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
- [x] **Appointments and walk-in queue tokens** (branch `feat/m1-foundation`, 2026-10-03)
  - `opd.Visit`: hospital, patient, sitting (`DoctorSchedule`), date, token, kind (appointment / walk-in), status (waiting / seen / cancelled), booked by/at; DB unique `(schedule, date, token)`
  - One token sequence per sitting per date shared by appointments and walk-ins, so token order is queue order; allocated in `visit_book` with the sitting row locked (`select_for_update`); cancelled tokens are never reused, so a printed slip never matches two patients
  - `DoctorSchedule.capacity` = sitting length ÷ slot length caps **appointments** (cancelled ones free their slot); walk-ins are not capped
  - Rules (`VisitForm`): date not in the past, walk-in only for today, date's weekday must match the sitting's, patient not already waiting in that sitting; sitting choices limited to the current hospital's active doctors and departments (this is where receptionists now see the schedules)
  - New permissions: `opd.book` (admin, receptionist), `opd.queue` (admin, receptionist, doctor, nurse)
  - `/opd/book/<patient>/` (linked from the patient page as "Book appointment / walk-in token"); patient page lists the patient's OPD visits
  - `/opd/queue/`: today's visits by sitting and token; a doctor sees only their own sittings; header "OPD queue" link. `/opd/visits/<id>/status/` (POST) marks a waiting visit seen or cancelled — 400 once closed, 403 for another doctor's visit, 404 across hospitals
  - A sitting with visits can no longer be removed from OPD setup (400) — it would orphan the queue history
  - `opd.visit.add`, `opd.visit.seen`, `opd.visit.cancelled` write an `AuditEvent`
  - Tests (`opd/tests.py`, +5): token sequence + capacity + duplicate + audit, cancelled slot freed / token not reused / closed visit locked, date rules, tenant scope + doctor-only-own + doctor cannot book, sitting with visits not removable
  - Not covered yet: no per-slot appointment times (only sitting time + token); no "called / in consultation" state or token display screen; queue is today only (future appointments show on the patient page); no date exceptions (doctor leave) so appointments can be booked on a holiday; the token lock is untested under real concurrency (SQLite)
- [x] **Consultation: vitals, complaint, diagnosis, notes (append-only corrections)** (branch `feat/m1-foundation`, 2026-10-03)
  - `opd.Consultation`: one entry of a visit's record — hospital, visit, vitals (BP systolic/diastolic, pulse, temperature °C, respiratory rate, SpO₂, weight kg; all optional, range-checked by model validators), presenting complaint (required), diagnosis and notes (free text), written by/at
  - Append-only like `AuditEvent`: `save()` on an existing row and `delete()` raise. A correction is a new entry with `corrects` → the entry it replaces (one-to-one, so the history is a single chain) and a required `correction_reason`; DB constraint allows only one original (non-correction) entry per visit
  - New permissions: `opd.consult` (doctor) writes, `consultation.view` (doctor, nurse) reads. Only the doctor of the visit's sitting may write; any doctor or nurse of the hospital may read (continuity of care); receptionist/admin/lab/pharmacy/billing get 403; another hospital's visit is 404; a cancelled visit cannot be written (400)
  - `/opd/visits/<id>/consultation/`: newest entry marked "Current", earlier ones "Superseded" with the correction reason; the writing doctor gets a form pre-filled from the latest entry. Linked from the queue (doctors, nurses) and from seen visits on the patient page
  - Stale-form guard: the form carries the id of the entry it was based on; the save runs with the visit row locked and is refused if a newer entry exists, so a correction never silently overrides one the doctor did not see
  - First entry on a waiting visit marks it seen. `opd.consultation.add`, `opd.consultation.correct`, `opd.consultation.view` (object = the visit) and `opd.visit.seen` write an `AuditEvent` (no clinical content in the event)
  - Tests (`opd/tests.py`, +4): first entry → seen + audit, correction needs reason and keeps the original, view audited; stale form refused twice + SpO₂ > 100 rejected; model-level save/delete raise; roles (other doctor read-only, nurse read-only, receptionist 403, cancelled 400, foreign hospital 404)
  - Not covered yet: no ICD-10 coding (diagnosis is free text); nurses cannot record vitals on their own (vitals belong to the doctor's entry); no BMI or abnormal-value flags; consultation is not printable; queryset `.update()`/`.delete()` bypass the append-only guard (same as `AuditEvent`, closed by the planned DB-level controls)
- [x] **Prescriptions** (branch `feat/m1-foundation`, 2026-10-03)
  - `opd.Prescription` (hospital, visit, written by/at, cancelled by/at + reason) with `opd.PrescriptionItem` rows: medicine (free text), dose, frequency (OD / BD / TDS / QID / HS / SOS / STAT), days (1–365), instructions
  - Never edited: item `save()` on an existing row and `delete()` raise; the prescription itself only accepts `save(update_fields=…)` limited to the cancellation fields, and cannot be deleted. A wrong prescription is cancelled with a reason and a new one written, so what the patient may already hold stays on record
  - New permission `opd.prescribe` (doctor). Only the doctor of the visit's sitting writes or cancels; the visit needs at least one consultation entry and must not be cancelled (400). Reading/printing uses `consultation.view` (doctor, nurse); receptionist 403, another hospital 404
  - `/opd/visits/<id>/prescribe/`: inline formset, 5 rows, blank rows skipped, at least one required. Consultation page lists prescriptions (cancelled ones greyed with reason), "Write prescription" link and a cancel-with-reason form for the writing doctor
  - `/opd/prescriptions/<id>/`: printable slip (hospital, patient, MRN, doctor, department, Rx number, items; browser print); a cancelled one shows "CANCELLED … Do not dispense"
  - `opd.prescription.add`, `opd.prescription.cancel`, `opd.prescription.view` write an `AuditEvent`
  - Tests (`opd/tests.py`, +4): write + print + cancel (reason required, once only, audited); validation (no rows, missing dose, bad frequency, no consultation, cancelled visit); model-level freeze; roles and tenant scope
  - Not covered yet: medicine is free text — link to the pharmacy catalogue in M5 (no drug-interaction or allergy checks, no quantity to dispense); no "repeat last prescription"; the slip has no doctor signature/registration number field; pharmacists cannot see prescriptions until the dispensing task

## Milestone 3 — IPD
- [x] **Wards, rooms, beds; bed board** (branch `feat/m1-foundation`, 2026-10-03)
  - New `ipd` app: `Ward` (hospital, name unique per hospital, active flag) → `Room` (hospital, ward, name unique per ward; a room or an open bay) → `Bed` (hospital, room, label unique per room, status available / cleaning / out of service). Every level carries the tenant `hospital` FK
  - Beds are never deleted (admissions will point at them): a broken or retired bed is set out of service. "Occupied" is deliberately not a stored status — the admission task will derive it from the bed's open admission
  - New permissions: `ipd.setup` (admin), `ipd.board` (admin, receptionist, doctor, nurse), `ipd.bed_status` (admin, nurse)
  - `/ipd/setup/`: one page with three forms (ward, room, beds; submit button `form=ward|room|beds` picks the form) and a ward → rooms → beds overview. The beds form takes several labels at once (`B1, B2, B3`), all-or-nothing in one transaction; rejected: a label already in that room or repeated in the input (case-insensitive), a label over 20 characters. Duplicate ward/room names are rejected case-insensitively
  - Room and bed choices are limited to the current hospital's **active** wards, so another hospital's id or an inactive ward is "not a valid choice". `/ipd/wards/<id>/toggle/` deactivates/reactivates (404 across hospitals); an inactive ward leaves the bed board and takes no new rooms or beds
  - `/ipd/board/`: active wards' beds grouped by ward and room, colour per status, "N of M available" per ward. Nurses and admins get a status dropdown per bed; `/ipd/beds/<id>/status/` (POST) sets it — 400 on an unknown status, 404 across hospitals, no audit event when the status does not change. Header links "IPD setup" (admins) and "Bed board"
  - `ipd.ward.add`, `ipd.ward.update`, `ipd.room.add`, `ipd.bed.add` (one per bed), `ipd.bed.status` write an `AuditEvent`
  - Tests (`ipd/tests.py`, 5): setup admin-only + tenant-scoped; ward/room/bed add with duplicate rules + audit counts; foreign and inactive-ward parents rejected + toggle; board counts, tenant scope, inactive ward hidden, receptionist read-only, lab 403; bed status roles (doctor 403), invalid value 400, no-op not audited, foreign 404, GET 405. Suite: 37 tests
  - Not covered yet: no occupancy (needs admissions — next task); no renaming/moving rooms or beds; no bed type, gender or tariff (billing M6 will need a bed/room category); deactivating a ward does not check for patients in it yet (add once admissions exist); board does not auto-refresh
- [x] **Admission, transfer, discharge; discharge summary** (branch `feat/m1-foundation`, 2026-10-04)
  - `ipd.Admission`: hospital, patient, current bed, attending doctor (an active doctor `Membership` of the hospital), reason, admitted by/at, then outcome (recovered / referred / LAMA / died), final diagnosis, course in hospital, discharge medications, follow-up, discharged by/at. Open while `discharged_at` is empty
  - DB partial unique constraints: one open admission per patient and one per bed. Never deleted; `save()` on an existing row only accepts `update_fields` within the bed (transfer) and the discharge fields
  - `ipd.Transfer` (append-only): from bed, to bed, moved by/at — the bed history of a stay
  - Occupancy is derived, not stored: a free bed = active ward + status available + no open admission (`free_beds()` in `ipd/forms.py`, using a subquery — `exclude(admissions__…isnull=True)` would also drop never-used beds through its LEFT JOIN). Admit and transfer re-check the chosen bed under a row lock (`select_for_update`); a lost race shows a form error / 400 instead of double-booking
  - New permissions: `ipd.admit` (admin, receptionist, doctor), `ipd.transfer` (doctor, nurse), `ipd.discharge` (doctor). Admission page and discharge summary use `consultation.view` (doctor, nurse); another hospital's admission is 404
  - `/ipd/admit/<patient>/` (patient page has an "Admit" link and an admissions table; a patient already in hospital sees "Already admitted"). `/ipd/admissions/<id>/` shows the stay, bed moves, and the transfer / discharge forms by role. Transfer and discharge set the vacated bed to "cleaning"
  - Discharge needs outcome + final diagnosis (400 otherwise, and 400 when already discharged); redirects to `/ipd/admissions/<id>/summary/`, a printable discharge summary (400 before discharge)
  - Bed board shows occupied beds in blue with the patient's MRN and name (linked to the admission for doctors/nurses) and "N occupied · N of M available" per ward; an occupied bed's status cannot be changed (400) and a ward with patients cannot be deactivated (400)
  - `ipd.admission.add`, `ipd.admission.transfer`, `ipd.admission.discharge`, `ipd.admission.view`, `ipd.discharge_summary.view` write an `AuditEvent`
  - Tests (`ipd/tests.py`, +3): admit + board occupancy + bed/patient double-booking + foreign/non-doctor/non-free choices + occupied bed and ward guards; transfer + discharge + summary + re-admission + audit; roles, tenant scope, model-level freeze, DB constraint. Suite: 40 tests
  - Not covered yet: admit/transfer races are untested under real concurrency (SQLite); discharge is any doctor of the hospital, not only the attending one; no change of attending doctor; no link from an OPD visit to the admission; discharge medications are free text (not a prescription); no bed charges (billing M6); a discharge cannot be corrected or reversed
- [x] **Nursing notes and vitals charting** (branch `feat/m1-foundation`, 2026-10-04)
  - Vitals fields moved into an abstract `opd.Vitals` model (BP, pulse, temperature, respiratory rate, SpO₂, weight; same range validators) that both `opd.Consultation` and the new IPD chart inherit — no schema change for consultations
  - `ipd.NursingEntry`: hospital, admission, vitals, free-text note, recorded by/at. Append-only (`save()` on an existing row and `delete()` raise); a mistake is put right by a later entry
  - New permission `ipd.chart` (nurse, doctor). `/ipd/admissions/<id>/chart/` (POST) adds an entry: at least one vital or a note required, out-of-range values rejected (400 with the form re-shown); a discharged admission's chart is closed (400); receptionist 403, another hospital 404
  - Admission page shows the chart newest first (time, BP, pulse, temp, RR, SpO₂, weight, note, by) and the entry form to nurses/doctors while the stay is open. The page's context is built in one helper (`_render_admission`) now also used for the discharge-form error page
  - `ipd.nursing.add` writes an `AuditEvent` (object = the admission; no clinical content)
  - Tests (`ipd/tests.py`, +1): nurse + doctor entries, empty/out-of-range rejected, audit count, model-level freeze, roles, tenant scope, closed after discharge. Suite: 41 tests
  - Not covered yet: no correction chain (unlike consultations); no abnormal-value flags, trend graph or fluid input/output; no medication administration record (MAR) — needs the pharmacy catalogue (M5); chart not printed on the discharge summary

## Milestone 4 — Lab
- [x] **Test catalogue with reference ranges** (branch `feat/m1-foundation`, 2026-10-04)
  - New `lab` app: `LabTest` (hospital, code, name, sample type blood / serum / urine / stool / swab / CSF / other, unit, reference low / high, reference text, active flag). Code is stored upper-case and unique per hospital (DB constraint + case-insensitive form check)
  - Reference is either a numeric range (either end may be open: `≤ 200 mg/dL`, `≥ 40`) or text for qualitative tests (`Negative`), not both; low above high is rejected by the form and by a DB check constraint. `LabTest.reference` formats it for the page and the future report (`13.5–17.5 g/dL`)
  - Tests are never deleted (orders will point at them): a retired test is deactivated, and the ordering task will offer active tests only
  - New permission `lab.setup` (admin only). `/lab/setup/` lists the catalogue and adds a test; `/lab/tests/<id>/` edits one (name, unit, range fix); `/lab/tests/<id>/toggle/` (POST) deactivates/reactivates; both 404 across hospitals. Header shows "Lab setup" to admins
  - `lab.test.add`, `lab.test.update` write an `AuditEvent`
  - Tests (`lab/tests.py`, 4): admin-only (lab tech, doctor, receptionist 403) + tenant-scoped list/edit/toggle; code and range validation, open-ended and text references, same code allowed in another hospital; edit + toggle + audit; DB rejects an inverted range. Suite: 45 tests
  - Not covered yet: one range per test — no sex- or age-specific ranges (e.g. Hb differs for men and women) and no critical/panic limits; no panels (CBC as a group of tests); no price (billing M6 tariffs); editing a range is safe only once results copy the range they were read against — the results task must snapshot it
- [x] **Orders from OPD/IPD, sample tracking, results, printable report** (branch `feat/m1-foundation`, 2026-10-04)
  - `lab.LabOrder`: hospital, patient, exactly one of OPD `visit` / IPD `admission` (DB check constraint), clinical note for the lab, ordered by/at. Never edited or deleted
  - `lab.LabOrderItem`: one test of an order, status ordered → sample collected → received in lab → reported, or cancelled (with reason) before it is reported; each step stamps who and when. `save()` after creation only accepts `update_fields` within the workflow fields; `delete()` raises
  - The result (number and/or text) **copies the test's unit and reference range** at reporting time, so a later catalogue edit never changes an issued report (closes the note on the catalogue task). `flag` is derived: `L` / `H` when a number is outside the copied range
  - New permissions: `lab.order` (doctor), `lab.collect` (nurse, lab tech), `lab.work` (lab tech: receive, enter result), `lab.cancel` (doctor, lab tech), `lab.report` (doctor, nurse, lab tech)
  - Ordering: `/lab/order/visit/<id>/` for the visit's sitting doctor only (403 otherwise, 400 on a cancelled visit); `/lab/order/admission/<id>/` for any doctor while the stay is open (400 after discharge). Tick boxes of the hospital's **active** tests; another hospital's or an inactive test is "not one of the available choices". Consultation and admission pages list the orders with each test's status and flag, and link "Order lab tests"
  - `/lab/worklist/` (nurses, lab techs; header link): open tests oldest first plus those reported today, with the next step per role — "Sample collected" button, "Received in lab" button, "Enter result" link. Each step runs with the item row locked (`select_for_update(of=("self",))`) and only from the expected status (400 otherwise, e.g. receive before collect, a second result)
  - `/lab/orders/<id>/`: printable report — patient, order source (OPD department or bed), each test's result, flag in red, copied reference, reporter; unreported tests show their status, with a cancel-with-reason form for doctors/lab techs (`/lab/items/<id>/cancel/`)
  - `lab.order.add`, `lab.sample.collected`, `lab.sample.received`, `lab.result.add`, `lab.order_item.cancel`, `lab.report.view` write an `AuditEvent` (no result values in the event)
  - Tests (`lab/tests.py`, +3): order from visit and admission (sitting doctor only, inactive/foreign test rejected, nurse 403, discharged 400, DB constraint); full sample path with step order and role checks, result validation, `H` flag, range snapshot survives a catalogue edit, audit sequence; cancel rules, worklist/report roles, tenant scope (404), model-level freeze. Suite: 48 tests
  - Not covered yet: a reported result cannot be corrected or amended (needs a correction chain like consultations); no sample barcode/accession number or specimen-rejection reasons list; any doctor (not only the ordering one) can cancel; the same test can be ordered twice while one is open; no critical-value alert to the doctor; no verification step (second tech/pathologist sign-off) before release; no lab charges (billing M6)

## Milestone 5 — Pharmacy
- [x] **Medicine catalogue, batches with expiry, stock movements** (branch `feat/m1-foundation`, 2026-10-04)
  - New `pharmacy` app: `Medicine` (hospital, generic name, strength, form tablet / capsule / syrup / injection / infusion / cream / drops / inhaler / other, reorder level, active flag; unique name + strength + form per hospital, checked case-insensitively by the form). Stock is counted in units of the form. Never deleted: a retired medicine is deactivated
  - `Batch` (hospital, medicine, batch no. stored upper-case and unique per medicine, expiry = last usable day). Never edited or deleted: a wrong batch is written off and received again
  - `StockMovement`: the append-only stock ledger (received / adjusted / dispensed, signed quantity, reason, by/at). **On-hand is derived, not stored** — a batch's balance is the sum of its movements, so the ledger always explains the number. DB checks: quantity ≠ 0, received > 0, dispensed < 0 (the dispensing task will write these)
  - New permissions: `pharmacy.catalogue` (admin, pharmacist) — list, add, edit, toggle medicines; `pharmacy.stock` (pharmacist) — receive and adjust. Doctor, nurse, receptionist, lab tech, billing 403; another hospital's medicine or batch 404. Header shows "Pharmacy" to admins and pharmacists
  - `/pharmacy/medicines/`: catalogue + add form; per medicine **usable** stock (expiry today or later), **expiring ≤ 90 days**, and **expired but not written off**; "LOW" when usable ≤ reorder level
  - `/pharmacy/medicines/<id>/`: batches oldest expiry first with on-hand and EXPIRED / expiring-soon marks, receive form, a per-batch adjust form, the last 100 ledger lines, and the medicine's edit form
  - Receive (`/pharmacy/medicines/<id>/receive/`): creates the batch or tops up the same batch no.; rejected: an already-expired expiry, quantity < 1, a known batch no. with a different expiry. Adjust (`/pharmacy/batches/<id>/adjust/`): signed non-zero quantity + required reason; runs with the batch row locked and is refused (400) if the balance would go below zero
  - `pharmacy.medicine.add`, `pharmacy.medicine.update`, `pharmacy.stock.receive`, `pharmacy.stock.adjust` write an `AuditEvent` (object = the medicine / the movement)
  - Tests (`pharmacy/tests.py`, 5): roles + tenant scope (admin cannot move stock, foreign medicine/batch 404); catalogue duplicate rule + edit + toggle + audit; receive top-up, expiry conflict, expired and zero rejected, usable / expiring / expired totals; adjust never below zero, reason required; model-level freeze + DB checks. Suite: 53 tests
  - Not covered yet: no purchase or sale price per batch (billing M6 tariffs will need a sale price); no supplier records or purchase orders/GRN; no brand names or pack sizes (strips vs tablets); no stock-count (cycle count) screen; no expiry/low-stock alert beyond the list flags; prescriptions are still free text — the dispensing task must link them to `Medicine` and pick batches first-expiry-first; the batch lock is untested under real concurrency (SQLite)
- [ ] Dispensing against prescriptions

## Milestone 6 — Billing
- [ ] Tariffs and charges from every module
- [ ] Invoices, payments, deposits, IPD running bill, daily cash report

## Milestone 7 — Reports & SaaS ops
- [ ] Census and revenue reports
- [ ] Hospital onboarding, backups/restore runbook
