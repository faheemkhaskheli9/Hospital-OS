from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hospitals.models import AuditEvent, Hospital, Membership

from .models import Allergy, Patient, allergy_terms, normalize_phone

User = get_user_model()
Role = Membership.Role


class FoundationTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.reception = self.member("rec", self.a, Role.RECEPTIONIST)
        self.doctor = self.member("doc", self.a, Role.DOCTOR)
        self.b_patient = Patient.objects.create(hospital=self.b, mrn="B-000001", full_name="Bea", sex="F")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        Membership.objects.create(user=user, hospital=hospital, role=role)
        return user

    def register(self, name="Ali Khan"):
        return self.client.post(reverse("patient_register"), {"full_name": name, "sex": "M"})

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse("patient_list"))
        self.assertRedirects(response, "/accounts/login/?next=/patients/")

    def test_registration_allocates_sequential_mrn_per_hospital(self):
        self.client.force_login(self.reception)
        self.register("One")
        self.register("Two")
        self.assertEqual(
            list(Patient.objects.filter(hospital=self.a).order_by("pk").values_list("mrn", flat=True)),
            ["A-000001", "A-000002"],
        )
        p = Patient.objects.get(full_name="Two")
        self.assertEqual(p.registered_by, self.reception)
        self.assertTrue(AuditEvent.objects.filter(action="patient.register", object_id=str(p.pk)).exists())

    def test_other_hospitals_patient_is_404_and_not_listed(self):
        self.client.force_login(self.reception)
        self.assertEqual(self.client.get(reverse("patient_detail", args=[self.b_patient.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("patient_list") + "?q=Bea"), "B-000001")
        self.assertNotContains(self.client.get(reverse("patient_list")), "B-000001")
        self.assertFalse(AuditEvent.objects.exists())

    def test_doctor_cannot_register(self):
        self.client.force_login(self.doctor)
        self.assertEqual(self.register().status_code, 403)
        self.assertFalse(Patient.objects.filter(hospital=self.a).exists())

    def test_viewing_a_patient_is_audited(self):
        self.client.force_login(self.doctor)
        p = Patient.objects.create(hospital=self.a, mrn="A-000009", full_name="Seen", sex="M")
        self.assertContains(self.client.get(reverse("patient_detail", args=[p.pk])), "Seen")
        event = AuditEvent.objects.get()
        self.assertEqual(
            (event.hospital, event.actor, event.action, event.object_id), (self.a, self.doctor, "patient.view", str(p.pk))
        )

    def test_list_search_and_duplicate_rows_are_audited(self):
        for i in range(30):
            Patient.objects.create(hospital=self.a, mrn=f"A-{i:06}", full_name=f"P{i}", sex="M", phone=f"0300{i:07}")
        self.client.force_login(self.reception)
        self.client.get(reverse("patient_list"))
        self.assertEqual(AuditEvent.objects.filter(action="patient.list", actor=self.reception).count(), 25)
        self.client.get(reverse("patient_list") + "?q=A-000007")
        seen = AuditEvent.objects.filter(action="patient.list").values_list("object_id", flat=True)
        self.assertEqual(len(seen), 26)
        self.assertNotIn(str(self.b_patient.pk), seen)
        self.client.get(reverse("patient_list") + "?q=nobody")
        self.assertEqual(AuditEvent.objects.filter(action="patient.list").count(), 26)
        self.client.post(reverse("patient_register"), {"full_name": "New", "sex": "M", "phone": "03000000003"})
        event = AuditEvent.objects.get(action="patient.duplicate_match")
        self.assertEqual(event.object_id, str(Patient.objects.get(mrn="A-000003").pk))

    def test_audit_events_are_append_only(self):
        event = AuditEvent.objects.create(hospital=self.a, action="x", object_type="t", object_id="1")
        with self.assertRaises(ValueError):
            event.save()
        with self.assertRaises(ValueError):
            event.delete()

    def test_multi_hospital_user_must_choose_and_cannot_pick_foreign_hospital(self):
        Membership.objects.create(user=self.doctor, hospital=self.b, role=Role.NURSE)
        outsider = Hospital.objects.create(name="Gamma", mrn_prefix="G")
        self.client.force_login(self.doctor)
        self.assertRedirects(self.client.get(reverse("patient_list")), reverse("choose_hospital"))
        self.assertEqual(self.client.post(reverse("choose_hospital"), {"hospital": outsider.pk}).status_code, 404)
        self.client.post(reverse("choose_hospital"), {"hospital": self.b.pk})
        self.assertEqual(self.client.get(reverse("patient_detail", args=[self.b_patient.pk])).status_code, 200)

    def test_possible_duplicate_warns_until_confirmed(self):
        Patient.objects.create(hospital=self.a, mrn="A-000009", full_name="Ali Khan", sex="M", cnic="12345-1234567-1")
        self.client.force_login(self.reception)
        data = {"full_name": "A. Khan", "sex": "M", "cnic": "12345-1234567-1"}
        response = self.client.post(reverse("patient_register"), data)
        self.assertContains(response, "Possible existing record")
        self.assertContains(response, "A-000009")
        self.assertEqual(Patient.objects.filter(hospital=self.a).count(), 1)
        self.client.post(reverse("patient_register"), {**data, "confirm_new": "1"})
        self.assertEqual(Patient.objects.filter(hospital=self.a).count(), 2)

    def test_name_and_dob_match_but_other_hospital_does_not(self):
        Patient.objects.create(hospital=self.a, mrn="A-000009", full_name="Ali Khan", sex="M", date_of_birth="1990-01-02")
        Patient.objects.filter(pk=self.b_patient.pk).update(phone="03001234567")
        self.client.force_login(self.reception)
        dup = {"full_name": "ali khan ", "sex": "M", "date_of_birth": "1990-01-02"}
        self.assertContains(self.client.post(reverse("patient_register"), dup), "A-000009")
        response = self.client.post(reverse("patient_register"), {"full_name": "Zed", "sex": "M", "phone": "03001234567"})
        self.assertEqual(response.status_code, 302)
        self.assertNotContains(self.client.get(response.url), "B-000001")

    def test_name_spelling_variants_and_initials_match(self):
        from .models import names_match
        same = [("Muhammad Ahmed Khan", "Mohammad Ahmad Khan"), ("Muhammed Ali", "Ali"), ("Ayesha Bibi", "Aisha Bibi"),
                ("Fatimah Noor", "Fatima Nur"), ("M. Ali Khan", "Muhammad Ali Khan"), ("A. Khan", "Ali Khan"),
                ("Qasim Raza", "Kasim Raza"), ("Mr Usman", "Osman"),
                ("Syed Hussain Shah", "syed husain shah"), ("Yousaf", "Yusuf")]
        for a, b in same:
            self.assertTrue(names_match(a, b), (a, b))
        for a, b in [("Ali Khan", "Ali"), ("Ali Khan", "Bilal Khan"), ("A. Khan", "Usman Khan"), ("Sana", "Sara"), ("", "")]:
            self.assertFalse(names_match(a, b), (a, b))
        Patient.objects.create(hospital=self.a, mrn="A-000009", full_name="Muhammad Ahmed", sex="M", date_of_birth="1990-01-01")
        Patient.objects.create(hospital=self.a, mrn="A-000010", full_name="Bilal Ahmed", sex="M", date_of_birth="1990-01-01")
        self.client.force_login(self.reception)
        response = self.client.post(reverse("patient_register"), {"full_name": "Mohd Ahmad", "sex": "M", "date_of_birth": "1990-01-01"})
        self.assertContains(response, "A-000009")
        self.assertNotContains(response, "A-000010")
        other_day = self.client.post(reverse("patient_register"), {"full_name": "Mohd Ahmad", "sex": "M", "date_of_birth": "1990-01-02"})
        self.assertEqual(other_day.status_code, 302)

    def test_phone_formats_are_normalised_for_duplicates_and_search(self):
        for raw in ["0300-1234567", "+92 300 1234567", "0092-300-1234567", "300 1234567", "(0300) 123 4567"]:
            self.assertEqual(normalize_phone(raw), "03001234567", raw)
        self.assertEqual(normalize_phone("021-34567890"), "02134567890")  # landline keeps its own digits
        self.client.force_login(self.reception)
        first = self.client.post(reverse("patient_register"), {"full_name": "Sana", "sex": "F", "phone": "0300-1234567"})
        self.assertEqual(first.status_code, 302)
        sana = Patient.objects.get(full_name="Sana")
        self.assertEqual(sana.phone, "03001234567")
        again = self.client.post(reverse("patient_register"), {"full_name": "Sana B", "sex": "F", "phone": "+92 300 1234567"})
        self.assertContains(again, "Possible existing record")
        self.assertContains(again, sana.mrn)
        self.assertContains(self.client.get(reverse("patient_list") + "?q=0300-1234567"), sana.mrn)
        bad = self.client.post(reverse("patient_register"), {"full_name": "X", "sex": "M", "phone": "call me"})
        self.assertContains(bad, "Enter a phone number")
        self.assertEqual(Patient.objects.filter(hospital=self.a).count(), 1)

    def test_deactivated_membership_loses_access_immediately(self):
        self.client.force_login(self.reception)
        self.assertEqual(self.client.get(reverse("patient_list")).status_code, 200)
        Membership.objects.filter(user=self.reception).update(is_active=False)
        self.assertRedirects(self.client.get(reverse("patient_list")), reverse("choose_hospital"))

    def test_allergies_recorded_removed_and_matched(self):
        p = Patient.objects.create(hospital=self.a, mrn="A-000009", full_name="Ali", sex="M")
        add = reverse("allergy_add", args=[p.pk])
        self.client.force_login(self.reception)
        self.assertNotContains(self.client.get(reverse("patient_detail", args=[p.pk])), "Record allergy")
        self.assertEqual(self.client.post(add, {"substance": "Penicillin"}).status_code, 403)
        self.client.force_login(self.doctor)
        self.assertContains(self.client.post(add, {"substance": " Pe "}), "at least 3 letters", status_code=400)
        self.assertRedirects(self.client.post(add, {"substance": " Penicillin ", "reaction": "rash"}), reverse("patient_detail", args=[p.pk]))
        self.assertEqual(self.client.post(reverse("allergy_add", args=[self.b_patient.pk]), {"substance": "Sulfa"}).status_code, 404)
        allergy = Allergy.objects.get()
        self.assertEqual((allergy.hospital, allergy.substance, allergy.recorded_by), (self.a, "Penicillin", self.doctor))
        self.assertEqual([str(a) for a in p.allergy_matches("Amoxicillin", "Co-PENICILLIN V")], ["Penicillin (rash)"])
        self.assertEqual(p.allergy_matches("Paracetamol", None), [])
        self.assertEqual(len(p.allergy_matches("Co-amoxiclav 625 mg")), 1)  # penicillin class
        self.assertEqual(p.allergy_matches("Cephalexin"), [])  # cross-class reactions not covered
        with self.assertRaises(ValueError):
            allergy.save()
        with self.assertRaises(ValueError):
            allergy.delete()
        remove = reverse("allergy_remove", args=[allergy.pk])
        self.assertEqual(self.client.post(remove, {"reason": " "}).status_code, 400)
        self.client.post(remove, {"reason": "Entered in error"})
        self.assertEqual(self.client.post(remove, {"reason": "again"}).status_code, 400)
        self.assertEqual(p.allergy_matches("Penicillin"), [])
        self.assertContains(self.client.get(reverse("patient_detail", args=[p.pk])), "Entered in error")
        self.assertEqual(AuditEvent.objects.filter(action__startswith="patient.allergy.").count(), 2)

    def test_allergy_terms_cover_drug_classes(self):
        cases = [  # (allergy, medicine, matches)
            ("Amoxicillin", "Ampicillin", True), ("Amoxicillin", "Flucloxacillin", True),
            ("Cephalosporins", "Ceftriaxone", True), ("Cefixime", "Cephradine", True), ("Cefixime", "Amoxicillin", False),
            ("Sulfa drugs", "Co-trimoxazole", True), ("Sulfa", "Sulfamethoxazole", True),
            ("Ciprofloxacin", "Levofloxacin", True), ("Erythromycin", "Azithromycin", True),
            ("Doxycycline", "Tetracycline", True), ("NSAIDs", "Diclofenac sodium", True), ("Aspirin", "Ibuprofen", True),
            ("Paracetamol", "Ibuprofen", False), ("Ibuprofen", "Paracetamol", False),
        ]
        for substance, medicine, expected in cases:
            with self.subTest(substance=substance, medicine=medicine):
                self.assertEqual(any(t in medicine.lower() for t in allergy_terms(substance)), expected)

    def test_no_known_allergies_confirmed_and_cleared(self):
        p = Patient.objects.create(hospital=self.a, mrn="A-000009", full_name="Ali", sex="M")
        none, detail = reverse("allergy_none", args=[p.pk]), reverse("patient_detail", args=[p.pk])
        self.client.force_login(self.reception)
        self.assertContains(self.client.get(detail), "Allergy status not recorded")
        self.assertNotContains(self.client.get(detail), "no known allergies</button>")
        self.assertEqual(self.client.post(none).status_code, 403)
        self.client.force_login(self.doctor)
        self.assertEqual(self.client.get(none).status_code, 405)
        self.assertEqual(self.client.post(reverse("allergy_none", args=[self.b_patient.pk])).status_code, 404)
        self.assertRedirects(self.client.post(none), detail)
        p.refresh_from_db()
        self.assertEqual(p.nkda_by, self.doctor)
        page = self.client.get(detail)
        self.assertContains(page, "No known allergies (confirmed")
        self.assertNotContains(page, "Allergy status not recorded")
        self.assertEqual(AuditEvent.objects.filter(action="patient.allergy.none", object_id=str(p.pk)).count(), 1)
        # recording an allergy withdraws the confirmation; NKDA is then refused until it is removed
        self.client.post(reverse("allergy_add", args=[p.pk]), {"substance": "Sulfa"})
        p.refresh_from_db()
        self.assertIsNone(p.nkda_at)
        self.assertEqual(self.client.post(none).status_code, 400)
        allergy = Allergy.objects.get(patient=p)
        self.client.post(reverse("allergy_remove", args=[allergy.pk]), {"reason": "Entered in error"})
        self.assertContains(self.client.get(detail), "Allergy status not recorded")
        self.assertRedirects(self.client.post(none), detail)


class ImportPatientsTests(TestCase):
    def setUp(self):
        import tempfile
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        Patient.objects.create(hospital=self.a, mrn="A-000001", full_name="Existing Ali", sex="M", phone="03001111111")
        self.a.next_mrn = 2
        self.a.save()
        self.dir = tempfile.mkdtemp()

    def run_import(self, text, *args):
        import os
        from io import StringIO
        from django.core.management import call_command
        path = os.path.join(self.dir, "p.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        out = StringIO()
        call_command("import_patients", "a", path, *args, stdout=out)
        return out.getvalue()

    def test_dry_run_duplicates_legacy_mrn_and_commit(self):
        from django.core.management.base import CommandError
        csv_text = ("mrn,full_name,sex,date_of_birth,phone,cnic,address\n"
                    "A-000050,Sana Bibi,female,1990-05-01,0300-2222222,,Street 1\n"
                    ",Bilal Ahmed,M,,,,\n"
                    ",Ali Existing,M,,+92 300 1111111,,\n"        # same phone as the existing patient
                    "OLD-7,Mohammad Usman,m,1980-01-01,,,\n"
                    ",Muhammad Usman,M,1980-01-01,,,\n")           # spelling variant of the line above
        out = self.run_import(csv_text)
        self.assertIn("5 rows: 3 to import, 0 with errors, 2 possible duplicates (skipped)", out)
        self.assertIn("line 4: POSSIBLE DUPLICATE Ali Existing ~ A-000001 Existing Ali", out)
        self.assertIn("line 6: POSSIBLE DUPLICATE Muhammad Usman ~ line 5 Mohammad Usman", out)
        self.assertIn("Dry run", out)
        self.assertEqual(Patient.objects.filter(hospital=self.a).count(), 1)
        out = self.run_import(csv_text, "--commit")
        self.assertIn("Imported 3 patients into Alpha", out)
        mrns = dict(Patient.objects.filter(hospital=self.a).values_list("full_name", "mrn"))
        self.assertEqual(mrns["Sana Bibi"], "A-000050")
        self.assertEqual(mrns["Mohammad Usman"], "OLD-7")
        self.assertEqual(mrns["Bilal Ahmed"], "A-000051")  # issued past the kept legacy number
        sana = Patient.objects.get(mrn="A-000050")
        self.assertEqual((sana.sex, sana.phone, sana.hospital), ("F", "03002222222", self.a))
        self.assertEqual(AuditEvent.objects.filter(hospital=self.a, action="patient.import").count(), 3)
        self.assertEqual(Patient.objects.filter(hospital=self.b).count(), 0)
        # MRNs now taken: a re-run refuses the whole file
        with self.assertRaisesMessage(CommandError, "nothing was imported"):
            self.run_import(csv_text, "--commit")
        self.assertEqual(Patient.objects.filter(hospital=self.a).count(), 4)

    def test_large_file_checks_in_linear_time(self):
        import time
        letters = lambda n: "".join("bcdfghjklm"[int(d)] + "r" for d in f"{n:05d}")  # distinct names, no doubled letters
        rows = "".join(f"Person {letters(i)},M,1980-01-{i % 28 + 1:02d},0300{i:07d},,\n" for i in range(20000))
        start = time.monotonic()
        out = self.run_import("full_name,sex,date_of_birth,phone,cnic,address\n" + rows + f"Person {letters(5)},M,1980-01-06,,,\n")
        self.assertLess(time.monotonic() - start, 60)
        self.assertIn("20001 rows: 20000 to import, 0 with errors, 1 possible duplicates", out)
        self.assertIn(f"~ line 7 Person {letters(5)}", out)

    def test_errors_refuse_everything_and_bad_header(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            self.run_import("full_name,sex\nGood Name,M\n,F\nX,Q\n", "--commit")
        self.assertEqual(Patient.objects.filter(hospital=self.a).count(), 1)
        with self.assertRaisesMessage(CommandError, "unknown: surname"):
            self.run_import("full_name,sex,surname\nA,M,B\n")
        out = self.run_import("full_name,sex\nTwin,M\nTwin,M\n", "--commit", "--allow-duplicates")
        self.assertIn("Imported 2 patients", out)
