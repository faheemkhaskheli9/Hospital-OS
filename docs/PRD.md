# Hospital-OS — Product Requirements

## Problem
Small and mid-size private hospitals run on paper registers, spreadsheets, and
disconnected billing tools. A patient's history is scattered, OPD queues are
managed by shouting names, beds are tracked on a whiteboard, and the cash
counter cannot reconcile what was billed against what was dispensed or tested.

## Product
A web-based hospital management system (HMS) that covers the patient journey
end to end: registration → OPD → admission (IPD) → lab → pharmacy → billing →
discharge. Multi-hospital SaaS from day one: one deployment serves many
hospitals, each fully isolated.

**Assumed first market (to validate):** private hospitals and clinics in
Pakistan — PKR billing, CNIC as an optional patient identifier, Asia/Karachi
time zone, English UI first.

## Personas and roles
| Role | Does |
|---|---|
| Hospital admin | Sets up departments, staff, tariffs, wards; sees reports |
| Receptionist | Registers patients, books/queues OPD visits, collects payments |
| Doctor | Sees queue, writes consultation notes, orders labs, prescribes, admits |
| Nurse | Ward/bed board, vitals, medication administration |
| Lab technician | Receives orders, enters results |
| Pharmacist | Dispenses prescriptions, manages stock |
| Billing officer | Invoices, payments, discharge settlement |

A user can belong to several hospitals with a different role in each.

## Scope by milestone
See [TASKS.md](TASKS.md) for status.

1. **Foundation** — hospitals (tenants), staff memberships and roles, audit
   log, patient registry with per-hospital MRN.
2. **OPD** — departments, doctor schedules, appointments and walk-in queue
   tokens, consultation notes (vitals, complaint, diagnosis), prescriptions.
3. **IPD** — wards, rooms, beds, admission/transfer/discharge, bed board,
   nursing notes, discharge summary.
4. **Lab** — test catalogue, orders from OPD/IPD, sample tracking, results
   with reference ranges, printable report.
5. **Pharmacy** — medicine catalogue, batches with expiry, stock movements,
   dispensing against prescriptions.
6. **Billing** — tariffs, charges from every module, invoices, payments,
   deposits, IPD running bill, daily cash report.
7. **Reports & SaaS ops** — census, revenue, hospital onboarding, backups.

**v1.0** (first pilot hospital): milestones 1–7, the safety items of the improvement plan, production
hardening and go-live tooling — see [V1_PLAN.md](V1_PLAN.md) and [CHANGELOG](../CHANGELOG.md).

## Non-negotiables
- **Patient data never crosses hospitals.** A user only sees the hospital
  they are currently working in, and only what their role allows.
- **Every access to a patient record is audited** — reads included.
- **Admins prove a second factor** at sign-in in production; sign-in attempts are throttled and logged.
- Money is computed by deterministic code with `Decimal`, never floats.
- Clinical records are append-only in spirit: corrections are new entries,
  not silent overwrites.

## Out of scope (for now)
- Insurance/claims integration, HL7/FHIR interfaces, PACS/imaging.
- Patient-facing mobile app or portal.
- Payroll/HR, general-ledger accounting.
- AI diagnosis or clinical decision support.
