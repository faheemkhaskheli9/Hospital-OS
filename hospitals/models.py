import calendar
from django.conf import settings
from django.core.validators import MaxValueValidator, RegexValidator
from django.db import models, transaction
from django.utils import timezone


class Hospital(models.Model):
    """The tenant. Every tenant-owned row carries a foreign key to one of these."""

    name = models.CharField(max_length=200)
    mrn_prefix = models.CharField(
        max_length=10, unique=True,
        validators=[RegexValidator(r"^[A-Z0-9]+$", "Use upper-case letters and digits only.")],
    )
    next_mrn = models.PositiveIntegerField(default=1, editable=False)
    currency = models.CharField(max_length=3, default="PKR", help_text="ISO code shown on charges and bills.")
    allergy_recheck_months = models.PositiveSmallIntegerField(
        "Re-ask allergy status after (months)", default=12, validators=[MaxValueValidator(120)],
        help_text='An OPD prescription stops for a "no known allergies" confirmed longer ago than this. 0 = never re-ask.',
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    def allergy_recheck_since(self, now=None):
        """The oldest "no known allergies" an OPD prescription still accepts: `allergy_recheck_months`
        calendar months before now (local time; day clamped to the month's end), or None when switched off."""
        months = self.allergy_recheck_months
        if not months:
            return None
        now = timezone.localtime(now)
        year, month = divmod(now.year * 12 + now.month - 1 - months, 12)
        month += 1
        return now.replace(year=year, month=month, day=min(now.day, calendar.monthrange(year, month)[1]))

    def allocate_mrn(self):
        """Next medical record number for this hospital. Locks the hospital row, so no two
        registrations get the same number; the caller's transaction holds the lock."""
        with transaction.atomic():
            locked = Hospital.objects.select_for_update().get(pk=self.pk)
            number = locked.next_mrn
            locked.next_mrn = number + 1
            locked.save(update_fields=["next_mrn"])
        return f"{locked.mrn_prefix}-{number:06d}"


class Membership(models.Model):
    class Role(models.TextChoices):
        ADMIN = "admin", "Hospital admin"
        DOCTOR = "doctor", "Doctor"
        NURSE = "nurse", "Nurse"
        RECEPTIONIST = "receptionist", "Receptionist"
        LAB_TECH = "lab_tech", "Lab technician"
        PHARMACIST = "pharmacist", "Pharmacist"
        BILLING = "billing", "Billing officer"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    hospital = models.ForeignKey(Hospital, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "hospital"], name="one_membership_per_hospital")]

    def __str__(self):
        return f"{self.user} @ {self.hospital} ({self.role})"


class AuditEvent(models.Model):
    """Append-only access log. Records who touched which record, never the clinical content."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="audit_events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    action = models.CharField(max_length=50)
    object_type = models.CharField(max_length=50)
    object_id = models.CharField(max_length=64)
    ip = models.GenericIPAddressField(null=True, blank=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-at"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Audit events are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Audit events are append-only.")

    @classmethod
    def record(cls, request, action, obj):
        return cls.objects.create(
            hospital=request.hospital,
            actor=request.user,
            action=action,
            object_type=obj._meta.label_lower,
            object_id=str(obj.pk),
            ip=request.META.get("REMOTE_ADDR") or None,
        )

    @classmethod
    def record_many(cls, request, action, objs):
        """One event per object, in one insert: for pages that show several patients at once."""
        ip = request.META.get("REMOTE_ADDR") or None
        return cls.objects.bulk_create(
            cls(hospital=request.hospital, actor=request.user, action=action,
                object_type=obj._meta.label_lower, object_id=str(obj.pk), ip=ip)
            for obj in objs
        )
