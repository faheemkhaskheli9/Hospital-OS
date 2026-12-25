from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from config.ops import scrub_event
from hospitals.models import AuditEvent, Hospital, Membership

from . import totp
from .models import Security, SignInEvent

User = get_user_model()
Role = Membership.Role
PASSWORD = "pw-Long-enough-1"


class SignInTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN)
        self.nurse = self.member("nurse", self.a, Role.NURSE)

    def member(self, username, hospital, role):
        user = User.objects.filter(username=username).first() or User.objects.create_user(username, password=PASSWORD)
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def sign_in(self, username, password=PASSWORD, **extra):
        return self.client.post(reverse("login"), {"username": username, "password": password}, **extra)

    @override_settings(LOGIN_LOCKOUT_ATTEMPTS=3)
    def test_lockout_after_failures_and_events(self):
        for _ in range(3):
            self.assertContains(self.sign_in("nurse", "wrong"), "Please enter a correct username")
        response = self.sign_in("nurse")  # right password, but locked
        self.assertContains(response, "Too many failed sign-ins")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(SignInEvent.objects.filter(username="nurse", action="login_failed").count(), 3)
        self.assertEqual(SignInEvent.objects.filter(username="nurse", action="locked_out").count(), 1)
        # another account from the same address is not locked by these
        self.assertRedirects(self.sign_in("boss"), reverse("home"), fetch_redirect_response=False)
        self.assertTrue(SignInEvent.objects.filter(username="boss", action="login").exists())
        # the window passes: failures older than LOGIN_LOCKOUT_MINUTES no longer count
        from datetime import timedelta

        from django.utils import timezone
        SignInEvent.objects.filter(username="nurse").update(at=timezone.now() - timedelta(minutes=16))
        self.client.logout()
        self.assertRedirects(self.sign_in("nurse"), reverse("home"), fetch_redirect_response=False)
        # the admin login page goes through the same form
        self.client.logout()
        self.assertRedirects(self.client.get("/admin/login/?next=/admin/"), reverse("login") + "?next=/admin/",
                             fetch_redirect_response=False)

    @override_settings(LOGIN_LOCKOUT_IP_ATTEMPTS=4)
    def test_lockout_per_address(self):
        for i in range(4):
            self.sign_in(f"guess{i}", "x", REMOTE_ADDR="10.0.0.9")
        self.assertContains(self.sign_in("nurse", REMOTE_ADDR="10.0.0.9"), "Too many failed sign-ins")
        self.assertRedirects(self.sign_in("nurse", REMOTE_ADDR="10.0.0.8"), reverse("home"), fetch_redirect_response=False)

    @override_settings(TWO_FACTOR_ROLES=["admin"])
    def test_two_factor_setup_verify_and_replay(self):
        self.sign_in("nurse")  # nurses are not in TWO_FACTOR_ROLES
        self.assertEqual(self.client.get(reverse("patient_list")).status_code, 200)
        self.client.logout()

        self.sign_in("boss")
        self.assertRedirects(self.client.get(reverse("staff_list")), reverse("two_factor") + "?next=/staff/",
                             fetch_redirect_response=False)
        page = self.client.get(reverse("two_factor"))
        self.assertContains(page, "Set it up once")
        secret = self.client.session["two_factor_setup_secret"]
        self.assertContains(self.client.post(reverse("two_factor"), {"code": "000000"}), "not right", status_code=400)
        code = totp.code_at(secret, totp.current_step())
        self.assertRedirects(self.client.post(reverse("two_factor"), {"code": code, "next": "/staff/"}), "/staff/")
        security = Security.objects.get(user=self.admin.user)
        self.assertEqual(security.totp_secret, secret)
        self.assertIsNotNone(security.totp_confirmed_at)
        self.assertEqual(self.client.get(reverse("staff_list")).status_code, 200)
        # next sign-in asks for a code, and the same code is not accepted twice
        self.client.logout()
        self.sign_in("boss")
        self.assertContains(self.client.get(reverse("two_factor")), "current 6-digit code")
        self.assertContains(self.client.post(reverse("two_factor"), {"code": code}), "not right", status_code=400)
        later = totp.code_at(secret, totp.current_step() + 1)  # within the drift window
        self.assertRedirects(self.client.post(reverse("two_factor"), {"code": later}), reverse("home"), fetch_redirect_response=False)
        # an off-site next is ignored
        self.client.logout()
        self.sign_in("boss")
        Security.objects.filter(user=self.admin.user).update(totp_last_step=0)
        response = self.client.post(reverse("two_factor"), {"code": totp.code_at(secret, totp.current_step()), "next": "https://evil.example/"})
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        actions = list(SignInEvent.objects.filter(username="boss").values_list("action", flat=True))
        self.assertEqual(actions.count("2fa_ok"), 3)
        self.assertEqual(actions.count("2fa_setup"), 1)

    @override_settings(TWO_FACTOR_ROLES=["admin"], LOGIN_LOCKOUT_ATTEMPTS=2)
    def test_wrong_codes_sign_out(self):
        self.sign_in("boss")
        self.client.post(reverse("two_factor"), {"code": "111111"})
        self.assertRedirects(self.client.post(reverse("two_factor"), {"code": "222222"}), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(TWO_FACTOR_ROLES=["admin"], LOGIN_LOCKOUT_ATTEMPTS=3)
    def test_wrong_codes_are_not_reset_by_signing_in_again(self):
        Security.objects.create(user=self.admin.user, totp_secret=totp.new_secret(), totp_confirmed_at="2026-01-01T00:00Z")
        for _ in range(2):  # sign in, one wrong code, sign out — the count must carry over
            self.sign_in("boss")
            self.client.post(reverse("two_factor"), {"code": "000000"})
            self.client.logout()
        self.sign_in("boss")
        self.assertRedirects(self.client.post(reverse("two_factor"), {"code": "000000"}), reverse("login"))
        # and the password sign-in itself is refused while the limit holds
        self.assertContains(self.sign_in("boss"), "Too many failed sign-ins")
        # a passed second factor (here: an old window) clears it
        from datetime import timedelta

        from django.utils import timezone
        SignInEvent.objects.filter(action="2fa_failed").update(at=timezone.now() - timedelta(minutes=16))
        self.assertRedirects(self.sign_in("boss"), reverse("home"), fetch_redirect_response=False)

    def test_two_factor_roles_are_trimmed(self):
        import os
        import subprocess
        import sys
        env = {**os.environ, "DJANGO_2FA_ROLES": "admin, billing ,", "DJANGO_SETTINGS_MODULE": "config.settings"}
        out = subprocess.run([sys.executable, "-c", "import django; django.setup(); from django.conf import settings; "
                              "print(settings.TWO_FACTOR_ROLES)"], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "['admin', 'billing']")

    def test_admin_cannot_reset_another_admin(self):
        other_admin = self.member("boss2", self.a, Role.ADMIN)
        self.client.force_login(self.admin.user)
        self.assertNotContains(self.client.get(reverse("staff_list")), reverse("staff_reset_sign_in", args=[other_admin.pk]))
        response = self.client.post(reverse("staff_reset_sign_in", args=[other_admin.pk]))
        self.assertContains(response, "platform operator", status_code=400)
        self.assertTrue(other_admin.user.check_password(PASSWORD))

    def test_totp_matches_rfc6238_vector(self):
        import base64
        secret = base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(totp.code_at(secret, 59 // 30), "287082")  # RFC 6238 SHA-1 at T=59 → 94287082 (last 6)
        self.assertEqual(totp.matching_step(secret, "287 082", now=59), 1)
        self.assertIsNone(totp.matching_step(secret, "287082", after_step=1, now=59))
        self.assertIsNone(totp.matching_step(secret, "28708", now=59))

    def test_admin_resets_staff_sign_in(self):
        Security.objects.create(user=self.nurse.user, totp_secret="X" * 32, totp_confirmed_at="2026-01-01T00:00Z")
        self.client.force_login(self.admin.user)
        response = self.client.post(reverse("staff_reset_sign_in", args=[self.nurse.pk]))
        password = response.context["temp_password"]
        self.assertContains(response, "Sign-in reset for nurse")
        security = Security.objects.get(user=self.nurse.user)
        self.assertEqual((security.must_change_password, security.totp_secret, security.totp_confirmed_at), (True, "", None))
        self.assertTrue(AuditEvent.objects.filter(hospital=self.a, action="staff.reset_sign_in", object_id=str(self.nurse.pk)).exists())
        # someone who also works at Beta, or the admin themselves, or another hospital's staff: refused
        both = self.member("both", self.a, Role.DOCTOR)
        self.member("both", self.b, Role.DOCTOR)
        self.assertEqual(self.client.post(reverse("staff_reset_sign_in", args=[both.pk])).status_code, 400)
        self.assertEqual(self.client.post(reverse("staff_reset_sign_in", args=[self.admin.pk])).status_code, 403)
        b_staff = self.member("bstaff", self.b, Role.NURSE)
        self.assertEqual(self.client.post(reverse("staff_reset_sign_in", args=[b_staff.pk])).status_code, 404)
        self.client.force_login(self.member("rec", self.a, Role.RECEPTIONIST).user)
        self.assertEqual(self.client.post(reverse("staff_reset_sign_in", args=[both.pk])).status_code, 403)
        # the nurse signs in with the temporary password and must change it first
        self.client.logout()
        self.sign_in("nurse", password)
        self.assertRedirects(self.client.get(reverse("patient_list")), reverse("password_change"))
        self.assertContains(self.client.get(reverse("password_change")), "set by an admin")
        self.client.post(reverse("password_change"), {"old_password": password, "new_password1": "Another-pass-77",
                                                      "new_password2": "Another-pass-77"})
        self.assertEqual(self.client.get(reverse("patient_list")).status_code, 200)
        self.assertTrue(SignInEvent.objects.filter(username="nurse", action="password_change").exists())

    def test_new_staff_account_must_change_password_and_operator_reset(self):
        self.client.force_login(self.admin.user)
        response = self.client.post(reverse("staff_list"), {"username": "newbie", "role": Role.NURSE})
        self.assertTrue(Security.objects.get(user__username="newbie").must_change_password)
        self.assertIsNotNone(response.context["temp_password"])
        out = StringIO()
        call_command("reset_sign_in", "boss", stdout=out)
        password = out.getvalue().rsplit(" ", 1)[1].strip()
        self.admin.user.refresh_from_db()
        self.assertTrue(self.admin.user.check_password(password))
        self.assertTrue(Security.objects.get(user=self.admin.user).must_change_password)

    def test_admin_site_superusers_only(self):
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get("/admin/").status_code, 302)  # hospital admin is not a platform operator
        root = User.objects.create_superuser("root", password=PASSWORD)
        self.client.force_login(root)
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertEqual(self.client.get("/admin/accounts/signinevent/").status_code, 200)


class OpsTests(TestCase):
    def test_healthz_and_request_id(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual((response.status_code, response.json()), (200, {"status": "ok"}))
        self.assertEqual(len(response["X-Request-ID"]), 32)
        self.assertEqual(self.client.get(reverse("healthz"), HTTP_X_REQUEST_ID="lb-123").headers["X-Request-ID"], "lb-123")
        self.assertEqual(len(self.client.get(reverse("healthz"), HTTP_X_REQUEST_ID="bad id<>").headers["X-Request-ID"]), 32)
        with mock.patch("config.ops.MigrationExecutor.migration_plan", return_value=[("x", False)]):
            self.assertEqual(self.client.get(reverse("healthz")).json(), {"status": "error", "migrations": "pending"})
        with mock.patch("config.ops.MigrationExecutor", side_effect=RuntimeError("db down")), self.assertLogs("hospitalos.health"):
            self.assertEqual(self.client.get(reverse("healthz")).status_code, 503)

    def test_client_address_behind_the_proxy(self):
        with self.settings(TRUST_X_FORWARDED_FOR=True):
            self.client.post(reverse("login"), {"username": "x", "password": "y"},
                             REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.7")
            self.client.post(reverse("login"), {"username": "x", "password": "y"},
                             REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR="not-an-ip")
        self.client.post(reverse("login"), {"username": "x", "password": "y"},
                         REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR="203.0.113.9")  # setting off: header ignored
        self.assertEqual(list(SignInEvent.objects.order_by("pk").values_list("ip", flat=True)),
                         ["203.0.113.7", "172.18.0.5", "172.18.0.5"])

    def test_error_pages_leak_nothing(self):
        user = User.objects.create_user("x", password=PASSWORD)
        hospital = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        Membership.objects.create(user=user, hospital=hospital, role=Role.NURSE)
        self.client.force_login(user)
        with self.settings(DEBUG=False):
            self.assertContains(self.client.get("/patients/999999/"), "does not exist in the hospital", status_code=404)
            self.assertContains(self.client.get(reverse("staff_list")), "does not allow this page", status_code=403)

    def test_sentry_events_are_scrubbed(self):
        event = {
            "request": {"method": "POST", "url": "https://h.example/patients/5/?q=Ali", "data": {"full_name": "Ali"},
                        "cookies": {"sessionid": "s"}, "headers": {"Cookie": "s"}, "query_string": "q=Ali"},
            "user": {"username": "boss"}, "breadcrumbs": {"values": [{"message": "SELECT ... Ali"}]},
            "exception": {"values": [{"type": "IntegrityError", "value": "Key (cnic)=(12345-1234567-1) Ali",
                                      "stacktrace": {"frames": [{"function": "f", "vars": {"name": "Ali"}}]}}]},
            "logentry": {"message": "Patient %s", "params": ["Ali"]}, "message": "Ali",
            "extra": {"patient": "Ali"}, "contexts": {"runtime": {"name": "CPython"}, "custom": {"x": "Ali"}},
        }
        scrubbed = scrub_event(event)
        self.assertEqual(scrubbed["request"], {"method": "POST", "url": "https://h.example/patients/5/"})
        self.assertNotIn("Ali", repr(scrubbed))
        self.assertEqual(scrubbed["contexts"], {"runtime": {"name": "CPython"}})
        self.assertEqual(scrubbed["exception"]["values"][0]["type"], "IntegrityError")
        self.assertNotIn("12345", repr(scrubbed))
