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
- [ ] Staff management UI for hospital admins (invite, change role, deactivate)
- [ ] Duplicate-patient warning on registration (same name + DOB / phone / CNIC)

## Milestone 2 — OPD
- [ ] Departments and doctor schedules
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
