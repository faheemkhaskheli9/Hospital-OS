from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hospitals.models import AuditEvent, Hospital, Membership
from patients.models import Allergy, Patient
from pharmacy.models import Medicine

from .models import Admission, Bed, MedicationOrder, Room, Ward

User = get_user_model()
Role = Membership.Role


class IpdSetupAndBoardTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN)
        self.ward = Ward.objects.create(hospital=self.a, name="Medical Ward")
        self.room = Room.objects.create(hospital=self.a, ward=self.ward, name="Bay 1")
        self.b_ward = Ward.objects.create(hospital=self.b, name="Surgical Ward")
        self.b_room = Room.objects.create(hospital=self.b, ward=self.b_ward, name="Bay 9")
        self.b_bed = Bed.objects.create(hospital=self.b, room=self.b_room, label="Z1")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def post_setup(self, **data):
        return self.client.post(reverse("ipd_setup"), data)

    def test_setup_admin_only_and_tenant_scoped(self):
        self.client.force_login(self.member("nurse", self.a, Role.NURSE).user)
        self.assertEqual(self.client.get(reverse("ipd_setup")).status_code, 403)
        self.client.force_login(self.admin.user)
        response = self.client.get(reverse("ipd_setup"))
        self.assertContains(response, "Medical Ward")
        self.assertNotContains(response, "Surgical Ward")

    def test_add_ward_room_beds_with_duplicate_rules_and_audit(self):
        self.client.force_login(self.admin.user)
        self.assertRedirects(self.post_setup(form="ward", name="ICU"), reverse("ipd_setup"))
        icu = Ward.objects.get(hospital=self.a, name="ICU")
        self.assertContains(self.post_setup(form="ward", name="medical ward"), "already has that ward")
        self.post_setup(form="ward", name="Surgical Ward")  # another hospital's name is free here
        self.assertEqual(Ward.objects.filter(name="Surgical Ward").count(), 2)

        self.post_setup(form="room", ward=icu.pk, name="Cubicle A")
        room = Room.objects.get(ward=icu, name="Cubicle A")
        self.assertEqual(room.hospital, self.a)
        self.assertContains(self.post_setup(form="room", ward=icu.pk, name="cubicle a"), "already has a room")

        self.post_setup(form="beds", room=room.pk, labels="1, 2 ,3,")
        self.assertEqual(sorted(room.beds.values_list("label", flat=True)), ["1", "2", "3"])
        self.assertEqual(set(room.beds.values_list("hospital", flat=True)), {self.a.pk})
        self.assertContains(self.post_setup(form="beds", room=room.pk, labels="3, 4"), "already has bed(s): 3")
        self.assertContains(self.post_setup(form="beds", room=room.pk, labels="5, 5"), "repeated")
        self.assertEqual(room.beds.count(), 3)  # rejected batches add nothing

        for action, count in (("ipd.ward.add", 2), ("ipd.room.add", 1), ("ipd.bed.add", 3)):
            self.assertEqual(AuditEvent.objects.filter(hospital=self.a, action=action).count(), count, action)

    def test_foreign_and_inactive_parents_rejected(self):
        self.client.force_login(self.admin.user)
        self.assertContains(self.post_setup(form="room", ward=self.b_ward.pk, name="X"), "valid choice")
        self.assertContains(self.post_setup(form="beds", room=self.b_room.pk, labels="X"), "valid choice")
        self.assertEqual(self.client.post(reverse("ward_toggle", args=[self.b_ward.pk])).status_code, 404)
        self.client.post(reverse("ward_toggle", args=[self.ward.pk]))
        self.ward.refresh_from_db()
        self.assertFalse(self.ward.is_active)
        self.assertTrue(AuditEvent.objects.filter(action="ipd.ward.update", object_id=str(self.ward.pk)).exists())
        self.assertContains(self.post_setup(form="room", ward=self.ward.pk, name="Bay 2"), "valid choice")
        self.assertContains(self.post_setup(form="beds", room=self.room.pk, labels="1"), "valid choice")

    def test_board_counts_scope_and_inactive_ward_hidden(self):
        Bed.objects.create(hospital=self.a, room=self.room, label="M1")
        Bed.objects.create(hospital=self.a, room=self.room, label="M2", status=Bed.Status.CLEANING)
        self.client.force_login(self.member("rec", self.a, Role.RECEPTIONIST).user)
        response = self.client.get(reverse("ipd_board"))
        self.assertContains(response, "1 of 2 available")
        # Bed labels are matched with their markup: a bare "Z1" can occur in the random CSRF token.
        self.assertContains(response, "<strong>M2</strong>")
        self.assertNotContains(response, "<strong>Z1</strong>")
        self.assertNotContains(response, 'name="status"')  # receptionist cannot change status
        self.ward.is_active = False
        self.ward.save()
        self.assertNotContains(self.client.get(reverse("ipd_board")), "<strong>M1</strong>")
        self.client.force_login(self.member("lab", self.a, Role.LAB_TECH).user)
        self.assertEqual(self.client.get(reverse("ipd_board")).status_code, 403)

    def test_bed_status_roles_scope_and_audit(self):
        bed = Bed.objects.create(hospital=self.a, room=self.room, label="M1")
        url = reverse("bed_status", args=[bed.pk])
        self.client.force_login(self.member("doc", self.a, Role.DOCTOR).user)
        self.assertEqual(self.client.post(url, {"status": "cleaning"}).status_code, 403)

        self.client.force_login(self.member("nurse", self.a, Role.NURSE).user)
        self.assertContains(self.client.get(reverse("ipd_board")), 'name="status"')
        self.assertRedirects(self.client.post(url, {"status": "out_of_service"}), reverse("ipd_board"))
        bed.refresh_from_db()
        self.assertEqual(bed.status, Bed.Status.OUT_OF_SERVICE)
        self.assertEqual(self.client.post(url, {"status": "occupied"}).status_code, 400)
        self.client.post(url, {"status": "out_of_service"})  # no change, no event
        self.assertEqual(AuditEvent.objects.filter(action="ipd.bed.status", object_id=str(bed.pk)).count(), 1)
        self.assertEqual(self.client.post(reverse("bed_status", args=[self.b_bed.pk]), {"status": "cleaning"}).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 405)


class AdmissionTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.doc = self.member("doc", self.a, Role.DOCTOR)
        self.nurse = self.member("nurse", self.a, Role.NURSE)
        self.rec = self.member("rec", self.a, Role.RECEPTIONIST)
        self.ward = Ward.objects.create(hospital=self.a, name="Medical Ward")
        room = Room.objects.create(hospital=self.a, ward=self.ward, name="Bay 1")
        self.bed1, self.bed2 = (Bed.objects.create(hospital=self.a, room=room, label=label) for label in ("M1", "M2"))
        self.p1, self.p2 = (Patient.objects.create(hospital=self.a, mrn=f"A-{i}", full_name=f"Pat {i}", sex="F") for i in (1, 2))
        b_room = Room.objects.create(hospital=self.b, ward=Ward.objects.create(hospital=self.b, name="W"), name="R")
        self.b_bed = Bed.objects.create(hospital=self.b, room=b_room, label="Z1")
        self.b_doc = self.member("bdoc", self.b, Role.DOCTOR)
        self.b_patient = Patient.objects.create(hospital=self.b, mrn="B-1", full_name="Other", sex="M")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def admit(self, patient, bed, doctor=None):
        return self.client.post(reverse("admit", args=[patient.pk]), {
            "bed": bed.pk, "doctor": (doctor or self.doc).pk, "reason": "Fever",
        })

    def test_admit_occupies_bed_and_rules(self):
        self.client.force_login(self.rec.user)
        self.assertRedirects(self.admit(self.p1, self.bed1), reverse("ipd_board"))
        stay = Admission.objects.get(patient=self.p1)
        self.assertEqual((stay.hospital, stay.bed, stay.admitted_by), (self.a, self.bed1, self.rec.user))
        self.assertTrue(AuditEvent.objects.filter(action="ipd.admission.add", object_id=str(stay.pk)).exists())

        board = self.client.get(reverse("ipd_board"))
        self.assertContains(board, "1 occupied · 1 of 2 available")
        self.assertContains(board, "A-1 Pat 1")
        self.assertNotContains(board, reverse("admission_detail", args=[stay.pk]))  # receptionist: no clinical page

        self.assertContains(self.admit(self.p2, self.bed1), "valid choice")  # bed taken
        self.assertContains(self.client.get(reverse("admit", args=[self.p1.pk])), "Already admitted")
        self.assertEqual(self.admit(self.p1, self.bed2).status_code, 200)  # second open stay refused
        self.assertEqual(Admission.objects.count(), 1)

        self.bed2.status = Bed.Status.CLEANING
        self.bed2.save()
        self.assertContains(self.admit(self.p2, self.bed2), "valid choice")  # not a free bed
        self.assertContains(self.admit(self.p2, self.b_bed), "valid choice")
        self.assertContains(self.admit(self.p2, self.bed1, doctor=self.b_doc), "valid choice")
        self.assertContains(self.admit(self.p2, self.bed1, doctor=self.nurse), "valid choice")
        self.assertEqual(self.client.get(reverse("admit", args=[self.b_patient.pk])).status_code, 404)

        # an occupied bed's status cannot be changed, and its ward cannot be closed
        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.post(reverse("bed_status", args=[self.bed1.pk]), {"status": "cleaning"}).status_code, 400)
        admin = self.member("boss", self.a, Role.ADMIN)
        self.client.force_login(admin.user)
        self.assertEqual(self.client.post(reverse("ward_toggle", args=[self.ward.pk])).status_code, 400)

    def test_transfer_and_discharge(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()

        self.client.force_login(self.nurse.user)
        detail = self.client.get(reverse("admission_detail", args=[stay.pk]))
        self.assertContains(detail, "Move patient")
        self.assertNotContains(detail, "Discharge</button>")  # nurses move, doctors discharge
        url = reverse("admission_transfer", args=[stay.pk])
        self.assertEqual(self.client.post(url, {"to_bed": self.b_bed.pk}).status_code, 400)
        self.assertRedirects(self.client.post(url, {"to_bed": self.bed2.pk}), reverse("admission_detail", args=[stay.pk]))
        stay.refresh_from_db()
        self.bed1.refresh_from_db()
        self.assertEqual(stay.bed, self.bed2)
        self.assertEqual(self.bed1.status, Bed.Status.CLEANING)
        move = stay.transfers.get()
        self.assertEqual((move.from_bed, move.to_bed, move.moved_by), (self.bed1, self.bed2, self.nurse.user))
        self.assertEqual(self.client.post(reverse("admission_discharge", args=[stay.pk]), {}).status_code, 403)

        self.client.force_login(self.doc.user)
        discharge = reverse("admission_discharge", args=[stay.pk])
        self.assertEqual(self.client.post(discharge, {"outcome": "recovered"}).status_code, 400)  # diagnosis required
        response = self.client.post(discharge, {"outcome": "recovered", "final_diagnosis": "Typhoid", "follow_up": "OPD in 1 week"})
        self.assertRedirects(response, reverse("discharge_summary", args=[stay.pk]))
        stay.refresh_from_db()
        self.bed2.refresh_from_db()
        self.assertEqual((stay.discharged_by, stay.final_diagnosis), (self.doc.user, "Typhoid"))
        self.assertEqual(self.bed2.status, Bed.Status.CLEANING)
        summary = self.client.get(reverse("discharge_summary", args=[stay.pk]))
        self.assertContains(summary, "Typhoid")
        self.assertContains(summary, "moved from")
        self.assertContains(summary, "<strong>Allergy status not recorded</strong> <small>(at discharge)</small>")
        self.assertContains(summary, "exact;color:#8a5a00\"><strong>Allergy status not recorded")  # amber, as on screen
        Allergy.objects.create(hospital=self.a, patient=self.p1, substance="Sulfa")  # found after discharge
        self.assertNotContains(self.client.get(reverse("discharge_summary", args=[stay.pk])), "Sulfa")
        self.assertEqual(self.client.post(discharge, {"outcome": "died", "final_diagnosis": "x"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"to_bed": self.bed1.pk}).status_code, 400)  # discharged stay cannot move
        for action in ("ipd.admission.transfer", "ipd.admission.discharge", "ipd.admission.view", "ipd.discharge_summary.view"):
            self.assertTrue(AuditEvent.objects.filter(action=action, object_id=str(stay.pk)).exists(), action)

        # discharged: the patient can be admitted again
        self.client.force_login(self.rec.user)
        self.bed1.status = Bed.Status.AVAILABLE
        self.bed1.save()
        self.assertRedirects(self.admit(self.p1, self.bed1), reverse("ipd_board"))
        self.assertEqual(self.p1.admissions.count(), 2)

    def test_only_attending_doctor_discharges_unless_covering(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        doc2 = self.member("doc2", self.a, Role.DOCTOR)
        discharge = reverse("admission_discharge", args=[stay.pk])
        data = {"outcome": "recovered", "final_diagnosis": "Typhoid"}

        self.client.force_login(doc2.user)
        self.assertContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "I am covering for the attending doctor")
        self.assertContains(self.client.post(discharge, data), "Only the attending doctor discharges", status_code=400)
        stay.refresh_from_db()
        self.assertIsNone(stay.discharged_at)

        # hand the stay to doc2: now they discharge without the tick
        attending = reverse("admission_attending", args=[stay.pk])
        self.assertEqual(self.client.post(attending, {"doctor": self.b_doc.pk}).status_code, 400)  # another hospital's
        self.assertEqual(self.client.post(attending, {"doctor": self.nurse.pk}).status_code, 400)  # not a doctor
        self.assertRedirects(self.client.post(attending, {"doctor": doc2.pk}), reverse("admission_detail", args=[stay.pk]))
        self.client.post(attending, {"doctor": doc2.pk})  # no change, no second event
        stay.refresh_from_db()
        self.assertEqual(stay.doctor, doc2)
        self.assertEqual(AuditEvent.objects.get(action="ipd.admission.attending", object_id=str(stay.pk)).detail,
                         "doctor: doc → doc2")
        self.assertNotContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "I am covering for the attending doctor")

        # the first doctor is now the one covering
        self.client.force_login(self.doc.user)
        self.assertEqual(self.client.post(discharge, data).status_code, 400)
        self.assertRedirects(self.client.post(discharge, {**data, "covering": "on"}), reverse("discharge_summary", args=[stay.pk]))
        stay.refresh_from_db()
        self.assertEqual(stay.discharged_by, self.doc.user)
        self.assertTrue(AuditEvent.objects.filter(action="ipd.admission.discharge_covering", object_id=str(stay.pk)).exists())
        self.assertEqual(self.client.post(attending, {"doctor": self.doc.pk}).status_code, 400)  # discharged

        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.post(attending, {"doctor": self.doc.pk}).status_code, 403)

    def test_roles_scope_and_frozen_records(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        self.assertEqual(self.client.get(reverse("admission_detail", args=[stay.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("discharge_summary", args=[stay.pk])).status_code, 403)
        self.client.force_login(self.member("lab", self.a, Role.LAB_TECH).user)
        self.assertEqual(self.client.get(reverse("admit", args=[self.p2.pk])).status_code, 403)
        self.client.force_login(self.doc.user)
        self.assertEqual(self.client.get(reverse("discharge_summary", args=[stay.pk])).status_code, 400)  # not discharged
        self.client.force_login(self.b_doc.user)
        self.assertEqual(self.client.get(reverse("admission_detail", args=[stay.pk])).status_code, 404)

        stay.reason = "edited"
        with self.assertRaises(ValueError):
            stay.save()
        with self.assertRaises(ValueError):
            stay.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Admission.objects.create(hospital=self.a, patient=self.p2, bed=self.bed1, doctor=self.doc, reason="x")

    def test_nursing_chart(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        url = reverse("admission_chart", args=[stay.pk])
        self.assertEqual(self.client.post(url, {"note": "x"}).status_code, 403)  # receptionist

        self.client.force_login(self.nurse.user)
        self.assertContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "Save chart entry")
        self.assertRedirects(self.client.post(url, {"bp_systolic": 120, "bp_diastolic": 80, "spo2": 97}), reverse("admission_detail", args=[stay.pk]))
        self.assertContains(self.client.post(url, {}), "at least one vital sign or a note", status_code=400)
        self.assertContains(self.client.post(url, {"spo2": 101}), "less than or equal to 100", status_code=400)
        self.client.force_login(self.doc.user)
        self.client.post(url, {"note": "Patient comfortable overnight"})
        entries = list(stay.nursing_entries.all())  # newest first
        self.assertEqual([(e.recorded_by, e.hospital) for e in entries], [(self.doc.user, self.a), (self.nurse.user, self.a)])
        self.assertEqual((entries[1].bp_systolic, entries[1].spo2, entries[1].pulse), (120, 97, None))
        detail = self.client.get(reverse("admission_detail", args=[stay.pk]))
        self.assertContains(detail, "120/80")
        self.assertContains(detail, "Patient comfortable overnight")
        self.assertEqual(AuditEvent.objects.filter(action="ipd.nursing.add", object_id=str(stay.pk)).count(), 2)

        with self.assertRaises(ValueError):
            entries[0].save()
        with self.assertRaises(ValueError):
            entries[0].delete()
        self.client.force_login(self.b_doc.user)
        self.assertEqual(self.client.post(url, {"note": "x"}).status_code, 404)

        self.client.force_login(self.doc.user)
        self.client.post(reverse("admission_discharge", args=[stay.pk]), {"outcome": "recovered", "final_diagnosis": "Typhoid"})
        self.assertEqual(self.client.post(url, {"note": "late"}).status_code, 400)  # chart closed
        self.assertNotContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "Save chart entry")
        self.assertEqual(stay.nursing_entries.count(), 2)

    def test_news2_score_on_nursing_chart(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        url = reverse("admission_chart", args=[stay.pk])
        normal = {"resp_rate": 16, "spo2": 97, "on_oxygen": "false", "bp_systolic": 120, "bp_diastolic": 80,
                  "pulse": 80, "consciousness": "A", "temperature_c": "37.0"}
        self.client.force_login(self.nurse.user)
        self.client.post(url, normal)
        self.client.post(url, {**normal, "consciousness": "V"})                      # single 3 → low-medium
        self.client.post(url, {**normal, "resp_rate": 22, "spo2": 94, "pulse": 115})  # 2 + 1 + 2 = 5 → medium
        self.client.post(url, {**normal, "resp_rate": 26, "spo2": 90, "on_oxygen": "true", "bp_systolic": 88,
                               "pulse": 135, "consciousness": "C", "temperature_c": "39.5"})  # 3+3+2+3+3+3+2 = 19
        self.client.post(url, {"spo2": 90})                                           # incomplete: no score
        entries = list(stay.nursing_entries.order_by("pk"))
        self.assertEqual([(e.news2 or {}).get("score") for e in entries], [0, 3, 5, 19, None])
        self.assertEqual([(e.news2 or {}).get("band") for e in entries], ["low", "low-medium", "medium", "high", None])
        self.assertEqual((entries[3].on_oxygen, entries[0].on_oxygen, entries[4].on_oxygen), (True, False, None))
        detail = self.client.get(reverse("admission_detail", args=[stay.pk]))
        self.assertContains(detail, '<strong class="news2 news2-high" title="NEWS2 high risk">19</strong>', html=False)
        self.assertContains(detail, "On supplemental oxygen")
        # band edges
        e = entries[0]
        for field, value, points in [("temperature_c", Decimal("35.0"), 3), ("temperature_c", Decimal("36.0"), 1),
                                     ("temperature_c", Decimal("38.1"), 1), ("bp_systolic", 220, 3), ("pulse", 40, 3),
                                     ("pulse", 91, 1), ("resp_rate", 8, 3), ("spo2", 96, 0)]:
            setattr(e, field, value)
            self.assertEqual(e.news2["points"][field], points, (field, value))
            setattr(e, field, getattr(entries[0].__class__.objects.get(pk=e.pk), field))
        # children are not scored (NEWS2 is for adults)
        self.p1.date_of_birth = timezone.localdate() - timedelta(days=365 * 10)
        self.p1.save()
        self.assertIsNone(Admission.objects.get().nursing_entries.order_by("pk").first().news2)

    def test_medication_order_allergy_warning(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        Allergy.objects.create(hospital=self.a, patient=self.p1, substance="ceftriax", reaction="hives")
        med = Medicine.objects.create(hospital=self.a, name="Ceftriaxone", strength="1 g", form="injection")
        order_url = reverse("medication_order", args=[stay.pk])
        data = {"medicine": med.pk, "dose": "1 g IV", "frequency": "BD"}
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "ceftriax (hives)")
        self.assertContains(self.client.post(order_url, data), "Allergy warning")
        self.assertFalse(MedicationOrder.objects.exists())
        self.assertRedirects(self.client.post(order_url, {**data, "confirm_allergy": "1"}), reverse("admission_detail", args=[stay.pk]))
        order = MedicationOrder.objects.get()
        self.assertTrue(AuditEvent.objects.filter(action="ipd.medication.allergy_override", object_id=str(order.pk)).exists())
        self.assertFalse(AuditEvent.objects.filter(action="ipd.medication.allergy_unrecorded").exists())  # status was recorded

    def test_medication_order_unrecorded_allergy_status(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        med = Medicine.objects.create(hospital=self.a, name="Paracetamol", strength="1 g", form="infusion")
        order_url, data = reverse("medication_order", args=[stay.pk]), {"medicine": med.pk, "dose": "1 g IV", "frequency": "QID"}
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.post(order_url, data), "<strong>Allergy status not recorded.</strong>")
        self.assertFalse(MedicationOrder.objects.exists())
        self.assertRedirects(self.client.post(order_url, {**data, "confirm_allergy": "1"}), reverse("admission_detail", args=[stay.pk]))
        order = MedicationOrder.objects.get()
        self.assertEqual(list(AuditEvent.objects.filter(action="ipd.medication.allergy_unrecorded").values_list("object_id", flat=True)),
                         [str(order.pk)])
        Patient.objects.filter(pk=self.p1.pk).update(nkda_at=timezone.now())
        self.assertRedirects(self.client.post(order_url, data), reverse("admission_detail", args=[stay.pk]))
        self.assertEqual(AuditEvent.objects.filter(action="ipd.medication.allergy_unrecorded").count(), 1)

    def test_medication_order_records_nkda_from_notice(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        med = Medicine.objects.create(hospital=self.a, name="Paracetamol", strength="1 g", form="infusion")
        order_url, data = reverse("medication_order", args=[stay.pk]), {"medicine": med.pk, "dose": "1 g IV", "frequency": "QID"}
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.post(order_url, data), 'name="record_nkda"')
        self.assertRedirects(self.client.post(order_url, {**data, "record_nkda": "1"}), reverse("admission_detail", args=[stay.pk]))
        self.assertTrue(MedicationOrder.objects.exists())
        self.assertIsNotNone(Patient.objects.get(pk=self.p1.pk).nkda_at)
        self.assertEqual(AuditEvent.objects.filter(action="patient.allergy.none").count(), 1)
        self.assertFalse(AuditEvent.objects.filter(action="ipd.medication.allergy_unrecorded").exists())

    def test_nkda_from_before_the_admission_is_asked_again(self):
        Patient.objects.filter(pk=self.p1.pk).update(nkda_at=timezone.now() - timedelta(days=400), nkda_by=self.doc.user)
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        med = Medicine.objects.create(hospital=self.a, name="Paracetamol", strength="1 g", form="infusion")
        order_url, data = reverse("medication_order", args=[stay.pk]), {"medicine": med.pk, "dose": "1 g IV", "frequency": "QID"}
        self.client.force_login(self.doc.user)
        # the admission page asks again; the patient page ages it by the hospital's OPD window (12 months)
        self.assertContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "Allergy status not confirmed this admission")
        detail = self.client.get(reverse("patient_detail", args=[self.p1.pk]))
        self.assertContains(detail, "Allergy status not confirmed in the last 12 months")
        self.assertContains(detail, "Patient asked again: no known allergies")
        # ordering stops on the stale confirmation, like an unrecorded status
        page = self.client.post(order_url, data)
        self.assertContains(page, "Allergy status not recorded this admission.")
        self.assertContains(page, 'name="record_nkda"')
        self.assertFalse(MedicationOrder.objects.exists())
        self.assertTrue(Patient.objects.get(pk=self.p1.pk).allergy_status_text(since=stay.admitted_at)
                        .startswith("Allergy status not confirmed this admission"))  # what a discharge would freeze
        # asking again from the notice records a fresh confirmation and orders
        self.assertRedirects(self.client.post(order_url, {**data, "record_nkda": "1"}), reverse("admission_detail", args=[stay.pk]))
        self.assertTrue(MedicationOrder.objects.exists())
        self.assertGreaterEqual(Patient.objects.get(pk=self.p1.pk).nkda_at, stay.admitted_at)
        self.assertNotContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "not confirmed this admission")

    def test_mar_warns_on_allergy_recorded_after_order(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        med = Medicine.objects.create(hospital=self.a, name="Ceftriaxone", strength="1 g", form="injection")
        old = Allergy.objects.create(hospital=self.a, patient=self.p1, substance="ceftriax")  # known when ordered (doctor warned)
        order = MedicationOrder.objects.create(hospital=self.a, admission=stay, medicine=med, dose="1 g", frequency="BD")
        now = timezone.now()
        Allergy.objects.filter(pk=old.pk).update(recorded_at=now - timedelta(minutes=2))
        MedicationOrder.objects.filter(pk=order.pk).update(ordered_at=now - timedelta(minutes=1))
        detail, give = reverse("admission_detail", args=[stay.pk]), reverse("medication_administer", args=[order.pk])
        self.client.force_login(self.nurse.user)
        self.assertNotContains(self.client.get(detail), "Allergy recorded after this order")
        self.assertRedirects(self.client.post(give, {"status": "given"}), detail)  # older allergy: no re-warning

        Allergy.objects.create(hospital=self.a, patient=self.p1, substance="CefTRIAXONE", reaction="anaphylaxis")
        self.assertContains(self.client.get(detail), "Allergy recorded after this order: Cef")
        page = self.client.post(give, {"status": "given"})
        self.assertContains(page, "I have checked the allergy and still want to give it")
        self.assertEqual(order.administrations.count(), 1)  # nothing written
        self.assertRedirects(self.client.post(give, {"status": "held", "note": "Allergy, asked doctor"}), detail)  # holding needs no confirm
        self.assertRedirects(self.client.post(give, {"status": "given", "confirm_allergy": "1"}), detail)
        dose = order.administrations.first()  # newest first
        self.assertEqual(dose.status, "given")
        self.assertEqual(list(AuditEvent.objects.filter(action="ipd.mar.allergy_override").values_list("object_id", flat=True)), [str(dose.pk)])

    def test_allergy_review_list_and_header_count(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        med = Medicine.objects.create(hospital=self.a, name="Ceftriaxone", strength="1 g", form="injection")
        order = MedicationOrder.objects.create(hospital=self.a, admission=stay, medicine=med, dose="1 g", frequency="BD")
        MedicationOrder.objects.filter(pk=order.pk).update(ordered_at=timezone.now() - timedelta(minutes=1))
        Allergy.objects.create(hospital=self.a, patient=self.p1, substance="c%")  # LIKE wildcards are literal, as in Python
        review = reverse("allergy_review")
        self.client.force_login(self.doc.user)
        self.assertNotContains(self.client.get(review), "Allergy review (")
        self.assertContains(self.client.get(review), "No running orders need an allergy review")

        allergy = Allergy.objects.create(hospital=self.a, patient=self.p1, substance="CEFTRI", reaction="rash")
        page = self.client.get(review)
        self.assertContains(page, "Allergy review (1)")
        self.assertContains(page, "Pat 1")
        self.assertContains(page, "CEFTRI (rash)")
        self.assertContains(self.client.get(review, {"mine": "1"}), "Pat 1")  # doc is the attending one
        self.client.force_login(self.member("doc2", self.a, Role.DOCTOR).user)
        self.assertContains(self.client.get(review), "Pat 1")
        self.assertNotContains(self.client.get(review, {"mine": "1"}), "Pat 1")
        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.get(review).status_code, 403)  # doctors stop orders
        self.assertNotContains(self.client.get(reverse("admission_detail", args=[stay.pk])), "Allergy review")
        self.client.force_login(self.b_doc.user)
        self.assertNotContains(self.client.get(review), "Pat 1")

        self.client.force_login(self.doc.user)
        Allergy.objects.filter(pk=allergy.pk).update(removed_at=timezone.now())
        self.assertNotContains(self.client.get(review), "Allergy review (")
        cls = Allergy.objects.create(hospital=self.a, patient=self.p1, substance="Cephalosporins")  # class, not the name
        self.assertContains(self.client.get(review), "Allergy review (1)")
        Allergy.objects.filter(pk=cls.pk).update(removed_at=timezone.now())
        Allergy.objects.filter(pk=allergy.pk).update(removed_at=None)
        self.client.post(reverse("medication_stop", args=[order.pk]), {"reason": "Allergy"})
        self.assertNotContains(self.client.get(review), "Allergy review (")

    def test_medication_order_by_another_doctor_needs_covering(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        Patient.objects.filter(pk=self.p1.pk).update(nkda_at=timezone.now())  # no allergy prompt in the way
        med = Medicine.objects.create(hospital=self.a, name="Paracetamol", strength="500 mg", form="tablet")
        order_url, data = reverse("medication_order", args=[stay.pk]), {"medicine": med.pk, "dose": "1 g", "frequency": "QID"}
        covering = "I am covering for the attending doctor and order this"

        self.client.force_login(self.doc.user)  # the attending doctor: no tick
        self.assertNotContains(self.client.get(reverse("admission_detail", args=[stay.pk])), covering)
        self.assertRedirects(self.client.post(order_url, data), reverse("admission_detail", args=[stay.pk]))
        self.client.force_login(self.member("doc2", self.a, Role.DOCTOR).user)
        self.assertContains(self.client.get(reverse("admission_detail", args=[stay.pk])), covering)
        self.assertContains(self.client.post(order_url, data), "tick the box if you are covering", status_code=400)
        self.assertEqual(MedicationOrder.objects.count(), 1)
        self.assertRedirects(self.client.post(order_url, {**data, "covering": "on"}), reverse("admission_detail", args=[stay.pk]))
        second = MedicationOrder.objects.latest("pk")
        self.assertEqual(
            list(AuditEvent.objects.filter(action__startswith="ipd.medication.order").order_by("pk").values_list("action", "object_id")),
            [("ipd.medication.order", str(second.pk - 1)), ("ipd.medication.order", str(second.pk)),
             ("ipd.medication.order_covering", str(second.pk))])

    def test_medication_orders_and_mar(self):
        self.client.force_login(self.rec.user)
        self.admit(self.p1, self.bed1)
        stay = Admission.objects.get()
        detail = reverse("admission_detail", args=[stay.pk])
        order_url = reverse("medication_order", args=[stay.pk])
        ceftri = Medicine.objects.create(hospital=self.a, name="Ceftriaxone", strength="1 g", form="injection")
        retired = Medicine.objects.create(hospital=self.a, name="Old", form="tablet", is_active=False)
        foreign = Medicine.objects.create(hospital=self.b, name="Ceftriaxone", strength="1 g", form="injection")
        order_data = {"medicine": ceftri.pk, "dose": "1 g IV", "frequency": "BD", "instructions": "over 30 min"}
        Patient.objects.filter(pk=self.p1.pk).update(nkda_at=timezone.now())  # asked: ordering is not stopped
        self.assertEqual(self.client.post(order_url, order_data).status_code, 403)  # receptionist
        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.post(order_url, order_data).status_code, 403)  # nurses give, doctors order

        self.client.force_login(self.doc.user)
        self.assertRedirects(self.client.post(order_url, order_data), detail)
        for medicine in (retired, foreign):
            self.assertContains(self.client.post(order_url, {**order_data, "medicine": medicine.pk}), "valid choice", status_code=400)
        order = MedicationOrder.objects.get()
        self.assertEqual((order.hospital, order.ordered_by, order.frequency), (self.a, self.doc.user, "BD"))
        give = reverse("medication_administer", args=[order.pk])
        self.assertEqual(self.client.post(give, {"status": "given"}).status_code, 403)  # doctor

        self.client.force_login(self.nurse.user)
        page = self.client.get(detail)
        self.assertContains(page, "Ceftriaxone 1 g Injection")
        self.assertContains(page, "Record dose")
        self.assertNotContains(page, "Stop order")
        self.assertRedirects(self.client.post(give, {"status": "given"}), detail)
        self.assertContains(self.client.post(give, {"status": "refused"}), "held or refused", status_code=400)
        self.client.post(give, {"status": "held", "note": "NPO for surgery"})
        doses = list(order.administrations.all())  # newest first
        self.assertEqual([(d.status, d.recorded_by, d.hospital) for d in doses],
                         [("held", self.nurse.user, self.a), ("given", self.nurse.user, self.a)])
        self.assertContains(self.client.get(detail), "NPO for surgery")
        with self.assertRaises(ValueError):
            doses[0].save()
        with self.assertRaises(ValueError):
            doses[0].delete()

        self.client.force_login(self.b_doc.user)
        self.assertEqual(self.client.post(reverse("medication_stop", args=[order.pk]), {"reason": "x"}).status_code, 404)
        self.assertEqual(self.client.post(order_url, order_data).status_code, 404)

        self.client.force_login(self.doc.user)
        stop = reverse("medication_stop", args=[order.pk])
        self.assertEqual(self.client.post(stop, {"reason": " "}).status_code, 400)
        self.assertRedirects(self.client.post(stop, {"reason": "Switched to oral"}), detail)
        self.assertEqual(self.client.post(stop, {"reason": "again"}).status_code, 400)  # already stopped
        order.refresh_from_db()
        self.assertEqual((order.stopped_by, order.stop_reason), (self.doc.user, "Switched to oral"))
        order.dose = "2 g"
        with self.assertRaises(ValueError):
            order.save()
        with self.assertRaises(ValueError):
            order.delete()
        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.post(give, {"status": "given"}).status_code, 400)  # stopped order
        self.assertNotContains(self.client.get(detail), "Record dose")

        self.client.force_login(self.doc.user)
        self.client.post(order_url, {**order_data, "frequency": "TDS"})
        self.client.post(reverse("admission_discharge", args=[stay.pk]), {"outcome": "recovered", "final_diagnosis": "Sepsis"})
        self.assertEqual(self.client.post(order_url, order_data).status_code, 400)  # discharged
        open_order = MedicationOrder.objects.get(stopped_at__isnull=True)
        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.post(reverse("medication_administer", args=[open_order.pk]), {"status": "given"}).status_code, 400)
        self.assertEqual(MedicationOrder.objects.count(), 2)
        self.assertEqual(order.administrations.count(), 2)
        counts = {action: AuditEvent.objects.filter(action=action).count()
                  for action in ("ipd.medication.order", "ipd.medication.administer", "ipd.medication.stop")}
        self.assertEqual(counts, {"ipd.medication.order": 2, "ipd.medication.administer": 2, "ipd.medication.stop": 1})
