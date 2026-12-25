# Operations runbook

## Deploy (single host, Docker)
The repository ships a production stack: `Dockerfile` (gunicorn, static files
served by WhiteNoise, non-root user) and `docker-compose.yml` (PostgreSQL 16,
the app, Caddy with automatic TLS).
```bash
cp .env.example .env            # fill in every value; keep .env out of git and backups
docker compose up -d --build    # first start creates the database and the app role, then migrates
docker compose exec web python manage.py onboard_hospital "City General Hospital" CGH cityadmin
```
- `deploy/initdb.sh` creates the app role `APP_DB_USER` on the first start of
  the database volume: it owns the database but is **not** superuser and has
  no `BYPASSRLS`, so row-level security applies (see "Database roles").
  `POSTGRES_USER` stays the superuser for backups and restores.
- The web container runs `migrate` before it starts (`RUN_MIGRATIONS=1`).
  Take a backup before deploying a release that migrates.
- Upgrade: `git pull && docker compose up -d --build web`. Roll back: check out
  the previous tag and the same command; a release that migrated needs the
  backup taken before it (migrations are not reversed automatically).
- `GET /healthz/` answers 200 `{"status": "ok"}` when the database answers and
  every migration is applied, else 503; no sign-in, no tenant data. It is
  exempt from the HTTPS redirect for load balancers, which must send a host
  listed in `DJANGO_ALLOWED_HOSTS` (the compose file adds `web` and `localhost`).
- Logs go to stdout (`docker compose logs web`), one line per record with the
  request id; the response header `X-Request-ID` carries the same id, so a
  user's report ("it failed at 10:42") can be matched. A proxy's
  `X-Request-ID` is reused when it sends one.
- Error tracking: set `SENTRY_DSN` (optional, `SENTRY_ENVIRONMENT`,
  `APP_RELEASE`). Events keep the URL path, method, exception types and stack
  only: request body, query string, cookies, headers, user, breadcrumbs, local
  variables and exception/log message texts are removed before sending
  (`config/ops.py`), so no patient data leaves.
- Scheduled jobs: install `deploy/crontab.example` on the host (daily
  `deploy/backup.sh` + off-host copy, monthly audit archive). The restore drill
  stays manual.

## Sign-in security
- **Throttling**: a username is refused for `LOGIN_LOCKOUT_MINUTES` (15) after
  `LOGIN_LOCKOUT_ATTEMPTS` (5) failures in that window since its last success,
  or 5 wrong authenticator codes since its last passed code (signing in again
  does not reset those); an address after `LOGIN_LOCKOUT_IP_ATTEMPTS` (30).
  The admin site's login goes through the same form.
- **Client address**: behind the compose stack's proxy every request would come
  from the proxy, so `DJANGO_TRUST_X_FORWARDED_FOR=1` (set in
  `docker-compose.yml`) takes the client address from the last
  `X-Forwarded-For` entry for throttling and the sign-in and audit logs. Set it
  only when the app is reachable through your own proxy alone.
- **Two-step sign-in**: roles in `DJANGO_2FA_ROLES` (default `admin` in
  production) and every superuser set up an authenticator app (TOTP) at their
  first sign-in and enter its code at every sign-in. Five wrong codes sign the
  user out.
- **Temporary passwords** (new staff, `onboard_hospital`, resets) must be
  changed at the first sign-in; nothing else opens until then.
- **Lost password or phone**: the hospital admin uses "Reset sign-in" on
  `/staff/` (new temporary password shown once, authenticator forgotten,
  audited as `staff.reset_sign_in`). It is refused for other admins, for accounts
  that also work in another hospital and for superusers; the operator resets those:
  `docker compose exec web python manage.py reset_sign_in <username>`.
- Every sign-in, failure, lockout and second-factor check is kept in
  `SignInEvent`, readable by superusers in `/admin/` (superusers only; set
  `DJANGO_ADMIN_ENABLED=0` to remove it).

## Onboard a hospital
```bash
python manage.py onboard_hospital "City General Hospital" CGH cityadmin [--currency PKR]
```
- Creates the `Hospital` (tenant), its first **admin** membership and a
  `hospital.onboard` audit event (no actor: it was run from the shell), all in
  one transaction. Bad input (MRN prefix taken or not `A-Z0-9`, bad username)
  creates nothing.
- An unknown username becomes a new account; its temporary password is printed
  **once**. Hand it over out of band. An existing account (e.g. a group admin of
  several hospitals) joins with its password unchanged.
- The MRN prefix cannot be changed once patients are registered (printed MRNs
  carry it), so agree on it with the hospital first.
- The new admin then signs in and sets up the hospital in order: `/staff/`,
  `/opd/setup/`, `/ipd/setup/`, `/lab/setup/`, `/pharmacy/medicines/`,
  `/billing/tariffs/`. List the services reception may bill under Tariffs:
  only admins and billing officers can bill a hand-priced "Other" service.
- **Allergy re-check window**: an outpatient's "no known allergies" older than
  `allergy_recheck_months` (default 12; `0` = never) is asked again before
  prescribing. Agree it with the hospital's clinical lead; the hospital admin
  sets it at `/settings/` (0–120 months, audited). The currency is set there
  too, until the first charge is posted; after that it is locked, because it
  is only a label on amounts already billed.

## Import existing patients (go-live)
```bash
docker compose cp patients.csv web:/tmp/patients.csv
docker compose exec web python manage.py import_patients CGH /tmp/patients.csv            # dry run: report only
docker compose exec web python manage.py import_patients CGH /tmp/patients.csv --commit   # import
```
- UTF-8 CSV with the header `mrn,full_name,sex,date_of_birth,phone,cnic,address`; only `full_name` and
  `sex` (M/F/O or male/female/other) are required, dates as `YYYY-MM-DD`. Excel: "CSV UTF-8".
- Every row is checked like the registration form. Any row with an error stops the whole import
  (nothing saved); the report gives the line numbers.
- Possible duplicates (same phone or CNIC as an existing patient or an earlier row, or a matching name
  with the same date of birth) are listed and **skipped**; check them with the hospital, then re-run with
  `--allow-duplicates` only if they are different people.
- A legacy `mrn` is kept (so old files still match); rows without one get the next MRN. The counter
  moves past any kept MRN in the hospital's own format. Each patient gets a `patient.import` audit event.
- Allergies are not imported: the system asks for allergy status at the first prescription.

## Training hospital
```bash
docker compose exec web python manage.py seed_demo TRAIN --name "Training Hospital" --patients 40
```
A new hospital with one account per role (`train-admin`, `train-receptionist`, `train-doctor`, …) sharing a
password printed once, departments with Monday–Saturday sittings, wards and beds, lab tests, medicines in
stock, services and sample patients. Refused for a prefix that exists. Use it for training and UAT only;
deactivate it before go-live (`/admin/` → Hospitals → untick active).

## Load check
`scripts/load_check.py` fills an **empty scratch database** with one large hospital (default 100,000
patients, 200,000 visits with charges, 100,000 payments, 5,000 past stays, 160 open stays, 20,000 lab orders,
1,000,000 audit events over two years) and times the busiest pages; over 1 s is marked SLOW. Run it before
a release that changes a list, report or the audit viewer (instructions in the script's docstring).
Last run (2026-11-30, PostgreSQL 16, one laptop core): every page under 0.55 s; slowest the 92-day report
(0.54 s) and the lab worklist (0.50 s, 2,000 open tests).

## Database roles (row-level security)
Tenant tables have PostgreSQL row-level security (hospitals migration `0003`):
each request only sees and writes its own hospital's rows, even if a view
forgets its filter. It only works if the app's role is subject to it:
- `DB_USER` for the web app must **not** be a superuser and must not have
  `BYPASSRLS` (both skip every policy). It may own the tables (`FORCE ROW LEVEL
  SECURITY` covers the owner). Check:
  `SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user;`
  must return `f | f`.
- Migrations and management commands run with no hospital set, which the
  policy treats as "all hospitals", so they need no special role.
- Backups and restores need a superuser or a `BYPASSRLS` role (`$DB_ADMIN_USER`
  below): plain `pg_dump`/`pg_restore` stop with an error on a table with
  forced row security, and `--enable-row-security` is no fix (COPY does not
  support it). If the managed provider offers neither, ask before onboarding.

## What to back up
The PostgreSQL database is the only state: there are no uploaded files, and
static files are rebuilt by `collectstatic`. Keep the environment variables
(`DJANGO_SECRET_KEY`, `DB_*`) in the secret store, not in the backup.
All hospitals share one database, so one dump covers every tenant.

## Back up (daily, plus before every deploy that migrates)
```bash
pg_dump -Fc -h "$DB_HOST" -U "$DB_ADMIN_USER" -d "$DB_NAME" -f "hospitalos-$(date +%F-%H%M).dump"
```
- Custom format (`-Fc`) is compressed and restores selectively with `pg_restore`.
- The dump holds patient data: store it encrypted, off the database host, with
  access limited to operators. Keep e.g. 14 daily + 12 monthly copies; the
  retention period is agreed with each customer (see TRD "Audit").
- A dump is a point in time. For less than a day of possible loss, enable WAL
  archiving / point-in-time recovery (or the managed provider's PITR).

## Restore
1. Stop the app (no writes during restore).
2. Restore into a **new** database, never over the live one:
   ```bash
   createdb -h "$DB_HOST" -U "$DB_ADMIN_USER" -O "$DB_USER" hospitalos_restore
   pg_restore -h "$DB_HOST" -U "$DB_ADMIN_USER" -d hospitalos_restore hospitalos-YYYY-MM-DD-HHMM.dump
   ```
   Ownership is kept from the dump, so the app role (`$DB_USER`) must exist on
   the target server and still owns its tables after the restore.
3. Point the app at it (`DB_NAME=hospitalos_restore`) and check:
   ```bash
   python manage.py migrate --check        # exits non-zero if the code expects newer migrations
   python manage.py check
   ```
   If the dump predates the deployed code, run `python manage.py migrate`.
4. Start the app, sign in, open the patient list and a recent bill.
5. Keep the old database until the restore is confirmed, then drop it.

Restoring one hospital alone is not supported: tenants share tables, so a
full restore rolls back every hospital. For one hospital's mistake, restore to
a scratch database and copy the needed rows by hand.

## Export one hospital (offboarding, data requests)
A per-hospital `pg_dump` is impossible (shared tables), so one hospital's data
leaves as a Django fixture:
```bash
python manage.py export_hospital CGH cgh-export-2026-10-06.json
```
- Takes the hospital's MRN prefix. Writes the hospital row, its staff accounts
  (username, name, email, active, joined — **no password hashes**), memberships
  and every row of every tenant table, including the audit log, then prints a
  count per table. Read-only apart from one `hospital.export` audit event.
- Never overwrites: an existing file name is refused.
- The file holds patient records. Treat it like a backup: encrypted, handed
  over through an agreed secure channel, deleted from the server afterwards.
- The format is Django's JSON fixture format, readable by
  `python manage.py loaddata` on an empty database of the same code version.
  Accounts load with no password and cannot sign in until one is set
  (`python manage.py changepassword <username>`).
- Exporting does not deactivate or delete the hospital. Deactivate it in
  `/admin/` (`is_active` off) to stop sign-ins; deleting its rows is the
  separate step below.

## Purge one hospital (end of offboarding)
Deletes a leaving hospital's records from the shared database. It cannot be
undone except from a backup, so agree it in writing with the hospital first,
and check that local law lets you delete its medical records rather than keep
them for a retention period.
1. Deactivate the hospital in `/admin/` (`is_active` off), so no one can
   work in it.
2. Export it (above) and confirm the hospital has received the file.
3. Dry run: `python manage.py purge_hospital CGH` prints the rows per table
   that would go and deletes nothing.
4. Purge: `python manage.py purge_hospital CGH --confirm CGH`.

The command refuses while the hospital is active, without a `hospital.export`
in the last 7 days, or when any staff member has an audit event after the last
export (export again). Everything goes in one transaction, which rolls back if
any row elsewhere still points at a deleted one. **Kept** as the tombstone: the
inactive hospital row, its audit log (who touched which record and when, no
clinical content) and a `hospital.purge` event. Staff accounts are kept too
(they may work at other hospitals); deactivate any that no longer need to sign
in. Last night's backups still hold the purged rows until they age out of
retention.

## Audit log retention (monthly)
Every patient page view adds audit rows, so the log outgrows the clinical
tables. Events older than `AUDIT_RETENTION_DAYS` (env, default 730 days,
minimum 365) leave the database. Two ways, same code:

**Web (platform operator):** sign in as a superuser and open
`/audit/retention/` ("Audit retention" in the header). It lists events online
and due per hospital, archives with one button into `AUDIT_ARCHIVE_DIR` (env,
default `audit-archives/` in the project; named `audit-<local time>.jsonl.gz`)
and lists the archive files for download. Hospital admins get 403: one run
covers every hospital. Copy the files from that directory to off-host storage.

![Audit retention page](screenshots/audit_retention_page.png)
![After archiving](screenshots/audit_retention_archived.png)

**Shell:**
```bash
python manage.py archive_audit_log audit-$(date +%F).jsonl.gz
```
- Writes the old events, oldest first, as a gzipped JSON-lines fixture, syncs
  it to disk, then deletes exactly those rows in one transaction (a count
  mismatch rolls back and removes the file). `--days N` overrides the setting.
- Never overwrites: an existing file name is refused and nothing is deleted.
- Adds one `audit.archive` event (no actor) per hospital that lost events.
  Nothing to archive → no file, no event.
- Take the nightly dump first, then archive. Store the file like a backup
  (encrypted, off-host) for the retention period agreed with each customer.
- To search an archive, load it into a scratch database of the same code
  version: `python manage.py loaddata audit-YYYY-MM-DD.jsonl.gz`.

![archive_audit_log run](screenshots/archive_audit_log.png)

## Restore drill (monthly)
With the compose stack, restore last night's dump into a scratch database on the same server:
```bash
docker compose exec -T db createdb -U postgres -O hospitalos_app hospitalos_drill
docker compose exec -T db pg_restore -U postgres -d hospitalos_drill < backups/hospitalos-YYYY-MM-DD-HHMM.dump
docker compose run --rm -e RUN_MIGRATIONS=0 -e DB_NAME=hospitalos_drill web python manage.py migrate --check
docker compose exec -T db dropdb -U postgres hospitalos_drill   # after comparing counts
```

Do steps 2-3 against a scratch database from last night's dump, then compare
counts with production:
```bash
python manage.py shell -c "from patients.models import Patient; from hospitals.models import AuditEvent; print(Patient.objects.count(), AuditEvent.objects.count())"
```
Record the date, dump size and restore time. A backup that has never been
restored is not a backup.
