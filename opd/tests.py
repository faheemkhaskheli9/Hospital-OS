from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hospitals.models import AuditEvent, Hospital, Membership

from .models import Department, DoctorSchedule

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
