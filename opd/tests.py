from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hospitals.models import AuditEvent, Hospital, Membership
from patients.models import Allergy, Patient

from .models import Consultation, Department, DoctorLeave, DoctorSchedule, Prescription, PrescriptionItem, Visit

User = get_user_model()
Role = Membership.Role


class OpdSetupTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN).user
        self.doc = self.member("drA", self.a, Role.DOCTOR)
        self.b_doc = self.member("drB", self.b, Role.DOCTOR)
        self.med = Department.objects.create(hospital=self.a, name="Medicine")
        self.b_dept = Department.objects.create(hospital=self.b, name="Surgery")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def sitting(self, **overrides):
        data = {"form": "schedule", "doctor": self.doc.pk, "department": self.med.pk, "weekday": 0,
                "start_time": "09:00", "end_time": "12:00", "slot_minutes": 15}
        return self.client.post(reverse("opd_setup"), {**data, **overrides})

    def test_only_admin_and_tenant_scoped(self):
        self.client.force_login(self.member("rec", self.a, Role.RECEPTIONIST).user)
        self.assertEqual(self.client.get(reverse("opd_setup")).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("opd_setup"))
        self.assertContains(response, "Medicine")
        self.assertNotContains(response, "Surgery")
        self.assertNotContains(response, "drB")

    def test_allergy_recheck_period(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("opd_setup")), 'name="allergy_recheck_months" value="12"')
        self.assertContains(self.client.post(reverse("opd_setup"), {"form": "allergy_recheck", "allergy_recheck_months": 121}),
                            "less than or equal to 120")
        Hospital.objects.filter(pk=self.a.pk).update(next_mrn=7)  # a registration while the page was open
        self.assertRedirects(self.client.post(reverse("opd_setup"), {"form": "allergy_recheck", "allergy_recheck_months": 6}),
                             reverse("opd_setup"))
        self.a.refresh_from_db()
        self.assertEqual((self.a.allergy_recheck_months, self.a.next_mrn), (6, 7))
        self.assertEqual(Hospital.objects.get(pk=self.b.pk).allergy_recheck_months, 12)
        self.assertTrue(AuditEvent.objects.filter(hospital=self.a, action="opd.allergy_recheck.update").exists())
        # calendar months back, the day clamped to the month's end; 0 = never re-ask
        now = timezone.make_aware(datetime(2026, 8, 31, 10, 0))
        self.assertEqual(self.a.allergy_recheck_since(now), timezone.make_aware(datetime(2026, 2, 28, 10, 0)))
        self.a.allergy_recheck_months = 20
        self.assertEqual(self.a.allergy_recheck_since(now), timezone.make_aware(datetime(2024, 12, 31, 10, 0)))
        self.a.allergy_recheck_months = 0
        self.assertIsNone(self.a.allergy_recheck_since(now))

    def test_add_department_rejects_case_insensitive_duplicate(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("opd_setup"), {"form": "department", "name": "Paediatrics"})
        dept = Department.objects.get(hospital=self.a, name="Paediatrics")
        self.assertTrue(AuditEvent.objects.filter(action="opd.department.add", object_id=str(dept.pk)).exists())
        self.assertContains(self.client.post(reverse("opd_setup"), {"form": "department", "name": "medicine"}), "already has")
        # same name in another hospital is fine
        self.assertEqual(Department.objects.filter(name__iexact="surgery").count(), 1)
        self.client.post(reverse("opd_setup"), {"form": "department", "name": "Surgery"})
        self.assertEqual(Department.objects.filter(name__iexact="surgery").count(), 2)

    def test_add_schedule_and_reject_overlap_and_bad_times(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.sitting(), reverse("opd_setup"))
        s = DoctorSchedule.objects.get(hospital=self.a)
        self.assertEqual((s.doctor, s.department, s.weekday), (self.doc, self.med, 0))
        self.assertContains(self.sitting(start_time="11:00", end_time="13:00"), "Overlaps")
        self.assertContains(self.sitting(start_time="14:00", end_time="13:00"), "End time must be after")
        self.assertRedirects(self.sitting(start_time="12:00", end_time="14:00"), reverse("opd_setup"))  # back-to-back ok
        self.assertRedirects(self.sitting(weekday=1), reverse("opd_setup"))  # same hours, other day ok
        self.assertEqual(DoctorSchedule.objects.count(), 3)

    def test_other_hospitals_doctor_or_department_is_not_a_choice(self):
        self.client.force_login(self.admin)
        self.assertContains(self.sitting(doctor=self.b_doc.pk), "Select a valid choice")
        self.assertContains(self.sitting(department=self.b_dept.pk), "Select a valid choice")
        nurse = self.member("nurse", self.a, Role.NURSE)
        self.assertContains(self.sitting(doctor=nurse.pk), "Select a valid choice")
        self.client.post(reverse("department_toggle", args=[self.med.pk]))
        self.assertContains(self.sitting(), "Select a valid choice")  # deactivated department
        self.assertFalse(DoctorSchedule.objects.exists())

    def test_toggle_and_delete_are_tenant_scoped(self):
        s = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc, department=self.med, weekday=2,
                                          start_time="09:00", end_time="10:00")
        b_s = DoctorSchedule.objects.create(hospital=self.b, doctor=self.b_doc, department=self.b_dept, weekday=2,
                                            start_time="09:00", end_time="10:00")
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(reverse("department_toggle", args=[self.b_dept.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("schedule_delete", args=[b_s.pk])).status_code, 404)
        self.client.post(reverse("schedule_delete", args=[s.pk]))
        self.assertEqual(list(DoctorSchedule.objects.all()), [b_s])
        self.assertTrue(AuditEvent.objects.filter(action="opd.schedule.delete", object_id=str(s.pk)).exists())
        self.client.post(reverse("department_toggle", args=[self.med.pk]))
        self.med.refresh_from_db()
        self.b_dept.refresh_from_db()
        self.assertEqual((self.med.is_active, self.b_dept.is_active), (False, True))


class VisitTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.rec = self.member("rec", self.a, Role.RECEPTIONIST)
        self.doc = self.member("drA", self.a, Role.DOCTOR)
        self.doc2 = self.member("drA2", self.a, Role.DOCTOR)
        med = Department.objects.create(hospital=self.a, name="Medicine")
        # 09:00-09:30 at 15 min = 2 appointment slots, sitting on today's weekday
        self.s = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc, department=med, weekday=self.today.weekday(),
                                               start_time="09:00", end_time="09:30")
        self.s2 = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc2, department=med, weekday=self.today.weekday(),
                                                start_time="10:00", end_time="11:00")
        self.p1, self.p2, self.p3 = (Patient.objects.create(hospital=self.a, mrn=f"A-{i}", full_name=f"Pat {i}", sex="F") for i in (1, 2, 3))
        self.b_patient = Patient.objects.create(hospital=self.b, mrn="B-1", full_name="Other", sex="M")

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        return Membership.objects.create(user=user, hospital=hospital, role=role)

    def book(self, patient, kind="walk_in", date=None, schedule=None):
        return self.client.post(reverse("visit_book", args=[patient.pk]), {
            "schedule": (schedule or self.s).pk, "date": (date or self.today).isoformat(), "kind": kind})

    def test_tokens_capacity_and_audit(self):
        self.client.force_login(self.rec.user)
        self.assertRedirects(self.book(self.p1, "appointment"), reverse("opd_queue"))
        self.assertRedirects(self.book(self.p2, "appointment"), reverse("opd_queue"))
        self.assertContains(self.book(self.p3, "appointment"), "appointment slots of this sitting are booked")
        self.assertRedirects(self.book(self.p3), reverse("opd_queue"))  # walk-ins are not capped
        self.assertEqual(list(Visit.objects.order_by("token").values_list("patient__full_name", "token")),
                         [("Pat 1", 1), ("Pat 2", 2), ("Pat 3", 3)])
        self.assertContains(self.book(self.p1), "already in that sitting")
        # another sitting starts its own sequence
        self.book(self.p1, schedule=self.s2)
        self.assertEqual(Visit.objects.get(schedule=self.s2).token, 1)
        first = Visit.objects.get(token=1, schedule=self.s)
        self.assertTrue(AuditEvent.objects.filter(action="opd.visit.add", object_id=str(first.pk)).exists())

    def test_cancelled_token_frees_a_slot_but_is_not_reused(self):
        self.client.force_login(self.rec.user)
        self.book(self.p1, "appointment")
        self.book(self.p2, "appointment")
        v1 = Visit.objects.get(patient=self.p1)
        self.client.post(reverse("visit_status", args=[v1.pk]), {"status": "cancelled"})
        self.assertRedirects(self.book(self.p3, "appointment"), reverse("opd_queue"))
        self.assertEqual(Visit.objects.get(patient=self.p3).token, 3)
        self.assertTrue(AuditEvent.objects.filter(action="opd.visit.cancelled", object_id=str(v1.pk)).exists())
        # a closed visit cannot change again
        self.assertEqual(self.client.post(reverse("visit_status", args=[v1.pk]), {"status": "seen"}).status_code, 400)

    def test_date_rules(self):
        self.client.force_login(self.rec.user)
        self.assertContains(self.book(self.p1, date=self.today + timedelta(days=7)), "A walk-in is for today")
        self.assertContains(self.book(self.p1, "appointment", date=self.today - timedelta(days=7)), "has passed")
        self.assertContains(self.book(self.p1, "appointment", date=self.today + timedelta(days=1)), "This sitting is on")
        self.assertRedirects(self.book(self.p1, "appointment", date=self.today + timedelta(days=7)), reverse("opd_queue"))

    def test_tenant_scope_and_roles(self):
        self.client.force_login(self.rec.user)
        self.assertEqual(self.book(self.b_patient).status_code, 404)
        b_doc = self.member("drB", self.b, Role.DOCTOR)
        b_dept = Department.objects.create(hospital=self.b, name="Surgery")
        b_s = DoctorSchedule.objects.create(hospital=self.b, doctor=b_doc, department=b_dept, weekday=self.today.weekday(),
                                            start_time="09:00", end_time="10:00")
        self.assertContains(self.book(self.p1, schedule=b_s), "Select a valid choice")
        b_visit = Visit.objects.create(hospital=self.b, patient=self.b_patient, schedule=b_s, date=self.today, token=1, kind="walk_in")
        self.assertEqual(self.client.post(reverse("visit_status", args=[b_visit.pk]), {"status": "seen"}).status_code, 404)
        self.assertNotContains(self.client.get(reverse("opd_queue")), "Other")
        # doctors cannot book; they see and close only their own queue
        self.book(self.p1)
        self.book(self.p2, schedule=self.s2)
        self.client.force_login(self.doc.user)
        self.assertEqual(self.book(self.p3).status_code, 403)
        page = self.client.get(reverse("opd_queue"))
        self.assertContains(page, "Pat 1")
        self.assertNotContains(page, "Pat 2")
        other = Visit.objects.get(patient=self.p2)
        self.assertEqual(self.client.post(reverse("visit_status", args=[other.pk]), {"status": "seen"}).status_code, 403)
        mine = Visit.objects.get(patient=self.p1)
        self.client.post(reverse("visit_status", args=[mine.pk]), {"status": "seen"})
        mine.refresh_from_db()
        self.assertEqual(mine.status, "seen")

    def test_sitting_with_visits_cannot_be_removed(self):
        Visit.objects.create(hospital=self.a, patient=self.p1, schedule=self.s, date=self.today, token=1, kind="walk_in")
        self.client.force_login(self.member("boss", self.a, Role.ADMIN).user)
        self.assertEqual(self.client.post(reverse("schedule_delete", args=[self.s.pk])).status_code, 400)
        self.assertTrue(DoctorSchedule.objects.filter(pk=self.s.pk).exists())

    def test_leave_and_holidays_block_booking(self):
        admin = self.member("boss", self.a, Role.ADMIN).user
        week = self.today + timedelta(days=7)

        def add_leave(doctor="", start=self.today, end=week, reason="Annual leave"):
            return self.client.post(reverse("opd_setup"), {"form": "leave", "leave-doctor": doctor,
                                    "leave-start_date": start.isoformat(), "leave-end_date": end.isoformat(), "leave-reason": reason})

        Visit.objects.create(hospital=self.a, patient=self.p1, schedule=self.s, date=self.today, token=1, kind="walk_in")
        self.client.force_login(admin)
        self.assertRedirects(add_leave(self.doc.pk), reverse("opd_setup"))
        leave = DoctorLeave.objects.get()
        self.assertEqual((leave.hospital, leave.doctor, leave.created_by), (self.a, self.doc, admin))
        self.assertTrue(AuditEvent.objects.filter(action="opd.leave.add", object_id=str(leave.pk)).exists())
        self.assertContains(self.client.get(reverse("opd_setup")), "1 patient to rebook")
        # bad input
        self.assertContains(add_leave(self.doc.pk, start=week, end=self.today), "cannot be before")
        self.assertContains(add_leave(self.doc.pk, start=self.today - timedelta(days=9), end=self.today - timedelta(days=8)), "have passed")
        self.assertContains(add_leave(self.doc.pk, reason=" "), "This field is required")
        self.assertContains(add_leave(self.member("drB", self.b, Role.DOCTOR).pk), "Select a valid choice")
        self.assertEqual(DoctorLeave.objects.count(), 1)

        # the doctor on leave cannot be booked today or next week; another doctor can
        self.client.force_login(self.rec.user)
        self.assertContains(self.book(self.p2), "No OPD for this sitting")
        self.assertContains(self.book(self.p2, "appointment", date=week), "Annual leave")
        self.assertRedirects(self.book(self.p2, schedule=self.s2), reverse("opd_queue"))
        # a holiday (no doctor) closes every sitting
        self.client.force_login(admin)
        add_leave(start=self.today + timedelta(days=14), end=self.today + timedelta(days=14), reason="Eid")
        self.client.force_login(self.rec.user)
        self.assertContains(self.book(self.p3, "appointment", date=self.today + timedelta(days=14), schedule=self.s2), "Eid")

        # removing is admin-only, tenant-scoped and audited; booking opens again
        self.assertEqual(self.client.post(reverse("leave_delete", args=[leave.pk])).status_code, 403)
        self.client.force_login(admin)
        b_leave = DoctorLeave.objects.create(hospital=self.b, start_date=self.today, end_date=self.today, reason="B holiday")
        self.assertEqual(self.client.post(reverse("leave_delete", args=[b_leave.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("opd_setup")), "B holiday")
        self.client.post(reverse("leave_delete", args=[leave.pk]))
        self.assertTrue(AuditEvent.objects.filter(action="opd.leave.delete", object_id=str(leave.pk)).exists())
        self.client.force_login(self.rec.user)
        self.assertRedirects(self.book(self.p2), reverse("opd_queue"))

    def test_doctor_enters_and_removes_own_leave_only(self):
        url, week = reverse("opd_my_leave"), self.today + timedelta(days=7)
        Visit.objects.create(hospital=self.a, patient=self.p1, schedule=self.s, date=self.today, token=1, kind="walk_in")
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.get(reverse("opd_queue")), "My leave")
        # a doctor field in the post is ignored: leave is always the signed-in doctor's
        self.assertRedirects(self.client.post(url, {"doctor": self.doc2.pk, "start_date": self.today.isoformat(),
                                                    "end_date": week.isoformat(), "reason": "Conference"}), url)
        leave = DoctorLeave.objects.get()
        self.assertEqual((leave.hospital, leave.doctor, leave.created_by), (self.a, self.doc, self.doc.user))
        self.assertTrue(AuditEvent.objects.filter(action="opd.leave.add", object_id=str(leave.pk)).exists())
        self.assertContains(self.client.get(url), "1 patient to rebook")
        self.assertContains(self.client.post(url, {"start_date": week.isoformat(), "end_date": self.today.isoformat(), "reason": "x"}),
                            "cannot be before")
        self.client.force_login(self.rec.user)
        self.assertContains(self.book(self.p2), "Conference")

        # another doctor's leave, a holiday and another hospital's leave are not listed and cannot be removed
        others = [DoctorLeave.objects.create(hospital=self.a, doctor=self.doc2, start_date=week, end_date=week, reason="Other doc"),
                  DoctorLeave.objects.create(hospital=self.a, start_date=week, end_date=week, reason="Eid"),
                  DoctorLeave.objects.create(hospital=self.b, doctor=self.member("drB", self.b, Role.DOCTOR), start_date=week,
                                             end_date=week, reason="B leave")]
        self.client.force_login(self.doc.user)
        page = self.client.get(url)
        for other in others:
            self.assertNotContains(page, other.reason)
            self.assertEqual(self.client.post(url, {"remove": other.pk}).status_code, 404)
        self.assertEqual(self.client.post(url, {"remove": "x"}).status_code, 400)
        self.assertRedirects(self.client.post(url, {"remove": leave.pk}), url)
        self.assertFalse(DoctorLeave.objects.filter(pk=leave.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(action="opd.leave.delete", object_id=str(leave.pk)).exists())
        # other roles cannot use the page
        for user in (self.rec.user, self.member("boss", self.a, Role.ADMIN).user):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_visit_on_leave_flagged_and_rebooked_in_one_step(self):
        from billing.models import Charge
        Department.objects.filter(pk=self.s.department_id).update(consultation_fee=500)
        self.client.force_login(self.rec.user)
        self.book(self.p1)
        self.book(self.p2, schedule=self.s2)
        old = Visit.objects.get(patient=self.p1)
        DoctorLeave.objects.create(hospital=self.a, doctor=self.doc, start_date=self.today, end_date=self.today, reason="Sick")
        DoctorLeave.objects.create(hospital=self.b, start_date=self.today, end_date=self.today, reason="B holiday")
        # only the waiting visit with the doctor on leave is flagged, with a rebook link
        queue = self.client.get(reverse("opd_queue"))
        self.assertContains(queue, "Doctor off — rebook", count=1)
        self.assertContains(queue, f"?replaces={old.pk}")
        self.assertNotContains(queue, "B holiday")
        self.assertContains(self.client.get(reverse("patient_detail", args=[self.p1.pk])), "Sick")
        self.assertNotContains(self.client.get(reverse("patient_detail", args=[self.p2.pk])), "Doctor off")
        # replaces must be this patient's waiting visit
        url = reverse("visit_book", args=[self.p1.pk]) + f"?replaces={old.pk}"
        self.assertEqual(self.client.get(reverse("visit_book", args=[self.p2.pk]) + f"?replaces={old.pk}").status_code, 404)
        self.assertContains(self.client.get(url), "Rebooking")
        # booking the new visit cancels the old one and its consultation charge
        self.assertRedirects(self.client.post(url, {"schedule": self.s2.pk, "date": self.today.isoformat(), "kind": "walk_in"}),
                             reverse("opd_queue") + "?rebook=1")
        old.refresh_from_db()
        new = Visit.objects.get(patient=self.p1, schedule=self.s2)
        self.assertEqual((old.status, new.status, new.token), ("cancelled", "waiting", 2))
        self.assertEqual(Charge.objects.get(visit=old).cancel_reason, f"Rebooked to token 2 on {self.today:%d %b %Y}")
        self.assertIsNone(Charge.objects.get(visit=new).cancelled_at)
        self.assertTrue(AuditEvent.objects.filter(action="opd.visit.cancelled", object_id=str(old.pk)).exists())
        self.assertNotContains(self.client.get(reverse("opd_queue")), "Doctor off")
        # a second click on the stale link no longer finds a waiting visit
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_rebook_list_shows_upcoming_visits_on_leave(self):
        week = self.today + timedelta(days=7)
        Patient.objects.filter(pk=self.p1.pk).update(phone="03001234567")
        self.client.force_login(self.rec.user)
        self.book(self.p1)
        self.assertRedirects(self.book(self.p2, "appointment", date=week), reverse("opd_queue"))
        self.book(self.p3, schedule=self.s2)
        past = Visit.objects.create(hospital=self.a, patient=self.p3, schedule=self.s, date=self.today - timedelta(days=7),
                                    token=1, kind="walk_in")
        DoctorLeave.objects.create(hospital=self.a, doctor=self.doc, start_date=past.date, end_date=week, reason="Hajj")
        DoctorLeave.objects.create(hospital=self.b, start_date=self.today, end_date=week, reason="B holiday")
        url = reverse("opd_queue") + "?rebook=1"
        # today's and next week's visits with the doctor on leave; not the other doctor's, not the past one
        page = self.client.get(url)
        self.assertContains(page, "Visits to rebook")
        self.assertContains(page, "Doctor off — rebook", count=2)
        self.assertContains(page, "03001234567")
        self.assertContains(page, f"{week:%d %b %Y}")
        self.assertNotContains(page, "Pat 3")
        self.assertNotContains(page, "B holiday")
        self.assertNotContains(page, ">Seen<")
        self.assertEqual(sorted(AuditEvent.objects.filter(action="patient.rebook_list").values_list("object_id", flat=True)),
                         sorted([str(self.p1.pk), str(self.p2.pk)]))
        # the plain queue links to the list and is unchanged; the setup count links to it too
        self.assertContains(self.client.get(reverse("opd_queue")), "?rebook=1")
        admin = self.member("adm", self.a, Role.ADMIN)
        self.client.force_login(admin.user)
        self.assertContains(self.client.get(reverse("opd_setup")), "?rebook=1")
        # a rebooked visit leaves the list; the other doctor sees only their own sittings
        self.client.force_login(self.rec.user)
        old = Visit.objects.get(patient=self.p1)
        self.client.post(reverse("visit_book", args=[self.p1.pk]) + f"?replaces={old.pk}",
                         {"schedule": self.s2.pk, "date": self.today.isoformat(), "kind": "walk_in"})
        self.assertContains(self.client.get(url), "Doctor off — rebook", count=1)
        self.client.force_login(self.doc2.user)
        self.assertContains(self.client.get(url), "No visits to rebook.")

    def test_rebook_keeps_kind_and_suggests_open_sittings(self):
        week, week2, week3 = (self.today + timedelta(days=d) for d in (7, 14, 21))
        self.client.force_login(self.rec.user)
        self.book(self.p1, "appointment", date=week)
        self.book(self.p2)  # walk-in today
        DoctorLeave.objects.create(hospital=self.a, doctor=self.doc, start_date=self.today, end_date=week, reason="Hajj")
        DoctorLeave.objects.create(hospital=self.a, start_date=week3, end_date=week3, reason="Holiday")
        for token in range(1, 5):  # fill drA2's 4 slots two weeks out
            Visit.objects.create(hospital=self.a, patient=self.p3, schedule=self.s2, date=week2, token=token, kind="appointment")
        old = Visit.objects.get(patient=self.p1)
        page = self.client.get(reverse("visit_book", args=[self.p1.pk]) + f"?replaces={old.pk}")
        link = "?replaces={}&amp;schedule={}&amp;date={:%Y-%m-%d}&amp;kind=appointment"
        self.assertContains(page, '<option value="appointment" selected>')  # the old kind
        self.assertContains(page, link.format(old.pk, self.s2.pk, week))  # drA2 is in
        self.assertContains(page, "4 slots free")
        self.assertNotContains(page, f"schedule={self.s.pk}&amp;date={week:%Y-%m-%d}")  # drA is on leave
        self.assertNotContains(page, f"schedule={self.s2.pk}&amp;date={week2:%Y-%m-%d}")  # full
        self.assertContains(page, link.format(old.pk, self.s.pk, week2))  # drA is back
        self.assertNotContains(page, f"date={week3:%Y-%m-%d}")  # holiday
        # a suggestion link pre-fills the form; a walk-in moved to a later day becomes an appointment
        filled = self.client.get(reverse("visit_book", args=[self.p1.pk]) + link.format(old.pk, self.s.pk, week2).replace("&amp;", "&"))
        self.assertContains(filled, f'value="{week2:%Y-%m-%d}"')
        walk_in = Visit.objects.get(patient=self.p2)
        self.assertContains(self.client.get(reverse("visit_book", args=[self.p2.pk]) + f"?replaces={walk_in.pk}"),
                            link.format(walk_in.pk, self.s2.pk, week))
        # booking returns to the rebook list
        response = self.client.post(reverse("visit_book", args=[self.p1.pk]) + f"?replaces={old.pk}",
                                    {"schedule": self.s.pk, "date": week2.isoformat(), "kind": "appointment"})
        self.assertRedirects(response, reverse("opd_queue") + "?rebook=1")

    def test_rebook_looks_further_and_in_other_departments_when_the_department_is_away(self):
        tomorrow, week5 = self.today + timedelta(days=1), self.today + timedelta(days=35)
        surgery = Department.objects.create(hospital=self.a, name="Surgery")
        closed = Department.objects.create(hospital=self.a, name="Closed", is_active=False)
        s3 = DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc2, department=surgery, weekday=tomorrow.weekday(),
                                           start_time="14:00", end_time="15:00")
        DoctorSchedule.objects.create(hospital=self.a, doctor=self.doc2, department=closed, weekday=tomorrow.weekday(),
                                      start_time="16:00", end_time="17:00")
        b_dept = Department.objects.create(hospital=self.b, name="B Surgery")
        DoctorSchedule.objects.create(hospital=self.b, doctor=self.member("drB", self.b, Role.DOCTOR), department=b_dept,
                                      weekday=tomorrow.weekday(), start_time="14:00", end_time="15:00")
        self.client.force_login(self.rec.user)
        self.book(self.p1, "appointment", date=self.today + timedelta(days=7))
        old = Visit.objects.get(patient=self.p1)
        # Medicine for the next 4 weeks: drA on leave, drA2's sittings full; drA2 has room in week 5
        DoctorLeave.objects.create(hospital=self.a, doctor=self.doc, start_date=self.today, end_date=week5, reason="Hajj")
        Visit.objects.bulk_create(Visit(hospital=self.a, patient=self.p3, schedule=self.s2, date=self.today + timedelta(days=d),
                                        token=t, kind="appointment") for d in range(0, 29, 7) for t in range(1, 5))
        page = self.client.get(reverse("visit_book", args=[self.p1.pk]) + f"?replaces={old.pk}")
        link = "?replaces={}&amp;schedule={}&amp;date={:%Y-%m-%d}&amp;kind=appointment"
        self.assertContains(page, "No sitting in the next 4 weeks has a free appointment slot.")
        self.assertContains(page, "Later in Medicine")
        self.assertContains(page, link.format(old.pk, self.s2.pk, week5))
        self.assertNotContains(page, f"schedule={self.s.pk}&amp;date={week5:%Y-%m-%d}")  # drA is away until then
        self.assertContains(page, "Other departments")
        self.assertContains(page, link.format(old.pk, s3.pk, tomorrow))
        self.assertContains(page, "Surgery · drA2")
        self.assertNotContains(page, "Closed")  # inactive department
        self.assertNotContains(page, "B Surgery")  # another hospital
        # a free sitting in the department hides both fallbacks
        Visit.objects.filter(patient=self.p3, date=self.today + timedelta(days=14)).delete()
        page = self.client.get(reverse("visit_book", args=[self.p1.pk]) + f"?replaces={old.pk}")
        self.assertContains(page, link.format(old.pk, self.s2.pk, self.today + timedelta(days=14)))
        self.assertNotContains(page, "Other departments")
        self.assertNotContains(page, "Later in Medicine")

class ConsultationTests(TestCase):
    setUp = VisitTests.setUp  # same hospitals, doctors, sittings and patients
    member = VisitTests.member

    def visit(self, patient=None, schedule=None, hospital=None, **kw):
        return Visit.objects.create(hospital=hospital or self.a, patient=patient or self.p1, schedule=schedule or self.s,
                                    date=self.today, token=Visit.objects.count() + 1, kind="walk_in", **kw)

    def write(self, visit, based_on="", **fields):
        data = {"complaint": "Fever 3 days", "bp_systolic": 120, "bp_diastolic": 80, "temperature_c": "38.5", "based_on": based_on, **fields}
        return self.client.post(reverse("consultation", args=[visit.pk]), data)

    def test_first_entry_marks_seen_and_correction_appends(self):
        v = self.visit()
        self.client.force_login(self.doc.user)
        self.assertRedirects(self.write(v, diagnosis="Viral fever"), reverse("consultation", args=[v.pk]))
        first = Consultation.objects.get()
        v.refresh_from_db()
        self.assertEqual((v.status, first.diagnosis, first.corrects), ("seen", "Viral fever", None))
        self.assertTrue(AuditEvent.objects.filter(action="opd.consultation.add", object_id=str(first.pk)).exists())
        # correcting needs a reason; the earlier entry is kept, not edited
        self.assertContains(self.write(v, based_on=first.pk, diagnosis="Typhoid"), "Say why")
        self.write(v, based_on=first.pk, diagnosis="Typhoid", correction_reason="Widal positive")
        first_now, second = Consultation.objects.all()
        self.assertEqual((first_now.diagnosis, second.diagnosis, second.corrects), ("Viral fever", "Typhoid", first))
        self.assertTrue(AuditEvent.objects.filter(action="opd.consultation.correct", object_id=str(second.pk)).exists())
        page = self.client.get(reverse("consultation", args=[v.pk]))
        self.assertContains(page, "Superseded")
        self.assertContains(page, "Widal positive")
        self.assertTrue(AuditEvent.objects.filter(action="opd.consultation.view", object_id=str(v.pk)).exists())

    def test_stale_form_and_out_of_range_vitals_rejected(self):
        v = self.visit()
        self.client.force_login(self.doc.user)
        self.write(v)
        first = Consultation.objects.get()
        self.assertContains(self.write(v), "changed while you were writing")  # form opened before the first save
        self.write(v, based_on=first.pk, correction_reason="typo")
        self.assertContains(self.write(v, based_on=first.pk, correction_reason="again"), "changed while you were writing")
        self.assertContains(self.write(v, based_on=Consultation.objects.last().pk, correction_reason="x", spo2=120), "less than or equal to 100")
        self.assertEqual(Consultation.objects.count(), 2)

    def test_append_only_at_model_level(self):
        entry = Consultation.objects.create(hospital=self.a, visit=self.visit(), complaint="Cough")
        entry.complaint = "Changed"
        with self.assertRaises(ValueError):
            entry.save()
        with self.assertRaises(ValueError):
            entry.delete()

    def test_abnormal_vitals_flagged(self):
        normal = Consultation(bp_systolic=139, bp_diastolic=60, pulse=100, temperature_c=Decimal("37.9"), resp_rate=12, spo2=95, weight_kg=150)
        self.assertEqual(normal.vital_flags, {})  # bounds are inclusive; weight is never flagged
        self.assertEqual(Consultation().vital_flags, {})  # nothing recorded, nothing flagged
        sick = Consultation(bp_systolic=85, bp_diastolic=95, pulse=120, temperature_c=Decimal("38.5"), resp_rate=24, spo2=91)
        self.assertEqual(sick.vital_flags, {"bp_systolic": "L", "bp_diastolic": "H", "pulse": "H", "temperature_c": "H", "resp_rate": "H", "spo2": "L"})
        v = self.visit()
        self.client.force_login(self.doc.user)
        self.write(v, temperature_c="36.8")
        self.assertNotContains(self.client.get(reverse("consultation", args=[v.pk])), "Outside the reference range")
        self.write(v, based_on=Consultation.objects.get().pk, pulse=130, correction_reason="Recounted")
        page = self.client.get(reverse("consultation", args=[v.pk]))
        self.assertContains(page, 'pulse 130 <strong class="vflag">H</strong>', html=False)
        self.assertContains(page, "Outside the reference range for adult (no date of birth)")

    def test_vital_ranges_follow_patient_age(self):
        def entry(dob, **vitals):
            self.p1.date_of_birth = dob
            return Consultation(visit=Visit(patient=self.p1, date=date(2026, 10, 5)), **vitals)

        # Normal for a 3-year-old, high/low for an adult; diastolic is not flagged for children
        toddler = entry(date(2023, 6, 1), pulse=120, resp_rate=30, bp_systolic=95, bp_diastolic=50)
        self.assertEqual((toddler.age_months, toddler.vital_flags, toddler.vital_range_label), (40, {}, "age 3 years"))
        adult = entry(None, pulse=120, resp_rate=30, bp_systolic=95, bp_diastolic=50)
        self.assertEqual(adult.vital_flags, {"pulse": "H", "resp_rate": "H", "bp_diastolic": "L"})
        # Newborn: pulse 110 is low, 150 normal; band edges are inclusive and switch on the birthday month
        self.assertEqual(entry(date(2026, 9, 20), pulse=110).vital_flags, {"pulse": "L"})
        self.assertEqual(entry(date(2026, 9, 20), pulse=150, resp_rate=60).vital_flags, {})
        self.assertEqual(entry(date(2026, 9, 20), pulse=150).vital_range_label, "age 0 months")
        self.assertEqual(entry(date(2025, 10, 5), pulse=105).age_months, 12)  # 1st birthday today
        self.assertEqual(entry(date(2025, 10, 6), pulse=105).age_months, 11)  # tomorrow
        self.assertEqual(entry(date(2025, 10, 6), pulse=105).vital_flags, {"pulse": "L"})  # 6-11 months: 110-170
        self.assertEqual(entry(date(2025, 10, 5), pulse=105).vital_flags, {})  # 1 year: 105-150
        # 16 and over use adult ranges; temperature and SpO2 are the same at every age
        self.assertEqual(entry(date(2010, 10, 5), pulse=110).vital_flags, {"pulse": "H"})
        self.assertEqual(entry(date(2010, 10, 6), pulse=110, spo2=93, temperature_c=Decimal("38.2")).vital_flags, {"spo2": "L", "temperature_c": "H"})
        # A date of birth after the visit is a data error: adult ranges, labelled as unknown
        self.assertEqual(entry(date(2027, 1, 1)).vital_range_label, "adult (no date of birth)")

        self.p1.date_of_birth = date(2024, 1, 1)
        self.p1.save()
        v = self.visit()
        self.client.force_login(self.doc.user)
        self.write(v, pulse=130, resp_rate=28, bp_systolic=95, bp_diastolic=55)
        page = self.client.get(reverse("consultation", args=[v.pk]))
        # pulse 130 / RR 28 are normal for a toddler (an adult would get H on both); the fever still flags
        self.assertContains(page, "pulse 130")
        self.assertNotContains(page, "pulse 130 <strong", html=False)
        self.assertNotContains(page, "RR 28 <strong", html=False)
        self.assertContains(page, 'temp 38.5 °C <strong class="vflag">H</strong>', html=False)
        self.assertContains(page, "Outside the reference range for age ")

    def test_roles_and_tenant_scope(self):
        v, other = self.visit(), self.visit(patient=self.p2, schedule=self.s2)
        cancelled = self.visit(patient=self.p3, status="cancelled")
        self.client.force_login(self.doc.user)
        self.assertEqual(self.write(other).status_code, 403)  # another doctor's sitting: read yes, write no
        page = self.client.get(reverse("consultation", args=[other.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "<form method=\"post\">")
        self.assertEqual(self.write(cancelled).status_code, 400)
        nurse = self.member("nurse", self.a, Role.NURSE)
        self.client.force_login(nurse.user)
        self.assertEqual(self.client.get(reverse("consultation", args=[v.pk])).status_code, 200)
        self.assertEqual(self.write(v).status_code, 403)
        self.client.force_login(self.rec.user)
        self.assertEqual(self.client.get(reverse("consultation", args=[v.pk])).status_code, 403)
        b_doc = self.member("drB", self.b, Role.DOCTOR)
        self.client.force_login(b_doc.user)
        self.assertEqual(self.client.get(reverse("consultation", args=[v.pk])).status_code, 404)
        self.assertFalse(Consultation.objects.exists())


class PrescriptionTests(TestCase):
    setUp = VisitTests.setUp
    member = VisitTests.member
    visit = ConsultationTests.visit

    def consulted(self, asked=True, **kw):
        """A visit with a consultation entry; `asked` confirms "no known allergies" so prescribing is not stopped."""
        v = self.visit(**kw)
        Consultation.objects.create(hospital=v.hospital, visit=v, complaint="Fever")
        if asked:
            Patient.objects.filter(pk=v.patient_id).update(nkda_at=timezone.now())
        return v

    def prescribe(self, visit, rows=({"medicine": "Paracetamol", "dose": "500 mg", "frequency": "TDS", "duration_days": 3},)):
        data = {"items-TOTAL_FORMS": 5, "items-INITIAL_FORMS": 0, "items-MIN_NUM_FORMS": 1, "items-MAX_NUM_FORMS": 1000}
        for i, row in enumerate(rows):
            data.update({f"items-{i}-{k}": val for k, val in row.items()})
        return self.client.post(reverse("prescribe", args=[visit.pk]), data)

    def test_write_print_and_cancel(self):
        v = self.consulted()
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.get(reverse("consultation", args=[v.pk])), "Write prescription")
        rows = ({"medicine": "Paracetamol", "dose": "500 mg", "frequency": "TDS", "duration_days": 3, "instructions": "after meals"},
                {"medicine": "ORS", "dose": "1 sachet", "frequency": "SOS", "duration_days": 2})
        self.assertRedirects(self.prescribe(v, rows), reverse("consultation", args=[v.pk]))
        rx = Prescription.objects.get()
        self.assertEqual([i.medicine for i in rx.items.all()], ["Paracetamol", "ORS"])
        self.assertTrue(AuditEvent.objects.filter(action="opd.prescription.add", object_id=str(rx.pk)).exists())
        page = self.client.get(reverse("prescription_print", args=[rx.pk]))
        self.assertContains(page, "Three times daily")
        self.assertContains(page, "after meals")
        self.assertContains(page, "No known allergies (confirmed")
        self.assertTrue(AuditEvent.objects.filter(action="opd.prescription.view", object_id=str(rx.pk)).exists())
        # cancelling needs a reason and happens once
        self.assertEqual(self.client.post(reverse("prescription_cancel", args=[rx.pk]), {"reason": " "}).status_code, 400)
        self.client.post(reverse("prescription_cancel", args=[rx.pk]), {"reason": "Wrong dose"})
        self.assertEqual(self.client.post(reverse("prescription_cancel", args=[rx.pk]), {"reason": "again"}).status_code, 400)
        rx.refresh_from_db()
        self.assertEqual(rx.cancel_reason, "Wrong dose")
        self.assertTrue(AuditEvent.objects.filter(action="opd.prescription.cancel", object_id=str(rx.pk)).exists())
        self.assertContains(self.client.get(reverse("prescription_print", args=[rx.pk])), "Do not dispense")

    def test_allergy_warning_needs_confirmation(self):
        v = self.consulted()
        Allergy.objects.create(hospital=self.a, patient=v.patient, substance="Penicillin")
        self.client.force_login(self.doc.user)
        self.assertContains(self.client.get(reverse("consultation", args=[v.pk])), "Allergies:")
        self.assertRedirects(self.prescribe(v), reverse("consultation", args=[v.pk]))  # Paracetamol: no match
        rows = ({"medicine": "Amoxicillin (penicillin)", "dose": "500 mg", "frequency": "TDS", "duration_days": 5},)
        self.assertContains(self.prescribe(v, rows), "Allergy warning")
        self.assertEqual(Prescription.objects.count(), 1)
        self.assertFalse(AuditEvent.objects.filter(action="opd.prescription.allergy_override").exists())
        data = {"items-TOTAL_FORMS": 5, "items-INITIAL_FORMS": 0, "items-MIN_NUM_FORMS": 1, "items-MAX_NUM_FORMS": 1000,
                "confirm_allergy": "1", **{f"items-0-{k}": val for k, val in rows[0].items()}}
        self.assertRedirects(self.client.post(reverse("prescribe", args=[v.pk]), data), reverse("consultation", args=[v.pk]))
        rx = Prescription.objects.last()
        self.assertTrue(AuditEvent.objects.filter(action="opd.prescription.allergy_override", object_id=str(rx.pk)).exists())
        self.assertContains(self.client.get(reverse("prescription_print", args=[rx.pk])),
                            '<p role="alert" style="color:#b00020"><strong>Allergies: Penicillin</strong> <small>(when written)</small></p>')
        # the slip is frozen: a reprint after the allergy list changes still shows what the doctor saw
        Allergy.objects.filter(patient=v.patient).update(removed_at=timezone.now())
        Allergy.objects.create(hospital=self.a, patient=v.patient, substance="Sulfa")
        reprint = self.client.get(reverse("prescription_print", args=[rx.pk]))
        self.assertContains(reprint, "Allergies: Penicillin")
        self.assertNotContains(reprint, "Sulfa")
        # a prescription written before the field existed falls back to the live banner
        Prescription.objects.filter(pk=rx.pk).update(allergy_status="")
        self.assertContains(self.client.get(reverse("prescription_print", args=[rx.pk])), "<strong>Allergies:</strong> Sulfa")

    def test_unrecorded_allergy_status_needs_confirmation(self):
        v = self.consulted(asked=False)
        self.client.force_login(self.doc.user)
        page = self.prescribe(v)
        self.assertContains(page, "<strong>Allergy status not recorded.</strong>")
        self.assertContains(page, reverse("patient_detail", args=[v.patient.pk]))
        self.assertFalse(Prescription.objects.exists())
        data = {"items-TOTAL_FORMS": 5, "items-INITIAL_FORMS": 0, "items-MIN_NUM_FORMS": 1, "items-MAX_NUM_FORMS": 1000,
                "confirm_allergy": "1", "items-0-medicine": "Paracetamol", "items-0-dose": "500 mg",
                "items-0-frequency": "TDS", "items-0-duration_days": 3}
        self.assertRedirects(self.client.post(reverse("prescribe", args=[v.pk]), data), reverse("consultation", args=[v.pk]))
        rx = Prescription.objects.get()
        self.assertEqual(list(AuditEvent.objects.filter(action__startswith="opd.prescription.allergy").values_list("action", "object_id")),
                         [("opd.prescription.allergy_unrecorded", str(rx.pk))])
        # once the doctor records "no known allergies", the next prescription goes straight through and is not flagged
        self.client.post(reverse("allergy_none", args=[v.patient.pk]))
        self.assertRedirects(self.prescribe(v), reverse("consultation", args=[v.pk]))
        self.assertEqual(AuditEvent.objects.filter(action="opd.prescription.allergy_unrecorded").count(), 1)

    def test_record_nkda_from_prescribing_notice(self):
        v = self.consulted(asked=False)
        self.client.force_login(self.doc.user)
        self.assertContains(self.prescribe(v), 'name="record_nkda"')
        data = {"items-TOTAL_FORMS": 5, "items-INITIAL_FORMS": 0, "items-MIN_NUM_FORMS": 1, "items-MAX_NUM_FORMS": 1000,
                "record_nkda": "1", "items-0-medicine": "Paracetamol", "items-0-dose": "500 mg",
                "items-0-frequency": "TDS", "items-0-duration_days": 3}
        # one submit records "no known allergies" and saves the prescription, with no override event
        self.assertRedirects(self.client.post(reverse("prescribe", args=[v.pk]), data), reverse("consultation", args=[v.pk]))
        self.assertEqual(Prescription.objects.get().items.get().medicine, "Paracetamol")
        v.patient.refresh_from_db()
        self.assertEqual((v.patient.nkda_by, v.patient.allergy_status_unrecorded), (self.doc.user, False))
        self.assertEqual(AuditEvent.objects.filter(action="patient.allergy.none", object_id=str(v.patient.pk)).count(), 1)
        self.assertFalse(AuditEvent.objects.filter(action="opd.prescription.allergy_unrecorded").exists())

    def test_old_nkda_is_asked_again_after_the_recheck_period(self):
        v = self.consulted(asked=False)
        Patient.objects.filter(pk=v.patient_id).update(nkda_at=timezone.now() - timedelta(days=400), nkda_by=self.doc.user)
        self.client.force_login(self.doc.user)
        # the banner and the notice ask again; nothing is saved without an answer
        self.assertContains(self.client.get(reverse("consultation", args=[v.pk])), "Allergy status not confirmed in the last 12 months")
        page = self.prescribe(v)
        self.assertContains(page, "<strong>Allergy status not confirmed in the last 12 months.</strong>")
        self.assertContains(page, 'name="record_nkda"')
        self.assertFalse(Prescription.objects.exists())
        # an override freezes the stale state onto the prescription and is audited
        data = {"items-TOTAL_FORMS": 5, "items-INITIAL_FORMS": 0, "items-MIN_NUM_FORMS": 1, "items-MAX_NUM_FORMS": 1000,
                "items-0-medicine": "Paracetamol", "items-0-dose": "500 mg", "items-0-frequency": "TDS", "items-0-duration_days": 3}
        self.client.post(reverse("prescribe", args=[v.pk]), {**data, "confirm_allergy": "1"})
        self.assertTrue(Prescription.objects.get().allergy_status.startswith(
            'Allergy status not confirmed in the last 12 months ("no known allergies" last confirmed'))
        self.assertEqual(AuditEvent.objects.filter(action="opd.prescription.allergy_unrecorded").count(), 1)
        # a longer period accepts the old confirmation; 0 switches re-asking off
        for months in (24, 0):
            Hospital.objects.filter(pk=v.hospital_id).update(allergy_recheck_months=months)
            self.assertRedirects(self.prescribe(v), reverse("consultation", args=[v.pk]))
        self.assertEqual(AuditEvent.objects.filter(action="opd.prescription.allergy_unrecorded").count(), 1)
        self.assertTrue(Prescription.objects.latest("pk").allergy_status.startswith("No known allergies (confirmed"))
        nkda = self.client.get(reverse("prescription_print", args=[Prescription.objects.latest("pk").pk]))
        self.assertContains(nkda, "<p><strong>No known allergies (confirmed")
        stale = self.client.get(reverse("prescription_print", args=[Prescription.objects.earliest("pk").pk]))
        self.assertContains(stale, '<p role="alert" style="color:#8a5a00"><strong>Allergy status not confirmed in the last 12 months')
        # asking again from the notice records a fresh confirmation
        Hospital.objects.filter(pk=v.hospital_id).update(allergy_recheck_months=12)
        self.assertRedirects(self.client.post(reverse("prescribe", args=[v.pk]), {**data, "record_nkda": "1"}),
                             reverse("consultation", args=[v.pk]))
        self.assertGreater(Patient.objects.get(pk=v.patient_id).nkda_at, timezone.now() - timedelta(minutes=1))

    def test_validation(self):
        v = self.consulted()
        self.client.force_login(self.doc.user)
        self.assertContains(self.prescribe(v, rows=()), "Please submit at least 1 form")
        self.assertContains(self.prescribe(v, rows=({"medicine": "Amoxicillin", "frequency": "XX", "duration_days": 0},)), "This field is required")
        self.assertFalse(Prescription.objects.exists())
        # needs a consultation first; not on a cancelled visit
        self.assertEqual(self.prescribe(self.visit(patient=self.p2)).status_code, 400)
        self.assertEqual(self.prescribe(self.consulted(patient=self.p3, status="cancelled")).status_code, 400)
        self.assertFalse(Prescription.objects.exists())

    def test_frozen_at_model_level(self):
        rx = Prescription.objects.create(hospital=self.a, visit=self.consulted())
        item = PrescriptionItem.objects.create(prescription=rx, medicine="X", dose="1", frequency="OD", duration_days=1)
        with self.assertRaises(ValueError):
            rx.save()
        with self.assertRaises(ValueError):
            rx.save(update_fields=["visit"])
        with self.assertRaises(ValueError):
            rx.delete()
        with self.assertRaises(ValueError):
            item.save()
        with self.assertRaises(ValueError):
            item.delete()
        rx.cancel_reason = "ok"
        rx.save(update_fields=["cancel_reason"])  # the cancellation fields are the one allowed change

    def test_roles_and_tenant_scope(self):
        v, other = self.consulted(), self.consulted(patient=self.p2, schedule=self.s2)
        self.client.force_login(self.doc.user)
        self.assertEqual(self.prescribe(other).status_code, 403)  # another doctor's visit
        self.prescribe(v)
        rx = Prescription.objects.get()
        nurse = self.member("nurse", self.a, Role.NURSE)
        self.client.force_login(nurse.user)
        self.assertEqual(self.client.get(reverse("prescription_print", args=[rx.pk])).status_code, 200)
        self.assertEqual(self.prescribe(v).status_code, 403)
        self.assertEqual(self.client.post(reverse("prescription_cancel", args=[rx.pk]), {"reason": "x"}).status_code, 403)
        self.client.force_login(self.rec.user)
        self.assertEqual(self.client.get(reverse("prescription_print", args=[rx.pk])).status_code, 403)
        b_doc = self.member("drB", self.b, Role.DOCTOR)
        self.client.force_login(b_doc.user)
        self.assertEqual(self.client.get(reverse("prescription_print", args=[rx.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("prescription_cancel", args=[rx.pk]), {"reason": "x"}).status_code, 404)
        self.assertEqual(Prescription.objects.count(), 1)
