# Implementation Tasks

Tracks the milestones in [PRD.md](PRD.md). Legend: [x] done · [~] partial · [ ] todo

## Milestone 1 — Foundation
- [x] **Django project scaffold + foundation** (branch `feat/m1-foundation`, 2026-10-03)
  - Django 5.2 project `config/`, env-driven settings (SQLite dev / Postgres prod), 8-hour idle session expiry, CI on Postgres 16 with `check --deploy`
  - `hospitals` app: `Hospital` (tenant, MRN prefix + counter), `Membership` (user × hospital × role), `AuditEvent` (append-only; save-after-create and delete raise; read-only in admin)
  - `CurrentHospitalMiddleware`: hospital bound from the session, re-validated against the user's active memberships on every request (a deactivated membership loses access at once); single-membership users are bound automatically; `/hospital/choose/` switch view rejects hospitals the user is not in (404)
  - `hospitals/permissions.py`: role → permission map and `@require_perm` decorator (login → hospital bound → permission, else 403)
  - `patients` app: `Patient` (name, sex, DOB, phone, CNIC with format check, address) with MRN `<prefix>-000001` allocated under a row lock; register / search (name, MRN, phone, CNIC) / detail views; registration and every detail view write an `AuditEvent`
  - `Patient` deliberately not registered in Django admin: admin access would bypass the tenant scope and the read audit
  - Tests (`patients/tests.py`, 8): anonymous redirect, sequential MRN, cross-hospital 404 and not listed, doctor cannot register, read audited, audit append-only, multi-hospital choose + foreign-hospital rejection, deactivation
  - Not covered yet: the MRN lock under real concurrency (SQLite ignores `select_for_update`; CI runs on Postgres but has no concurrent test); list/search views are not audited (only detail and register)
- [ ] PostgreSQL row-level security as the second isolation layer
- [x] **Staff management UI for hospital admins** (branch `feat/m1-foundation`, 2026-10-03)
  - New permission `staff.manage` (admin role only); `/staff/` lists the current hospital's memberships (active first) and adds staff by username + role; header shows a "Staff" link to admins
  - Unknown username → new account with a random temporary password (`secrets.token_urlsafe`) shown once on the response page; existing user (e.g. from another hospital) joins without a password change; adding someone already on staff is a form error
  - `/staff/<id>/` (POST only) changes role / active flag; 404 for another hospital's membership, 403 on the admin's own membership (no self-demotion lockout), 400 on an invalid role
  - `staff.add` and `staff.update` write an `AuditEvent` (object = the membership; the new role is not stored in the event)
  - Tests (`hospitals/tests.py`, 4): non-admin 403 + tenant-scoped list, new account + one-time password + audit + existing-user join + repeat rejected, role change + deactivation cuts access, self-edit 403 / foreign 404
  - Not covered yet: no email invite, no forced password change on first login, no "last active admin" guard beyond self-edit (another admin can still demote you)
- [x] **Duplicate-patient warning on registration** (branch `feat/m1-foundation`, 2026-10-03)
  - `possible_duplicates()` in `patients/views.py`: same-hospital patients matching name (case-insensitive) + DOB, or phone, or CNIC; up to 10 shown
  - A match re-renders the form with a warning table (MRN links to the record) and a "none of these is this patient" checkbox; the record is only saved once that box is ticked
  - Tests (2): CNIC match blocks until confirmed; name + DOB match found, a matching phone in another hospital is never shown
  - Not covered yet: exact match only (phone formats like `0300-1234567` vs `03001234567` and name spelling variants slip past); showing matches is not audited (same as list/search)

## Milestone 2 — OPD
- [x] **Departments and doctor schedules** (branch `feat/m1-foundation`, 2026-10-03)
  - New `opd` app: `Department` (hospital, name unique per hospital, active flag) and `DoctorSchedule` (hospital, doctor = the doctor's `Membership`, department, weekday 0=Mon…6=Sun, start/end time, slot length default 15 min; DB check `end_time > start_time`)
  - New permission `opd.setup` (admin only); `/opd/setup/` lists and adds departments and weekly sittings on one page (submit button `form=department|schedule` picks the form); header shows "OPD setup" to admins
  - Doctor and department choices are limited to the current hospital's active doctors / active departments, so another hospital's id (or a nurse's membership) is "not a valid choice"
  - Rejected: duplicate department name (case-insensitive, per hospital), end ≤ start, a sitting overlapping the same doctor's sitting on the same weekday (back-to-back is allowed; a doctor may sit in two departments on different hours)
  - `/opd/departments/<id>/toggle/` deactivates/reactivates (existing sittings stay, marked "(inactive)"); `/opd/schedules/<id>/delete/` removes a sitting; both 404 across hospitals
  - `opd.department.add`, `opd.department.update`, `opd.schedule.add`, `opd.schedule.delete` write an `AuditEvent`
  - Tests (`opd/tests.py`, 5): admin-only + tenant-scoped page, duplicate department rule, overlap/time validation, foreign/non-doctor/inactive choices rejected, toggle/delete tenant-scoped + audited
  - Not covered yet: no date-specific exceptions (leave, holidays), no editing a sitting (delete and re-add), schedules are not yet visible to receptionists/doctors — the appointments task will read them; deactivating a doctor's membership leaves their sittings in place
- [ ] Appointments and walk-in queue tokens
- [ ] Consultation: vitals, complaint, diagnosis, notes (append-only corrections)
- [ ] Prescriptions

## Milestone 3 — IPD
- [ ] Wards, rooms, beds; bed board
- [ ] Admission, transfer, discharge; discharge summary
- [ ] Nursing notes and vitals charting

## Milestone 4 — Lab
- [ ] Test catalogue with reference ranges
- [ ] Orders from OPD/IPD, sample tracking, results, printable report

## Milestone 5 — Pharmacy
- [ ] Medicine catalogue, batches with expiry, stock movements
- [ ] Dispensing against prescriptions

## Milestone 6 — Billing
- [ ] Tariffs and charges from every module
- [ ] Invoices, payments, deposits, IPD running bill, daily cash report

## Milestone 7 — Reports & SaaS ops
- [ ] Census and revenue reports
- [ ] Hospital onboarding, backups/restore runbook
