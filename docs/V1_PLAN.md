# Hospital-OS — v1.0 Release Plan

v1.0 = the first version a real hospital runs its daily work on (one pilot
hospital, then open to more). All 7 PRD milestones are done; v1 closes the
safety gaps still open, makes the app deployable and operable, and proves it
with a pilot.

## Status (2026-11-30)
Phases 1–3 are done, Phase 4's tooling is ready, CI is green, and `v1.0.0` is tagged (see
[CHANGELOG](../CHANGELOG.md) and [TASKS.md](TASKS.md) "v1.0 release"). The owner chose to tag before the
pilot, so the pilot exit criterion is moved after the release: the decisions below, staging UAT, the pilot
go-live and two weeks of hypercare still run with [GO_LIVE.md](GO_LIVE.md), and their fixes ship as 1.0.x.

## Exit criteria
- Every task in "Must have" below is `[x]` in [TASKS.md](TASKS.md).
- A pilot hospital has run registration → OPD → IPD → lab → pharmacy →
  billing for 2 weeks with no data-isolation, audit or money defect open.
- Production deploy is one documented command; backup restore drill passed.
- CI green: checks, migrations, tests on PostgreSQL, `check --deploy`,
  dependency scan, browser smoke test.
- `v1.0.0` tagged with a CHANGELOG. (Done 2026-11-30, before the pilot, by the owner's decision.)

## Phase 1 — Clinical and money gaps (must have) ✅
From the improvement plan in TASKS.md, patient-safety first.

| # | Task | Why for v1 |
|---|---|---|
| 31 ✅ | Amended lab result seen by the ordering doctor | A changed result nobody reads is a safety risk |
| 32 ✅ | Name spelling variants in duplicate-patient check | Duplicate records hide allergies |
| 33 ✅ | NEWS2 early-warning score on the nursing chart | Deterioration shown as one number |
| 24 ✅ | Opening float on till close | Till closes are wrong without it |
| 25 ✅ | Supervisor sign-off for till differences | Cash control the pilot will ask for |
| 8 ✅ | Mark task 8 (audit log retention) done | Implemented (`archive_audit_log`, `/audit/retention/`); list not updated |

Post-v1 (nice to have): 28 discount approval request, 29 OPD waiting-time
report, 34 change detail on remaining setup edits.

## Phase 2 — Production hardening (must have) ✅
1. **App server and static files** — `gunicorn` + `whitenoise` pinned in
   `requirements.txt`; `collectstatic` in the deploy.
2. **Container** — `Dockerfile` + `docker-compose.yml` (app, PostgreSQL 16,
   reverse proxy with TLS); non-superuser, no-`BYPASSRLS` DB role created by
   an init script.
3. **Error pages** — `403.html`, `404.html`, `500.html` that leak nothing.
4. **Health check** — `/healthz/` (DB reachable, migrations applied), no auth,
   no tenant data.
5. **Logging and monitoring** — `LOGGING` to stdout with request id; error
   tracking (e.g. Sentry) with PII scrubbing — no patient fields in events.
6. **Login protection** — lockout/throttle after failed sign-ins (audited);
   staff password change page; admin-triggered password reset.
7. **Two-factor sign-in for admins** (TOTP) — admins can read the audit log
   and every patient.
8. **Restrict `/admin/`** — superusers only, or behind an env flag in production.
9. **Scheduled jobs** — daily `pg_dump`, weekly `archive_audit_log`,
   monthly restore drill; documented cron/systemd timers in OPERATIONS.md.
10. **CI additions** — `pip-audit`, a Playwright smoke test (sign in, register,
    book, admit, order lab, dispense, invoice), build of the Docker image.

## Phase 3 — Pilot readiness (must have) ✅
1. **Patient import** — `import_patients <prefix> <file.csv>`: dry run,
   duplicate check, MRN kept or issued, audited. Go-live needs existing records.
2. **Demo data** — `seed_demo <prefix>`: departments, doctors, wards, tariffs,
   tests, medicines, sample patients for training.
3. **Load check** — seed 100k patients / 1M audit events; list, search, bed
   board, reports and audit viewer under 1 s; add indexes where not.
4. **Print check** — prescription, lab report, discharge summary, invoice,
   receipt on A4 and 80 mm thermal.
5. **Role guides** — one page per role in `docs/guides/` (reception, doctor,
   nurse, lab, pharmacy, billing, admin).
6. **Security review** — tenant isolation (RLS on every table, 404 not 403),
   permission matrix test per role and URL, session and CSRF settings.

## Phase 4 — Pilot and release (runbook ready; needs the owner)
1. Deploy to staging; owner's UAT with the role guides.
2. Go-live at the pilot hospital: onboard, import patients, train staff.
3. Two weeks of hypercare: daily check of errors, till closes, audit, backups.
   Fix blockers only; log the rest for v1.1.
4. Tag `v1.0.0`, write `CHANGELOG.md`, update README and PRD.

Ready: [GO_LIVE.md](GO_LIVE.md) (staging, UAT checklist per role, production set-up, go-live day,
hypercare, issue log), `manage.py daily_check` for the hypercare mornings, `CHANGELOG.md` at
`1.0.0-rc.1`, README and PRD updated.

## Order of work
Phase 1 (31, 32, 33, 24, 25) → Phase 2 (1–5, then 6–10) → Phase 3 →
Phase 4. Phase 2 items 1–4 can run beside Phase 1. One task per commit, each
recorded in TASKS.md as before.

## Decisions needed from the owner
- **Hosting**: VPS vs managed cloud, and region (data residency).
- **Pilot hospital**: which one, go-live date, legacy data format.
- **Retention**: medical-record and audit-archive periods to state in contracts.
- **2FA scope**: admins only, or every role.
- **Thermal printers**: models in use at the pilot.

## Out of v1
Unchanged from the PRD: insurance/claims, HL7/FHIR, PACS, patient portal,
payroll/HR, general ledger, AI decision support. Also: Urdu UI, SMS/WhatsApp
reminders, self-service hospital sign-up.
