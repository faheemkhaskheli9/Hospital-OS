import random
import secrets
from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Security
from billing.models import Service
from hospitals.models import AuditEvent, Hospital, Membership
from ipd.models import Bed, Room, Ward
from lab.models import LabTest
from opd.models import Department, DoctorSchedule
from patients.models import Patient
from pharmacy.models import Batch, Medicine, StockMovement

DEPARTMENTS = [("General Medicine", "1500"), ("Paediatrics", "1500"), ("Gynaecology", "2000"), ("Surgery", "2000")]
WARDS = [("General", "3000", 2, 4), ("Private", "8000", 4, 1), ("ICU", "15000", 1, 4)]  # name, rate, rooms, beds per room
TESTS = [
    ("HB", "Haemoglobin", "blood", "g/dL", "12", "17.5", "", "7", "20", "400"),
    ("TLC", "Total leucocyte count", "blood", "×10⁹/L", "4", "11", "", "", "30", "400"),
    ("FBS", "Fasting blood sugar", "blood", "mg/dL", "70", "100", "", "40", "400", "250"),
    ("CREAT", "Serum creatinine", "serum", "mg/dL", "0.6", "1.3", "", "", "10", "500"),
    ("K", "Serum potassium", "serum", "mmol/L", "3.5", "5.1", "", "2.5", "6.5", "600"),
    ("UA", "Urine analysis", "urine", "", "", "", "Normal", "", "", "350"),
    ("MP", "Malaria parasite (ICT)", "blood", "", "", "", "Negative", "", "", "500"),
]
MEDICINES = [
    ("Paracetamol", "500 mg", "tablet", "2.50"), ("Amoxicillin", "500 mg", "capsule", "12.00"),
    ("Ceftriaxone", "1 g", "injection", "350.00"), ("Metformin", "500 mg", "tablet", "4.00"),
    ("Omeprazole", "20 mg", "capsule", "8.00"), ("ORS sachet", "20.5 g", "other", "25.00"),
    ("Normal saline", "500 ml", "infusion", "180.00"), ("Salbutamol syrup", "2 mg/5 ml", "syrup", "95.00"),
]
SERVICES = [("Registration", "200"), ("ECG", "800"), ("Dressing", "300"), ("Nebulisation", "250"), ("Injection (IM/IV)", "150")]
FIRST = ["Muhammad", "Ahmed", "Ali", "Usman", "Bilal", "Hamza", "Ayesha", "Fatima", "Zainab", "Sana", "Maryam", "Hira", "Imran", "Asma"]
LAST = ["Khan", "Ahmed", "Hussain", "Malik", "Qureshi", "Siddiqui", "Shah", "Butt", "Raza", "Iqbal", "Sheikh", "Chaudhry"]
ROLES = ["admin", "receptionist", "doctor", "doctor2", "doctor3", "nurse", "lab_tech", "pharmacist", "billing"]


class Command(BaseCommand):
    help = ("Create a fully set-up demo hospital for training: staff in every role, departments with weekly "
            "sittings, wards and beds, lab tests, medicines in stock, services and sample patients. "
            "Never use on a hospital that holds real patients.")

    def add_arguments(self, parser):
        parser.add_argument("mrn_prefix", help="A new, unused MRN prefix, e.g. DEMO.")
        parser.add_argument("--name", default="Demo Hospital")
        parser.add_argument("--patients", type=int, default=40)
        parser.add_argument("--seed", type=int, default=1, help="Random seed, so a training set can be rebuilt the same.")

    def handle(self, mrn_prefix, name, patients, seed, **options):
        prefix = mrn_prefix.strip().upper()
        if Hospital.objects.filter(mrn_prefix=prefix).exists():
            raise CommandError(f"MRN prefix {prefix} is taken; demo data only goes into a new hospital.")
        rng = random.Random(seed)
        password = secrets.token_urlsafe(9)
        User = get_user_model()
        usernames = [f"{prefix.lower()}-{r}" for r in ROLES]
        if User.objects.filter(username__in=usernames).exists():
            raise CommandError("Demo usernames already exist; choose another prefix.")
        with transaction.atomic():
            hospital = Hospital.objects.create(name=name, mrn_prefix=prefix, till_float=Decimal("5000"))
            staff = {}
            for role_key, username in zip(ROLES, usernames):
                user = User.objects.create_user(username, password=password, first_name=role_key.replace("_", " ").title())
                Security.objects.create(user=user)  # demo accounts share one known password: no forced change
                staff[role_key] = Membership.objects.create(user=user, hospital=hospital, role=role_key.rstrip("23"))
            doctors = [staff["doctor"], staff["doctor2"], staff["doctor3"]]
            for i, (dept_name, fee) in enumerate(DEPARTMENTS):
                dept = Department.objects.create(hospital=hospital, name=dept_name, consultation_fee=Decimal(fee))
                for weekday in range(6):  # Monday to Saturday, morning and evening sittings
                    DoctorSchedule.objects.create(hospital=hospital, doctor=doctors[i % 3], department=dept, weekday=weekday,
                                                  start_time=time(9), end_time=time(13))
                    DoctorSchedule.objects.create(hospital=hospital, doctor=doctors[(i + 1) % 3], department=dept, weekday=weekday,
                                                  start_time=time(17), end_time=time(21))
            for ward_name, rate, rooms, beds in WARDS:
                ward = Ward.objects.create(hospital=hospital, name=ward_name, bed_day_rate=Decimal(rate))
                for r in range(1, rooms + 1):
                    room = Room.objects.create(hospital=hospital, ward=ward, name=f"{ward_name[0]}{r}")
                    for b in range(1, beds + 1):
                        Bed.objects.create(hospital=hospital, room=room, label=f"{room.name}-{b}")
            for code, test_name, sample, unit, low, high, text, crit_low, crit_high, price in TESTS:
                dec = lambda v: Decimal(v) if v else None
                LabTest.objects.create(hospital=hospital, code=code, name=test_name, sample=sample, unit=unit, ref_low=dec(low),
                                       ref_high=dec(high), ref_text=text, crit_low=dec(crit_low), crit_high=dec(crit_high),
                                       price=Decimal(price))
            today = timezone.localdate()
            for med_name, strength, form, price in MEDICINES:
                medicine = Medicine.objects.create(hospital=hospital, name=med_name, strength=strength, form=form,
                                                   unit_price=Decimal(price), reorder_level=20)
                batch = Batch.objects.create(hospital=hospital, medicine=medicine, batch_no=f"{med_name[:3].upper()}-01",
                                             expiry=today + timedelta(days=rng.randint(60, 700)), created_by=staff["pharmacist"].user)
                StockMovement.objects.create(hospital=hospital, batch=batch, kind="received", quantity=rng.choice([50, 100, 200, 500]),
                                             created_by=staff["pharmacist"].user)
            for service_name, price in SERVICES:
                Service.objects.create(hospital=hospital, name=service_name, price=Decimal(price))
            for _ in range(patients):
                female = rng.random() < 0.5
                first = rng.choice(FIRST[6:12] if female else FIRST[:6] + FIRST[12:13])
                patient = Patient.objects.create(
                    hospital=hospital, mrn=hospital.allocate_mrn(), full_name=f"{first} {rng.choice(LAST)}", sex="F" if female else "M",
                    date_of_birth=date(rng.randint(1945, 2022), rng.randint(1, 12), rng.randint(1, 28)),
                    phone=f"03{rng.randint(0, 4)}{rng.randint(0, 9)}{rng.randint(1000000, 9999999)}",
                    registered_by=staff["receptionist"].user)
                AuditEvent.objects.create(hospital=hospital, actor=None, action="patient.register",
                                          object_type=patient._meta.label_lower, object_id=str(patient.pk))
            AuditEvent.objects.create(hospital=hospital, actor=None, action="hospital.seed_demo",
                                      object_type=hospital._meta.label_lower, object_id=str(hospital.pk))
        self.stdout.write(f"Demo hospital {hospital.name} ({prefix}) created with {patients} patients.")
        self.stdout.write(f"Staff ({', '.join(usernames)}) share the password (shown once): {password}")
