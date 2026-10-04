from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from hospitals.models import AuditEvent, Hospital, Membership

from .models import LabTest

User = get_user_model()
Role = Membership.Role


class LabCatalogueTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN).user
        self.hb = LabTest.objects.create(hospital=self.a, code="HB", name="Haemoglobin", sample="blood",
                                         unit="g/dL", ref_low=Decimal("13.5"), ref_high=Decimal("17.5"))
        self.b_test = LabTest.objects.create(hospital=self.b, code="TSH", name="Thyroid stimulating hormone", sample="serum")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def add(self, **overrides):
        data = {"code": "fbs", "name": "Fasting blood sugar", "sample": "blood", "unit": "mg/dL",
                "ref_low": "70", "ref_high": "100", "ref_text": ""}
        return self.client.post(reverse("lab_setup"), {**data, **overrides})

    def test_admin_only_and_tenant_scoped(self):
        for role in (Role.LAB_TECH, Role.DOCTOR, Role.RECEPTIONIST):
            self.client.force_login(self.member(f"u-{role}", self.a, role).user)
            self.assertEqual(self.client.get(reverse("lab_setup")).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("lab_setup"))
        self.assertContains(response, "13.5–17.5 g/dL")
        self.assertNotContains(response, "TSH")
        for name in ("lab_test_edit", "lab_test_toggle"):
            self.assertEqual(self.client.post(reverse(name, args=[self.b_test.pk])).status_code, 404)

    def test_add_validates_code_and_range(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.add(), reverse("lab_setup"))
        fbs = LabTest.objects.get(hospital=self.a, code="FBS")  # code upper-cased
        self.assertTrue(AuditEvent.objects.filter(action="lab.test.add", object_id=str(fbs.pk)).exists())
        self.assertContains(self.add(code="Hb", name="x"), "already has a test with that code")
        self.assertContains(self.add(code="X1", ref_low="200", ref_high="100"), "Must not be below")
        self.assertContains(self.add(code="X2", ref_text="Negative"), "not both")
        # same code in another hospital is fine; open-ended and text-only references are allowed
        self.add(code="TSH", ref_low="", ref_high="")
        self.add(code="CHOL", ref_low="", ref_high="200")
        self.add(code="UPT", sample="urine", unit="", ref_low="", ref_high="", ref_text="Negative")
        self.assertEqual(LabTest.objects.filter(code="TSH").count(), 2)
        self.assertEqual(LabTest.objects.get(hospital=self.a, code="CHOL").reference, "≤ 200 mg/dL")
        self.assertEqual(LabTest.objects.get(hospital=self.a, code="UPT").reference, "Negative")
        self.assertEqual(LabTest.objects.filter(hospital=self.a).count(), 5)

    def test_edit_and_toggle_audited(self):
        self.client.force_login(self.admin)
        url = reverse("lab_test_edit", args=[self.hb.pk])
        self.assertContains(self.client.get(url), "Haemoglobin")
        response = self.client.post(url, {"code": "HB", "name": "Haemoglobin", "sample": "blood", "unit": "g/dL",
                                          "ref_low": "12", "ref_high": "16", "ref_text": ""})
        self.assertRedirects(response, reverse("lab_setup"))
        self.hb.refresh_from_db()
        self.assertEqual(self.hb.reference, "12–16 g/dL")
        self.client.post(reverse("lab_test_toggle", args=[self.hb.pk]))
        self.hb.refresh_from_db()
        self.assertFalse(self.hb.is_active)
        self.assertEqual(self.client.get(reverse("lab_test_toggle", args=[self.hb.pk])).status_code, 405)
        self.assertEqual(AuditEvent.objects.filter(action="lab.test.update", object_id=str(self.hb.pk)).count(), 2)

    def test_db_rejects_inverted_range(self):
        with self.assertRaises(IntegrityError):
            LabTest.objects.create(hospital=self.a, code="BAD", name="x", sample="blood", ref_low=5, ref_high=1)
