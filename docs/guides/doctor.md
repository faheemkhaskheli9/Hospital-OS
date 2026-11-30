# Doctor

## OPD
1. **OPD queue** shows your sittings today. **Call in** marks the token "In consultation" for everyone.
2. **Consultation**: vitals, complaint, diagnosis, notes. Out-of-range vitals show a red H/L for the
   patient's age. A correction is a new entry with a reason; the earlier one stays visible.
3. **Prescribe** after the consultation is recorded. If the patient's allergy status was never asked (or
   "no known allergies" is older than the hospital's re-check window), the system stops you: ask, then tick
   **no known allergies** or record the allergy. A medicine matching a recorded allergy (including its drug
   class, e.g. penicillin → amoxicillin) needs an explicit "still prescribe" tick, which is audited.
4. **Order lab tests** from the consultation. A test the patient already has open, or had reported in the
   last 24 hours, asks you to confirm.
5. Print the prescription (A4 or 80 mm) for the patient.

## Inpatients
- **Bed board** → the admission page. The attending doctor orders medicines and lab tests and discharges.
  Another doctor may act only by ticking **I am covering for the attending doctor** (audited).
- **Allergy review** (header, red count): inpatients whose allergy status needs asking before medicines are given.
- **Discharge** with outcome and final diagnosis; print the discharge summary. Bed nights are charged then.

## Results
- **Critical results (N)** in red: results beyond a test's panic limit. Open, act, **Acknowledge**.
- **Amended results (N)** in red: the lab corrected a result on a test you ordered or on a stay you attend.
  Check the new value and **Mark read**.

## Your leave
**My leave**: add or remove your own leave. Reception is shown the visits that need rebooking.
