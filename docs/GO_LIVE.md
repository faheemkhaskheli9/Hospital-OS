# Pilot go-live runbook (v1.0)

Phase 4 of [V1_PLAN.md](V1_PLAN.md). Steps marked **owner** need the product owner or the pilot hospital;
the rest is the operator's. Tick each box in a copy of this file kept with the pilot's notes.

## 1. Staging (one week before)
- [ ] Server per OPERATIONS.md "Deploy" with its own `.env`, domain (e.g. `staging.<domain>`) and database.
- [ ] `docker compose up -d --build`; `curl https://staging.<domain>/healthz/` → `{"status": "ok"}`.
- [ ] `seed_demo TRAIN --name "Training Hospital"`; hand the role accounts to the trainers.
- [ ] Backups: install `deploy/crontab.example`; next morning `daily_check --backup-dir backups` shows a dump.
- [ ] Restore drill (OPERATIONS.md) done once on staging; time taken: ______.
- [ ] Error tracking: `SENTRY_DSN` set; trigger a test error and confirm the event has no patient data.

## 2. UAT with the role guides (owner)
Each role works through its guide in [guides/](guides/README.md) on the training hospital, then the
end-to-end scenario below. Log every problem in the issue log (section 6) as **blocker** (stops a patient's
care or loses money/data) or **later**.
- [ ] Reception: register (incl. a duplicate spelling), walk-in and appointment, rebook a visit on leave.
- [ ] Doctor: consultation, prescription with an allergy warning, lab order, admission orders, discharge.
- [ ] Nurse: chart with all seven NEWS2 parameters (see amber and red), MAR, sample collection, critical ack.
- [ ] Lab: receive, report a critical value, amend a result; the doctor sees it under Amended results.
- [ ] Pharmacy: receive stock, dispense OPD and ward medicines, stock count.
- [ ] Billing: payment, deposit, invoice, credit note, discount over the cap (admin), till close with a
      difference and its sign-off, cash report, CSV report.
- [ ] Admin: staff, reset sign-in, settings, audit log by MRN.
- [ ] Printouts on the hospital's own printers: receipt and prescription on the 80 mm printer, invoice,
      lab report and discharge summary on A4.
- [ ] **Owner sign-off**: no blocker open. Date: ______ Name: ______

## 3. Production set-up (owner decisions first)
- [ ] Decisions recorded (V1_PLAN "Decisions needed"): hosting and region, retention periods, 2FA roles.
- [ ] Production server deployed as staging; `DJANGO_2FA_ROLES` set; HSTS on once HTTPS is confirmed.
- [ ] `onboard_hospital "<name>" <PREFIX> <admin>`; the admin sets up the hospital (guides/admin.md).
- [ ] Legacy patients: `import_patients <PREFIX> patients.csv` dry run → duplicates reviewed with the
      hospital → `--commit`. Count imported: ______.
- [ ] Every staff account created; temporary passwords handed over in person.
- [ ] Training hospital deactivated on production (if created there).

## 4. Go-live day
- [ ] Backup taken before opening: `deploy/backup.sh`.
- [ ] Operator on site or on call for the first OPD session; reception starts registering at opening time.
- [ ] Midday: `daily_check --hours 6`; skim `docker compose logs web | grep -E " 5[0-9]{2} |ERROR"`.
- [ ] End of day: every cashier closed their till; cash report reviewed with the billing officer.

## 5. Hypercare (two weeks)
Every morning:
```bash
docker compose exec web python manage.py daily_check --backup-dir /backups   # or on the host with BACKUP_DIR
docker compose logs --since 24h web | grep -cE '" 5[0-9]{2} '                  # server errors in 24 h (want 0)
```
- [ ] Day 1–14: `daily_check` clean, or each item it lists followed up the same day.
- [ ] Fix blockers only (each with a test, through CI, deployed after a backup); everything else goes to the
      v1.1 list.
- [ ] One restore drill from a production dump during the two weeks.
- [ ] End of hypercare: V1_PLAN exit criteria met → tag the current `1.0.x` (CHANGELOG), update README.

## 6. Issue log
| Date | Role | What happened | Blocker? | Fixed in | Notes |
|---|---|---|---|---|---|
| | | | | | |
