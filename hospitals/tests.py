import re
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse

from .models import AuditEvent, Hospital, Membership

User = get_user_model()
Role = Membership.Role


class StaffManagementTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN)
        self.rec = self.member("rec", self.a, Role.RECEPTIONIST)
        self.b_staff = Membership.objects.get(user=self.member("bee", self.b, Role.NURSE))

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        Membership.objects.create(user=user, hospital=hospital, role=role)
        return user

    def test_only_admin_can_manage_staff(self):
        self.client.force_login(self.rec)
        self.assertEqual(self.client.get(reverse("staff_list")).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("staff_list"))
        self.assertContains(response, "rec")
        self.assertNotContains(response, "bee")

    def test_adding_new_username_creates_account_with_one_time_password(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("staff_list"), {"username": "newdoc", "role": Role.DOCTOR})
        membership = Membership.objects.get(user__username="newdoc", hospital=self.a)
        self.assertEqual(membership.role, Role.DOCTOR)
        password = response.context["temp_password"]
        self.assertTrue(membership.user.check_password(password))
        self.assertTrue(AuditEvent.objects.filter(action="staff.add", object_id=str(membership.pk)).exists())
        # existing user from another hospital joins without a new password; repeat add is rejected
        self.assertIsNone(self.client.post(reverse("staff_list"), {"username": "bee", "role": Role.NURSE}).context["temp_password"])
        self.assertTrue(Membership.objects.filter(user__username="bee", hospital=self.a).exists())
        self.assertContains(self.client.post(reverse("staff_list"), {"username": "bee", "role": Role.DOCTOR}), "Already on staff")

    def test_change_role_and_deactivate(self):
        self.client.force_login(self.admin)
        m = Membership.objects.get(user=self.rec)
        self.client.post(reverse("staff_update", args=[m.pk]), {"role": Role.BILLING, "is_active": "on"})
        m.refresh_from_db()
        self.assertEqual((m.role, m.is_active), (Role.BILLING, True))
        self.client.post(reverse("staff_update", args=[m.pk]), {"role": Role.BILLING})
        m.refresh_from_db()
        self.assertFalse(m.is_active)
        self.assertEqual(AuditEvent.objects.filter(action="staff.update").count(), 2)
        self.client.force_login(self.rec)
        self.assertRedirects(self.client.get(reverse("patient_list")), reverse("choose_hospital"))

    def test_cannot_edit_self_or_other_hospitals_staff(self):
        self.client.force_login(self.admin)
        own = Membership.objects.get(user=self.admin)
        self.assertEqual(self.client.post(reverse("staff_update", args=[own.pk]), {"role": Role.NURSE}).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("staff_update", args=[self.b_staff.pk]), {"role": Role.ADMIN}).status_code, 404
        )
        own.refresh_from_db()
        self.b_staff.refresh_from_db()
        self.assertEqual((own.role, self.b_staff.role), (Role.ADMIN, Role.NURSE))


class OnboardHospitalTests(TestCase):
    def onboard(self, *args):
        out = StringIO()
        call_command("onboard_hospital", *args, stdout=out)
        return out.getvalue()

    def test_creates_hospital_admin_and_audit_then_admin_can_work(self):
        output = self.onboard("City General", "cgh", "cityadmin")
        hospital = Hospital.objects.get(mrn_prefix="CGH")
        membership = Membership.objects.get(hospital=hospital)
        self.assertEqual((membership.user.username, membership.role, hospital.currency), ("cityadmin", Role.ADMIN, "PKR"))
        password = re.search(r"shown once\): (\S+)", output).group(1)
        self.assertTrue(membership.user.check_password(password))
        self.assertTrue(AuditEvent.objects.filter(hospital=hospital, action="hospital.onboard", actor=None).exists())
        self.assertTrue(self.client.login(username="cityadmin", password=password))
        self.assertEqual(self.client.get(reverse("staff_list")).status_code, 200)

    def test_existing_user_keeps_password_and_bad_input_creates_nothing(self):
        self.onboard("City General", "CGH", "cityadmin")
        output = self.onboard("Second Site", "SS", "cityadmin", "--currency", "usd")
        self.assertIn("password unchanged", output)
        self.assertEqual(Membership.objects.filter(user__username="cityadmin", role=Role.ADMIN).count(), 2)
        self.assertEqual(Hospital.objects.get(mrn_prefix="SS").currency, "USD")
        for args in [("Dup", "CGH", "x"), ("Bad", "A-1", "x"), ("Bad", "OK", "no spaces")]:
            with self.assertRaises(CommandError):
                self.onboard(*args)
        self.assertEqual(Hospital.objects.count(), 2)
        self.assertFalse(User.objects.filter(username="x").exists())
