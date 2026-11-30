"""A small, fully set-up hospital for the browser smoke test and for `seed_demo`-style checks."""
from datetime import time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from hospitals.models import Hospital, Membership
from ipd.models import Bed, Room, Ward
from lab.models import LabTest
from opd.models import Department, DoctorSchedule
from pharmacy.models import Batch, Medicine, StockMovement

PASSWORD = "Smoke-test-pass-2026"


def build_hospital(prefix="SMK"):
    """Hospital + one member per role (username = role, password PASSWORD), a department with a sitting
    covering all of today, a ward with a bed, a priced lab test, and a priced medicine in stock."""
    User = get_user_model()
    hospital = Hospital.objects.create(name="Smoke General", mrn_prefix=prefix)
    staff = {}
    for role in Membership.Role.values:
        user = User.objects.create_user(f"{role}-{prefix.lower()}", password=PASSWORD)
        staff[role] = Membership.objects.create(user=user, hospital=hospital, role=role)
    today = timezone.localdate()
    dept = Department.objects.create(hospital=hospital, name="Medicine", consultation_fee=Decimal("1500"))
    DoctorSchedule.objects.create(hospital=hospital, doctor=staff["doctor"], department=dept, weekday=today.weekday(),
                                  start_time=time(0, 0), end_time=time(23, 59))
    ward = Ward.objects.create(hospital=hospital, name="General", bed_day_rate=Decimal("2000"))
    Bed.objects.create(hospital=hospital, room=Room.objects.create(hospital=hospital, ward=ward, name="R1"), label="B1")
    LabTest.objects.create(hospital=hospital, code="HB", name="Haemoglobin", sample="blood", unit="g/dL",
                           ref_low=Decimal("13.5"), ref_high=Decimal("17.5"), price=Decimal("400"))
    medicine = Medicine.objects.create(hospital=hospital, name="Paracetamol", strength="500 mg", form="tablet", unit_price=Decimal("2.50"))
    batch = Batch.objects.create(hospital=hospital, medicine=medicine, batch_no="P1", expiry=today + timedelta(days=300))
    StockMovement.objects.create(hospital=hospital, batch=batch, kind="received", quantity=100)
    return hospital, staff
