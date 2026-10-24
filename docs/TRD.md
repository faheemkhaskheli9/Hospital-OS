# Hospital-OS — Technical Requirements

## Stack
- Django 5.2 (server-rendered templates + Django admin), Python 3.12+.
- PostgreSQL in production and CI; SQLite allowed for local development.
- Modular monolith: one Django project (`config/`), one app per module
  (`hospitals`, `patients`, then `opd`, `ipd`, `lab`, `pharmacy`, `billing`).

## Multi-tenancy
Tenant = `hospitals.Hospital`. Every tenant-owned table has a non-null
`hospital` foreign key.

- **Binding.** `hospitals.middleware.CurrentHospitalMiddleware` sets
  `request.hospital` and `request.membership` from the session. The session
  value is only written by the hospital-switch view after checking the user
  has an active membership there. The hospital is never taken from a URL or
  form parameter on a data request.
- **Scoping.** Views fetch tenant rows only through
  `Model.objects.filter(hospital=request.hospital)` (or
  `get_object_or_404(..., hospital=request.hospital)`). A row from another
  hospital is a 404, never a 403, so its existence is not leaked.
- **Second layer.** PostgreSQL row-level security (`hospitals` migration
  `0003`) on every table with a `hospital_id` except `Membership`, keyed on the
  `app.hospital_id` session setting that `CurrentHospitalMiddleware` sets for
  the request and clears after it. A missed filter returns no foreign rows and
  cannot write one. Unset means unrestricted (migrations, commands, requests
  with no hospital bound). The app's DB role must not be a superuser or have
  `BYPASSRLS` (see OPERATIONS.md).

## Authorization
Roles live on `Membership.role`. `hospitals.permissions.ROLE_PERMISSIONS`
maps each role to a set of permission strings (`patient.view`,
`patient.register`, ...). Views declare what they need with
`@require_perm("...")`. Permissions are code, not data, until a hospital needs
custom roles.

## Audit
`hospitals.AuditEvent` is append-only: time, hospital, actor, action,
object type, object id, IP. Recorded for writes **and** reads of patient
records. It never stores clinical content. It is not pruned on the clinical
data's schedule. Retention: events stay online for `AUDIT_RETENTION_DAYS`
(default 730, at least 365); `manage.py archive_audit_log` moves older ones to a
gzipped fixture file and deletes them (see OPERATIONS.md "Audit log
retention"). The archive is kept with the backups for the period agreed with
each customer.

## Identifiers
- MRN (medical record number) is per hospital: `<hospital.mrn_prefix>-<n>`,
  `n` from a counter on the hospital row taken with `select_for_update`
  inside the registration transaction. Unique on `(hospital, mrn)`.

## Money
`DecimalField(max_digits=12, decimal_places=2)`, currency per hospital
(default PKR). No floats anywhere in billing.

## Quality gates (CI)
`manage.py check`, `makemigrations --check`, `manage.py test` on PostgreSQL 16,
`check --deploy` with production settings.

## Configuration
Environment variables, same names as Academy-Management:
`DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `DB_ENGINE`,
`DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`.
