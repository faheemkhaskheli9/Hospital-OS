# Implementation Tasks

Tracks the milestones in [PRD.md](PRD.md). Legend: [x] done · [~] partial · [ ] todo

## Milestone 1 — Foundation
- [~] **In progress — Django project scaffold + foundation** (branch `feat/m1-foundation`)
  - Django 5.2 project `config/`, env-driven settings (SQLite dev / Postgres prod), CI on Postgres 16
  - `hospitals` app: `Hospital` (tenant, MRN prefix + counter), `Membership` (user × hospital × role), `AuditEvent` (append-only)
  - `CurrentHospitalMiddleware`: hospital bound from session, validated against the user's active memberships; switch view
  - Role → permission map and `@require_perm` decorator
  - `patients` app: `Patient` with per-hospital MRN, register / search list / detail views; detail reads are audited
  - Tests: tenant isolation (other hospital's patient is 404), role denial, MRN sequencing, audit on read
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
