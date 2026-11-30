"""Browser smoke test of one patient's journey through every module, as each role would click it.

Runs only with BROWSER_TESTS=1 and Playwright installed (CI's "browser" job); the normal suite skips it.
PLAYWRIGHT_CHROMIUM may point at a Chromium binary when Playwright's own download is not used.
"""
import os
import unittest
from decimal import Decimal

from django.contrib.staticfiles.testing import StaticLiveServerTestCase

from billing.models import Invoice, Payment
from ipd.models import Admission
from lab.models import LabOrderItem
from opd.models import Prescription, Visit
from patients.models import Patient
from pharmacy.models import StockMovement

from .fixtures import PASSWORD, build_hospital

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - only CI's browser job installs it
    sync_playwright = None


@unittest.skipUnless(os.environ.get("BROWSER_TESTS") == "1" and sync_playwright, "browser tests: set BROWSER_TESTS=1")
class PatientJourneyTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"  # Playwright's sync API runs an event loop in this thread
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM") or None
        cls.browser = cls.playwright.chromium.launch(executable_path=executable)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hospital, self.staff = build_hospital()
        self.page = self.browser.new_page()
        self.page.set_default_timeout(10_000)

    def tearDown(self):
        self.page.close()

    def go(self, path):
        self.page.goto(f"{self.live_server_url}{path}")

    def submit(self, selector):
        """Click and wait for the page the form posts to (or redirects to) to load."""
        with self.page.expect_navigation():
            self.page.click(selector)

    def sign_in_as(self, role):
        self.page.context.clear_cookies()
        self.go("/accounts/login/")
        self.page.fill("input[name=username]", self.staff[role].user.username)
        self.page.fill("input[name=password]", PASSWORD)
        self.submit("button[type=submit]")
        expect(self.page.locator("header")).to_contain_text(self.staff[role].get_role_display())

    def test_registration_to_invoice(self):
        page = self.page
        # Reception registers the patient and issues a walk-in token.
        self.sign_in_as("receptionist")
        self.go("/patients/register/")
        page.fill("input[name=full_name]", "Ayesha Khan")
        page.select_option("select[name=sex]", "F")
        page.fill("input[name=phone]", "0300-1234567")
        self.submit("form button[type=submit]")
        patient = Patient.objects.get(full_name="Ayesha Khan")
        expect(page.locator("main")).to_contain_text(patient.mrn)
        self.submit("text=Book appointment / walk-in token")
        page.select_option("select[name=schedule]", index=1)
        page.select_option("select[name=kind]", "walk_in")
        self.submit("main form button")
        visit = Visit.objects.get(patient=patient)

        # The doctor calls the token, records the consultation, prescribes and orders a test.
        self.sign_in_as("doctor")
        self.go("/opd/queue/")
        self.submit("text=Call in")
        expect(page.locator("main")).to_contain_text("In consultation")
        self.go(f"/opd/visits/{visit.pk}/consultation/")
        page.fill("textarea[name=complaint]", "Fever for three days")
        page.fill("textarea[name=diagnosis]", "Viral fever")
        page.fill("input[name=temperature_c]", "38.6")
        self.submit("form:has(textarea[name=complaint]) button")
        expect(page.locator("main")).to_contain_text("Viral fever")
        self.go(f"/opd/visits/{visit.pk}/prescribe/")
        page.fill("input[name$='-0-medicine']", "Paracetamol 500 mg")
        page.fill("input[name$='-0-dose']", "1 tab")
        page.select_option("select[name$='-0-frequency']", index=1)
        page.fill("input[name$='-0-duration_days']", "3")
        self.submit("text=Save prescription")
        if page.locator("input[name=record_nkda]").count():  # allergy status not yet asked
            page.check("input[name=record_nkda]")
            self.submit("text=Save prescription")
        prescription = Prescription.objects.get(visit=visit)
        self.go(f"/lab/order/visit/{visit.pk}/")
        page.check("input[name=tests] >> nth=0")
        self.submit("main form button")
        item = LabOrderItem.objects.get(order__patient=patient)

        # Nurse collects the sample; the lab receives it and reports.
        self.sign_in_as("nurse")
        self.go("/lab/worklist/")
        self.submit("text=Sample collected")
        self.sign_in_as("lab_tech")
        self.go("/lab/worklist/")
        self.submit("text=Received in lab")
        self.go(f"/lab/items/{item.pk}/result/")
        page.fill("input[name=result_value]", "12.1")
        self.submit("main form button")
        item.refresh_from_db()
        self.assertEqual((item.status, item.flag), ("reported", "L"))

        # Pharmacy dispenses the prescription from stock.
        self.sign_in_as("pharmacist")
        self.go(f"/pharmacy/dispense/{prescription.pk}/")
        page.select_option("select[name=medicine]", index=1)
        page.fill("input[name=quantity]", "6")
        self.submit("main form:has(select[name=medicine]) button[type=submit]")
        self.assertEqual(StockMovement.objects.filter(kind="dispensed").count(), 1, page.inner_text("main"))

        # Reception admits the patient to the free bed.
        self.sign_in_as("receptionist")
        self.go(f"/ipd/admit/{patient.pk}/")
        page.select_option("select[name=bed]", index=1)
        page.select_option("select[name=doctor]", index=1)
        page.fill("textarea[name=reason]", "Observation")
        self.submit("main form button")
        self.assertTrue(Admission.objects.filter(patient=patient, discharged_at__isnull=True).exists())

        # Billing takes payment for the visit and issues the invoice.
        self.sign_in_as("billing")
        self.go(f"/billing/visit/{visit.pk}/")
        expect(page.locator("main")).to_contain_text("1500.00")
        page.select_option("select[name=kind]", "payment")
        page.select_option("select[name=method]", "cash")
        page.fill("input[name=amount]", "1915")
        self.submit("main button:text-is(\"Record\")")
        self.submit("text=Issue invoice for uninvoiced charges")
        invoice = Invoice.objects.get(visit=visit)
        # consultation 1500 + lab 400 + 6 tablets at 2.50
        self.assertEqual(invoice.total, Decimal("1915.00"))
        self.assertEqual(Payment.objects.get(visit=visit).amount, Decimal("1915.00"))
        expect(page.locator("body")).to_contain_text("1915.00")  # the invoice page
