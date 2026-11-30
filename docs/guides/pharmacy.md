# Pharmacist

## Stock
- **Pharmacy** → medicine catalogue (name, strength, form, reorder level, price per unit).
- **Receive** stock into a batch with its expiry date and supplier/invoice reference.
- **Adjust** a batch (breakage, expiry) with a reason. Stock never goes below zero.
- **Stock count**: enter the counted quantity per batch; differences are posted as adjustments. If stock
  moved while you counted, reload and count those batches again.

## Dispensing
- **Dispense**: OPD prescriptions. Pick the catalogue medicine for each line and the quantity; stock is
  taken from the earliest-expiring usable batches and charged to the visit.
- **Ward medicines**: inpatients' medication orders, charged to the admission.
- A medicine matching the patient's recorded allergy needs an explicit "still dispense" tick (audited).
- Expired stock is never dispensed. Watch the expiring-soon and low-stock flags.
