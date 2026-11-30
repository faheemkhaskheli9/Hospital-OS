from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hospitals.models import AuditEvent, Hospital, Membership
from ipd.models import Admission, Bed, Room, Transfer, Ward
from lab.models import LabTest
from opd.models import Department, DoctorSchedule, Prescription, PrescriptionItem, Visit
from patients.models import Patient
from pharmacy.models import Batch, Medicine, StockMovement

from .models import Charge, CreditNote, Invoice, Payment, Service, TillClose, bed_nights

User = get_user_model()
Role = Membership.Role


class BillingTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin, self.rec, self.doc = (self.member(n, self.a, r) for n, r in (("boss", Role.ADMIN), ("rec", Role.RECEPTIONIST), ("doc", Role.DOCTOR)))
        self.patient = Patient.objects.create(hospital=self.a, mrn="A-1", full_name="Pat One", sex="F")
        self.dept = Department.objects.create(hospital=self.a, name="Medicine", consultation_fee=Decimal("1500"))
        self.today = timezone.localdate()
        self.sitting = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc, department=self.dept, weekday=self.today.weekday(),
                                                     start_time=time(9), end_time=time(12))
        self.ward = Ward.objects.create(hospital=self.a, name="General", bed_day_rate=Decimal("2000"))
        self.icu = Ward.objects.create(hospital=self.a, name="ICU", bed_day_rate=Decimal("9000"))
        self.bed = Bed.objects.create(hospital=self.a, room=Room.objects.create(hospital=self.a, ward=self.ward, name="R1"), label="B1")
        self.icu_bed = Bed.objects.create(hospital=self.a, room=Room.objects.create(hospital=self.a, ward=self.icu, name="R1"), label="I1")
        self.b_test = LabTest.objects.create(hospital=self.b, code="TSH", name="Thyroid", sample="serum", price=Decimal("900"))

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def book(self):
        self.client.force_login(self.rec.user)
        self.client.post(reverse("visit_book", args=[self.patient.pk]),
                         {"schedule": self.sitting.pk, "date": self.today.isoformat(), "kind": "walk_in"})
        return Visit.objects.get(patient=self.patient)

    def test_tariffs_admin_only_tenant_scoped_and_audited(self):
        url = reverse("billing_tariffs")
        for role in (Role.RECEPTIONIST, Role.BILLING, Role.DOCTOR, Role.PHARMACIST):
            self.client.force_login(self.member(f"u-{role}", self.a, role).user)
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin.user)
        page = self.client.get(url)
        self.assertContains(page, "ICU")
        self.assertNotContains(page, "Thyroid")
        self.assertRedirects(self.client.post(url, {"kind": "ward", "pk": self.icu.pk, "price": "9500.50"}), f"{url}#ward",
                             fetch_redirect_response=False)
        self.icu.refresh_from_db()
        self.assertEqual(self.icu.bed_day_rate, Decimal("9500.50"))
        self.assertEqual(AuditEvent.objects.get(action="billing.tariff.update", object_id=str(self.icu.pk)).detail,
                         "bed_day_rate: 9000.00 → 9500.50")
        self.assertEqual(self.client.post(url, {"kind": "ward", "pk": self.icu.pk, "price": "-1"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"kind": "ward", "pk": self.icu.pk, "price": "1.234"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"kind": "bed", "pk": self.icu.pk, "price": "1"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"kind": "lab_test", "pk": self.b_test.pk, "price": "1"}).status_code, 404)

    def test_opd_lab_and_pharmacy_post_charges_and_cancellations_follow(self):
        visit = self.book()
        fee = visit.charges.get()
        self.assertEqual((fee.source, fee.amount, fee.patient, fee.created_by), ("consultation", Decimal("1500"), self.patient, self.rec.user))
        self.dept.consultation_fee = Decimal("2000")  # a new tariff never reprices an existing charge
        self.dept.save()
        fee.refresh_from_db()
        self.assertEqual(fee.unit_price, Decimal("1500"))

        hb = LabTest.objects.create(hospital=self.a, code="HB", name="Haemoglobin", sample="blood", price=Decimal("450"))
        free = LabTest.objects.create(hospital=self.a, code="BG", name="Blood group", sample="blood")  # price 0: not charged
        self.client.force_login(self.doc.user)
        self.client.post(reverse("lab_order_visit", args=[visit.pk]), {"tests": [hb.pk, free.pk]})
        lab = Charge.objects.get(source="lab")
        self.assertEqual((lab.visit, lab.amount, lab.lab_item.test), (visit, Decimal("450"), hb))
        self.client.post(reverse("lab_item_cancel", args=[lab.lab_item.pk]), {"reason": "Duplicate"})
        lab.refresh_from_db()
        self.assertEqual((lab.cancelled_by, lab.cancel_reason), (self.doc.user, "Lab test cancelled: Duplicate"))

        pharmacist = self.member("pharm", self.a, Role.PHARMACIST).user
        pcm = Medicine.objects.create(hospital=self.a, name="Paracetamol", strength="500 mg", form="tablet", unit_price=Decimal("2.50"))
        batch = Batch.objects.create(hospital=self.a, medicine=pcm, batch_no="P1", expiry=self.today + timedelta(days=300))
        StockMovement.objects.create(hospital=self.a, batch=batch, kind="received", quantity=100)
        rx = Prescription.objects.create(hospital=self.a, visit=visit, written_by=self.doc.user)
        line = PrescriptionItem.objects.create(prescription=rx, medicine="PCM", dose="1 tab", frequency="TDS", duration_days=5)
        self.client.force_login(pharmacist)
        self.client.post(reverse("pharmacy_dispense", args=[rx.pk]), {"item": line.pk, "medicine": pcm.pk, "quantity": 15})
        med = Charge.objects.get(source="pharmacy")
        self.assertEqual((med.quantity, med.amount, med.visit, med.stock_movement.batch), (15, Decimal("37.50"), visit, batch))

        self.client.force_login(self.member("cash", self.a, Role.BILLING).user)
        page = self.client.get(reverse("patient_charges", args=[self.patient.pk]))
        self.assertEqual(page.context["total"], Decimal("1537.50"))  # the cancelled lab test is not counted
        self.assertContains(page, "Cancelled")
        self.assertTrue(AuditEvent.objects.filter(action="billing.charges.view", object_id=str(self.patient.pk)).exists())

        self.client.force_login(self.rec.user)
        self.client.post(reverse("visit_status", args=[visit.pk]), {"status": "cancelled"})
        fee.refresh_from_db()
        self.assertEqual(fee.cancel_reason, "Visit cancelled")
        med.refresh_from_db()
        self.assertIsNone(med.cancelled_at)  # medicines already handed over stay charged

    def test_bed_nights_by_midnight_census_posted_at_discharge(self):
        stay = Admission.objects.create(hospital=self.a, patient=self.patient, bed=self.icu_bed, doctor=self.doc, reason="Sepsis")
        at = lambda days_ago, hour: timezone.make_aware(datetime.combine(self.today - timedelta(days=days_ago), time(hour)))
        Admission.objects.filter(pk=stay.pk).update(admitted_at=at(3, 10))
        stay.refresh_from_db()
        self.assertEqual(bed_nights(stay, until=at(3, 23)), [(self.icu, 1)])  # no midnight crossed: still one night
        move = Transfer.objects.create(hospital=self.a, admission=stay, from_bed=self.bed, to_bed=self.icu_bed)
        Transfer.objects.filter(pk=move.pk).update(moved_at=at(1, 15))
        self.assertEqual(bed_nights(stay), [(self.ward, 2), (self.icu, 1)])

        self.client.force_login(self.doc.user)
        self.client.post(reverse("admission_discharge", args=[stay.pk]), {"outcome": "recovered", "final_diagnosis": "Sepsis"})
        rows = list(stay.charges.values_list("description", "quantity", "unit_price"))
        self.assertEqual(rows, [("Bed · General", 2, Decimal("2000")), ("Bed · ICU", 1, Decimal("9000"))])

    def test_roles_tenant_scope_and_freeze(self):
        b_patient = Patient.objects.create(hospital=self.b, mrn="B-1", full_name="Other", sex="M")
        for role in (Role.DOCTOR, Role.NURSE, Role.PHARMACIST, Role.LAB_TECH):
            self.client.force_login(self.member(f"u-{role}", self.a, role).user)
            self.assertEqual(self.client.get(reverse("patient_charges", args=[self.patient.pk])).status_code, 403)
        self.client.force_login(self.rec.user)
        self.assertContains(self.client.get(reverse("patient_detail", args=[self.patient.pk])), "Charges")
        self.assertEqual(self.client.get(reverse("patient_charges", args=[b_patient.pk])).status_code, 404)

        fee = self.book().charges.get()
        fee.unit_price = 0
        with self.assertRaises(ValueError):
            fee.save()
        with self.assertRaises(ValueError):
            fee.delete()
        stay = Admission.objects.create(hospital=self.a, patient=self.patient, bed=self.bed, doctor=self.doc, reason="x")
        for extra in ({"admission": stay}, {}):  # both or neither of visit/admission
            with self.assertRaises(IntegrityError), transaction.atomic():
                Charge.objects.create(hospital=self.a, patient=self.patient, source="consultation", description="x", quantity=1,
                                      unit_price=1, **({"visit": fee.visit, **extra} if extra else {}))
        with self.assertRaises(IntegrityError), transaction.atomic():  # one consultation fee per visit
            Charge.objects.create(hospital=self.a, patient=self.patient, visit=fee.visit, source="consultation", description="x",
                                  quantity=1, unit_price=1)

    def pay(self, owner_kind, pk, **data):
        return self.client.post(reverse("billing_payment_add", args=[owner_kind, pk]), {"method": "cash", "note": "", **data})

    def test_visit_payment_invoice_and_refund(self):
        visit = self.book()
        cash = self.member("cash", self.a, Role.BILLING).user
        self.client.force_login(cash)
        page = self.client.get(reverse("billing_account", args=["visit", visit.pk]))
        self.assertEqual(page.context["balance"], Decimal("1500"))
        self.assertTrue(AuditEvent.objects.filter(action="billing.account.view", object_id=str(visit.pk)).exists())
        self.assertEqual(self.pay("visit", visit.pk, kind="deposit", amount="100").status_code, 400)  # deposits: open stays only
        self.assertEqual(self.pay("visit", visit.pk, kind="payment", amount="0").status_code, 400)
        self.assertEqual(self.pay("visit", visit.pk, kind="payment", amount="1000").status_code, 302)
        self.assertEqual(self.pay("visit", visit.pk, kind="refund", amount="1").status_code, 400)  # nothing owed to the patient

        url = reverse("billing_invoice_issue", args=["visit", visit.pk])
        invoice = Invoice.objects.get(pk=self.client.post(url).url.rstrip("/").split("/")[-1])
        self.assertEqual((invoice.number, invoice.total, invoice.patient, invoice.issued_by), (1, Decimal("1500"), self.patient, cash))
        self.assertEqual(visit.charges.get().invoice, invoice)
        self.assertEqual(self.client.post(url).status_code, 400)  # nothing left to invoice
        late = Charge.objects.create(hospital=self.a, patient=self.patient, visit=visit, source="lab", description="HB", quantity=1, unit_price=200)
        self.client.post(url)
        self.assertEqual((Invoice.objects.get(number=2).total, list(Invoice.objects.get(number=2).charges.all())), (Decimal("200"), [late]))

        self.pay("visit", visit.pk, kind="payment", method="card", amount="800")  # 1800 paid on 1700 charged
        self.assertEqual(self.pay("visit", visit.pk, kind="refund", amount="100.01").status_code, 400)
        self.assertEqual(self.pay("visit", visit.pk, kind="refund", amount="100").status_code, 302)
        page = self.client.get(reverse("billing_invoice", args=[invoice.pk]))
        self.assertEqual((page.context["paid"], page.context["balance"]), (Decimal("1700"), 0))
        self.assertContains(page, "Invoice #1")
        self.assertEqual(AuditEvent.objects.filter(action__in=["billing.payment.add", "billing.refund.add", "billing.invoice.issue",
                                                               "billing.invoice.view"]).count(), 6)

        self.client.force_login(self.rec.user)  # cancelling an invoiced visit leaves the invoice and credits the account
        self.client.post(reverse("visit_status", args=[visit.pk]), {"status": "cancelled"})
        self.assertEqual(self.client.get(reverse("billing_account", args=["visit", visit.pk])).context["credit"], Decimal("1500"))
        self.assertContains(self.client.get(reverse("billing_invoice", args=[invoice.pk])), "Cancelled after invoicing")

    def test_void_invoice_with_credit_note_and_reissue(self):
        visit = self.book()  # 1500 consultation
        account = reverse("billing_account", args=["visit", visit.pk])
        cash = self.member("cash", self.a, Role.BILLING).user
        self.client.force_login(cash)
        self.client.post(reverse("billing_invoice_issue", args=["visit", visit.pk]))
        invoice = Invoice.objects.get()
        void = reverse("billing_invoice_void", args=[invoice.pk])
        # a discount after invoicing would otherwise become its own negative invoice
        self.client.post(reverse("billing_discount_add", args=["visit", visit.pk]), {"discount-amount": "500", "discount-reason": "Welfare"})
        self.assertContains(self.client.get(reverse("billing_invoice", args=[invoice.pk])), "Void with a credit note")

        self.client.force_login(self.rec.user)  # reception issues invoices but does not void them
        self.assertNotContains(self.client.get(reverse("billing_invoice", args=[invoice.pk])), "Void with a credit note")
        self.assertEqual(self.client.post(void, {"reason": "Wrong"}).status_code, 403)
        self.client.force_login(cash)
        self.assertEqual(self.client.post(void, {"reason": "  "}).status_code, 400)
        balance = self.client.get(account).context["balance"]
        self.assertRedirects(self.client.post(void, {"reason": "Discount given after issue"}), reverse("billing_invoice", args=[invoice.pk]))
        note = CreditNote.objects.get()
        self.assertEqual((note.number, note.invoice, note.issued_by, note.reason), (1, invoice, cash, "Discount given after issue"))
        self.assertEqual(note.lines, [{"item": f"OPD consultation · {visit.charges.get(source='consultation').description}",
                                       "quantity": 1, "unit_price": "1500.00", "amount": "1500.00", "cancelled": False}])
        self.assertEqual(self.client.get(account).context["balance"], balance)  # voiding moves no money
        self.assertEqual(self.client.post(void, {"reason": "Again"}).status_code, 400)  # one credit note per invoice
        self.assertTrue(AuditEvent.objects.filter(action="billing.credit_note.issue", object_id=str(note.pk)).exists())

        # the voided invoice keeps its lines; the charges are free to be invoiced again, with the discount
        page = self.client.get(reverse("billing_invoice", args=[invoice.pk]))
        self.assertContains(page, "VOID")
        self.assertContains(page, "Voided by credit note #1")
        self.assertContains(page, "1500.00")
        self.assertNotContains(page, "Void with a credit note")
        self.assertContains(self.client.get(account), "void — credit note #1")
        self.client.post(reverse("billing_invoice_issue", args=["visit", visit.pk]))
        reissued = Invoice.objects.get(number=2)
        self.assertEqual((reissued.total, reissued.charges.count()), (Decimal("1000"), 2))
        self.assertContains(self.client.get(reverse("billing_invoice", args=[invoice.pk])), "1500.00")  # still the old lines

        # another hospital's invoice is not found; credit notes cannot be edited or deleted
        self.client.force_login(self.member("bcash", self.b, Role.BILLING).user)
        self.assertEqual(self.client.post(void, {"reason": "x"}).status_code, 404)
        with self.assertRaises(ValueError):
            note.save()
        with self.assertRaises(ValueError):
            note.delete()

    def test_payment_receipt_printable_audited_and_tenant_scoped(self):
        visit = self.book()
        stay = Admission.objects.create(hospital=self.a, patient=self.patient, bed=self.icu_bed, doctor=self.doc, reason="Sepsis")
        # another hospital's receipts do not use up this hospital's numbers (rows on the stay, so the visit's balance is untouched)
        for n in (1, 2):
            Payment.objects.create(hospital=self.b, patient=self.patient, admission=stay, kind="deposit", method="cash", amount=1, number=n)
        self.client.force_login(self.member("cash", self.a, Role.BILLING).user)
        self.pay("visit", visit.pk, kind="payment", method="card", amount="600", note="Part payment")
        self.pay("admission", stay.pk, kind="deposit", amount="100")
        payment, second = Payment.objects.filter(hospital=self.a).order_by("pk")
        self.assertEqual((payment.number, second.number), (1, 2))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Payment.objects.create(hospital=self.a, patient=self.patient, admission=stay, kind="deposit", method="cash", amount=1, number=2)
        url = reverse("billing_receipt", args=[payment.pk])
        self.assertContains(self.client.get(reverse("billing_account", args=["visit", visit.pk])), url)
        self.assertContains(self.client.get(reverse("billing_cash_report")), f'<a href="{url}">#1</a>', html=True)
        page = self.client.get(url)
        for text in ("Payment receipt #1", "Pat One", "A-1", "Card", "Part payment", "600.00", "Balance due: PKR 900"):
            self.assertContains(page, text)
        self.assertContains(page, "size: A4")
        self.assertContains(page, '<a href="?paper=80mm">80 mm receipt printer</a>', html=True)
        self.assertContains(self.client.get(url + "?paper=80mm"), "size: 80mm 297mm")
        self.assertTrue(AuditEvent.objects.filter(action="billing.receipt.view", object_id=str(payment.pk)).exists())
        self.client.force_login(self.doc.user)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.member("b-cash", self.b, Role.BILLING).user)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_running_bill_deposit_then_settlement(self):
        stay = Admission.objects.create(hospital=self.a, patient=self.patient, bed=self.icu_bed, doctor=self.doc, reason="Sepsis")
        Admission.objects.filter(pk=stay.pk).update(admitted_at=timezone.make_aware(datetime.combine(self.today - timedelta(days=2), time(10))))
        self.client.force_login(self.rec.user)
        url = reverse("billing_account", args=["admission", stay.pk])
        page = self.client.get(url)
        self.assertEqual((page.context["pending"][0][1:], page.context["balance"]), ((2, Decimal("9000"), Decimal("18000")), Decimal("18000")))
        self.assertContains(page, "Running bill")
        self.assertEqual(self.pay("admission", stay.pk, kind="deposit", amount="20000").status_code, 302)
        self.assertEqual(self.client.get(url).context["credit"], Decimal("2000"))
        self.assertEqual(self.pay("admission", stay.pk, kind="refund", amount="100").status_code, 400)  # not before discharge
        self.assertEqual(self.client.post(reverse("billing_invoice_issue", args=["admission", stay.pk])).status_code, 400)
        self.assertFalse(stay.charges.exists())  # the running bill posts nothing

        self.client.force_login(self.doc.user)
        self.client.post(reverse("admission_discharge", args=[stay.pk]), {"outcome": "recovered", "final_diagnosis": "Sepsis"})
        self.client.force_login(self.rec.user)
        page = self.client.get(url)
        self.assertEqual((page.context["pending"], page.context["charged"], page.context["credit"]), ([], Decimal("18000"), Decimal("2000")))
        self.client.post(reverse("billing_invoice_issue", args=["admission", stay.pk]))
        self.assertEqual(Invoice.objects.get(admission=stay).total, Decimal("18000"))
        self.assertEqual(self.pay("admission", stay.pk, kind="deposit", amount="1").status_code, 400)  # stay closed
        self.assertEqual(self.pay("admission", stay.pk, kind="refund", amount="2000").status_code, 302)
        self.assertEqual(self.client.get(url).context["balance"], 0)

    def test_service_charges_discounts_and_write_offs(self):
        visit = self.book()  # 1500 consultation
        fee = visit.charges.get()
        url = reverse("billing_account", args=["visit", visit.pk])
        service = reverse("billing_service_add", args=["visit", visit.pk])
        discount = reverse("billing_discount_add", args=["visit", visit.pk])
        cancel = lambda c, reason="Waived": self.client.post(reverse("billing_charge_cancel", args=[c.pk]), {"reason": reason})

        self.client.force_login(self.rec.user)  # reception adds listed services but cannot discount or write off
        listed = Service.objects.create(hospital=self.a, name="Dressing", price=Decimal("250"))
        self.assertEqual(self.client.post(service, {"service": listed.pk, "quantity": 2}).status_code, 302)
        dressing = visit.charges.get(source="service")
        self.assertEqual((dressing.amount, dressing.created_by), (Decimal("500"), self.rec.user))
        self.assertNotContains(self.client.get(url), "Give a discount")
        self.assertEqual(self.client.post(discount, {"discount-amount": "100", "discount-reason": "Staff"}).status_code, 403)
        self.assertEqual(cancel(fee).status_code, 403)

        self.client.force_login(self.member("cash", self.a, Role.BILLING).user)
        # a hand-priced ("Other") service still needs a name and a price above 0
        self.assertEqual(self.client.post(service, {"description": "Free", "quantity": 1, "unit_price": "0"}).status_code, 400)
        self.assertEqual(self.client.post(service, {"description": "", "quantity": 1, "unit_price": "5"}).status_code, 400)
        self.assertEqual(self.client.post(discount, {"discount-amount": "2000.01", "discount-reason": "Too much"}).status_code, 400)
        self.assertEqual(self.client.post(discount, {"discount-amount": "300", "discount-reason": ""}).status_code, 400)
        self.assertEqual(self.client.post(discount, {"discount-amount": "300", "discount-reason": "Welfare"}).status_code, 302)
        off = visit.charges.get(source="discount")
        self.assertEqual((off.amount, off.description), (Decimal("-300"), "Welfare"))
        self.assertEqual(self.client.get(url).context["charged"], Decimal("1700"))

        self.assertEqual(cancel(fee, "  ").status_code, 400)  # a reason is required
        self.assertEqual(cancel(fee).status_code, 302)
        self.assertEqual(cancel(fee).status_code, 400)  # already cancelled
        fee.refresh_from_db()
        self.assertEqual(fee.cancel_reason, "Waived")
        self.assertEqual(cancel(dressing).status_code, 400)  # would leave the 300 discount on a 0 bill
        self.assertEqual(cancel(off, "Withdrawn").status_code, 302)
        self.assertEqual(cancel(dressing).status_code, 302)
        self.assertEqual(self.client.get(url).context["charged"], 0)

        self.client.post(service, {"description": "ECG", "quantity": 1, "unit_price": "800"})  # discounts go on the next invoice
        self.client.post(discount, {"discount-amount": "800", "discount-reason": "Poor patient"})
        self.client.post(reverse("billing_invoice_issue", args=["visit", visit.pk]))
        self.assertEqual(Invoice.objects.get(visit=visit).total, 0)
        self.assertEqual(AuditEvent.objects.filter(action__in=["billing.charge.add", "billing.discount.add", "billing.charge.cancel"]).count(), 7)

        b_charge = Charge.objects.create(hospital=self.b, patient=Patient.objects.create(hospital=self.b, mrn="B-1", full_name="X", sex="M"),
                                         admission=Admission.objects.create(hospital=self.b, patient=Patient.objects.get(mrn="B-1"),
                                                                            bed=Bed.objects.create(hospital=self.b, room=Room.objects.create(
                                                                                hospital=self.b, ward=Ward.objects.create(hospital=self.b, name="W"), name="R"), label="1"),
                                                                            doctor=self.member("bdoc", self.b, Role.DOCTOR), reason="x"),
                                         source="service", description="x", quantity=1, unit_price=1)
        self.assertEqual(cancel(b_charge).status_code, 404)
        self.client.force_login(self.rec.user)  # a cancelled visit takes no new services
        self.client.post(reverse("visit_status", args=[visit.pk]), {"status": "cancelled"})
        self.assertEqual(self.client.post(service, {"description": "Late", "quantity": 1, "unit_price": "5"}).status_code, 400)

    def test_discount_percent_and_cap_per_role(self):
        visit = self.book()  # 1500 consultation
        discount = reverse("billing_discount_add", args=["visit", visit.pk])
        give = lambda **d: self.client.post(discount, {f"discount-{k}": v for k, v in {"reason": "Welfare", **d}.items()})
        self.a.discount_cap_percent = 10
        self.a.save()
        self.client.force_login(self.member("cash", self.a, Role.BILLING).user)
        self.assertContains(self.client.get(reverse("billing_account", args=["visit", visit.pk])), "above 10% of the account need")
        self.assertEqual(give().status_code, 400)  # neither amount nor percent
        self.assertEqual(give(amount="10", percent="5").status_code, 400)  # both
        self.assertEqual(give(percent="10").status_code, 302)
        off = visit.charges.get(source="discount")
        self.assertEqual((off.amount, off.description), (Decimal("-150.00"), "Welfare (10%)"))
        self.assertContains(give(amount="1"), "need the hospital admin", status_code=400)  # 151 of 1500 is over the cap
        self.client.force_login(self.admin.user)  # the admin may go above it, never above the bill
        self.assertEqual(give(percent="100").status_code, 400)  # 1500 more than the 1350 left
        self.assertEqual(give(amount="500", reason="Board approved").status_code, 302)
        self.assertEqual(visit.charges.filter(source="discount").count(), 2)
        self.assertEqual(AuditEvent.objects.filter(action="billing.discount.add").count(), 2)

    def test_service_catalogue_fixes_the_price(self):
        tariffs = reverse("billing_tariffs")
        add = lambda name, price: self.client.post(tariffs, {"action": "add_service", "name": name, "price": price})
        self.client.force_login(self.rec.user)
        self.assertEqual(add("ECG", "800").status_code, 403)  # the catalogue is the admin's, like every tariff

        self.client.force_login(self.admin.user)
        self.assertRedirects(add(" ECG ", "800"), f"{tariffs}#service", fetch_redirect_response=False)
        ecg = Service.objects.get(hospital=self.a)
        self.assertEqual((ecg.name, ecg.price, ecg.is_active), ("ECG", Decimal("800"), True))
        self.assertEqual(add("ecg", "900").status_code, 400)  # one price per service, names compared without case
        self.assertEqual(add("Dressing", "-1").status_code, 400)
        self.assertEqual(self.client.post(tariffs, {"kind": "service", "pk": ecg.pk, "price": "850"}).status_code, 302)  # inline price edit
        b_service = Service.objects.create(hospital=self.b, name="X-ray", price=Decimal("1200"))
        free = Service.objects.create(hospital=self.a, name="Advice", price=0)
        page = self.client.get(tariffs)
        self.assertContains(page, "ECG")
        self.assertNotContains(page, "X-ray")
        self.assertEqual(self.client.post(tariffs, {"action": "toggle_service", "pk": b_service.pk}).status_code, 404)

        visit = self.book()
        url = reverse("billing_account", args=["visit", visit.pk])
        charge_url = reverse("billing_service_add", args=["visit", visit.pk])
        self.assertContains(self.client.get(url), "ECG")  # rec is logged in by book()
        # a listed service ignores a hand-typed name and price
        self.assertEqual(self.client.post(charge_url, {"service": ecg.pk, "description": "Cheap ECG", "quantity": 2, "unit_price": "1"}).status_code, 302)
        charge = visit.charges.get(source="service")
        self.assertEqual((charge.description, charge.unit_price, charge.amount), ("ECG", Decimal("850"), Decimal("1700")))
        for pk in (b_service.pk, free.pk):  # another hospital's, or priced 0 (not charged)
            self.assertEqual(self.client.post(charge_url, {"service": pk, "quantity": 1}).status_code, 400)
        self.assertEqual(self.client.post(charge_url, {"service": "", "quantity": 1, "unit_price": "5"}).status_code, 400)  # unlisted needs a name
        # pricing by hand is an adjustment: the receptionist has no "Other" and a forged one is refused
        page = self.client.get(url)
        self.assertNotContains(page, "Other (describe")
        self.assertNotContains(page, 'name="unit_price"')
        other = {"service": "", "description": "Dressing", "quantity": 1, "unit_price": "5"}
        self.assertEqual(self.client.post(charge_url, other).status_code, 400)
        self.assertEqual(visit.charges.filter(source="service").count(), 1)
        self.client.force_login(self.member("cash", self.a, Role.BILLING).user)  # billing officers keep it
        self.assertContains(self.client.get(url), "Other (describe")
        self.assertEqual(self.client.post(charge_url, other).status_code, 302)
        self.assertEqual(visit.charges.get(description="Dressing").unit_price, Decimal("5"))
        self.client.force_login(self.rec.user)

        self.client.force_login(self.admin.user)
        self.client.post(tariffs, {"action": "toggle_service", "pk": ecg.pk})  # retired: off the picker, posted charge unchanged
        self.client.force_login(self.rec.user)
        self.assertEqual(self.client.post(charge_url, {"service": ecg.pk, "quantity": 1}).status_code, 400)
        charge.refresh_from_db()
        self.assertEqual(charge.unit_price, Decimal("850"))
        self.assertEqual(AuditEvent.objects.filter(action__in=["billing.service.add", "billing.service.update"]).count(), 2)

    def test_cash_report_roles_tenant_scope_and_freeze(self):
        visit = self.book()
        cash = self.member("cash", self.a, Role.BILLING).user
        self.pay("visit", visit.pk, kind="payment", amount="1000")  # by the receptionist
        self.client.force_login(cash)
        self.pay("visit", visit.pk, kind="payment", method="card", amount="700.50")
        self.pay("visit", visit.pk, kind="refund", amount="200.50")
        report = reverse("billing_cash_report")
        page = self.client.get(report)
        self.assertEqual(page.context["net"], Decimal("1500"))
        self.assertEqual(page.context["by_method"], [("Card", Decimal("700.50")), ("Cash", Decimal("799.50"))])
        self.assertEqual(page.context["by_staff"], [("cash", Decimal("500")), ("rec", Decimal("1000"))])
        self.assertEqual(self.client.get(report, {"date": (self.today - timedelta(days=1)).isoformat()}).context["payments"], [])
        self.assertEqual(self.client.get(report, {"date": "yesterday"}).status_code, 400)
        self.assertTrue(AuditEvent.objects.filter(action="billing.cash_report.view").exists())

        for role in (Role.RECEPTIONIST, Role.DOCTOR, Role.PHARMACIST):
            self.client.force_login(self.member(f"r-{role}", self.a, role).user)
            self.assertEqual(self.client.get(report).status_code, 403)
        self.client.force_login(self.doc.user)
        self.assertEqual(self.client.get(reverse("billing_account", args=["visit", visit.pk])).status_code, 403)
        self.client.force_login(self.admin.user)  # admins read the report and bills but do not handle cash
        self.assertEqual(self.client.get(report).status_code, 200)
        self.assertEqual(self.pay("visit", visit.pk, kind="payment", amount="1").status_code, 403)

        b_stay = Admission.objects.create(hospital=self.b, patient=Patient.objects.create(hospital=self.b, mrn="B-1", full_name="O", sex="M"),
                                                 bed=Bed.objects.create(hospital=self.b, label="X", room=Room.objects.create(
                                                     hospital=self.b, name="R", ward=Ward.objects.create(hospital=self.b, name="W"))),
                                                 doctor=self.member("bdoc", self.b, Role.DOCTOR), reason="x")
        self.client.force_login(cash)
        self.assertEqual(self.client.get(reverse("billing_account", args=["admission", b_stay.pk])).status_code, 404)
        self.assertEqual(self.pay("admission", b_stay.pk, kind="deposit", amount="5").status_code, 404)
        self.assertEqual(self.client.get(reverse("billing_account", args=["patient", visit.pk])).status_code, 404)

        payment = Payment.objects.first()
        with self.assertRaises(ValueError):
            payment.save()
        with self.assertRaises(ValueError):
            payment.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Payment.objects.create(hospital=self.a, patient=self.patient, visit=visit, kind="payment", method="cash", amount=0, number=99)

    def test_till_close_per_cashier(self):
        visit = self.book()
        self.pay("visit", visit.pk, kind="payment", amount="1000")  # receptionist, cash
        cash = self.member("cash", self.a, Role.BILLING).user
        self.client.force_login(cash)
        self.pay("visit", visit.pk, kind="payment", method="card", amount="700.50")  # card: not in the drawer
        self.pay("visit", visit.pk, kind="refund", amount="200.50")  # cash out
        till = reverse("billing_till")

        for user in (self.doc.user, self.admin.user):
            self.client.force_login(user)
            self.assertEqual(self.client.get(till).status_code, 403)

        self.client.force_login(self.rec.user)
        self.assertEqual(self.client.get(till).context["taken"], Decimal("1000"))
        self.assertContains(self.client.post(till, {"opening_float": "0", "counted": "990"}), "differs from the expected 1000", status_code=400)
        self.assertEqual(self.client.post(till, {"opening_float": "0", "counted": "-1"}).status_code, 400)
        self.assertFalse(TillClose.objects.exists())
        self.assertRedirects(self.client.post(till, {"opening_float": "0", "counted": "990", "reason": "Gave change twice"}), till)
        close = TillClose.objects.get()
        self.assertEqual((close.cashier, close.opened_at, close.expected, close.difference), (self.rec.user, None, Decimal("1000"), Decimal("-10")))
        # the next shift starts from this close
        self.assertEqual(self.client.get(till).context["taken"], 0)
        self.assertRedirects(self.client.post(till, {"opening_float": "0", "counted": "0"}), till)  # no difference, no reason needed
        self.assertEqual(TillClose.objects.first().opened_at, close.closed_at)

        self.client.force_login(cash)
        self.assertEqual(self.client.get(till).context["taken"], Decimal("-200.50"))  # only their own cash
        # a refund-only shift with a 500 float: expected 299.50, not negative
        self.assertRedirects(self.client.post(till, {"opening_float": "500", "counted": "299.50"}), till)
        self.assertEqual((TillClose.objects.first().opening_float, TillClose.objects.first().expected), (Decimal("500"), Decimal("299.50")))
        self.assertEqual(AuditEvent.objects.filter(action="billing.till.close").count(), 3)
        report = self.client.get(reverse("billing_cash_report"))
        self.assertEqual(len(report.context["till_closes"]), 3)
        self.assertContains(report, "Gave change twice")
        self.assertEqual(list(report.context["awaiting_signoff"]), [close])  # threshold 0: any difference
        with self.assertRaises(ValueError):
            close.save()

    def test_till_float_default_and_signoff(self):
        self.a.till_float, self.a.till_signoff_above = Decimal("1000"), Decimal("50")
        self.a.save()
        visit = self.book()
        self.pay("visit", visit.pk, kind="payment", amount="1500")  # receptionist, cash
        till = reverse("billing_till")
        self.client.force_login(self.rec.user)
        self.assertContains(self.client.get(till), 'value="1000.00"')  # float pre-filled from the settings
        self.client.post(till, {"opening_float": "1000", "counted": "2470", "reason": "Short 30"})   # within 50: no sign-off
        self.client.post(till, {"opening_float": "1000", "counted": "900", "reason": "Short 100"})   # beyond 50
        small, big = TillClose.objects.order_by("pk")
        self.assertEqual((small.needs_signoff, big.needs_signoff, big.expected), (False, True, Decimal("1000")))
        url = reverse("billing_till_signoff", args=[big.pk])
        self.assertEqual(self.client.post(url).status_code, 403)  # receptionists do not sign off
        officer = self.member("officer", self.a, Role.BILLING).user
        self.client.force_login(officer)
        self.assertEqual(self.client.post(reverse("billing_till_signoff", args=[small.pk])).status_code, 400)
        report = self.client.get(reverse("billing_cash_report"))
        self.assertContains(report, "awaiting sign-off (1)")
        self.assertRedirects(self.client.post(url), reverse("billing_cash_report") + f"?date={self.today.isoformat()}")
        self.assertEqual(self.client.post(url).status_code, 400)  # once
        big.refresh_from_db()
        self.assertEqual(big.signed_off_by, officer)
        self.assertEqual(AuditEvent.objects.get(action="billing.till.signoff").detail, "difference -100.00")
        # nobody signs off their own till
        self.client.post(till, {"opening_float": "0", "counted": "5", "reason": "Found 5"})
        own = TillClose.objects.get(cashier=officer)
        self.assertEqual(self.client.post(reverse("billing_till_signoff", args=[own.pk])).status_code, 400)
        self.client.force_login(self.member("bbill", self.b, Role.BILLING).user)
        self.assertEqual(self.client.post(reverse("billing_till_signoff", args=[own.pk])).status_code, 404)
        with self.assertRaises(ValueError):
            big.save()
        with self.assertRaises(ValueError):
            big.delete()

    def test_census_and_revenue_report(self):
        at = lambda days_ago, hour: timezone.make_aware(datetime.combine(self.today - timedelta(days=days_ago), time(hour)))
        admit = lambda bed, admitted, **discharge: Admission.objects.filter(pk=Admission.objects.create(  # one open stay per patient
            hospital=bed.hospital, patient=Patient.objects.create(hospital=self.a, mrn=f"A-{admitted:%d%H}", full_name="P", sex="M"), bed=bed, doctor=self.doc, reason="x").pk).update(admitted_at=admitted, **discharge)
        admit(self.icu_bed, at(2, 9), discharged_at=at(2, 20), outcome="died")  # crosses no midnight: never in the census
        admit(self.bed, at(3, 10))
        admit(self.icu_bed, at(1, 12))
        b_bed = Bed.objects.create(hospital=self.b, label="X", room=Room.objects.create(hospital=self.b, name="R", ward=Ward.objects.create(
            hospital=self.b, name="W")))
        Admission.objects.create(hospital=self.b, patient=Patient.objects.create(hospital=self.b, mrn="B-1", full_name="O", sex="M"),
                                 bed=b_bed, doctor=self.member("bdoc", self.b, Role.DOCTOR), reason="x")
        self.client.force_login(self.doc.user)  # 3 nights in General posted today
        self.client.post(reverse("admission_discharge", args=[Admission.objects.get(bed=self.bed).pk]),
                         {"outcome": "recovered", "final_diagnosis": "x"})
        visit = self.book()
        self.pay("visit", visit.pk, kind="payment", amount="1000")

        url = reverse("billing_reports")
        self.client.force_login(self.admin.user)
        page = self.client.get(url, {"from": (self.today - timedelta(days=3)).isoformat()})
        rows = page.context["rows"]
        self.assertEqual([(r["admitted"], r["discharged"], r["died"], r["census"]) for r in rows],
                         [(1, 0, 0, 1), (1, 1, 1, 1), (1, 0, 0, 2), (0, 1, 0, 1)])
        self.assertEqual((page.context["patient_days"], page.context["beds"], page.context["occupancy"], page.context["alos"]), (5, 2, 62, 2.0))
        self.assertEqual([r["visits"] for r in rows], [0, 0, 0, 1])
        self.assertEqual(page.context["by_department"], [("Medicine", 1)])
        self.assertEqual(rows[-1]["revenue"], {"consultation": Decimal("1500"), "bed": Decimal("6000"), "lab": 0, "pharmacy": 0,
                                                "service": 0, "discount": 0})
        self.assertEqual((page.context["totals"]["revenue_total"], page.context["totals"]["collected"]), (Decimal("7500"), Decimal("1000")))
        self.assertEqual(len(self.client.get(url).context["rows"]), 7)  # default: the last 7 days
        self.assertTrue(AuditEvent.objects.filter(action="billing.reports.view").exists())

        export = self.client.get(url, {"from": (self.today - timedelta(days=3)).isoformat(), "format": "csv"})
        self.assertEqual(export["Content-Type"], "text/csv")
        self.assertIn(f'filename="report-{self.today - timedelta(days=3)}-to-{self.today}.csv"', export["Content-Disposition"])
        lines = export.content.decode().splitlines()
        self.assertEqual(lines[0], "Day,Admitted,Discharged,Died,Census,OPD visits,OPD consultation,Bed nights,Lab test,Pharmacy,Service,Discount,"
                                   "Revenue total,Collected")
        self.assertEqual(lines[4], f"{self.today},0,1,0,1,1,1500.00,6000.00,0,0,0,0,7500.00,1000.00")
        self.assertEqual(lines[5], "Total,3,2,1,5,1,1500.00,6000.00,0,0,0,0,7500.00,1000.00")
        self.assertTrue(AuditEvent.objects.filter(action="billing.reports.export").exists())
        self.assertIn(b"format=csv", page.content)

        Visit.objects.filter(pk=visit.pk).update(status=Visit.Status.CANCELLED)  # cancelled visits and charges drop out
        visit.charges.update(cancelled_at=timezone.now(), cancel_reason="x")
        page = self.client.get(url)
        self.assertEqual((page.context["totals"]["visits"], page.context["totals"]["revenue_total"]), (0, Decimal("6000")))

        for bad in ({"from": "x"}, {"from": self.today.isoformat(), "to": (self.today - timedelta(days=1)).isoformat()},
                    {"from": (self.today - timedelta(days=92)).isoformat()}):
            self.assertEqual(self.client.get(url, bad).status_code, 400)
        for role in (Role.RECEPTIONIST, Role.DOCTOR, Role.NURSE):
            self.client.force_login(self.member(f"rep-{role}", self.a, role).user)
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.member("rep-billing", self.a, Role.BILLING).user)
        self.assertEqual(self.client.get(url).status_code, 200)
