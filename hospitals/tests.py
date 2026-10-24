import json
import os
import re
from datetime import timedelta
from importlib import import_module
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from patients.models import Patient

from .middleware import CurrentHospitalMiddleware, set_db_hospital
from .models import AuditEvent, Hospital, Membership
from .views import PATIENT_LINKS

rls_migration = import_module("hospitals.migrations.0003_row_level_security")

User = get_user_model()
Role = Membership.Role


class StaffManagementTests(TestCase):
    def setUp(self):
        self.a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        self.b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        self.admin = self.member("boss", self.a, Role.ADMIN)
        self.rec = self.member("rec", self.a, Role.RECEPTIONIST)
        self.b_staff = Membership.objects.get(user=self.member("bee", self.b, Role.NURSE))

    def member(self, username, hospital, role):
        user = User.objects.create_user(username, password="pw-Long-enough-1")
        Membership.objects.create(user=user, hospital=hospital, role=role)
        return user

    def test_only_admin_can_manage_staff(self):
        self.client.force_login(self.rec)
        self.assertEqual(self.client.get(reverse("staff_list")).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("staff_list"))
        self.assertContains(response, "rec")
        self.assertNotContains(response, "bee")

    def test_adding_new_username_creates_account_with_one_time_password(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("staff_list"), {"username": "newdoc", "role": Role.DOCTOR})
        membership = Membership.objects.get(user__username="newdoc", hospital=self.a)
        self.assertEqual(membership.role, Role.DOCTOR)
        password = response.context["temp_password"]
        self.assertTrue(membership.user.check_password(password))
        self.assertTrue(AuditEvent.objects.filter(action="staff.add", object_id=str(membership.pk)).exists())
        # existing user from another hospital joins without a new password; repeat add is rejected
        self.assertIsNone(self.client.post(reverse("staff_list"), {"username": "bee", "role": Role.NURSE}).context["temp_password"])
        self.assertTrue(Membership.objects.filter(user__username="bee", hospital=self.a).exists())
        self.assertContains(self.client.post(reverse("staff_list"), {"username": "bee", "role": Role.DOCTOR}), "Already on staff")

    def test_change_role_and_deactivate(self):
        self.client.force_login(self.admin)
        m = Membership.objects.get(user=self.rec)
        self.client.post(reverse("staff_update", args=[m.pk]), {"role": Role.BILLING, "is_active": "on"})
        m.refresh_from_db()
        self.assertEqual((m.role, m.is_active), (Role.BILLING, True))
        self.client.post(reverse("staff_update", args=[m.pk]), {"role": Role.BILLING})
        m.refresh_from_db()
        self.assertFalse(m.is_active)
        self.assertEqual(AuditEvent.objects.filter(action="staff.update").count(), 2)
        self.client.force_login(self.rec)
        self.assertRedirects(self.client.get(reverse("patient_list")), reverse("choose_hospital"))

    def test_cannot_edit_self_or_other_hospitals_staff(self):
        self.client.force_login(self.admin)
        own = Membership.objects.get(user=self.admin)
        self.assertEqual(self.client.post(reverse("staff_update", args=[own.pk]), {"role": Role.NURSE}).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("staff_update", args=[self.b_staff.pk]), {"role": Role.ADMIN}).status_code, 404
        )
        own.refresh_from_db()
        self.b_staff.refresh_from_db()
        self.assertEqual((own.role, self.b_staff.role), (Role.ADMIN, Role.NURSE))

    def test_audit_log_is_admin_only_tenant_scoped_filtered_and_audited(self):
        p = Patient.objects.create(hospital=self.a, mrn="A-000001", full_name="Ali", sex="M")
        other = Patient.objects.create(hospital=self.a, mrn="A-000002", full_name="Sara", sex="F")
        b_p = Patient.objects.create(hospital=self.b, mrn="B-000001", full_name="Bea", sex="F")
        event = lambda h, user, action, obj: AuditEvent.objects.create(
            hospital=h, actor=user, action=action, object_type=obj._meta.label_lower, object_id=str(obj.pk))
        event(self.a, self.rec, "patient.view", p)
        event(self.a, self.admin, "patient.list", p)
        event(self.a, self.rec, "patient.view", other)
        event(self.b, self.b_staff.user, "patient.view", b_p)
        url = reverse("audit_log")

        self.client.force_login(self.rec)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        rows = lambda **q: [(e.actor.username if e.actor else None, e.action, e.object_id)
                            for e in self.client.get(url, q).context["page"]]
        # Another hospital's event never shows; opening the page is itself logged
        self.assertNotIn(("bee", "patient.view", str(b_p.pk)), rows())
        self.assertEqual(AuditEvent.objects.filter(hospital=self.a, action="audit.view", actor=self.admin).count(), 1)
        self.assertEqual(rows(mrn="a-000001"), [("boss", "patient.list", str(p.pk)), ("rec", "patient.view", str(p.pk))])
        self.assertEqual(rows(mrn="B-000001"), [])  # another hospital's MRN finds nothing
        self.assertEqual(rows(user="rec", action="patient."), [("rec", "patient.view", str(other.pk)),
                                                               ("rec", "patient.view", str(p.pk))])
        today = timezone.localdate()
        self.assertEqual(len(rows(action="patient.", **{"from": str(today), "to": str(today)})), 3)
        self.assertEqual(rows(**{"from": str(today + timedelta(days=1))}), [])
        self.assertEqual(self.client.get(url, {"to": "2026-13-01"}).status_code, 400)
        self.assertContains(self.client.get(url, {"user": "rec"}), "patient.view")

    def test_mrn_filter_traces_records_linked_to_the_patient(self):
        from billing.models import Charge, Payment
        from lab.models import LabOrder, LabOrderItem, LabTest
        from opd.models import Department, DoctorSchedule, Prescription, PrescriptionItem, Visit
        from patients.models import Allergy

        doc = Membership.objects.get(user=self.member("doc", self.a, Role.DOCTOR))
        sitting = DoctorSchedule.objects.create(
            hospital=self.a, doctor=doc, department=Department.objects.create(hospital=self.a, name="Medicine"),
            weekday=timezone.localdate().weekday(), start_time="09:00", end_time="12:00")

        def records(mrn):
            p = Patient.objects.create(hospital=self.a, mrn=mrn, full_name=mrn, sex="F")
            visit = Visit.objects.create(hospital=self.a, patient=p, schedule=sitting, date=timezone.localdate(),
                                         token=Visit.objects.count() + 1, kind="walk_in")
            rx = Prescription.objects.create(hospital=self.a, visit=visit)
            order = LabOrder.objects.create(hospital=self.a, patient=p, visit=visit)
            return [
                Allergy.objects.create(hospital=self.a, patient=p, substance="Penicillin"), visit, rx,
                PrescriptionItem.objects.create(prescription=rx, medicine="Amoxil", dose="1", frequency="BD", duration_days=5),
                order, LabOrderItem.objects.create(order=order, test=LabTest.objects.get_or_create(
                    hospital=self.a, code="HB", defaults={"name": "Hb", "sample": "blood"})[0]),
                Charge.objects.create(hospital=self.a, patient=p, visit=visit, source="service", description="ECG",
                                      quantity=1, unit_price=500),
                Payment.objects.create(hospital=self.a, number=Payment.objects.count() + 1, patient=p, visit=visit,
                                       kind="payment", method="cash", amount=500),
            ]

        mine, theirs = records("A-000001"), records("A-000002")
        for obj in mine + theirs:
            AuditEvent.objects.create(hospital=self.a, actor=self.admin, action="x.view",
                                      object_type=obj._meta.label_lower, object_id=str(obj.pk))
        self.client.force_login(self.admin)
        found = {(e.object_type, e.object_id) for e in self.client.get(reverse("audit_log"), {"mrn": "A-000001"}).context["page"]}
        self.assertEqual(found, {(o._meta.label_lower, str(o.pk)) for o in mine})

        # Every model with a direct patient FK is traced (deeper chains are listed by hand)
        direct = {m._meta.label_lower for m in apps.get_models()
                  if any(f.name == "patient" and f.is_relation for f in m._meta.fields)}
        self.assertLessEqual(direct, set(PATIENT_LINKS))


class OnboardHospitalTests(TestCase):
    def onboard(self, *args):
        out = StringIO()
        call_command("onboard_hospital", *args, stdout=out)
        return out.getvalue()

    def test_creates_hospital_admin_and_audit_then_admin_can_work(self):
        output = self.onboard("City General", "cgh", "cityadmin")
        hospital = Hospital.objects.get(mrn_prefix="CGH")
        membership = Membership.objects.get(hospital=hospital)
        self.assertEqual((membership.user.username, membership.role, hospital.currency), ("cityadmin", Role.ADMIN, "PKR"))
        password = re.search(r"shown once\): (\S+)", output).group(1)
        self.assertTrue(membership.user.check_password(password))
        self.assertTrue(AuditEvent.objects.filter(hospital=hospital, action="hospital.onboard", actor=None).exists())
        self.assertTrue(self.client.login(username="cityadmin", password=password))
        self.assertEqual(self.client.get(reverse("staff_list")).status_code, 200)

    def test_existing_user_keeps_password_and_bad_input_creates_nothing(self):
        self.onboard("City General", "CGH", "cityadmin")
        output = self.onboard("Second Site", "SS", "cityadmin", "--currency", "usd")
        self.assertIn("password unchanged", output)
        self.assertEqual(Membership.objects.filter(user__username="cityadmin", role=Role.ADMIN).count(), 2)
        self.assertEqual(Hospital.objects.get(mrn_prefix="SS").currency, "USD")
        for args in [("Dup", "CGH", "x"), ("Bad", "A-1", "x"), ("Bad", "OK", "no spaces")]:
            with self.assertRaises(CommandError):
                self.onboard(*args)
        self.assertEqual(Hospital.objects.count(), 2)
        self.assertFalse(User.objects.filter(username="x").exists())


class ExportHospitalTests(TestCase):
    def test_exports_one_hospital_only_without_passwords_and_never_overwrites(self):
        from opd.models import Department, DoctorSchedule, Prescription, PrescriptionItem, Visit

        a, b = Hospital.objects.create(name="Alpha", mrn_prefix="A"), Hospital.objects.create(name="Beta", mrn_prefix="B")
        for hospital in (a, b):  # the same chain in both, down to a child table with no hospital column
            doctor = Membership.objects.create(user=User.objects.create_user(f"dr{hospital.mrn_prefix}", password="pw-Long-enough-1"),
                                               hospital=hospital, role=Role.DOCTOR)
            schedule = DoctorSchedule.objects.create(hospital=hospital, doctor=doctor, weekday=0, start_time="09:00", end_time="10:00",
                                                     department=Department.objects.create(hospital=hospital, name="Medicine"))
            patient = Patient.objects.create(hospital=hospital, mrn=f"{hospital.mrn_prefix}-1", full_name=f"Pat {hospital.mrn_prefix}", sex="F")
            visit = Visit.objects.create(hospital=hospital, patient=patient, schedule=schedule, date=timezone.localdate(), token=1, kind="walk_in")
            PrescriptionItem.objects.create(prescription=Prescription.objects.create(hospital=hospital, visit=visit),
                                            medicine=f"{hospital.mrn_prefix}-med", dose="1 tab", frequency="OD", duration_days=3)

        with TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alpha.json")
            out = StringIO()
            call_command("export_hospital", "a", path, stdout=out)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            rows = json.loads(text)
            self.assertEqual(len(list(serializers.deserialize("json", text))), len(rows))  # loadable Django fixture format
            with self.assertRaises(CommandError):  # never overwrites
                call_command("export_hospital", "A", path, stdout=StringIO())
            self.assertEqual(os.path.getsize(path), len(text.encode()))
        with self.assertRaises(CommandError):
            call_command("export_hospital", "ZZ", os.path.join(tmp, "none.json"), stdout=StringIO())

        by_model = {}
        for row in rows:
            by_model.setdefault(row["model"], []).append(row)
        self.assertEqual([r["pk"] for r in by_model["hospitals.hospital"]], [a.pk])
        self.assertEqual([r["fields"]["username"] for r in by_model["auth.user"]], ["drA"])
        self.assertNotIn("password", by_model["auth.user"][0]["fields"])
        self.assertEqual([r["fields"]["full_name"] for r in by_model["patients.patient"]], ["Pat A"])
        self.assertEqual([r["fields"]["medicine"] for r in by_model["opd.prescriptionitem"]], ["A-med"])
        self.assertTrue(all(r["fields"]["hospital"] == a.pk for r in rows if "hospital" in r["fields"]))
        self.assertIn("opd.prescriptionitem: 1", out.getvalue())
        self.assertTrue(AuditEvent.objects.filter(hospital=a, action="hospital.export", actor=None).exists())
        self.assertFalse(AuditEvent.objects.filter(hospital=b, action="hospital.export").exists())


class ArchiveAuditLogTests(TestCase):
    def test_archives_old_events_to_a_loadable_file_then_deletes_them(self):
        import gzip

        a, b = Hospital.objects.create(name="Alpha", mrn_prefix="A"), Hospital.objects.create(name="Beta", mrn_prefix="B")
        old_a = AuditEvent.objects.create(hospital=a, action="patient.view", object_type="patients.patient", object_id="1")
        old_b = AuditEvent.objects.create(hospital=b, action="patient.view", object_type="patients.patient", object_id="2")
        recent = AuditEvent.objects.create(hospital=a, action="patient.view", object_type="patients.patient", object_id="3")
        AuditEvent.objects.filter(pk__in=[old_a.pk, old_b.pk]).update(at=timezone.now() - timedelta(days=800))
        AuditEvent.objects.filter(pk=recent.pk).update(at=timezone.now() - timedelta(days=700))

        with TemporaryDirectory() as tmp:
            with self.assertRaises(CommandError):  # a typo cannot wipe the recent log
                call_command("archive_audit_log", os.path.join(tmp, "x.jsonl.gz"), "--days", "30", stdout=StringIO())
            path = os.path.join(tmp, "audit.jsonl.gz")
            out = StringIO()
            call_command("archive_audit_log", path, stdout=out)  # default AUDIT_RETENTION_DAYS = 730
            with gzip.open(path, "rt", encoding="utf-8") as f:
                text = f.read()
            archived = [obj.object for obj in serializers.deserialize("jsonl", text)]
            self.assertEqual(sorted(e.pk for e in archived), sorted([old_a.pk, old_b.pk]))
            self.assertIn("Archived 2 audit events", out.getvalue())
            self.assertIn("  A: 1", out.getvalue())

            self.assertFalse(AuditEvent.objects.filter(pk__in=[old_a.pk, old_b.pk]).exists())
            self.assertTrue(AuditEvent.objects.filter(pk=recent.pk).exists())
            self.assertEqual(AuditEvent.objects.filter(action="audit.archive", actor=None).count(), 2)  # one per hospital

            AuditEvent.objects.filter(pk=recent.pk).update(at=timezone.now() - timedelta(days=800))
            with self.assertRaises(CommandError):  # never overwrites
                call_command("archive_audit_log", path, stdout=StringIO())
            self.assertTrue(AuditEvent.objects.filter(pk=recent.pk).exists())  # refused run deletes nothing
            with gzip.open(path, "rt", encoding="utf-8") as f:
                self.assertEqual(f.read(), text)

            out = StringIO()
            call_command("archive_audit_log", os.path.join(tmp, "none.jsonl.gz"), "--days", "1000", stdout=out)
            self.assertIn("nothing archived", out.getvalue())
            self.assertFalse(os.path.exists(os.path.join(tmp, "none.jsonl.gz")))

            call_command("loaddata", path, stdout=StringIO())  # the archive restores with loaddata
            self.assertTrue(AuditEvent.objects.filter(pk=old_a.pk).exists())


class AuditRetentionPageTests(TestCase):
    def test_superuser_archives_from_the_web_and_downloads_the_file(self):
        import gzip

        a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        admin = User.objects.create_user("adm", password="pw-Long-enough-1")
        Membership.objects.create(user=admin, hospital=a, role=Role.ADMIN)
        op = User.objects.create_superuser("op", password="pw-Long-enough-1")
        old = AuditEvent.objects.create(hospital=a, action="patient.view", object_type="patients.patient", object_id="1")
        AuditEvent.objects.filter(pk=old.pk).update(at=timezone.now() - timedelta(days=800))
        AuditEvent.objects.create(hospital=a, action="patient.view", object_type="patients.patient", object_id="2")
        url = reverse("audit_retention")

        self.assertEqual(self.client.get(url).status_code, 302)  # anonymous → login
        self.client.force_login(admin)  # a hospital admin is not a platform operator
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(pk=old.pk).exists())
        self.assertNotContains(self.client.get(reverse("audit_log")), "Audit retention")

        self.client.force_login(op)
        with TemporaryDirectory() as tmp, self.settings(AUDIT_ARCHIVE_DIR=Path(tmp) / "archives"):
            page = self.client.get(url)
            self.assertContains(page, "No archives yet.")
            self.assertContains(page, "Archive 1 event")
            self.assertEqual(page.context["due"], 1)
            self.assertEqual(page.context["online"], 3)  # + the admin's audit.view above

            page = self.client.post(url, follow=True)
            self.assertContains(page, "Archived 1 audit events to audit-")
            self.assertFalse(AuditEvent.objects.filter(pk=old.pk).exists())
            self.assertTrue(AuditEvent.objects.filter(hospital=a, action="audit.archive", actor=op).exists())
            name = page.context["files"][0]["name"]
            self.assertContains(page, "Archive 0 events")

            response = self.client.get(reverse("audit_archive_download", args=[name]))
            self.assertEqual(response["Content-Type"], "application/gzip")
            self.assertIn(f'filename="{name}"', response["Content-Disposition"])
            rows = [o.object for o in serializers.deserialize("jsonl", gzip.decompress(b"".join(response.streaming_content)).decode())]
            self.assertEqual([e.pk for e in rows], [old.pk])

            self.assertContains(self.client.post(url, follow=True), "Nothing was due")
            self.assertEqual(len(list((Path(tmp) / "archives").iterdir())), 1)
            self.assertEqual(self.client.get(reverse("audit_archive_download", args=["settings.py"])).status_code, 404)
            self.assertEqual(self.client.get(reverse("audit_archive_download", args=["audit-1.jsonl.gz"])).status_code, 404)
            self.client.force_login(admin)
            self.assertEqual(self.client.get(reverse("audit_archive_download", args=[name])).status_code, 403)


class RowLevelSecurityTests(TestCase):
    def test_every_tenant_table_has_a_policy(self):
        tenant_tables = {
            m._meta.db_table for m in apps.get_models()
            if m is not Membership and any(f.name == "hospital" and f.is_relation for f in m._meta.fields)
        }
        covered = [*rls_migration.TENANT_TABLES, *(table for name in ("0004_rls_medication", "0005_rls_doctor_leave", "0006_rls_service", "0007_rls_allergy")
                                                    for table in import_module(f"hospitals.migrations.{name}").TENANT_TABLES)]
        self.assertEqual(tenant_tables, set(covered))
        self.assertEqual(len(covered), len(tenant_tables))  # no table given the policy twice

    @skipUnless(connection.vendor == "postgresql", "row-level security is PostgreSQL only")
    def test_policy_hides_and_rejects_other_hospitals_rows(self):
        a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        b = Hospital.objects.create(name="Beta", mrn_prefix="B")
        pa = Patient.objects.create(hospital=a, mrn="A-1", full_name="Pat A", sex="F")
        Patient.objects.create(hospital=b, mrn="B-1", full_name="Pat B", sex="M")
        with connection.cursor() as cursor:
            # The CI database user is a superuser, which bypasses RLS: probe as a plain role.
            cursor.execute("CREATE ROLE rls_probe NOLOGIN")
            cursor.execute("GRANT SELECT, UPDATE ON patients_patient TO rls_probe")
            cursor.execute("SET LOCAL ROLE rls_probe")
            try:
                set_db_hospital(a.pk)
                # No hospital filter, as in a view that forgot one.
                self.assertEqual(list(Patient.objects.values_list("mrn", flat=True)), ["A-1"])
                self.assertEqual(Patient.objects.filter(hospital=b).update(full_name="x"), 0)
                with self.assertRaises(DatabaseError), transaction.atomic():
                    Patient.objects.filter(pk=pa.pk).update(hospital=b)
                set_db_hospital("")
                self.assertEqual(Patient.objects.count(), 2)
            finally:
                set_db_hospital("")
                cursor.execute("RESET ROLE")

    @skipUnless(connection.vendor == "postgresql", "row-level security is PostgreSQL only")
    def test_middleware_scopes_the_request_and_clears_after(self):
        a = Hospital.objects.create(name="Alpha", mrn_prefix="A")
        user = User.objects.create_user("nurse", password="pw-Long-enough-1")
        Membership.objects.create(user=user, hospital=a, role=Role.NURSE)

        def current_setting():
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('app.hospital_id', true)")
                return cursor.fetchone()[0]

        request = RequestFactory().get("/")
        request.user, request.session = user, {}
        seen = CurrentHospitalMiddleware(lambda r: current_setting())(request)
        self.assertEqual(seen, str(a.pk))
        self.assertEqual(current_setting(), "")
