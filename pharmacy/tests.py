from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hospitals.models import AuditEvent, Hospital, Membership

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

    def test_ledger_is_append_only(self):
        batch = Batch.objects.create(hospital=self.a, medicine=self.pcm, batch_no="B1", expiry=self.today)
        movement = StockMovement.objects.create(hospital=self.a, batch=batch, kind="received", quantity=5)
        for obj in (batch, movement):
            with self.assertRaises(ValueError):
                obj.save()
            with self.assertRaises(ValueError):
                obj.delete()
        for kind, qty in (("received", -1), ("dispensed", 3), ("adjusted", 0)):
            with self.assertRaises(IntegrityError), transaction.atomic():
                StockMovement.objects.create(hospital=self.a, batch=batch, kind=kind, quantity=qty)
