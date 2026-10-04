# Operations runbook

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
  `/billing/tariffs/`.

## What to back up
The PostgreSQL database is the only state: there are no uploaded files, and
static files are rebuilt by `collectstatic`. Keep the environment variables
(`DJANGO_SECRET_KEY`, `DB_*`) in the secret store, not in the backup.
All hospitals share one database, so one dump covers every tenant.

## Back up (daily, plus before every deploy that migrates)
```bash
pg_dump -Fc -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -f "hospitalos-$(date +%F-%H%M).dump"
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
   createdb -h "$DB_HOST" -U "$DB_USER" hospitalos_restore
   pg_restore --no-owner -h "$DB_HOST" -U "$DB_USER" -d hospitalos_restore hospitalos-YYYY-MM-DD-HHMM.dump
   ```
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

## Restore drill (monthly)
Do steps 2-3 against a scratch database from last night's dump, then compare
counts with production:
```bash
python manage.py shell -c "from patients.models import Patient; from hospitals.models import AuditEvent; print(Patient.objects.count(), AuditEvent.objects.count())"
```
Record the date, dump size and restore time. A backup that has never been
restored is not a backup.
