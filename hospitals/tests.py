import re
from importlib import import_module
from io import StringIO
from unittest import skipUnless

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, TestCase
from django.urls import reverse

from patients.models import Patient

from .middleware import CurrentHospitalMiddleware, set_db_hospital
from .models import AuditEvent, Hospital, Membership

rls_migration = import_module("hospitals.migrations.0003_row_level_security")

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


class RowLevelSecurityTests(TestCase):
    def test_every_tenant_table_has_a_policy(self):
        tenant_tables = {
            m._meta.db_table for m in apps.get_models()
            if m is not Membership and any(f.name == "hospital" and f.is_relation for f in m._meta.fields)
        }
        covered = [*rls_migration.TENANT_TABLES, *import_module("hospitals.migrations.0004_rls_medication").TENANT_TABLES]
        self.assertEqual(tenant_tables, set(covered))
        self.assertEqual(len(covered), len(tenant_tables))  # no table given the policy twice

    @skipUnless(connection.vendor == "postgresql", "row-level security is PostgreSQL only")
    def test_policy_hides_and_rejects_other_hospitals_rows(self):
        a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        pa = Patient.objects.create(hospital=a, mrn="A-1", full_name="Pat A", sex="F")
        Patient.objects.create(hospital=b, mrn="B-1", full_name="Pat B", sex="M")
        with connection.cursor() as cursor:
            # The CI database user is a superuser, which bypasses RLS: probe as a plain role.
            cursor.execute("CREATE ROLE rls_probe NOLOGIN")
            cursor.execute("GRANT SELECT, UPDATE ON patients_patient TO rls_probe")
            cursor.execute("SET LOCAL ROLE rls_probe")
            try:
                set_db_hospital(a.pk)
                # No hospital filter, as in a view that forgot one.
                self.assertEqual(list(Patient.objects.values_list("mrn", flat=True)), ["A-1"])
                self.assertEqual(Patient.objects.filter(hospital=b).update(full_name="x"), 0)
                with self.assertRaises(DatabaseError), transaction.atomic():
                    Patient.objects.filter(pk=pa.pk).update(hospital=b)
                set_db_hospital("")
                self.assertEqual(Patient.objects.count(), 2)
            finally:
                set_db_hospital("")
                cursor.execute("RESET ROLE")

    @skipUnless(connection.vendor == "postgresql", "row-level security is PostgreSQL only")
    def test_middleware_scopes_the_request_and_clears_after(self):
        a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        user = User.objects.create_user("nurse", password="pw-Long-enough-1")
        Membership.objects.create(user=user, hospital=a, role=Role.NURSE)

        def current_setting():
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('app.hospital_id', true)")
                return cursor.fetchone()[0]

        request = RequestFactory().get("/")
        request.user, request.session = user, {}
        seen = CurrentHospitalMiddleware(lambda r: current_setting())(request)
        self.assertEqual(seen, str(a.pk))
        self.assertEqual(current_setting(), "")
