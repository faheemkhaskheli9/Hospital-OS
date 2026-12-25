# Hospital-OS

Multi-hospital management system: patient registry, OPD, IPD, lab, pharmacy and
billing, with each hospital's data isolated. Built with Django and PostgreSQL.

- Product scope: [docs/PRD.md](docs/PRD.md)
- Architecture and rules (tenancy, audit, MRN, money): [docs/TRD.md](docs/TRD.md)
- Task status: [docs/TASKS.md](docs/TASKS.md)
- v1.0 release plan: [docs/V1_PLAN.md](docs/V1_PLAN.md); next: [docs/V1_1_PLAN.md](docs/V1_1_PLAN.md) (proposed)
- Role guides for training: [docs/guides/](docs/guides/README.md)

## What works today
- Hospitals as tenants; staff belong to one or more hospitals with a role in each.
- The working hospital is bound to the session and validated on every request;
  another hospital's records return 404.
- Patient registration with a per-hospital MRN (`A-000001`), search, and detail view.
- Duplicate-patient warning (name + DOB, phone or CNIC) before a new record is saved.
- Allergies: doctors and nurses record them on the patient page (removed with a
  reason, never deleted). They show as a red banner on the consultation, admission
  and pharmacy pages, and prescribing or ordering a matching medicine needs an
  explicit "still prescribe" tick, which is audited. Matching covers common
  drug classes, so a penicillin allergy also warns on amoxicillin.
- An append-only audit log of patient registrations **and** views; hospital admins
  read it at `/audit/`, filtered by patient MRN (every record of that patient:
  visits, prescriptions, lab orders, medicines, bills), user, action or date.
  Settings, staff-role, price and attending-doctor changes also record what
  changed ("price: 500.00 → 600.00").
- Hospital admins set their hospital's currency, allergy re-check window and
  discount cap (billing officers' discounts above it need the admin) at `/settings/`.
- Hospital admins manage staff (`/staff/`) and set up OPD departments and weekly
  doctor schedules, leave and holidays (`/opd/setup/`); doctors also enter and
  remove their own leave at `/opd/my-leave/`.
- Reception books appointments or issues walk-in tokens from the patient page;
  `/opd/queue/` shows today's queue (doctors see their own sittings) and marks
  visits seen or cancelled; a doctor calls a token in and everyone sees it as
  "In consultation".
- Doctors record the consultation (vitals, complaint, diagnosis, notes) for
  their own visits; doctors and nurses can read it. Entries are append-only: a
  correction is a new entry with a reason, and the earlier one stays visible.
  Vitals outside the adult reference range show a red H/L flag here and on the
  IPD nursing chart.
- IPD: admins set up wards, rooms and beds (`/ipd/setup/`); `/ipd/board/` shows
  every bed and who is in it. Reception or doctors admit from the patient page,
  nurses or doctors move a patient to another bed, and a doctor discharges with
  a printable discharge summary. One open stay per patient and per bed is
  enforced by the database.
- Inpatient medications: doctors order catalogue medicines (dose, frequency)
  on the admission page and stop them with a reason; nurses record each dose
  as given, held or refused, building an append-only medication
  administration record (MAR).
- Lab: admins keep the hospital's test catalogue (`/lab/setup/`) — code, sample
  type, unit and a reference range or reference text per test. Doctors order
  tests from a consultation or an admission (on a stay, a doctor other than
  the attending one ticks that they are covering, audited; ordering a test the patient
  already has open asks for confirmation, audited); nurses and lab techs move each
  sample through `/lab/worklist/` (collected → received → result), and
  `/lab/orders/<id>/` is the printable report with high/low flags. A result
  keeps the reference range it was read against. A test can have critical
  (panic) limits; a result beyond one is flagged LL/HH and shows in red as
  "Critical results (N)" in every doctor's and nurse's header until one of
  them acknowledges it at `/lab/critical/` (audited).
- Pharmacy: admins and pharmacists keep the medicine catalogue
  (`/pharmacy/medicines/`); pharmacists receive stock into batches with an
  expiry date and adjust it with a reason. Stock on hand is the sum of an
  append-only ledger, never below zero, with usable, expiring-soon and expired
  quantities and a low-stock flag per medicine. Pharmacists dispense OPD
  prescriptions from `/pharmacy/dispense/`: each line is matched to a
  catalogue medicine and stock is taken from the earliest-expiring usable
  batches. Ward medicines for inpatients' medication orders are issued the
  same way from `/pharmacy/ward/` and charged to the admission.
- Billing: admins set prices on `/billing/tariffs/` (consultation fee per
  department, bed rate per night per ward, lab test prices, medicine price per
  unit, and a list of services such as registration or ECG, picked on the bill
  at their fixed price). Every module posts charges at the price of the moment: booking a visit,
  ordering a lab test, dispensing, and bed nights at discharge (midnight census).
  Cancelling a visit or a lab test cancels its charge. Reception and billing
  staff see a patient's charges from the patient page, open each visit's or
  admission's bill, take payments (deposits while a patient is admitted,
  refunds of any credit once the bill is final) and issue numbered, printable
  invoices; admins and billing officers void a wrong invoice with a numbered
  credit note and re-issue it. An open admission shows a running bill with
  bed nights to date.
  Reception and billing staff add service charges priced by hand (registration
  fee, procedures); admins and billing officers give discounts and write off
  charges, each with a reason. Admins and billing officers read the daily cash report at `/billing/cash/`.
  Cashiers close their till at `/billing/till/` (cash counted vs. expected, with a reason for any difference).
- Reports: `/billing/reports/` shows, per day over a date range, the inpatient
  census (admissions, discharges, deaths, patients in a bed at midnight) with
  occupancy and average length of stay, OPD visits per department, and revenue
  by source next to the money collected, and downloads the same figures as CSV.

- Sign-in security: throttled sign-in, two-step sign-in (authenticator app) for admins in production,
  forced change of temporary passwords, and "Reset sign-in" for admins on `/staff/`.
- Clinical safety additions: doctors see and mark read lab results the lab amended; the duplicate check
  matches spelling variants of names; the nursing chart shows a NEWS2 score with amber/red bands.
- Tills start from an opening float, and large differences wait for a supervisor's sign-off.
- Receipts, invoices and prescriptions print on A4 or an 80 mm receipt printer.
- Go-live tools: `import_patients` (legacy records, dry run first), `seed_demo` (training hospital),
  `daily_check` (morning check), role guides in [docs/guides/](docs/guides/README.md), and the pilot
  runbook [docs/GO_LIVE.md](docs/GO_LIVE.md).

## Run locally
```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # .venv/bin/python on Linux/macOS
.venv/Scripts/python manage.py migrate
.venv/Scripts/python manage.py onboard_hospital "Demo Hospital" DEMO admin   # prints admin's password
.venv/Scripts/python manage.py runserver
```
Sign in as `admin` and open `/`. Onboarding, backups, restore, and exporting
and purging one hospital's data:
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Test
```bash
.venv/Scripts/python manage.py test
```
CI runs the checks, migration check, tests on PostgreSQL 16, `check --deploy`,
`pip-audit`, a browser smoke test and a build of the production image. The
browser test runs locally with `pip install -r requirements-dev.txt`,
`python -m playwright install chromium` and `BROWSER_TESTS=1 python manage.py test smoke`.

## Deploy
`docker compose up -d --build` after filling `.env` from `.env.example`:
PostgreSQL 16, the app (gunicorn) and Caddy with automatic TLS. Details,
backups and sign-in security: [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Configuration
SQLite by default. For PostgreSQL set `DB_ENGINE=django.db.backends.postgresql`
and `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`. Production needs
`DJANGO_DEBUG=0`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, and the
`DJANGO_SECURE_HSTS_*` settings; optional `DJANGO_2FA_ROLES`,
`LOGIN_LOCKOUT_*`, `SENTRY_DSN`, `DJANGO_ADMIN_ENABLED`, `DJANGO_LOG_LEVEL`.
