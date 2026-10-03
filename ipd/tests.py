from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hospitals.models import AuditEvent, Hospital, Membership

from .models import Bed, Room, Ward

User = get_user_model()
Role = Membership.Role


class IpdSetupAndBoardTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN)
        self.ward = Ward.objects.create(hospital=self.a, name="Medical Ward")
        self.room = Room.objects.create(hospital=self.a, ward=self.ward, name="Bay 1")
        self.b_ward = Ward.objects.create(hospital=self.b, name="Surgical Ward")
        self.b_room = Room.objects.create(hospital=self.b, ward=self.b_ward, name="Bay 9")
        self.b_bed = Bed.objects.create(hospital=self.b, room=self.b_room, label="Z1")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def post_setup(self, **data):
        return self.client.post(reverse("ipd_setup"), data)

    def test_setup_admin_only_and_tenant_scoped(self):
        self.client.force_login(self.member("nurse", self.a, Role.NURSE).user)
        self.assertEqual(self.client.get(reverse("ipd_setup")).status_code, 403)
        self.client.force_login(self.admin.user)
        response = self.client.get(reverse("ipd_setup"))
        self.assertContains(response, "Medical Ward")
        self.assertNotContains(response, "Surgical Ward")

    def test_add_ward_room_beds_with_duplicate_rules_and_audit(self):
        self.client.force_login(self.admin.user)
        self.assertRedirects(self.post_setup(form="ward", name="ICU"), reverse("ipd_setup"))
        icu = Ward.objects.get(hospital=self.a, name="ICU")
        self.assertContains(self.post_setup(form="ward", name="medical ward"), "already has that ward")
        self.post_setup(form="ward", name="Surgical Ward")  # another hospital's name is free here
        self.assertEqual(Ward.objects.filter(name="Surgical Ward").count(), 2)

        self.post_setup(form="room", ward=icu.pk, name="Cubicle A")
        room = Room.objects.get(ward=icu, name="Cubicle A")
        self.assertEqual(room.hospital, self.a)
        self.assertContains(self.post_setup(form="room", ward=icu.pk, name="cubicle a"), "already has a room")

        self.post_setup(form="beds", room=room.pk, labels="1, 2 ,3,")
        self.assertEqual(sorted(room.beds.values_list("label", flat=True)), ["1", "2", "3"])
        self.assertEqual(set(room.beds.values_list("hospital", flat=True)), {self.a.pk})
        self.assertContains(self.post_setup(form="beds", room=room.pk, labels="3, 4"), "already has bed(s): 3")
        self.assertContains(self.post_setup(form="beds", room=room.pk, labels="5, 5"), "repeated")
        self.assertEqual(room.beds.count(), 3)  # rejected batches add nothing

        for action, count in (("ipd.ward.add", 2), ("ipd.room.add", 1), ("ipd.bed.add", 3)):
            self.assertEqual(AuditEvent.objects.filter(hospital=self.a, action=action).count(), count, action)

    def test_foreign_and_inactive_parents_rejected(self):
        self.client.force_login(self.admin.user)
        self.assertContains(self.post_setup(form="room", ward=self.b_ward.pk, name="X"), "valid choice")
        self.assertContains(self.post_setup(form="beds", room=self.b_room.pk, labels="X"), "valid choice")
        self.assertEqual(self.client.post(reverse("ward_toggle", args=[self.b_ward.pk])).status_code, 404)
        self.client.post(reverse("ward_toggle", args=[self.ward.pk]))
        self.ward.refresh_from_db()
        self.assertFalse(self.ward.is_active)
        self.assertTrue(AuditEvent.objects.filter(action="ipd.ward.update", object_id=str(self.ward.pk)).exists())
        self.assertContains(self.post_setup(form="room", ward=self.ward.pk, name="Bay 2"), "valid choice")
        self.assertContains(self.post_setup(form="beds", room=self.room.pk, labels="1"), "valid choice")

    def test_board_counts_scope_and_inactive_ward_hidden(self):
        Bed.objects.create(hospital=self.a, room=self.room, label="M1")
        Bed.objects.create(hospital=self.a, room=self.room, label="M2", status=Bed.Status.CLEANING)
        self.client.force_login(self.member("rec", self.a, Role.RECEPTIONIST).user)
        response = self.client.get(reverse("ipd_board"))
        self.assertContains(response, "1 of 2 available")
        self.assertContains(response, "M2")
        self.assertNotContains(response, "Z1")
        self.assertNotContains(response, 'name="status"')  # receptionist cannot change status
        self.ward.is_active = False
        self.ward.save()
        self.assertNotContains(self.client.get(reverse("ipd_board")), "M1")
        self.client.force_login(self.member("lab", self.a, Role.LAB_TECH).user)
        self.assertEqual(self.client.get(reverse("ipd_board")).status_code, 403)

    def test_bed_status_roles_scope_and_audit(self):
        bed = Bed.objects.create(hospital=self.a, room=self.room, label="M1")
        url = reverse("bed_status", args=[bed.pk])
        self.client.force_login(self.member("doc", self.a, Role.DOCTOR).user)
        self.assertEqual(self.client.post(url, {"status": "cleaning"}).status_code, 403)

        self.client.force_login(self.member("nurse", self.a, Role.NURSE).user)
        self.assertContains(self.client.get(reverse("ipd_board")), 'name="status"')
        self.assertRedirects(self.client.post(url, {"status": "out_of_service"}), reverse("ipd_board"))
        bed.refresh_from_db()
        self.assertEqual(bed.status, Bed.Status.OUT_OF_SERVICE)
        self.assertEqual(self.client.post(url, {"status": "occupied"}).status_code, 400)
        self.client.post(url, {"status": "out_of_service"})  # no change, no event
        self.assertEqual(AuditEvent.objects.filter(action="ipd.bed.status", object_id=str(bed.pk)).count(), 1)
        self.assertEqual(self.client.post(reverse("bed_status", args=[self.b_bed.pk]), {"status": "cleaning"}).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 405)
