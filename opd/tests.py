from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hospitals.models import AuditEvent, Hospital, Membership
from patients.models import Patient

from .models import Department, DoctorSchedule, Visit

User = get_user_model()
Role = Membership.Role


class OpdSetupTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN).user
        self.doc = self.member("drA", self.a, Role.DOCTOR)
        self.b_doc = self.member("drB", self.b, Role.DOCTOR)
        self.med = Department.objects.create(hospital=self.a, name="Medicine")
        self.b_dept = Department.objects.create(hospital=self.b, name="Surgery")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def sitting(self, **overrides):
        data = {"form": "schedule", "doctor": self.doc.pk, "department": self.med.pk, "weekday": 0,
                "start_time": "09:00", "end_time": "12:00", "slot_minutes": 15}
        return self.client.post(reverse("opd_setup"), {**data, **overrides})

    def test_only_admin_and_tenant_scoped(self):
        self.client.force_login(self.member("rec", self.a, Role.RECEPTIONIST).user)
        self.assertEqual(self.client.get(reverse("opd_setup")).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("opd_setup"))
        self.assertContains(response, "Medicine")
        self.assertNotContains(response, "Surgery")
        self.assertNotContains(response, "drB")

    def test_add_department_rejects_case_insensitive_duplicate(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("opd_setup"), {"form": "department", "name": "Paediatrics"})
        dept = Department.objects.get(hospital=self.a, name="Paediatrics")
        self.assertTrue(AuditEvent.objects.filter(action="opd.department.add", object_id=str(dept.pk)).exists())
        self.assertContains(self.client.post(reverse("opd_setup"), {"form": "department", "name": "medicine"}), "already has")
        # same name in another hospital is fine
        self.assertEqual(Department.objects.filter(name__iexact="surgery").count(), 1)
        self.client.post(reverse("opd_setup"), {"form": "department", "name": "Surgery"})
        self.assertEqual(Department.objects.filter(name__iexact="surgery").count(), 2)

    def test_add_schedule_and_reject_overlap_and_bad_times(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.sitting(), reverse("opd_setup"))
        s = DoctorSchedule.objects.get(hospital=self.a)
        self.assertEqual((s.doctor, s.department, s.weekday), (self.doc, self.med, 0))
        self.assertContains(self.sitting(start_time="11:00", end_time="13:00"), "Overlaps")
        self.assertContains(self.sitting(start_time="14:00", end_time="13:00"), "End time must be after")
        self.assertRedirects(self.sitting(start_time="12:00", end_time="14:00"), reverse("opd_setup"))  # back-to-back ok
        self.assertRedirects(self.sitting(weekday=1), reverse("opd_setup"))  # same hours, other day ok
        self.assertEqual(DoctorSchedule.objects.count(), 3)

    def test_other_hospitals_doctor_or_department_is_not_a_choice(self):
        self.client.force_login(self.admin)
        self.assertContains(self.sitting(doctor=self.b_doc.pk), "Select a valid choice")
        self.assertContains(self.sitting(department=self.b_dept.pk), "Select a valid choice")
        nurse = self.member("nurse", self.a, Role.NURSE)
        self.assertContains(self.sitting(doctor=nurse.pk), "Select a valid choice")
        self.client.post(reverse("department_toggle", args=[self.med.pk]))
        self.assertContains(self.sitting(), "Select a valid choice")  # deactivated department
        self.assertFalse(DoctorSchedule.objects.exists())

    def test_toggle_and_delete_are_tenant_scoped(self):
        s = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc, department=self.med, weekday=2,
                                          start_time="09:00", end_time="10:00")
        b_s = DoctorSchedule.objects.create(hospital=self.b, doctor=self.b_doc, department=self.b_dept, weekday=2,
                                            start_time="09:00", end_time="10:00")
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(reverse("department_toggle", args=[self.b_dept.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("schedule_delete", args=[b_s.pk])).status_code, 404)
        self.client.post(reverse("schedule_delete", args=[s.pk]))
        self.assertEqual(list(DoctorSchedule.objects.all()), [b_s])
        self.assertTrue(AuditEvent.objects.filter(action="opd.schedule.delete", object_id=str(s.pk)).exists())
        self.client.post(reverse("department_toggle", args=[self.med.pk]))
        self.med.refresh_from_db()
        self.b_dept.refresh_from_db()
        self.assertEqual((self.med.is_active, self.b_dept.is_active), (False, True))


class VisitTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.rec = self.member("rec", self.a, Role.RECEPTIONIST)
        self.doc = self.member("drA", self.a, Role.DOCTOR)
        self.doc2 = self.member("drA2", self.a, Role.DOCTOR)
        med = Department.objects.create(hospital=self.a, name="Medicine")
        # 09:00-09:30 at 15 min = 2 appointment slots, sitting on today's weekday
        self.s = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc, department=med, weekday=self.today.weekday(),
                                               start_time="09:00", end_time="09:30")
        self.s2 = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc2, department=med, weekday=self.today.weekday(),
                                                start_time="10:00", end_time="11:00")
        self.p1, self.p2, self.p3 = (Patient.objects.create(hospital=self.a, mrn=f"A-{i}", full_name=f"Pat {i}", sex="F") for i in (1, 2, 3))
        self.b_patient = Patient.objects.create(hospital=self.b, mrn="B-1", full_name="Other", sex="M")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def book(self, patient, kind="walk_in", date=None, schedule=None):
        return self.client.post(reverse("visit_book", args=[patient.pk]), {
            "schedule": (schedule or self.s).pk, "date": (date or self.today).isoformat(), "kind": kind})

    def test_tokens_capacity_and_audit(self):
        self.client.force_login(self.rec.user)
        self.assertRedirects(self.book(self.p1, "appointment"), reverse("opd_queue"))
        self.assertRedirects(self.book(self.p2, "appointment"), reverse("opd_queue"))
        self.assertContains(self.book(self.p3, "appointment"), "appointment slots of this sitting are booked")
        self.assertRedirects(self.book(self.p3), reverse("opd_queue"))  # walk-ins are not capped
        self.assertEqual(list(Visit.objects.order_by("token").values_list("patient__full_name", "token")),
                         [("Pat 1", 1), ("Pat 2", 2), ("Pat 3", 3)])
        self.assertContains(self.book(self.p1), "already in that sitting")
        # another sitting starts its own sequence
        self.book(self.p1, schedule=self.s2)
        self.assertEqual(Visit.objects.get(schedule=self.s2).token, 1)
        first = Visit.objects.get(token=1, schedule=self.s)
        self.assertTrue(AuditEvent.objects.filter(action="opd.visit.add", object_id=str(first.pk)).exists())

    def test_cancelled_token_frees_a_slot_but_is_not_reused(self):
        self.client.force_login(self.rec.user)
        self.book(self.p1, "appointment")
        self.book(self.p2, "appointment")
        v1 = Visit.objects.get(patient=self.p1)
        self.client.post(reverse("visit_status", args=[v1.pk]), {"status": "cancelled"})
        self.assertRedirects(self.book(self.p3, "appointment"), reverse("opd_queue"))
        self.assertEqual(Visit.objects.get(patient=self.p3).token, 3)
        self.assertTrue(AuditEvent.objects.filter(action="opd.visit.cancelled", object_id=str(v1.pk)).exists())
        # a closed visit cannot change again
        self.assertEqual(self.client.post(reverse("visit_status", args=[v1.pk]), {"status": "seen"}).status_code, 400)

    def test_date_rules(self):
        self.client.force_login(self.rec.user)
        self.assertContains(self.book(self.p1, date=self.today + timedelta(days=7)), "A walk-in is for today")
        self.assertContains(self.book(self.p1, "appointment", date=self.today - timedelta(days=7)), "has passed")
        self.assertContains(self.book(self.p1, "appointment", date=self.today + timedelta(days=1)), "This sitting is on")
        self.assertRedirects(self.book(self.p1, "appointment", date=self.today + timedelta(days=7)), reverse("opd_queue"))

    def test_tenant_scope_and_roles(self):
        self.client.force_login(self.rec.user)
        self.assertEqual(self.book(self.b_patient).status_code, 404)
        b_doc = self.member("drB", self.b, Role.DOCTOR)
        b_dept = Department.objects.create(hospital=self.b, name="Surgery")
        b_s = DoctorSchedule.objects.create(hospital=self.b, doctor=b_doc, department=b_dept, weekday=self.today.weekday(),
                                            start_time="09:00", end_time="10:00")
        self.assertContains(self.book(self.p1, schedule=b_s), "Select a valid choice")
        b_visit = Visit.objects.create(hospital=self.b, patient=self.b_patient, schedule=b_s, date=self.today, token=1, kind="walk_in")
        self.assertEqual(self.client.post(reverse("visit_status", args=[b_visit.pk]), {"status": "seen"}).status_code, 404)
        self.assertNotContains(self.client.get(reverse("opd_queue")), "Other")
        # doctors cannot book; they see and close only their own queue
        self.book(self.p1)
        self.book(self.p2, schedule=self.s2)
        self.client.force_login(self.doc.user)
        self.assertEqual(self.book(self.p3).status_code, 403)
        page = self.client.get(reverse("opd_queue"))
        self.assertContains(page, "Pat 1")
        self.assertNotContains(page, "Pat 2")
        other = Visit.objects.get(patient=self.p2)
        self.assertEqual(self.client.post(reverse("visit_status", args=[other.pk]), {"status": "seen"}).status_code, 403)
        mine = Visit.objects.get(patient=self.p1)
        self.client.post(reverse("visit_status", args=[mine.pk]), {"status": "seen"})
        mine.refresh_from_db()
        self.assertEqual(mine.status, "seen")

    def test_sitting_with_visits_cannot_be_removed(self):
        Visit.objects.create(hospital=self.a, patient=self.p1, schedule=self.s, date=self.today, token=1, kind="walk_in")
        self.client.force_login(self.member("boss", self.a, Role.ADMIN).user)
        self.assertEqual(self.client.post(reverse("schedule_delete", args=[self.s.pk])).status_code, 400)
        self.assertTrue(DoctorSchedule.objects.filter(pk=self.s.pk).exists())
