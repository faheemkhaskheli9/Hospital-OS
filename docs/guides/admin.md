# Hospital admin

Your account uses **two-step sign-in**: at the first sign-in, set up an authenticator app (Google or
Microsoft Authenticator) with the key shown; afterwards enter its 6-digit code at every sign-in.

## Set-up order (first day)
1. **Staff**: add each person by username and role. A new account gets a temporary password shown once —
   give it in person; they must change it at first sign-in.
2. **OPD setup**: departments (with consultation fee), weekly doctor sittings, leave and holidays.
3. **IPD setup**: wards (bed rate per night), rooms, beds.
4. **Lab setup**: tests with sample type, unit, reference range and critical limits.
5. **Pharmacy**: medicine catalogue; the pharmacist receives stock.
6. **Tariffs**: prices per department, ward, test and medicine, and the list of services reception may bill.
7. **Settings**: currency (locked once anything is charged), allergy re-check window, discount cap, opening
   float per till, and the till difference above which a supervisor must sign off.
8. Existing patients are imported by the operator (`import_patients`), never typed twice.

## Daily
- **Staff**: change a role, deactivate someone who left (they lose access at once), or **Reset sign-in**
  for a forgotten password or lost phone (new temporary password, authenticator set up again). For another
  admin, or someone who also works in another hospital, ask the platform operator.
- **Audit log**: who opened or changed what, filtered by patient MRN, user, action or date.
- **Cash report** and **Reports**, and signing off till differences.
- Discounts above the cap are given from your own login.
