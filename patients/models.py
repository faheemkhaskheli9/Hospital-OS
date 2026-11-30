from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

from hospitals.models import Hospital


def normalize_phone(value):
    """Digits only, Pakistani country code folded to the trunk 0: "+92 300-1234567" -> "03001234567"."""
    # ponytail: Pakistan numbering only; a foreign number keeps its digits and still matches itself
    digits = "".join(c for c in value if c.isdigit())
    if digits.startswith("0092"):
        digits = digits[4:]
    elif digits.startswith("92") and len(digits) == 12:
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("3"):  # mobile typed without the leading 0
        digits = "0" + digits
    return digits


TITLES = {"mr", "mrs", "ms", "miss", "dr", "master", "baby"}
MUHAMMAD = {"muhammad", "mohammad", "mohammed", "muhammed", "mohamed", "mohamad", "muhamad", "mohd", "muhd", "md", "mhd"}
VOWELS = "aeiouy"


def name_tokens(name, drop_muhammad=True):
    """Comparison form of a name: lower case, letters only, titles and the Muhammad prefix dropped, each word
    folded to a sound skeleton (q→k, ph→f, a trailing h after a vowel dropped, every run of vowels → "a",
    doubled letters once), so Mohammed Ahmed and Muhammad Ahmad compare equal. Each word comes back as
    (skeleton, first letter as typed); a one-letter word is an initial."""
    words = ["".join(c for c in w if c.isalpha()) for w in name.lower().replace(".", " ").replace("-", " ").split()]
    words = [w for w in words if w and w not in TITLES]
    words = ["muhammad" if w in MUHAMMAD else w for w in words]
    if drop_muhammad:
        words = [w for w in words if w != "muhammad"] or words  # "Muhammad" alone stays
    folded = []
    for w in words:
        if len(w) == 1:
            folded.append((w, w))
            continue
        first = w[0]
        w = w.replace("ph", "f").replace("q", "k")
        if len(w) > 2 and w.endswith("h") and w[-2] in VOWELS:
            w = w[:-1]
        out = "a" if w[0] in "aeiou" else w[0]  # a leading y stays a consonant (Yasir)
        for c in w[1:]:
            c = "a" if c in VOWELS else c
            if c != out[-1]:
                out += c
        folded.append((out, first))
    return folded


def names_match(a, b):
    """Same number of words, each pair equal in `name_tokens` form or an initial matching the other word;
    tried with the Muhammad prefix dropped and kept (so "M. Ali" matches "Muhammad Ali")."""
    for drop in (True, False):
        x, y = name_tokens(a, drop), name_tokens(b, drop)
        if x and len(x) == len(y) and all(p == q or (min(len(p), len(q)) == 1 and pf == qf) for (p, pf), (q, qf) in zip(x, y)):
            return True
    return False


class Patient(models.Model):
    class Sex(models.TextChoices):
        MALE = "M", "Male"
        FEMALE = "F", "Female"
        OTHER = "O", "Other"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="patients")
    mrn = models.CharField("MRN", max_length=20, editable=False)
    full_name = models.CharField(max_length=200)
    sex = models.CharField(max_length=1, choices=Sex.choices)
    date_of_birth = models.DateField(null=True, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    cnic = models.CharField(
        "CNIC", max_length=15, blank=True,
        validators=[RegexValidator(r"^\d{5}-\d{7}-\d$", "Format: 12345-1234567-1")],
    )
    address = models.TextField(blank=True)
    registered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    registered_at = models.DateTimeField(auto_now_add=True)
    # "No known allergies" was asked and confirmed; cleared when an allergy is recorded
    nkda_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    nkda_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-registered_at"]
        constraints = [models.UniqueConstraint(fields=["hospital", "mrn"], name="unique_mrn_per_hospital")]

    def __str__(self):
        return f"{self.mrn} {self.full_name}"

    @property
    def active_allergies(self):
        return self.allergies.filter(removed_at__isnull=True)

    @property
    def allergy_status_unrecorded(self):
        """Nobody has recorded an allergy or confirmed "no known allergies": the banner's amber state."""
        return self.allergy_unrecorded_since(None)

    def allergy_unrecorded_since(self, since):
        """As `allergy_status_unrecorded`, but a "no known allergies" confirmed before `since` (e.g. the
        current admission) no longer counts: the patient is asked again for each stay."""
        confirmed = self.nkda_at and (since is None or self.nkda_at >= since)
        return not confirmed and not self.active_allergies.exists()

    def allergy_status_text(self, since=None, when="this admission"):
        """The allergy banner as one line of text, to freeze onto a document when it is written.
        `when` names the period `since` starts (the admission, or the hospital's OPD re-check window)."""
        allergies = list(self.active_allergies)
        if allergies:
            return "Allergies: " + ", ".join(map(str, allergies))
        if self.nkda_at:
            confirmed = f"{timezone.localtime(self.nkda_at):%d %b %Y} by {self.nkda_by or '—'}"
            if since and self.nkda_at < since:
                return f'Allergy status not confirmed {when} ("no known allergies" last confirmed {confirmed})'
            return f"No known allergies (confirmed {confirmed})"
        return "Allergy status not recorded"

    def allergy_matches(self, *names):
        """Active allergies whose substance, or a drug class it belongs to (`ALLERGY_CLASSES`), appears in
        any of `names` (case-insensitive)."""
        names = [n.lower() for n in names if n]
        return [a for a in self.active_allergies if any(t in n for t in allergy_terms(a.substance) for n in names)]


# Drug classes for allergy matching. An allergy whose substance contains any term of a class also matches
# every medicine name containing any term of it: "Penicillin" warns on Amoxicillin, "Amoxicillin" on
# Ampicillin, "Sulfa" on Co-trimoxazole. Name stems ("cillin", "cef") cover a class without listing brands.
# ponytail: a short hand-kept list of the common cross-reacting classes, matched on name text; cross-class
# reactions (penicillin -> cephalosporin) and brand names are not covered - a drug database is the upgrade
ALLERGY_CLASSES = (
    ("penicillin", "cillin", "co-amoxiclav"),
    ("cephalosporin", "cef", "ceph"),
    ("sulfa", "sulpha", "sulfonamide", "co-trimoxazole", "cotrimoxazole"),
    ("quinolone", "floxacin"),
    ("macrolide", "thromycin"),
    ("tetracycline", "cycline"),
    ("nsaid", "aspirin", "ibuprofen", "diclofenac", "naproxen", "mefenamic", "ketorolac", "piroxicam", "meloxicam"),
)


def allergy_terms(substance):
    """The lower-cased texts an allergy to `substance` matches: the substance plus its classes' terms."""
    substance = substance.lower()
    terms = {substance}
    for cls in ALLERGY_CLASSES:
        if any(t in substance for t in cls):
            terms.update(cls)
    return terms


class Allergy(models.Model):
    """A recorded allergy. Never edited or deleted: one entered in error, or no longer true, is
    removed with a reason and stays on record."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="allergies")
    substance = models.CharField(max_length=100, help_text="Medicine or substance, e.g. Penicillin")
    reaction = models.CharField(max_length=200, blank=True, help_text="e.g. rash, anaphylaxis")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    removed_at = models.DateTimeField(null=True, blank=True)
    remove_reason = models.CharField(max_length=200, blank=True)

    REMOVE_FIELDS = {"removed_by", "removed_at", "remove_reason"}

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        fields = set(kwargs.get("update_fields") or ())
        if self.pk is not None and not (fields and fields <= self.REMOVE_FIELDS):
            raise ValueError("Allergies cannot be edited; remove it with a reason and record a new one.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Allergies cannot be deleted; remove it with a reason instead.")

    def __str__(self):
        return f"{self.substance} ({self.reaction})" if self.reaction else self.substance
