import csv
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from hospitals.middleware import set_db_hospital
from hospitals.models import AuditEvent, Hospital
from patients.forms import PatientForm
from patients.models import Patient, name_tokens, names_match

COLUMNS = ["mrn", "full_name", "sex", "date_of_birth", "phone", "cnic", "address"]
SEX = {"m": "M", "male": "M", "f": "F", "female": "F", "o": "O", "other": "O"}
MAX_MRN = Patient._meta.get_field("mrn").max_length


class DuplicateIndex:
    """Possible-duplicate lookup with the registration check's rules (same phone, same CNIC, or same date of
    birth with `names_match`), in memory. Same-birthday names are bucketed by their last word: its skeleton,
    or, for an initial, its letter (with every word also filed under its first letter, so "Ali K." finds
    "Ali Khan"). `names_match` then runs only on a handful of candidates."""

    def __init__(self):
        self.by_phone, self.by_cnic, self.by_dob_name = {}, {}, {}

    @staticmethod
    def _surnames(full_name):
        """(skeleton, first letter as typed) of the last word, with and without the Muhammad prefix dropped."""
        return {tokens[-1] for drop in (True, False) if (tokens := name_tokens(full_name, drop))}

    def add(self, label, full_name, phone, cnic, dob):
        if phone:
            self.by_phone.setdefault(phone, label)
        if cnic:
            self.by_cnic.setdefault(cnic, label)
        if dob:
            for skeleton, first in self._surnames(full_name):
                keys = [(dob, "initial", first)] if len(skeleton) == 1 else [(dob, "word", skeleton), (dob, "letter", first)]
                for key in keys:
                    self.by_dob_name.setdefault(key, []).append((label, full_name))

    def matches(self, full_name, phone, cnic, dob, limit=3):
        found = []
        for label in (self.by_phone.get(phone) if phone else None, self.by_cnic.get(cnic) if cnic else None):
            if label and label not in found:
                found.append(label)
        if dob:
            candidates = []
            for skeleton, first in self._surnames(full_name):
                if len(skeleton) == 1:  # an initial matches a word or an initial with that letter
                    candidates += self.by_dob_name.get((dob, "initial", first), []) + self.by_dob_name.get((dob, "letter", first), [])
                else:
                    candidates += self.by_dob_name.get((dob, "word", skeleton), []) + self.by_dob_name.get((dob, "initial", first), [])
            for label, other in candidates:
                if label not in found and names_match(full_name, other):
                    found.append(label)
        return found[:limit]


class Command(BaseCommand):
    help = ("Import a hospital's existing patients from a UTF-8 CSV (header: " + ", ".join(COLUMNS) + "; only "
            "full_name and sex required). Dry run unless --commit. A legacy MRN is kept when given, else one is issued.")

    def add_arguments(self, parser):
        parser.add_argument("mrn_prefix", help="The hospital's MRN prefix, e.g. CGH.")
        parser.add_argument("csv_file")
        parser.add_argument("--commit", action="store_true", help="Write the patients; without it nothing is saved.")
        parser.add_argument("--allow-duplicates", action="store_true",
                            help="Import rows that look like an existing patient or an earlier row (they are listed either way).")

    def handle(self, mrn_prefix, csv_file, commit, allow_duplicates, **options):
        hospital = Hospital.objects.filter(mrn_prefix=mrn_prefix.strip().upper()).first()
        if hospital is None:
            raise CommandError(f"No hospital with MRN prefix {mrn_prefix!r}.")
        rows = self.read(csv_file)
        set_db_hospital(hospital.pk)
        try:
            valid, errors, duplicates = self.check(hospital, rows)
        finally:
            set_db_hospital("")
        for line, message in errors:
            self.stdout.write(f"line {line}: ERROR {message}")
        for line, message in duplicates:
            self.stdout.write(f"line {line}: POSSIBLE DUPLICATE {message}")
        skipped = set() if allow_duplicates else {line for line, _ in duplicates}
        to_import = [(line, data, mrn) for line, data, mrn in valid if line not in skipped]
        self.stdout.write(f"{len(rows)} rows: {len(to_import)} to import, {len(errors)} with errors, "
                          f"{len(duplicates)} possible duplicates{'' if allow_duplicates else ' (skipped)'}.")
        if errors:
            raise CommandError("Fix the rows with errors first; nothing was imported.")
        if not commit:
            self.stdout.write("Dry run: nothing saved. Run again with --commit to import.")
            return
        with transaction.atomic():
            created = self.save(hospital, to_import)
        self.stdout.write(self.style.SUCCESS(f"Imported {len(created)} patients into {hospital.name}."))

    def read(self, path):
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                header = [h.strip().lower() for h in (reader.fieldnames or [])]
                unknown = set(header) - set(COLUMNS)
                if unknown or not {"full_name", "sex"} <= set(header):
                    raise CommandError(f"Header must use {', '.join(COLUMNS)} (full_name and sex required); "
                                       f"unknown: {', '.join(sorted(unknown)) or 'none'}.")
                return [(reader.line_num, {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}) for row in reader]
        except FileNotFoundError:
            raise CommandError(f"No such file: {path}")
        except UnicodeDecodeError:
            raise CommandError("The file is not UTF-8; save it as 'CSV UTF-8' and try again.")

    def check(self, hospital, rows):
        """Validate every row as the registration form would; flag possible duplicates against the
        hospital's patients and against earlier rows of the file. Both are held in one in-memory index (by
        phone, CNIC, and date of birth + surname), so a row is compared only with the few that share a key."""
        valid, errors, duplicates = [], [], []
        index = DuplicateIndex()
        existing_mrns = set()
        for mrn, full_name, phone, cnic, dob in Patient.objects.filter(hospital=hospital).values_list(
                "mrn", "full_name", "phone", "cnic", "date_of_birth").iterator(chunk_size=5000):
            existing_mrns.add(mrn)
            index.add(f"{mrn} {full_name}", full_name, phone, cnic, dob)
        seen_mrns = set()
        for line, row in rows:
            data = {k: row.get(k, "") for k in COLUMNS if k != "mrn"}
            data["sex"] = SEX.get(data["sex"].lower(), data["sex"])
            form = PatientForm(data)
            mrn = row.get("mrn", "")
            if not form.is_valid():
                errors.append((line, "; ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items())))
                continue
            if mrn and (len(mrn) > MAX_MRN or mrn in existing_mrns or mrn in seen_mrns):
                errors.append((line, f"mrn {mrn!r} is too long or already used"))
                continue
            seen_mrns.add(mrn)
            c = form.cleaned_data
            matches = index.matches(c["full_name"], c["phone"], c["cnic"], c["date_of_birth"])
            if matches:
                duplicates.append((line, f"{c['full_name']} ~ {', '.join(matches)}"))
            index.add(f"line {line} {c['full_name']}", c["full_name"], c["phone"], c["cnic"], c["date_of_birth"])
            valid.append((line, c, mrn))
        return valid, errors, duplicates

    def save(self, hospital, to_import):
        hospital = Hospital.objects.select_for_update().get(pk=hospital.pk)
        # a kept legacy MRN in this hospital's own format must never be issued again: move the counter past it first
        pattern = re.compile(rf"^{re.escape(hospital.mrn_prefix)}-(\d+)$")
        highest = max((int(m.group(1)) for _, _, mrn in to_import if (m := pattern.match(mrn))), default=0)
        if highest >= hospital.next_mrn:
            hospital.next_mrn = highest + 1
            hospital.save(update_fields=["next_mrn"])
        created = []
        for _, data, mrn in to_import:
            patient = Patient(hospital=hospital, **data)
            patient.mrn = mrn or hospital.allocate_mrn()
            patient.save()
            created.append(patient)
        AuditEvent.objects.bulk_create(
            AuditEvent(hospital=hospital, actor=None, action="patient.import", object_type=p._meta.label_lower, object_id=str(p.pk))
            for p in created)
        return created
