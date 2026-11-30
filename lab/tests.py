from datetime import time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hospitals.models import AuditEvent, Hospital, Membership
from ipd.models import Admission, Bed, Room, Ward
from opd.models import Department, DoctorSchedule, Visit
from patients.models import Patient

from .models import LabOrder, LabOrderItem, LabTest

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


class LabOrderTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.doc, self.doc2 = self.member("doc", self.a, Role.DOCTOR), self.member("doc2", self.a, Role.DOCTOR)
        self.nurse = self.member("nurse", self.a, Role.NURSE)
        self.tech = self.member("tech", self.a, Role.LAB_TECH)
        self.patient = Patient.objects.create(hospital=self.a, mrn="A-1", full_name="Pat One", sex="F")
        dept = Department.objects.create(hospital=self.a, name="Medicine")
        today = timezone.localdate()
        sitting = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc, department=dept, weekday=today.weekday(),
                                                start_time=time(9), end_time=time(12))
        self.visit = Visit.objects.create(hospital=self.a, patient=self.patient, schedule=sitting, date=today, token=1, kind="walk_in")
        bed = Bed.objects.create(hospital=self.a, room=Room.objects.create(hospital=self.a, ward=Ward.objects.create(hospital=self.a, name="W"), name="R"), label="B1")
        self.stay = Admission.objects.create(hospital=self.a, patient=self.patient, bed=bed, doctor=self.doc, reason="Fever")
        self.hb = LabTest.objects.create(hospital=self.a, code="HB", name="Haemoglobin", sample="blood",
                                         unit="g/dL", ref_low=Decimal("13.5"), ref_high=Decimal("17.5"))
        self.ua = LabTest.objects.create(hospital=self.a, code="UA", name="Urine analysis", sample="urine", ref_text="Normal")
        self.b_test = LabTest.objects.create(hospital=self.b, code="TSH", name="TSH", sample="serum")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def order_visit(self, *tests, note=""):
        return self.client.post(reverse("lab_order_visit", args=[self.visit.pk]), {"tests": [t.pk for t in tests], "clinical_note": note})

    def test_order_from_visit_and_admission(self):
        self.client.force_login(self.doc.user)
        self.assertRedirects(self.order_visit(self.hb, self.ua, note="fasting"), reverse("consultation", args=[self.visit.pk]))
        order = LabOrder.objects.get(visit=self.visit)
        self.assertEqual([i.test.code for i in order.items.all()], ["HB", "UA"])
        self.assertEqual(AuditEvent.objects.filter(action="lab.order.add").count(), 1)
        self.assertContains(self.client.get(reverse("consultation", args=[self.visit.pk])), "HB (Ordered)")
        self.assertContains(self.order_visit(), "This field is required")
        self.assertContains(self.order_visit(self.b_test), "not one of the available choices")  # another hospital's test
        self.ua.is_active = False
        self.ua.save()
        self.assertContains(self.order_visit(self.ua), "not one of the available choices")
        # Admission: the attending doctor, or another doctor who ticks that they are covering; a discharged stay is closed.
        self.client.force_login(self.doc2.user)
        self.assertEqual(self.order_visit(self.hb).status_code, 403)  # not this sitting's doctor
        url = reverse("lab_order_admission", args=[self.stay.pk])
        self.assertContains(self.client.get(url), "I am covering for the attending doctor")
        refused = self.client.post(url, {"tests": [self.hb.pk], "confirm_duplicate": "1"})
        self.assertContains(refused, "The attending doctor orders the tests; tick the box if you are covering for them.")
        self.assertFalse(LabOrder.objects.filter(admission=self.stay).exists())
        self.assertRedirects(self.client.post(url, {"tests": [self.hb.pk], "confirm_duplicate": "1", "covering": "on"}),  # HB still open from OPD
                             reverse("admission_detail", args=[self.stay.pk]))
        self.assertEqual(LabOrder.objects.get(admission=self.stay).patient, self.patient)
        self.client.force_login(self.doc.user)  # the attending doctor: no tick
        self.assertNotContains(self.client.get(url), "I am covering for the attending doctor")
        self.assertRedirects(self.client.post(url, {"tests": [self.hb.pk], "confirm_duplicate": "1"}),
                             reverse("admission_detail", args=[self.stay.pk]))
        self.assertEqual(list(AuditEvent.objects.filter(action__startswith="lab.order.").exclude(action="lab.order.duplicate_override")
                              .order_by("pk").values_list("action", flat=True)),
                         ["lab.order.add", "lab.order.add", "lab.order.covering", "lab.order.add"])
        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.get(url).status_code, 403)
        Admission.objects.filter(pk=self.stay.pk).update(discharged_at=timezone.now())
        self.client.force_login(self.doc.user)
        self.assertEqual(self.client.post(url, {"tests": [self.hb.pk]}).status_code, 400)
        with self.assertRaises(IntegrityError):  # neither a visit nor an admission
            LabOrder.objects.create(hospital=self.a, patient=self.patient)

    def test_duplicate_open_test_warns_until_confirmed(self):
        self.client.force_login(self.doc.user)
        self.order_visit(self.hb)
        url = reverse("lab_order_admission", args=[self.stay.pk])
        response = self.client.post(url, {"tests": [self.hb.pk, self.ua.pk]})  # HB open from OPD, other source
        self.assertContains(response, "Duplicate order warning")
        self.assertContains(response, "HB Haemoglobin — Ordered")
        self.assertNotContains(response, "UA Urine analysis — ")
        self.assertEqual(LabOrder.objects.count(), 1)
        self.assertRedirects(self.client.post(url, {"tests": [self.hb.pk, self.ua.pk], "confirm_duplicate": "1"}),
                             reverse("admission_detail", args=[self.stay.pk]))
        self.assertEqual(LabOrder.objects.count(), 2)
        self.assertEqual(AuditEvent.objects.filter(action="lab.order.duplicate_override").count(), 1)
        # Reported or cancelled tests are not open: no warning, no override.
        LabOrderItem.objects.filter(test=self.ua).update(status=LabOrderItem.Status.CANCELLED)
        LabOrderItem.objects.filter(test=self.hb).update(status=LabOrderItem.Status.REPORTED)
        self.assertRedirects(self.client.post(url, {"tests": [self.hb.pk, self.ua.pk]}), reverse("admission_detail", args=[self.stay.pk]))
        self.assertEqual(AuditEvent.objects.filter(action="lab.order.duplicate_override").count(), 1)
        # Another patient's open HB never warns.
        other = Patient.objects.create(hospital=self.a, mrn="A-2", full_name="Pat Two", sex="M")
        LabOrderItem.objects.filter(test=self.hb, status=LabOrderItem.Status.ORDERED).update(status=LabOrderItem.Status.REPORTED)
        other_order = LabOrder.objects.create(hospital=self.a, patient=other, visit=self.visit, ordered_by=self.doc.user)
        LabOrderItem.objects.create(order=other_order, test=self.hb)
        self.assertRedirects(self.order_visit(self.hb), reverse("consultation", args=[self.visit.pk]))

    def test_recently_reported_test_warns(self):
        self.client.force_login(self.doc.user)
        self.order_visit(self.hb)
        hours_ago = lambda h: timezone.now() - timedelta(hours=h)
        LabOrderItem.objects.filter(test=self.hb).update(status=LabOrderItem.Status.REPORTED, result_value=Decimal("9.1"),
                                                         unit="g/dL", ref_low=Decimal("13.5"), reported_at=hours_ago(2))
        url = reverse("lab_order_admission", args=[self.stay.pk])
        response = self.client.post(url, {"tests": [self.hb.pk]})
        self.assertContains(response, "Duplicate order warning")
        self.assertContains(response, ": 9.1 g/dL L")
        self.assertEqual(LabOrder.objects.count(), 1)
        self.assertRedirects(self.client.post(url, {"tests": [self.hb.pk], "confirm_duplicate": "1"}),
                             reverse("admission_detail", args=[self.stay.pk]))
        self.assertEqual(AuditEvent.objects.filter(action="lab.order.duplicate_override").count(), 1)
        # Older than 24 hours: a follow-up orders straight through.
        LabOrderItem.objects.filter(test=self.hb).update(status=LabOrderItem.Status.REPORTED, reported_at=hours_ago(25))
        self.assertRedirects(self.client.post(url, {"tests": [self.hb.pk]}), reverse("admission_detail", args=[self.stay.pk]))
        self.assertEqual(AuditEvent.objects.filter(action="lab.order.duplicate_override").count(), 1)

    def test_sample_path_result_snapshot_and_report(self):
        order = LabOrder.objects.create(hospital=self.a, patient=self.patient, visit=self.visit, ordered_by=self.doc.user)
        hb = LabOrderItem.objects.create(order=order, test=self.hb)
        step = lambda name, item: self.client.post(reverse(f"lab_item_{name}", args=[item.pk]))
        self.client.force_login(self.tech.user)
        self.assertEqual(step("receive", hb).status_code, 400)  # not collected yet
        self.assertEqual(self.client.get(reverse("lab_item_result", args=[hb.pk])).status_code, 400)
        self.client.force_login(self.nurse.user)
        self.assertContains(self.client.get(reverse("lab_worklist")), "Pat One")
        self.assertRedirects(step("collect", hb), reverse("lab_worklist"))
        self.assertEqual(step("collect", hb).status_code, 400)  # only once
        self.assertEqual(step("receive", hb).status_code, 403)  # nurses collect, the lab receives
        self.client.force_login(self.tech.user)
        self.assertRedirects(step("receive", hb), reverse("lab_worklist"))
        url = reverse("lab_item_result", args=[hb.pk])
        self.assertContains(self.client.post(url, {"result_value": "", "result_text": " "}), "Enter a numeric result")
        self.assertRedirects(self.client.post(url, {"result_value": "18.20", "result_text": ""}), reverse("lab_worklist"))
        self.assertEqual(self.client.post(url, {"result_value": "1"}).status_code, 400)  # already reported
        hb.refresh_from_db()
        self.assertEqual((hb.status, hb.flag, hb.result, hb.collected_by, hb.received_by),
                         ("reported", "H", "18.2 g/dL", self.nurse.user, self.tech.user))
        self.hb.ref_high = Decimal("20")  # a later catalogue edit does not change the issued report
        self.hb.save()
        self.client.force_login(self.doc.user)
        report = self.client.get(reverse("lab_report", args=[order.pk]))
        self.assertContains(report, "13.5–17.5 g/dL")
        self.assertContains(report, '<td class="flag">H</td>', html=False)
        self.assertEqual([e.action for e in AuditEvent.objects.order_by("pk")],
                         ["lab.sample.collected", "lab.sample.received", "lab.result.add", "lab.report.view"])

    def test_amend_reported_result(self):
        order = LabOrder.objects.create(hospital=self.a, patient=self.patient, visit=self.visit)
        hb = LabOrderItem.objects.create(order=order, test=self.hb)
        url = reverse("lab_item_amend", args=[hb.pk])
        self.client.force_login(self.tech.user)
        self.assertEqual(self.client.get(url).status_code, 400)  # not reported yet
        LabOrderItem.objects.filter(pk=hb.pk).update(status="reported", result_value=Decimal("18.2"), unit="g/dL",
                                                     ref_low=Decimal("13.5"), ref_high=Decimal("17.5"), reported_by=self.tech.user)
        amend = lambda **data: self.client.post(url, {"result_value": "", "result_text": "", "reason": "", "amendments": 0, **data})
        self.assertContains(amend(result_value="18.2", reason="x"), "unchanged")
        self.assertContains(amend(result_value="14.2"), "This field is required")  # reason
        self.assertRedirects(amend(result_value="14.2", reason="Transcription error"), reverse("lab_report", args=[order.pk]))
        self.assertEqual(amend(result_value="14.5", reason="stale").status_code, 400)  # form based on 0 amendments
        hb.refresh_from_db()
        self.assertEqual((hb.result, hb.flag, hb.reference, hb.reported_by), ("14.2 g/dL", "", "13.5–17.5 g/dL", self.tech.user))
        amendment = hb.amendments.get()
        self.assertEqual((amendment.previous, amendment.reason, amendment.amended_by), ("18.2 g/dL", "Transcription error", self.tech.user))
        self.assertEqual(AuditEvent.objects.filter(action="lab.result.amend", object_id=str(hb.pk)).count(), 1)
        self.client.force_login(self.doc.user)
        report = self.client.get(reverse("lab_report", args=[order.pk]))
        self.assertContains(report, "was 18.2 g/dL (Transcription error)")
        self.assertNotContains(report, "Amend result")  # doctors read, the lab amends
        self.assertContains(self.client.get(reverse("consultation", args=[self.visit.pk])),
                            'HB (Reported, <strong class="vflag">amended</strong>)', html=False)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.member("btech", self.b, Role.LAB_TECH).user)
        self.assertEqual(self.client.get(url).status_code, 404)
        with self.assertRaises(ValueError):
            amendment.save()
        with self.assertRaises(ValueError):
            amendment.delete()

    def test_amended_result_read_by_ordering_and_attending_doctor(self):
        opd_order = LabOrder.objects.create(hospital=self.a, patient=self.patient, visit=self.visit, ordered_by=self.doc.user)
        ipd_order = LabOrder.objects.create(hospital=self.a, patient=self.patient, admission=self.stay, ordered_by=self.doc2.user)
        reported = dict(status="reported", result_value=Decimal("18.2"), unit="g/dL", ref_low=Decimal("13.5"), ref_high=Decimal("17.5"))
        opd_hb = LabOrderItem.objects.create(order=opd_order, test=self.hb, **reported)
        ipd_hb = LabOrderItem.objects.create(order=ipd_order, test=self.hb, **reported)
        self.client.force_login(self.tech.user)
        for item in (opd_hb, ipd_hb):
            self.client.post(reverse("lab_item_amend", args=[item.pk]),
                             {"result_value": "14.2", "result_text": "", "reason": "Transcription error", "amendments": 0})
        self.assertEqual(self.client.get(reverse("lab_amended")).status_code, 403)  # the lab amends, doctors read
        # doc ordered the OPD test and attends the stay: both; doc2 ordered the IPD test: that one only
        self.client.force_login(self.doc.user)
        page = self.client.get(reverse("lab_amended"))
        self.assertContains(page, "Amended results (2)")
        self.assertContains(page, "18.2 g/dL")
        self.assertContains(self.client.get(reverse("lab_report", args=[opd_order.pk])), "not yet read by the doctor")
        self.client.force_login(self.doc2.user)
        self.assertContains(self.client.get(reverse("lab_amended")), "Amended results (1)")
        self.assertEqual(self.client.post(reverse("lab_amendment_seen", args=[opd_hb.amendments.get().pk])).status_code, 404)
        self.assertRedirects(self.client.post(reverse("lab_amendment_seen", args=[ipd_hb.amendments.get().pk])), reverse("lab_amended"))
        self.assertNotContains(self.client.get(reverse("lab_amended")), "Amended results (")
        self.assertEqual(self.client.post(reverse("lab_amendment_seen", args=[ipd_hb.amendments.get().pk])).status_code, 404)
        # read once by anyone entitled clears it for everyone
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.get(reverse("lab_amended")), "Amended results (1)")
        self.assertContains(self.client.get(reverse("lab_report", args=[ipd_order.pk])), "read by doc2")
        self.client.force_login(self.member("bdoc", self.b, Role.DOCTOR).user)
        self.assertEqual(self.client.post(reverse("lab_amendment_seen", args=[opd_hb.amendments.get().pk])).status_code, 404)
        self.client.force_login(self.nurse.user)
        self.assertEqual(self.client.get(reverse("lab_amended")).status_code, 403)
        self.assertEqual(AuditEvent.objects.filter(action="lab.amendment.seen", object_id=str(ipd_hb.pk)).count(), 1)
        amendment = ipd_hb.amendments.get()
        self.assertEqual(amendment.seen_by, self.doc2.user)
        with self.assertRaises(ValueError):
            amendment.save()

    def test_critical_limits_alert_and_acknowledge(self):
        # catalogue: limits must sit outside the reference range and low below high
        self.client.force_login(self.member("boss", self.a, Role.ADMIN).user)
        edit = lambda **data: self.client.post(reverse("lab_test_edit", args=[self.hb.pk]), {
            "code": "HB", "name": "Haemoglobin", "sample": "blood", "unit": "g/dL", "ref_low": "13.5", "ref_high": "17.5",
            "ref_text": "", "crit_low": "", "crit_high": "", **data})
        self.assertContains(edit(crit_low="14"), "Must be below the reference low")
        self.assertContains(edit(crit_high="17"), "Must be above the reference high")
        self.assertRedirects(edit(crit_low="7", crit_high="20"), reverse("lab_setup"))
        self.assertNotContains(self.client.get(reverse("lab_setup")), "Critical results")  # admins do not get the alert
        with self.assertRaises(IntegrityError), transaction.atomic():
            LabTest.objects.create(hospital=self.a, code="BAD", name="x", sample="blood", crit_low=5, crit_high=5)
        # a reported 6.5 snapshots the limits and is critical; 12 is only low
        order = LabOrder.objects.create(hospital=self.a, patient=self.patient, admission=self.stay, ordered_by=self.doc.user)
        hb, hb2 = (LabOrderItem.objects.create(order=order, test=self.hb, status="received") for _ in range(2))
        self.client.force_login(self.tech.user)
        self.client.post(reverse("lab_item_result", args=[hb.pk]), {"result_value": "6.5"})
        self.client.post(reverse("lab_item_result", args=[hb2.pk]), {"result_value": "12"})
        hb.refresh_from_db()
        hb2.refresh_from_db()
        self.assertEqual((hb.flag, hb.crit_low, hb2.flag), ("LL", Decimal("7"), "L"))
        self.assertContains(self.client.get(reverse("lab_worklist")), "CRITICAL LL")
        self.assertEqual(self.client.get(reverse("lab_critical")).status_code, 403)  # lab techs report, clinicians acknowledge
        self.assertEqual(self.client.post(reverse("lab_item_acknowledge", args=[hb.pk])).status_code, 403)
        # the nurse sees the count in the header and the result on the list
        self.client.force_login(self.nurse.user)
        page = self.client.get(reverse("lab_critical"))
        self.assertContains(page, "Critical results (1)")
        self.assertContains(page, "6.5 g/dL")
        self.assertEqual(self.client.post(reverse("lab_item_acknowledge", args=[hb2.pk])).status_code, 400)  # not critical
        self.client.force_login(self.member("bnurse", self.b, Role.NURSE).user)
        self.assertNotContains(self.client.get(reverse("lab_critical")), "6.5 g/dL")  # other hospital
        self.assertEqual(self.client.post(reverse("lab_item_acknowledge", args=[hb.pk])).status_code, 404)
        # the doctor acknowledges from the report; a second acknowledgement is refused
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.get(reverse("lab_report", args=[order.pk])), "not yet acknowledged")
        url = reverse("lab_item_acknowledge", args=[hb.pk])
        self.assertRedirects(self.client.post(url, {"next": "report"}), reverse("lab_report", args=[order.pk]))
        self.assertEqual(self.client.post(url).status_code, 400)
        hb.refresh_from_db()
        self.assertEqual(hb.critical_ack_by, self.doc.user)
        self.assertContains(self.client.get(reverse("lab_report", args=[order.pk])), "acknowledged")
        self.assertNotContains(self.client.get(reverse("lab_critical")), "Critical results (")
        self.assertEqual(AuditEvent.objects.filter(action="lab.critical.acknowledge", object_id=str(hb.pk)).count(), 1)
        # amending to another critical value needs a fresh acknowledgement
        self.client.force_login(self.tech.user)
        self.client.post(reverse("lab_item_amend", args=[hb.pk]), {"result_value": "6.0", "result_text": "", "reason": "Recheck", "amendments": 0})
        hb.refresh_from_db()
        self.assertEqual((hb.flag, hb.critical_ack_at), ("LL", None))
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.get(reverse("lab_critical")), "Critical results (1)")

    def test_cancel_roles_tenant_scope_and_freeze(self):
        order = LabOrder.objects.create(hospital=self.a, patient=self.patient, admission=self.stay)
        hb, ua = (LabOrderItem.objects.create(order=order, test=t) for t in (self.hb, self.ua))
        cancel = lambda item, reason: self.client.post(reverse("lab_item_cancel", args=[item.pk]), {"reason": reason})
        self.client.force_login(self.doc.user)
        self.assertEqual(cancel(hb, " ").status_code, 400)
        self.assertRedirects(cancel(hb, "Duplicate"), reverse("lab_report", args=[order.pk]))
        self.assertEqual(cancel(hb, "again").status_code, 400)
        self.assertContains(self.client.get(reverse("lab_report", args=[order.pk])), "Cancelled: Duplicate")
        self.assertEqual(self.client.get(reverse("lab_worklist")).status_code, 403)  # doctors order, they do not work the bench
        self.client.force_login(self.nurse.user)
        self.assertEqual(cancel(ua, "x").status_code, 403)
        worklist = self.client.get(reverse("lab_worklist"))
        self.assertContains(worklist, "UA · Urine analysis")
        self.assertNotContains(worklist, "HB · Haemoglobin")  # cancelled leaves the worklist
        self.client.force_login(self.member("rec", self.a, Role.RECEPTIONIST).user)
        self.assertEqual(self.client.get(reverse("lab_report", args=[order.pk])).status_code, 403)
        self.client.force_login(self.member("btech", self.b, Role.LAB_TECH).user)
        self.assertNotContains(self.client.get(reverse("lab_worklist")), "Pat One")
        self.assertEqual(self.client.get(reverse("lab_report", args=[order.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("lab_item_collect", args=[ua.pk])).status_code, 404)
        with self.assertRaises(ValueError):
            ua.save()
        with self.assertRaises(ValueError):
            ua.delete()
        with self.assertRaises(ValueError):
            order.save()
