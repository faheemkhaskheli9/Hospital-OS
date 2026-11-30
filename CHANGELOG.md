# Changelog

## 1.0.0 — 2026-11-30
First release ([docs/V1_PLAN.md](docs/V1_PLAN.md)). Tagged by the owner's decision before the pilot: the
two-week pilot with hypercare ([docs/GO_LIVE.md](docs/GO_LIVE.md)) is still to run, and its fixes go into
1.0.x releases.

### Clinical safety
- Amended lab results are listed to the ordering and attending doctor until they mark them read.
- Duplicate-patient check matches spelling variants (Muhammad / Mohammad, Ayesha / Aisha) and initials.
- NEWS2 early-warning score on the nursing chart (oxygen and ACVPU added), amber / red bands.

### Money
- Opening float on till close; differences above a per-hospital threshold need a supervisor's sign-off,
  listed on the cash report until done.

### Security
- Sign-in throttling per username and per address; sign-in log (`SignInEvent`).
- Two-step sign-in (authenticator app) for admins and superusers in production.
- Temporary passwords must be changed at first sign-in; admins reset a staff member's sign-in.
- `/admin/` for superusers only; e-mail password reset removed.
- Django 5.2.19 (pip-audit found known issues in 5.2.6).

### Operations
- Docker image and compose stack (PostgreSQL 16, gunicorn, Caddy TLS), app database role without RLS bypass.
- `/healthz/`, request ids in logs, optional Sentry with patient data scrubbed, error pages.
- `deploy/backup.sh`, crontab example, `daily_check`, `import_patients`, `seed_demo`, `reset_sign_in`.
- Audit log indexes and faster report; load check script (100k patients, 1M audit events: every page < 0.6 s).
- A4 and 80 mm receipt-printer layouts.

### Quality
- CI: dependency audit, browser smoke test of a full patient journey with print checks, image build and
  health check; permission matrix over every route and role.
- Role guides in `docs/guides/`.

## Before 1.0
Milestones 1–7 of the PRD and the improvement plan: see [docs/TASKS.md](docs/TASKS.md).
