import csv
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from hospitals.middleware import set_db_hospital
from hospitals.models import AuditEvent, Hospital
from patients.forms import PatientForm
from patients.models import Patient, names_match
from patients.views import possible_duplicates

COLUMNS = ["mrn", "full_name", "sex", "date_of_birth", "phone", "cnic", "address"]
SEX = {"m": "M", "male": "M", "f": "F", "female": "F", "o": "O", "other": "O"}
MAX_MRN = Patient._meta.get_field("mrn").max_length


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
        hospital's patients and against earlier rows of the file."""
        valid, errors, duplicates = [], [], []
        existing_mrns = set(Patient.objects.filter(hospital=hospital).values_list("mrn", flat=True))
        seen_mrns, earlier = set(), []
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
            cleaned = form.cleaned_data
            matches = [f"{p.mrn} {p.full_name}" for p in possible_duplicates(hospital, cleaned, limit=3)]
            for other_line, other in earlier:
                if ((cleaned["phone"] and cleaned["phone"] == other["phone"]) or (cleaned["cnic"] and cleaned["cnic"] == other["cnic"])
                        or (cleaned["date_of_birth"] and cleaned["date_of_birth"] == other["date_of_birth"]
                            and names_match(cleaned["full_name"], other["full_name"]))):
                    matches.append(f"line {other_line} {other['full_name']}")
                    break
            if matches:
                duplicates.append((line, f"{cleaned['full_name']} ~ {', '.join(matches)}"))
            earlier.append((line, cleaned))
            valid.append((line, cleaned, mrn))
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
