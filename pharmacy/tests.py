from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from billing.models import Charge, statement
from hospitals.models import AuditEvent, Hospital, Membership
from ipd.models import Admission, Bed, MedicationOrder, Room, Ward
from opd.models import Department, DoctorSchedule, Prescription, PrescriptionItem, Visit
from patients.models import Allergy, Patient

from .models import Batch, Medicine, StockMovement

User = get_user_model()
Role = Membership.Role


class PharmacyStockTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN).user
        self.pharmacist = self.member("pharm", self.a, Role.PHARMACIST).user
        self.pcm = Medicine.objects.create(hospital=self.a, name="Paracetamol", strength="500 mg", form="tablet", reorder_level=50)
        self.b_med = Medicine.objects.create(hospital=self.b, name="Amoxicillin", strength="250 mg", form="capsule")
        self.today = timezone.localdate()

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def receive(self, batch_no="b1", days=365, qty=100, medicine=None):
        return self.client.post(reverse("pharmacy_receive", args=[(medicine or self.pcm).pk]), {
            "batch_no": batch_no, "expiry": (self.today + timedelta(days=days)).isoformat(), "quantity": qty, "reason": "Inv 42"})

    def test_roles_and_tenant_scope(self):
        for role in (Role.DOCTOR, Role.NURSE, Role.RECEPTIONIST, Role.LAB_TECH, Role.BILLING):
            self.client.force_login(self.member(f"u-{role}", self.a, role).user)
            self.assertEqual(self.client.get(reverse("pharmacy_medicines")).status_code, 403)
        self.client.force_login(self.admin)  # admin keeps the catalogue but does not move stock
        response = self.client.get(reverse("pharmacy_medicines"))
        self.assertContains(response, "Paracetamol")
        self.assertNotContains(response, "Amoxicillin")
        self.assertEqual(self.receive().status_code, 403)
        self.client.force_login(self.pharmacist)
        self.assertEqual(self.client.get(reverse("pharmacy_medicine", args=[self.b_med.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("pharmacy_medicine_toggle", args=[self.b_med.pk])).status_code, 404)
        self.assertEqual(self.receive(medicine=self.b_med).status_code, 404)
        self.receive()
        self.client.force_login(self.member("pharm-b", self.b, Role.PHARMACIST).user)
        b1 = Batch.objects.get(medicine=self.pcm)
        self.assertEqual(self.client.post(reverse("pharmacy_adjust", args=[b1.pk]), {"quantity": -1, "reason": "x"}).status_code, 404)

    def test_catalogue_add_edit_toggle(self):
        self.client.force_login(self.pharmacist)
        add = lambda **kw: self.client.post(reverse("pharmacy_medicines"), {"name": "Ibuprofen", "strength": "400 mg",
                                                                            "form": "tablet", "reorder_level": 20, **kw})
        self.assertRedirects(add(), reverse("pharmacy_medicines"))
        self.assertContains(add(name="ibuprofen "), "already in the catalogue")
        self.assertRedirects(add(form="syrup", strength="100 mg/5 mL"), reverse("pharmacy_medicines"))
        self.client.post(reverse("pharmacy_medicine", args=[self.pcm.pk]),
                         {"name": "Paracetamol", "strength": "500 mg", "form": "tablet", "reorder_level": 10})
        self.pcm.refresh_from_db()
        self.assertEqual(self.pcm.reorder_level, 10)
        self.client.post(reverse("pharmacy_medicine_toggle", args=[self.pcm.pk]))
        self.pcm.refresh_from_db()
        self.assertFalse(self.pcm.is_active)
        self.assertEqual(AuditEvent.objects.filter(action__startswith="pharmacy.medicine.").count(), 4)

    def test_receive_batches_and_balances(self):
        self.client.force_login(self.pharmacist)
        self.assertRedirects(self.receive(), reverse("pharmacy_medicine", args=[self.pcm.pk]))
        self.receive(batch_no="B1", qty=20)  # same batch (case-insensitive), same expiry: topped up
        self.assertContains(self.receive(batch_no="b1", days=30), "already recorded with expiry", status_code=400)
        self.assertContains(self.receive(batch_no="old", days=-1), "already expired", status_code=400)
        self.assertEqual(self.receive(qty=0).status_code, 400)
        self.receive(batch_no="soon", days=30, qty=10)
        batch = Batch.objects.get(medicine=self.pcm, batch_no="B1")
        self.assertEqual(batch.balance(), 120)
        self.assertEqual(AuditEvent.objects.filter(action="pharmacy.stock.receive").count(), 3)
        # an expired batch (back-dated: the form refuses to receive one) is counted apart from usable stock
        expired = Batch.objects.create(hospital=self.a, medicine=self.pcm, batch_no="X", expiry=self.today - timedelta(days=1))
        StockMovement.objects.create(hospital=self.a, batch=expired, kind="received", quantity=7)
        row = self.client.get(reverse("pharmacy_medicines")).context["medicines"].get(pk=self.pcm.pk)
        self.assertEqual((row.usable, row.expiring, row.expired), (130, 10, 7))
        page = self.client.get(reverse("pharmacy_medicine", args=[self.pcm.pk]))
        self.assertContains(page, "EXPIRED")
        self.assertContains(page, "expiring soon")

    def test_adjust_never_below_zero(self):
        self.client.force_login(self.pharmacist)
        self.receive(qty=10)
        batch = Batch.objects.get(medicine=self.pcm)
        adjust = lambda qty, reason="Count": self.client.post(reverse("pharmacy_adjust", args=[batch.pk]), {"quantity": qty, "reason": reason})
        self.assertContains(adjust(-11), "Only 10 in stock", status_code=400)
        self.assertEqual(adjust(-3, reason="").status_code, 400)
        self.assertEqual(adjust(0).status_code, 400)
        self.assertRedirects(adjust(-10, reason="Damaged in storage"), reverse("pharmacy_medicine", args=[self.pcm.pk]))
        self.assertEqual(batch.balance(), 0)
        adjust(2, reason="Found in count")
        self.assertEqual(batch.balance(), 2)
        self.assertEqual(AuditEvent.objects.filter(action="pharmacy.stock.adjust").count(), 2)

    def test_stock_count_posts_differences_as_one_batch(self):
        self.client.force_login(self.pharmacist)
        self.receive("b1", qty=10)
        self.receive("b2", qty=20)
        b1, b2 = Batch.objects.filter(medicine=self.pcm).order_by("batch_no")
        b_batch = Batch.objects.create(hospital=self.b, medicine=self.b_med, batch_no="x", expiry=self.today + timedelta(days=30))
        StockMovement.objects.create(hospital=self.b, batch=b_batch, kind="received", quantity=5)
        url = reverse("pharmacy_stock_count")

        page = self.client.get(url)
        self.assertEqual([b.pk for b in page.context["batches"]], [b1.pk, b2.pk])  # not another hospital's
        self.assertContains(self.client.post(url, {"reason": "Monthly"}), "at least one batch", status_code=400)
        self.assertContains(self.client.post(url, {f"count-{b1.pk}": "8", f"seen-{b1.pk}": "10"}), "Give the count a reason", status_code=400)
        self.assertContains(self.client.post(url, {"reason": "Monthly", f"count-{b1.pk}": "-1", f"seen-{b1.pk}": "10"}),
                            "whole number", status_code=400)
        self.assertEqual(StockMovement.objects.filter(kind="adjusted").count(), 0)

        # b2 moved after the page loaded: nothing is posted, not even b1
        stale = {"reason": "Monthly", f"count-{b1.pk}": "8", f"seen-{b1.pk}": "10", f"count-{b2.pk}": "20", f"seen-{b2.pk}": "19"}
        self.assertContains(self.client.post(url, stale), "Stock moved since the page loaded (now 20)", status_code=400)
        self.assertEqual(StockMovement.objects.filter(kind="adjusted").count(), 0)

        counted = {"reason": "Monthly", f"count-{b1.pk}": "8", f"seen-{b1.pk}": "10", f"count-{b2.pk}": "20", f"seen-{b2.pk}": "20"}
        self.assertRedirects(self.client.post(url, counted), reverse("pharmacy_medicines"))
        self.assertEqual((b1.balance(), b2.balance()), (8, 20))
        move = StockMovement.objects.get(kind="adjusted")  # b2 matched: no movement
        self.assertEqual((move.batch, move.quantity, move.reason, move.created_by), (b1, -2, "Stock count: Monthly", self.pharmacist))
        self.assertEqual(AuditEvent.objects.filter(action="pharmacy.stock.count").count(), 1)
        # a repeat of the same post is refused: the balance it saw is gone
        self.assertEqual(self.client.post(url, counted).status_code, 400)

        # a batch counted to zero leaves the list but a stale count of it is still refused, not dropped
        self.client.post(url, {"reason": "Shelf A", f"count-{b1.pk}": "0", f"seen-{b1.pk}": "8"})
        self.assertEqual(b1.balance(), 0)
        self.assertNotIn(b1.pk, [b.pk for b in self.client.get(url).context["batches"]])
        self.assertContains(self.client.post(url, {"reason": "Again", f"count-{b1.pk}": "3", f"seen-{b1.pk}": "8"}), "now 0", status_code=400)
        self.assertEqual(self.client.post(url, {"reason": "x", f"count-{b_batch.pk}": "1", f"seen-{b_batch.pk}": "5"}).status_code, 400)
        self.assertEqual(b_batch.balance(), 5)  # another hospital's batch is never touched

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_ledger_is_append_only(self):
        batch = Batch.objects.create(hospital=self.a, medicine=self.pcm, batch_no="B1", expiry=self.today)
        movement = StockMovement.objects.create(hospital=self.a, batch=batch, kind="received", quantity=5)
        for obj in (batch, movement):
            with self.assertRaises(ValueError):
                obj.save()
            with self.assertRaises(ValueError):
                obj.delete()
        for kind, qty in (("received", -1), ("dispensed", 3), ("adjusted", 0), ("dispensed", -1)):  # last: no prescription line
            with self.assertRaises(IntegrityError), transaction.atomic():
                StockMovement.objects.create(hospital=self.a, batch=batch, kind=kind, quantity=qty)


class DispensingTests(TestCase):
    setUp = PharmacyStockTests.setUp
    member = PharmacyStockTests.member

    def rx(self, hospital=None):
        hospital = hospital or self.a
        doc = self.member(f"dr{Prescription.objects.count()}", hospital, Role.DOCTOR)
        dept = Department.objects.create(hospital=hospital, name=f"Med{Prescription.objects.count()}")
        sitting = DoctorSchedule.objects.create(hospital=hospital, doctor=doc, department=dept, weekday=self.today.weekday(),
                                                start_time="09:00", end_time="12:00")
        patient = Patient.objects.create(hospital=hospital, mrn=f"{hospital.mrn_prefix}-{Patient.objects.count() + 1}", full_name="Pat", sex="F")
        visit = Visit.objects.create(hospital=hospital, patient=patient, schedule=sitting, date=self.today, token=1, kind="walk_in")
        rx = Prescription.objects.create(hospital=hospital, visit=visit, written_by=doc.user)
        PrescriptionItem.objects.create(prescription=rx, medicine="Paracetamol 500", dose="1 tab", frequency="TDS", duration_days=5)
        return rx

    def stock(self, batch_no, days, qty):
        batch = Batch.objects.create(hospital=self.a, medicine=self.pcm, batch_no=batch_no, expiry=self.today + timedelta(days=days))
        StockMovement.objects.create(hospital=self.a, batch=batch, kind="received", quantity=qty)
        return batch

    def dispense(self, rx, qty, medicine=None, item=None):
        return self.client.post(reverse("pharmacy_dispense", args=[rx.pk]), {
            "item": (item or rx.items.get()).pk, "medicine": (medicine or self.pcm).pk, "quantity": qty})

    def test_first_expiry_first_and_never_short(self):
        expired = self.stock("OLD", -1, 50)
        late, soon = self.stock("LATE", 300, 20), self.stock("SOON", 30, 10)
        rx = self.rx()
        self.client.force_login(self.pharmacist)
        page = self.client.get(reverse("pharmacy_dispense_queue"))
        self.assertContains(page, f"#{rx.pk}")
        self.assertContains(page, "0 of 1")
        self.assertContains(self.dispense(rx, 31), "Only 30 usable", status_code=400)  # the expired batch never counts
        self.assertRedirects(self.dispense(rx, 15), reverse("pharmacy_dispense", args=[rx.pk]))
        self.assertEqual((soon.balance(), late.balance(), expired.balance()), (0, 15, 50))
        self.assertEqual(AuditEvent.objects.filter(action="pharmacy.stock.dispense").count(), 2)  # one movement per batch
        self.assertEqual(set(StockMovement.objects.filter(kind="dispensed").values_list("prescription_item", flat=True)), {rx.items.get().pk})
        page = self.client.get(reverse("pharmacy_dispense", args=[rx.pk]))
        self.assertEqual(page.context["items"][0].dispensed, 15)
        self.assertTrue(AuditEvent.objects.filter(action="pharmacy.prescription.view", object_id=str(rx.pk)).exists())
        self.assertContains(self.client.get(reverse("pharmacy_dispense_queue")), "1 of 1")

    def test_allergy_warning_before_dispensing(self):
        self.stock("B1", 300, 20)
        rx = self.rx()
        allergy = Allergy.objects.create(hospital=self.a, patient=rx.visit.patient, substance="PARACETAMOL", reaction="rash")
        self.client.force_login(self.pharmacist)
        page = self.dispense(rx, 5)  # the catalogue item handed over matches, whatever the prescribed text said
        self.assertContains(page, "Allergy warning")
        self.assertContains(page, f'value="{self.pcm.pk}" selected')  # the choice survives the re-render
        self.assertFalse(StockMovement.objects.filter(kind="dispensed").exists())
        page = self.client.post(reverse("pharmacy_dispense", args=[rx.pk]), {
            "item": rx.items.get().pk, "medicine": self.pcm.pk, "quantity": 5, "confirm_allergy": "1"})
        self.assertRedirects(page, reverse("pharmacy_dispense", args=[rx.pk]))
        self.assertEqual(StockMovement.objects.filter(kind="dispensed").count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="pharmacy.dispense.allergy_override",
                                                   object_id=str(rx.items.get().pk)).count(), 1)
        allergy.removed_at, allergy.remove_reason = timezone.now(), "Entered in error"
        allergy.save(update_fields=["removed_at", "remove_reason"])
        self.assertRedirects(self.dispense(rx, 1), reverse("pharmacy_dispense", args=[rx.pk]))  # removed allergy: no warning
        self.assertEqual(AuditEvent.objects.filter(action="pharmacy.dispense.allergy_override").count(), 1)

    def test_rejected_requests(self):
        self.stock("B1", 300, 20)
        rx, other = self.rx(), self.rx()
        self.client.force_login(self.pharmacist)
        self.assertEqual(self.dispense(rx, 0).status_code, 400)
        self.assertEqual(self.dispense(rx, 1, medicine=self.b_med).status_code, 400)  # another hospital's medicine
        self.assertEqual(self.dispense(rx, 1, item=other.items.get()).status_code, 400)  # line of another prescription
        self.pcm.is_active = False
        self.pcm.save(update_fields=["is_active"])
        self.assertEqual(self.dispense(rx, 1).status_code, 400)
        self.pcm.is_active = True
        self.pcm.save(update_fields=["is_active"])
        rx.cancelled_at, rx.cancel_reason = timezone.now(), "Wrong dose"
        rx.save(update_fields=["cancelled_at", "cancel_reason"])
        self.assertEqual(self.dispense(rx, 1).status_code, 400)
        self.assertNotContains(self.client.get(reverse("pharmacy_dispense_queue")), f"#{rx.pk}<")
        self.assertFalse(StockMovement.objects.filter(kind="dispensed").exists())

    def test_roles_and_tenant_scope(self):
        rx, b_rx = self.rx(), self.rx(self.b)
        for role in (Role.ADMIN, Role.DOCTOR, Role.NURSE, Role.RECEPTIONIST):
            self.client.force_login(self.member(f"u-{role}", self.a, role).user)
            self.assertEqual(self.client.get(reverse("pharmacy_dispense_queue")).status_code, 403)
            self.assertEqual(self.client.get(reverse("pharmacy_dispense", args=[rx.pk])).status_code, 403)
        self.client.force_login(self.pharmacist)
        self.assertEqual(self.client.get(reverse("pharmacy_dispense", args=[b_rx.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("pharmacy_dispense_queue")), f"#{b_rx.pk}<")
        self.assertContains(self.client.get(reverse("pharmacy_dispense_queue"), {"rx": rx.pk}), f"#{rx.pk}<")


class WardDispensingTests(TestCase):
    setUp = PharmacyStockTests.setUp
    member = PharmacyStockTests.member
    stock = DispensingTests.stock

    def admit(self, hospital, mrn, medicine):
        doc = self.member(f"dr-{mrn}", hospital, Role.DOCTOR)
        room = Room.objects.create(hospital=hospital, ward=Ward.objects.create(hospital=hospital, name=f"Ward {mrn}"), name="Bay")
        patient = Patient.objects.create(hospital=hospital, mrn=mrn, full_name=f"Pat {mrn}", sex="F")
        admission = Admission.objects.create(hospital=hospital, patient=patient, bed=Bed.objects.create(hospital=hospital, room=room, label="1"),
                                             doctor=doc, reason="Fever")
        order = MedicationOrder.objects.create(hospital=hospital, admission=admission, medicine=medicine, dose="1 tab", frequency="TDS")
        return admission, order

    def issue(self, admission, order, qty):
        return self.client.post(reverse("pharmacy_ward_dispense", args=[admission.pk]), {"order": order.pk, "quantity": qty})

    def test_allergy_recorded_after_order_warns_before_issue(self):
        self.stock("SOON", 30, 20)
        admission, order = self.admit(self.a, "A-1", self.pcm)
        old = Allergy.objects.create(hospital=self.a, patient=admission.patient, substance="Paracet")  # the doctor saw this one
        now = timezone.now()
        Allergy.objects.filter(pk=old.pk).update(recorded_at=now - timedelta(minutes=2))
        MedicationOrder.objects.filter(pk=order.pk).update(ordered_at=now - timedelta(minutes=1))
        self.client.force_login(self.pharmacist)
        self.assertRedirects(self.issue(admission, order, 2), reverse("pharmacy_ward_dispense", args=[admission.pk]))

        Allergy.objects.create(hospital=self.a, patient=admission.patient, substance="PARACETAMOL")
        page = self.issue(admission, order, 3)
        self.assertContains(page, "Recorded after this order was written: PARACETAMOL")
        self.assertContains(page, 'value="3"')  # quantity kept
        self.assertEqual(StockMovement.objects.filter(kind="dispensed").count(), 1)
        self.assertContains(self.client.post(reverse("pharmacy_ward_dispense", args=[admission.pk]),
                                             {"order": order.pk, "quantity": 99, "confirm_allergy": "1"}), "Only 18 usable", status_code=400)
        self.assertFalse(AuditEvent.objects.filter(action="pharmacy.ward.allergy_override").exists())  # nothing issued, no override
        self.client.post(reverse("pharmacy_ward_dispense", args=[admission.pk]), {"order": order.pk, "quantity": 3, "confirm_allergy": "1"})
        self.assertEqual(StockMovement.objects.filter(kind="dispensed").count(), 2)
        self.assertEqual(list(AuditEvent.objects.filter(action="pharmacy.ward.allergy_override").values_list("object_id", flat=True)), [str(order.pk)])

    def test_issue_fefo_charged_to_admission_and_rules(self):
        self.pcm.unit_price = Decimal("2.50")
        self.pcm.save(update_fields=["unit_price"])
        expired = self.stock("OLD", -1, 50)
        late, soon = self.stock("LATE", 300, 20), self.stock("SOON", 30, 10)
        admission, order = self.admit(self.a, "A-1", self.pcm)
        other, other_order = self.admit(self.a, "A-2", self.pcm)
        b_admission, _ = self.admit(self.b, "B-1", self.b_med)
        self.client.force_login(self.pharmacist)
        queue = self.client.get(reverse("pharmacy_ward_queue"))
        self.assertContains(queue, "A-1 · Pat A-1")
        self.assertNotContains(queue, "B-1")
        self.assertContains(queue, "0 of 1")

        self.assertContains(self.issue(admission, order, 31), "Only 30 usable", status_code=400)  # expired batch never counts
        self.assertEqual(self.issue(admission, order, 0).status_code, 400)
        self.assertEqual(self.issue(admission, other_order, 1).status_code, 400)  # another patient's order
        self.assertRedirects(self.issue(admission, order, 15), reverse("pharmacy_ward_dispense", args=[admission.pk]))
        self.assertEqual((soon.balance(), late.balance(), expired.balance()), (0, 15, 50))
        moves = StockMovement.objects.filter(kind="dispensed")
        self.assertEqual(set(moves.values_list("medication_order", "prescription_item")), {(order.pk, None)})
        charges = Charge.objects.filter(source="pharmacy")
        self.assertEqual(set(charges.values_list("admission", "visit")), {(admission.pk, None)})
        self.assertEqual(statement(admission)["charged"], Decimal("37.50"))  # 15 × 2.50 on the running bill
        self.assertEqual(AuditEvent.objects.filter(action="pharmacy.stock.dispense").count(), 2)  # one per batch
        self.assertContains(self.client.get(reverse("pharmacy_ward_queue")), "1 of 1")
        self.assertContains(self.client.get(reverse("pharmacy_ward_dispense", args=[admission.pk])), "SOON")
        self.assertTrue(AuditEvent.objects.filter(action="pharmacy.admission.view", object_id=str(admission.pk)).exists())

        self.client.force_login(admission.doctor.user)  # the ward sees what pharmacy issued
        self.assertEqual(self.client.get(reverse("admission_detail", args=[admission.pk])).context["medication_orders"][0].issued, 15)

        self.client.force_login(self.pharmacist)
        order.stopped_at, order.stop_reason = timezone.now(), "Course done"
        order.save(update_fields=["stopped_at", "stop_reason"])
        self.assertEqual(self.issue(admission, order, 1).status_code, 400)
        self.assertNotContains(self.client.get(reverse("pharmacy_ward_queue")), "A-1 · Pat A-1")  # no running order left
        other.discharged_at = timezone.now()
        other.save(update_fields=["discharged_at"])
        self.assertEqual(self.issue(other, other_order, 1).status_code, 400)
        self.assertEqual(moves.count(), 2)

        for role in (Role.ADMIN, Role.DOCTOR, Role.NURSE):
            self.client.force_login(self.member(f"u-{role}", self.a, role).user)
            self.assertEqual(self.client.get(reverse("pharmacy_ward_queue")).status_code, 403)
            self.assertEqual(self.issue(admission, order, 1).status_code, 403)
        self.client.force_login(self.member("pharm-b", self.b, Role.PHARMACIST).user)
        self.assertEqual(self.client.get(reverse("pharmacy_ward_dispense", args=[admission.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("pharmacy_ward_dispense", args=[b_admission.pk])).status_code, 200)

        batch = Batch.objects.create(hospital=self.a, medicine=self.pcm, batch_no="X", expiry=self.today)
        item = DispensingTests.rx(self).items.get()
        for kind, src in (("dispensed", {"medication_order": order, "prescription_item": item}), ("adjusted", {"medication_order": order})):
            with self.assertRaises(IntegrityError), transaction.atomic():
                StockMovement.objects.create(hospital=self.a, batch=batch, kind=kind, quantity=-1, **src)
