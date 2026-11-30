from datetime import timedelta

from django.conf import settings
from django.core.validators import RegexValidator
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
        default=12, help_text='Ask outpatients again when "no known allergies" is older than this; 0 = never.')
    discount_cap_percent = models.PositiveSmallIntegerField(
        default=100, help_text="Billing officers may discount up to this percent of an account's charges; above it only the admin. 100 = no cap.")
    till_float = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Change money a cashier's drawer starts each shift with; pre-filled on the till close.")
    till_signoff_above = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="A till close whose count differs by more than this needs a supervisor's sign-off; 0 = any difference.")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    def allergy_recheck_since(self):
        """Oldest "no known allergies" confirmation an OPD prescription still accepts, or None (never re-ask)."""
        if not self.allergy_recheck_months:
            return None
        # ponytail: a month is 365/12 days, so the cut-off can be a day off the calendar date
        return timezone.now() - timedelta(days=self.allergy_recheck_months * 365 // 12)

    def allergy_recheck_label(self):
        """The re-check window as the allergy banner names it ("not confirmed in the last 12 months")."""
        return f"in the last {self.allergy_recheck_months} months"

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
    # What changed, for settings-type edits ("price: 500.00 → 600.00"). Never patient or clinical data.
    detail = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-at"]
        indexes = [
            # the audit viewer: one hospital newest first, and "every event on this patient's records"
            models.Index(fields=["hospital", "-at"], name="audit_hospital_at"),
            models.Index(fields=["hospital", "object_type", "object_id"], name="audit_hospital_object"),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Audit events are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Audit events are append-only.")

    @classmethod
    def record(cls, request, action, obj, detail=""):
        return cls.objects.create(
            hospital=request.hospital,
            actor=request.user,
            action=action,
            object_type=obj._meta.label_lower,
            object_id=str(obj.pk),
            ip=request.META.get("REMOTE_ADDR") or None,
            detail=detail[:200],
        )

    @staticmethod
    def form_changes(form):
        """'field: old → new; …' for a bound, valid form's changed fields. Only for forms on
        settings, tariffs or staff roles: the values land in the audit log as written."""
        return "; ".join(f"{f}: {form.initial.get(f)} → {form.cleaned_data[f]}" for f in form.changed_data)

    @classmethod
    def record_many(cls, request, action, objs):
        """One event per object, in one insert: for pages that show several patients at once."""
        ip = request.META.get("REMOTE_ADDR") or None
        return cls.objects.bulk_create(
            cls(hospital=request.hospital, actor=request.user, action=action,
                object_type=obj._meta.label_lower, object_id=str(obj.pk), ip=ip)
            for obj in objs
        )
