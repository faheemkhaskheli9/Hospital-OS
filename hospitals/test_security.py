"""Security review checks over every URL (V1_PLAN phase 3): sign-in required, role permissions enforced,
another hospital's ids answered with 404, and no server error for any role on any route."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from patients.models import Patient

from .models import Hospital, Membership
from .permissions import ROLE_PERMISSIONS

User = get_user_model()
Role = Membership.Role
PUBLIC = {"login", "logout", "healthz"}
MISSING = 987654  # an id no row has


def named_routes():
    """(name, path with every argument filled) for each named project URL; the admin site is excluded."""
    routes = []

    def walk(patterns, prefix=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                if getattr(p, "app_name", None) == "admin":
                    continue
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern) and p.name:
                kwargs = {}
                for key, converter in p.pattern.converters.items():
                    kwargs[key] = MISSING if converter.regex == "[0-9]+" else ("visit" if key == "kind" else "x")
                try:
                    routes.append((p.name, reverse(p.name, kwargs=kwargs)))
                except Exception:  # noqa: BLE001 - a route reversed differently (e.g. extra kwargs) is skipped below
                    pass
    walk(get_resolver().url_patterns)
    return routes


def view_perm(path):
    from django.urls import resolve
    return getattr(resolve(path).func, "required_perm", None)


@override_settings(TWO_FACTOR_ROLES=[])
class PermissionMatrixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        cls.members = {}
        for role in Role.values:
            user = User.objects.create_user(f"u-{role}", password="pw-Long-enough-1")
            cls.members[role] = Membership.objects.create(user=user, hospital=cls.a, role=role)
        cls.routes = named_routes()

    def test_routes_found(self):
        names = {n for n, _ in self.routes}
        self.assertNotIn("password_reset", names)  # no e-mail reset: admins reset sign-in
        for expected in ("patient_detail", "billing_account", "lab_report", "staff_reset_sign_in", "billing_till_signoff"):
            self.assertIn(expected, names)
        self.assertGreater(len(self.routes), 80)

    def test_every_route_needs_sign_in(self):
        for name, path in self.routes:
            if name in PUBLIC:
                continue
            for method in ("get", "post"):
                response = getattr(self.client, method)(path)
                self.assertIn(response.status_code, (302, 405), f"{method.upper()} {path} answered {response.status_code} signed out")
                if response.status_code == 302:
                    self.assertTrue(response.url.startswith(reverse("login")), f"{path} → {response.url}")

    def test_roles_get_exactly_their_permissions_and_no_server_error(self):
        checked = 0
        for role, membership in self.members.items():
            self.client.force_login(membership.user)
            allowed = ROLE_PERMISSIONS[role]
            for name, path in self.routes:
                perm = view_perm(path)
                for method in ("get", "post"):
                    response = getattr(self.client, method)(path)
                    status = response.status_code
                    self.assertLess(status, 500, f"{role} {method.upper()} {path}")
                    if perm and perm not in allowed:
                        self.assertIn(status, (403, 405), f"{role} lacks {perm} but {method.upper()} {path} answered {status}")
                    elif perm:
                        self.assertNotEqual(status, 403, f"{role} has {perm} but {method.upper()} {path} answered 403")
                    checked += 1
        self.assertGreater(checked, 1000)

    def test_record_ids_of_another_hospital_are_404(self):
        b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        other = Patient.objects.create(hospital=b, mrn="B-1", full_name="Other", sex="F")
        for role in ("receptionist", "doctor", "nurse", "billing"):
            self.client.force_login(self.members[role].user)
            for name in ("patient_detail", "patient_charges", "visit_book", "admit"):
                path = reverse(name, args=[other.pk])
                if view_perm(path) in ROLE_PERMISSIONS[role]:
                    self.assertEqual(self.client.get(path).status_code, 404, f"{role} {path}")


class SettingsHardeningTests(TestCase):
    def test_session_and_cookie_settings(self):
        from django.conf import settings
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
        self.assertLessEqual(settings.SESSION_COOKIE_AGE, 8 * 60 * 60)
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertIn("django.middleware.csrf.CsrfViewMiddleware", settings.MIDDLEWARE)
        self.assertIn("django.middleware.clickjacking.XFrameOptionsMiddleware", settings.MIDDLEWARE)
        self.assertEqual(settings.X_FRAME_OPTIONS, "DENY")

    def test_tenant_tables_have_forced_rls_in_the_live_database(self):
        if connection.vendor != "postgresql":
            self.skipTest("row-level security is PostgreSQL only")
        from django.apps import apps
        tables = {m._meta.db_table for m in apps.get_models()
                  if m is not Membership and any(f.name == "hospital" and f.is_relation for f in m._meta.fields)}
        with connection.cursor() as cursor:
            cursor.execute("SELECT c.relname FROM pg_class c JOIN pg_policies p ON p.tablename = c.relname "
                           "WHERE c.relrowsecurity AND c.relforcerowsecurity AND p.policyname = 'tenant_isolation'")
            protected = {row[0] for row in cursor.fetchall()}
        self.assertEqual(tables - protected, set())
