"""Load check (V1_PLAN phase 3): fill a scratch database with one large hospital and time the busiest pages.

Never run against a database with real patients. Use an empty PostgreSQL database, e.g.:

    docker run -d --name loadpg -e POSTGRES_PASSWORD=pg -p 55432:5432 postgres:16
    export DB_ENGINE=django.db.backends.postgresql DB_NAME=postgres DB_USER=postgres DB_PASSWORD=pg DB_HOST=localhost DB_PORT=55432
    python manage.py migrate
    python scripts/load_check.py --patients 100000 --audit 1000000

Prints each page's time and query count; a page over the budget (1 s) is marked SLOW.
"""
import argparse
import os
import random
import sys
import time
from datetime import datetime, timedelta
from datetime import time as clock
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_2FA_ROLES", "")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "testserver,localhost")
os.environ.setdefault("DJANGO_LOG_LEVEL", "ERROR")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection, reset_queries  # noqa: E402
from django.test import Client  # noqa: E402
from django.utils import timezone  # noqa: E402

from billing.models import Charge, Payment  # noqa: E402
from hospitals.models import AuditEvent, Hospital, Membership  # noqa: E402
from ipd.models import Admission, Bed, Room, Ward  # noqa: E402
from lab.models import LabOrder, LabOrderItem, LabTest  # noqa: E402
from opd.models import Department, DoctorSchedule, Visit  # noqa: E402
from patients.models import Patient  # noqa: E402

BUDGET = 1.0
BATCH = 5000


def bulk(model, rows):
    for i in range(0, len(rows), BATCH):
        model.objects.bulk_create(rows[i:i + BATCH])


def build(prefix, n_patients, n_audit, rng):
    User = get_user_model()
    hospital = Hospital.objects.create(name="Load Hospital", mrn_prefix=prefix)
    staff = {role: Membership.objects.create(user=User.objects.create_user(f"{prefix.lower()}-{role}"), hospital=hospital, role=role)
             for role in Membership.Role.values}
    doctors = [staff["doctor"]] + [Membership.objects.create(user=User.objects.create_user(f"{prefix.lower()}-doc{i}"), hospital=hospital,
                                                             role="doctor") for i in range(9)]
    depts = [Department.objects.create(hospital=hospital, name=f"Dept {i}", consultation_fee=Decimal("1500")) for i in range(5)]
    schedules = [DoctorSchedule.objects.create(hospital=hospital, doctor=doctors[(d * 2 + w) % 10], department=depts[d], weekday=w,
                                               start_time=clock(0), end_time=clock(23, 59)) for d in range(5) for w in range(7)]
    beds = []
    for w in range(5):
        ward = Ward.objects.create(hospital=hospital, name=f"Ward {w}", bed_day_rate=Decimal("3000"))
        for r in range(10):
            room = Room.objects.create(hospital=hospital, ward=ward, name=f"{w}-{r}")
            beds += [Bed.objects.create(hospital=hospital, room=room, label=f"{w}-{r}-{b}") for b in range(4)]
    test = LabTest.objects.create(hospital=hospital, code="HB", name="Haemoglobin", sample="blood", price=Decimal("400"))

    t0 = time.monotonic()
    first = ["Muhammad", "Ahmed", "Ali", "Ayesha", "Fatima", "Sana", "Bilal", "Zainab", "Usman", "Hira"]
    last = ["Khan", "Ahmed", "Hussain", "Malik", "Shah", "Butt", "Raza", "Iqbal"]
    bulk(Patient, [Patient(hospital=hospital, mrn=f"{prefix}-{i:06d}", full_name=f"{rng.choice(first)} {rng.choice(last)} {i}",
                           sex=rng.choice("MF"), phone=f"03{i:09d}") for i in range(1, n_patients + 1)])
    hospital.next_mrn = n_patients + 1
    hospital.save(update_fields=["next_mrn"])
    patient_ids = list(Patient.objects.filter(hospital=hospital).values_list("pk", flat=True))
    print(f"patients: {n_patients} in {time.monotonic() - t0:.0f}s")

    t0 = time.monotonic()
    today = timezone.localdate()
    visits, tokens = [], {}
    for i in range(n_patients * 2):  # two visits per patient over the last year
        day = today - timedelta(days=rng.randint(0, 364))
        schedule = schedules[rng.randrange(len(schedules))]
        key = (schedule.pk, day)
        tokens[key] = tokens.get(key, 0) + 1
        visits.append(Visit(hospital=hospital, patient_id=rng.choice(patient_ids), schedule=schedule, date=day, token=tokens[key],
                            kind="walk_in", status="seen" if day < today else "waiting"))
    bulk(Visit, visits)
    visit_rows = list(Visit.objects.filter(hospital=hospital).values_list("pk", "patient_id"))
    bulk(Charge, [Charge(hospital=hospital, patient_id=p, visit_id=v, source="consultation", description="Consultation",
                         quantity=1, unit_price=Decimal("1500")) for v, p in visit_rows])
    bulk(Payment, [Payment(hospital=hospital, number=i + 1, patient_id=p, visit_id=v, kind="payment", method="cash", amount=Decimal("1500"))
                   for i, (v, p) in enumerate(visit_rows[: len(visit_rows) // 2])])
    if connection.vendor == "postgresql":  # timestamps are auto_now_add: move charges and payments to their visit's day
        with connection.cursor() as cursor:
            for table, column in ((Charge._meta.db_table, "created_at"), (Payment._meta.db_table, "received_at")):
                cursor.execute(f"UPDATE {table} t SET {column} = v.date + time '10:00' FROM {Visit._meta.db_table} v "
                               f"WHERE t.visit_id = v.id AND t.hospital_id = %s", [hospital.pk])
    print(f"visits, charges, payments: {len(visit_rows)} each in {time.monotonic() - t0:.0f}s")

    t0 = time.monotonic()
    now = timezone.now()
    stays = []
    for i in range(min(5000, n_patients)):  # past stays, plus one open stay in most beds
        admitted = now - timedelta(days=rng.randint(5, 360))
        stays.append(Admission(hospital=hospital, patient_id=patient_ids[i], bed=beds[i % len(beds)], doctor=doctors[i % 10],
                               reason="Load", admitted_at=admitted, discharged_at=admitted + timedelta(days=rng.randint(1, 4)),
                               outcome="recovered"))
    bulk(Admission, stays)
    Admission.objects.bulk_update(  # admitted_at is auto_now_add: put the past stays back in the past
        [Admission(pk=s.pk, admitted_at=s.discharged_at - timedelta(days=2)) for s in stays if s.pk], ["admitted_at"], batch_size=BATCH)
    bulk(Admission, [Admission(hospital=hospital, patient_id=patient_ids[-(i + 1)], bed=bed, doctor=doctors[i % 10], reason="Load")
                     for i, bed in enumerate(beds[: int(len(beds) * 0.8)])])
    orders = [LabOrder(hospital=hospital, patient_id=p, visit_id=v) for v, p in visit_rows[:20000]]
    bulk(LabOrder, orders)
    order_ids = list(LabOrder.objects.filter(hospital=hospital).values_list("pk", flat=True))
    bulk(LabOrderItem, [LabOrderItem(order_id=o, test=test, status="reported" if i % 10 else "ordered", result_value=Decimal("13"),
                                     reported_at=now - timedelta(days=i % 300)) for i, o in enumerate(order_ids)])
    print(f"stays and lab orders in {time.monotonic() - t0:.0f}s")

    t0 = time.monotonic()
    actors = [m.user_id for m in staff.values()]
    for start in range(0, n_audit, 50000):
        rows = [AuditEvent(hospital=hospital, actor_id=rng.choice(actors), action=rng.choice(["patient.view", "patient.list", "opd.visit.book"]),
                           object_type="patients.patient", object_id=str(rng.choice(patient_ids))) for _ in range(min(50000, n_audit - start))]
        bulk(AuditEvent, rows)
    # spread them over two years (auto_now_add stamped them all now)
    with connection.cursor() as cursor:
        cursor.execute(f"UPDATE {AuditEvent._meta.db_table} SET at = %s - (id %% 730) * interval '1 day' WHERE hospital_id = %s",
                       [now, hospital.pk]) if connection.vendor == "postgresql" else None
    print(f"audit events: {n_audit} in {time.monotonic() - t0:.0f}s")
    return hospital, staff


def time_pages(hospital, staff):
    patient = Patient.objects.filter(hospital=hospital).order_by("pk")[n // 2] if (n := Patient.objects.filter(hospital=hospital).count()) else None
    today = timezone.localdate()
    pages = [
        ("receptionist", "patient list", "/patients/"),
        ("receptionist", "search by name", "/patients/?q=Ayesha"),
        ("receptionist", "search by phone", f"/patients/?q={patient.phone}"),
        ("receptionist", "search by MRN", f"/patients/?q={patient.mrn}"),
        ("receptionist", "patient page", f"/patients/{patient.pk}/"),
        ("receptionist", "patient charges", f"/billing/patients/{patient.pk}/charges/"),
        ("receptionist", "OPD queue", "/opd/queue/"),
        ("nurse", "bed board", "/ipd/board/"),
        ("nurse", "critical results", "/lab/critical/"),
        ("lab_tech", "lab worklist", "/lab/worklist/"),
        ("pharmacist", "dispense queue", "/pharmacy/dispense/"),
        ("admin", "audit log", "/audit/"),
        ("admin", "audit log by MRN", f"/audit/?mrn={patient.mrn}"),
        ("admin", "audit log by user", f"/audit/?user={staff['receptionist'].user.username}"),
        ("billing", "cash report", "/billing/cash/"),
        ("billing", "reports, 7 days", "/billing/reports/"),
        ("billing", "reports, 92 days", f"/billing/reports/?from={(today - timedelta(days=91)).isoformat()}"),
    ]
    client = Client()
    settings.DEBUG = True  # count queries
    slow = 0
    for role, label, url in pages:
        client.force_login(staff[role].user)
        client.get(url)  # warm caches the way a second click would
        reset_queries()
        start = time.monotonic()
        response = client.get(url)
        elapsed = time.monotonic() - start
        flag = "SLOW" if elapsed > BUDGET else "ok"
        slow += elapsed > BUDGET
        print(f"{flag:4} {elapsed * 1000:7.0f} ms {len(connection.queries):4} queries  {response.status_code}  {label}")
    return slow


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--patients", type=int, default=100000)
    parser.add_argument("--audit", type=int, default=1000000)
    parser.add_argument("--prefix", default="LOAD")
    parser.add_argument("--reuse", action="store_true", help="Time the pages of an existing load hospital without adding data.")
    args = parser.parse_args()
    rng = random.Random(7)
    if args.reuse:
        hospital = Hospital.objects.get(mrn_prefix=args.prefix)
        staff = {m.role: m for m in Membership.objects.filter(hospital=hospital).select_related("user").order_by("pk")}
    else:
        hospital, staff = build(args.prefix, args.patients, args.audit, rng)
    sys.exit(1 if time_pages(hospital, staff) else 0)
