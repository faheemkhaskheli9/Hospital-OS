# Hospital-OS — working notes for Claude

Multi-hospital management system (Django 5.2, PostgreSQL in prod/CI, SQLite locally).
Read these before changing behaviour — they are the source of truth:

- `docs/PRD.md` — product scope and non-negotiables
- `docs/TRD.md` — architecture rules (tenancy, RLS, audit, MRN, money)
- `docs/TASKS.md` — what is done, partial, and the known gaps
- `docs/OPERATIONS.md` — DB roles, backups, deploy

## Commands
```bash
python manage.py check
python manage.py makemigrations --check --dry-run   # must say "No changes detected"
python manage.py test                               # full suite: ~12 s, 104 tests
python manage.py test <app>                          # one app
```
Tests use a fast password hasher (`config/settings.py`, test runs only) — that
is why the suite is quick; don't remove it. Avoid `--parallel`: without `tblib`
installed it turns a test failure into an unreadable pickling error.
CI (`.github/workflows/ci.yml`) also runs the suite on PostgreSQL 16 and
`check --deploy`. Two RLS tests are skipped on SQLite; CI is their only run.

## Rules that must never break
1. **Tenancy.** Every tenant row is fetched with `filter(hospital=request.hospital)`
   or `get_object_or_404(..., hospital=request.hospital)`. Another hospital's row
   is a **404, never a 403**. Never read the hospital from a URL or form field.
2. **New model with a `hospital` FK** → ship a new RLS migration in
   `hospitals/migrations/` with its own `TENANT_TABLES = ["<app>_<model>"]` and
   `rls.policies(TENANT_TABLES)`, depending on the previous RLS migration and the
   model's migration (copy `0007_rls_allergy.py`). A test fails if you forget.
3. **Permissions.** Views declare `@require_perm("area.action")`; new permissions
   go in `hospitals/permissions.py::ROLE_PERMISSIONS`.
4. **Audit.** Writes **and reads** of patient data call `AuditEvent.record` /
   `record_many`. Never put clinical content or search text in an event. If the
   new object belongs to a patient, add it to `PATIENT_LINKS` in
   `hospitals/views.py` so the audit MRN filter finds it.
5. **Append-only clinical data.** Corrections are new entries with a reason;
   never update or delete consultations, MAR lines, results, stock ledger rows.
6. **Money.** `DecimalField(max_digits=12, decimal_places=2)`, `Decimal("…")`
   literals, no floats.
7. **Migrations.** Every model change ships its migration; data migrations need
   a reverse (a no-op is fine if documented).
8. Don't register `Patient` (or other patient data) in Django admin — it bypasses
   tenant scope and the read audit.

## Workflow
- Branch per change: `feat/<short-name>` or `fix/<short-name>` (CI runs on both).
- Plan first for anything touching more than one app (use the Plan agent).
- Each feature ships tests in the app's `tests.py`: at minimum permission 403,
  cross-hospital 404, and the audit event.
- When done, add a `docs/TASKS.md` entry in the existing style: **Why**, what
  changed, Tests (+N, suite total), **Not covered yet**.
- Before declaring done, run the `hospital-reviewer` agent on the diff and fix
  what it reports. `/ship-feature` runs this whole loop.
- Commit messages: `feat: …` / `fix: …` / `docs: …`, imperative, one line summary.
