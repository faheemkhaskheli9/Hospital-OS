from collections import Counter
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max
from django.forms.models import model_to_dict
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from billing.models import cancel_charges, charge_visit
from hospitals.models import AuditEvent, Membership
from hospitals.permissions import has_perm, require_perm
from patients.models import Patient
from patients.views import record_nkda

from .forms import ConsultationForm, DepartmentForm, LeaveForm, PrescriptionItemFormSet, ScheduleForm, VisitForm
from .models import Department, DoctorLeave, DoctorSchedule, Prescription, Visit


@require_perm("opd.book")
@require_http_methods(["GET", "POST"])
def visit_book(request, patient_pk):
    """Book an appointment or issue a walk-in token. The sitting row is locked while the token is
    allocated, so two counters cannot hand out the same number or overbook the appointment slots."""
    patient = get_object_or_404(Patient, pk=patient_pk, hospital=request.hospital)
    # ?replaces=<visit> comes from a "Rebook" link: the new visit takes the place of a waiting one
    replaces = request.GET.get("replaces")
    replaces = get_object_or_404(Visit.objects.select_related("schedule__doctor__user"), pk=replaces,
                                 patient=patient, status=Visit.Status.WAITING) if replaces else None
    # a suggestion link pre-fills sitting, date and kind; a rebook keeps the old visit's kind
    initial = {k: request.GET[k] for k in ("schedule", "date", "kind") if request.GET.get(k)}
    if replaces:
        initial.setdefault("kind", replaces.kind)
    form = VisitForm(request.POST or None, hospital=request.hospital, patient=patient, initial=initial)
    if form.is_bound and form.is_valid():
        with transaction.atomic():
            if replaces:
                replaces = Visit.objects.select_for_update().filter(pk=replaces.pk, status=Visit.Status.WAITING).first()
                if not replaces:
                    form.add_error(None, "The visit being rebooked is no longer waiting; nothing was booked. Check the queue.")
                    return render(request, "opd/book.html", {"form": form, "patient": patient})
            schedule = DoctorSchedule.objects.select_for_update().get(pk=form.cleaned_data["schedule"].pk)
            same_day = Visit.objects.filter(schedule=schedule, date=form.cleaned_data["date"])
            booked = same_day.filter(kind=Visit.Kind.APPOINTMENT).exclude(status=Visit.Status.CANCELLED).count()
            if form.cleaned_data["kind"] == Visit.Kind.APPOINTMENT and booked >= schedule.capacity:
                form.add_error(None, f"All {schedule.capacity} appointment slots of this sitting are booked; add a walk-in on the day instead.")
            else:
                visit = form.save(commit=False)
                visit.hospital, visit.patient, visit.booked_by = request.hospital, patient, request.user
                # cancelled tokens are not reused, so a printed slip never matches two patients
                visit.token = (same_day.aggregate(n=Max("token"))["n"] or 0) + 1
                visit.save()
                charge_visit(visit, request.user)
                AuditEvent.record(request, "opd.visit.add", visit)
                if replaces:
                    replaces.status = Visit.Status.CANCELLED
                    replaces.save(update_fields=["status"])
                    cancel_charges(replaces.charges.filter(source="consultation"), request.user,
                                   f"Rebooked to token {visit.token} on {visit.date:%d %b %Y}")
                    AuditEvent.record(request, "opd.visit.cancelled", replaces)
                    return redirect(reverse("opd_queue") + "?rebook=1")  # back to the call list
                return redirect("opd_queue")
    suggestions, heading = rebook_suggestions(replaces) if replaces else ([], "")
    return render(request, "opd/book.html", {"form": form, "patient": patient, "replaces": replaces,
                                             "suggestions": suggestions, "suggestions_heading": heading})


def rebook_suggestions(visit):
    """(open sittings, heading): the department's next 4 weeks, else its next 13 weeks, else the next
    4 weeks of the other departments — so a full or absent department still leaves reception a choice."""
    dept = visit.schedule.department
    for days, same, heading in ((28, True, f"Next open sittings in {dept}"),
                                (91, True, f"Nothing open in {dept} for 4 weeks; open sittings within 13 weeks"),
                                (28, False, f"Nothing open in {dept} for 13 weeks; open sittings in other departments")):
        found = open_sittings(visit, days, same_department=same)
        if found:
            return found, heading
    return [], f"Next open sittings in {dept}"


def open_sittings(visit, days=28, limit=5, same_department=True):
    """Rebook suggestions: the next sittings of the visit's department (or, with same_department=False,
    of every other active department), from today for `days` days, that are not on leave and still have
    appointment slots. [(schedule, date, free slots, kind)]; kind is the visit's own unless it was a
    walk-in moved to a later day (walk-ins are same-day)."""
    today, now = timezone.localdate(), timezone.localtime().time()
    end = today + timedelta(days=days)
    schedules = DoctorSchedule.objects.select_related("doctor__user", "department").filter(
        hospital=visit.hospital_id, doctor__is_active=True, department__is_active=True)
    dept = {"department": visit.schedule.department_id}
    schedules = list(schedules.filter(**dept) if same_department else schedules.exclude(**dept))
    leaves = list(DoctorLeave.objects.filter(hospital=visit.hospital_id, start_date__lte=end, end_date__gte=today))
    booked = Counter(Visit.objects.filter(schedule__in=schedules, date__range=(today, end), kind=Visit.Kind.APPOINTMENT)
                     .exclude(status=Visit.Status.CANCELLED).values_list("schedule_id", "date"))
    found = []
    for day in (today + timedelta(days=n) for n in range(days + 1)):
        for s in sorted((s for s in schedules if s.weekday == day.weekday()), key=lambda s: s.start_time):
            if day == today and s.end_time <= now:
                continue
            if any(lv.start_date <= day <= lv.end_date and lv.doctor_id in (None, s.doctor_id) for lv in leaves):
                continue
            free = s.capacity - booked[(s.pk, day)]
            if free > 0:
                kind = visit.kind if day == today else Visit.Kind.APPOINTMENT
                found.append((s, day, free, kind))
                if len(found) == limit:
                    return found
    return found


@require_perm("opd.queue")
def queue(request):
    """Today's OPD queue. A doctor sees their own sittings; other roles see every sitting.
    `?rebook=1`: instead, every waiting visit from today on that falls on its doctor's leave or a
    holiday, with the patient's phone — reception's call list. Those rows are audited (a phone list)."""
    today = timezone.localdate()
    rebook = request.GET.get("rebook") == "1"
    visits = Visit.objects.filter(hospital=request.hospital).select_related(
        "patient", "schedule__doctor__user", "schedule__department",
    )
    visits = visits.filter(date__gte=today, status=Visit.Status.WAITING) if rebook else visits.filter(date=today)
    if request.membership.role == Membership.Role.DOCTOR:
        visits = visits.filter(schedule__doctor=request.membership)
    visits = DoctorLeave.flag(visits)
    if rebook:
        visits = [v for v in visits if v.leave]
        AuditEvent.record_many(request, "patient.rebook_list", {v.patient_id: v.patient for v in visits}.values())
    return render(request, "opd/queue.html", {"visits": visits, "today": today, "rebook": rebook,
                                              "can_book": has_perm(request.membership, "opd.book")})


@require_perm("opd.queue")
@require_POST
def visit_status(request, pk):
    """Mark a waiting visit seen or cancelled. Only a waiting visit changes; doctors only touch their own."""
    visit = get_object_or_404(Visit, pk=pk, hospital=request.hospital)
    new = request.POST.get("status")
    if new not in (Visit.Status.SEEN, Visit.Status.CANCELLED) or visit.status != Visit.Status.WAITING:
        return HttpResponseBadRequest("Only a waiting visit can be marked seen or cancelled.")
    if request.membership.role == Membership.Role.DOCTOR and visit.schedule.doctor_id != request.membership.pk:
        raise PermissionDenied
    with transaction.atomic():
        visit.status = new
        visit.save(update_fields=["status"])
        if new == Visit.Status.CANCELLED:
            cancel_charges(visit.charges.filter(source="consultation"), request.user, "Visit cancelled")
        AuditEvent.record(request, f"opd.visit.{new}", visit)
    return redirect("opd_queue")


@require_perm("opd.consult")
@require_POST
def visit_call(request, pk):
    """The sitting's doctor calls a waiting token in today; reception's queue shows it "in consultation"."""
    with transaction.atomic():
        visit = get_object_or_404(Visit.objects.select_for_update(of=("self",)).select_related("schedule"), pk=pk, hospital=request.hospital)
        if visit.schedule.doctor_id != request.membership.pk:
            raise PermissionDenied
        if visit.status != Visit.Status.WAITING or visit.called_at or visit.date != timezone.localdate():
            return HttpResponseBadRequest("Only today's waiting, uncalled visit can be called in.")
        visit.called_at = timezone.now()
        visit.save(update_fields=["called_at"])
        AuditEvent.record(request, "opd.visit.call", visit)
    return redirect("opd_queue")


@require_perm("consultation.view")
@require_http_methods(["GET", "POST"])
def consultation(request, pk):
    """A visit's consultation record: every entry, newest first, and for the sitting's doctor a form
    pre-filled from the latest entry. Saving never edits; it appends an entry (a correction after the first)."""
    visit = get_object_or_404(Visit.objects.select_related("patient", "schedule__doctor__user", "schedule__department"),
                              pk=pk, hospital=request.hospital)
    can_write = has_perm(request.membership, "opd.consult") and visit.schedule.doctor_id == request.membership.pk
    entries = list(visit.consultations.select_related("written_by"))
    latest = entries[-1] if entries else None
    form = None
    if request.method == "POST":
        if not can_write:
            raise PermissionDenied
        if visit.status == Visit.Status.CANCELLED:
            return HttpResponseBadRequest("This visit was cancelled.")
        form = ConsultationForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                visit = Visit.objects.select_for_update().get(pk=visit.pk)
                current = visit.consultations.last()
                if (current.pk if current else None) != form.cleaned_data["based_on"]:
                    form.add_error(None, "This record changed while you were writing; your text is below, re-check it against the latest entry and save again.")
                    form.data = form.data.copy()
                    form.data["based_on"] = current.pk if current else ""
                else:
                    entry = form.save(commit=False)
                    entry.hospital, entry.visit, entry.corrects, entry.written_by = request.hospital, visit, current, request.user
                    entry.save()
                    AuditEvent.record(request, "opd.consultation.correct" if current else "opd.consultation.add", entry)
                    if visit.status == Visit.Status.WAITING:
                        visit.status = Visit.Status.SEEN
                        visit.save(update_fields=["status"])
                        AuditEvent.record(request, "opd.visit.seen", visit)
                    return redirect("consultation", visit.pk)
    else:
        AuditEvent.record(request, "opd.consultation.view", visit)
        if can_write and visit.status != Visit.Status.CANCELLED:
            initial = model_to_dict(latest, fields=ConsultationForm._meta.fields) if latest else {}
            form = ConsultationForm(initial={**initial, "correction_reason": "", "based_on": latest.pk if latest else None})
    return render(request, "opd/consultation.html", {
        "visit": visit, "entries": entries[::-1], "form": form,
        "prescriptions": visit.prescriptions.prefetch_related("items").select_related("written_by", "cancelled_by"),
        "can_prescribe": can_write and has_perm(request.membership, "opd.prescribe") and bool(entries) and visit.status != Visit.Status.CANCELLED,
        "lab_orders": visit.lab_orders.prefetch_related("items__test", "items__amendments"),
        "lab_order_url": reverse("lab_order_visit", args=[visit.pk])
        if can_write and has_perm(request.membership, "lab.order") and visit.status != Visit.Status.CANCELLED else "",
    })


def _own_visit(request, visit):
    """Only the doctor of the visit's sitting prescribes or cancels for it."""
    if visit.schedule.doctor_id != request.membership.pk:
        raise PermissionDenied


@require_perm("opd.prescribe")
@require_http_methods(["GET", "POST"])
def prescribe(request, pk):
    """Write a prescription for a visit that already has a consultation entry."""
    visit = get_object_or_404(Visit.objects.select_related("patient", "schedule"), pk=pk, hospital=request.hospital)
    _own_visit(request, visit)
    if visit.status == Visit.Status.CANCELLED:
        return HttpResponseBadRequest("This visit was cancelled.")
    if not visit.consultations.exists():
        return HttpResponseBadRequest("Record the consultation before prescribing.")
    formset = PrescriptionItemFormSet(request.POST or None)
    allergy_matches, unrecorded = [], False
    # an outpatient's "no known allergies" goes stale after the hospital's re-check window
    since = request.hospital.allergy_recheck_since()
    since_label = request.hospital.allergy_recheck_label()
    if formset.is_bound and formset.is_valid():
        allergy_matches = visit.patient.allergy_matches(*(f.cleaned_data.get("medicine") for f in formset.forms))
        unrecorded = visit.patient.allergy_unrecorded_since(since)
        if unrecorded and request.POST.get("record_nkda") and has_perm(request.membership, "allergy.record"):
            unrecorded = not record_nkda(request, visit.patient)
        if not (allergy_matches or unrecorded) or request.POST.get("confirm_allergy"):
            with transaction.atomic():
                visit.patient.refresh_from_db(fields=["nkda_at", "nkda_by"])  # record_nkda may have just set it
                prescription = Prescription.objects.create(hospital=request.hospital, visit=visit, written_by=request.user,
                                                           allergy_status=visit.patient.allergy_status_text(since, since_label))
                formset.instance = prescription
                formset.save()
                AuditEvent.record(request, "opd.prescription.add", prescription)
                if allergy_matches:
                    AuditEvent.record(request, "opd.prescription.allergy_override", prescription)
                if unrecorded:
                    AuditEvent.record(request, "opd.prescription.allergy_unrecorded", prescription)
            return redirect("consultation", visit.pk)
    return render(request, "opd/prescribe.html", {"visit": visit, "formset": formset, "allergy_matches": allergy_matches,
                                                  "allergy_unrecorded": unrecorded,
                                                  "recheck_since": since, "recheck_label": since_label,
                                                  "can_record_allergy": has_perm(request.membership, "allergy.record")})


@require_perm("opd.prescribe")
@require_POST
def prescription_cancel(request, pk):
    prescription = get_object_or_404(Prescription.objects.select_related("visit__schedule"), pk=pk, hospital=request.hospital)
    _own_visit(request, prescription.visit)
    reason = request.POST.get("reason", "").strip()[:200]
    if prescription.cancelled_at or not reason:
        return HttpResponseBadRequest("Only an active prescription can be cancelled, and a reason is required.")
    prescription.cancelled_by, prescription.cancelled_at, prescription.cancel_reason = request.user, timezone.now(), reason
    prescription.save(update_fields=["cancelled_by", "cancelled_at", "cancel_reason"])
    AuditEvent.record(request, "opd.prescription.cancel", prescription)
    return redirect("consultation", prescription.visit_id)


@require_perm("consultation.view")
def prescription_print(request, pk):
    """Printable prescription slip (the browser's print does the rest)."""
    prescription = get_object_or_404(
        Prescription.objects.select_related("visit__patient", "visit__schedule__doctor__user", "visit__schedule__department", "written_by"),
        pk=pk, hospital=request.hospital,
    )
    AuditEvent.record(request, "opd.prescription.view", prescription)
    return render(request, "opd/prescription_print.html", {"p": prescription, "visit": prescription.visit})


@require_perm("opd.setup")
@require_http_methods(["GET", "POST"])
def setup(request):
    """Departments, weekly doctor schedules and leave/holidays of the current hospital. Three forms on
    one page; the submit button's `form` value says which one was posted."""
    posted = request.POST.get("form")
    dept_form = DepartmentForm(request.POST if posted == "department" else None, hospital=request.hospital)
    schedule_form = ScheduleForm(request.POST if posted == "schedule" else None, hospital=request.hospital)
    leave_form = LeaveForm(request.POST if posted == "leave" else None, hospital=request.hospital, prefix="leave")
    form = {"department": dept_form, "schedule": schedule_form, "leave": leave_form}.get(posted)
    if form is not None and form.is_valid():
        obj = form.save(commit=False)
        obj.hospital = request.hospital
        if posted == "leave":
            obj.created_by = request.user
        obj.save()
        AuditEvent.record(request, f"opd.{posted}.add", obj)
        return redirect("opd_setup")
    return render(request, "opd/setup.html", {
        "dept_form": dept_form,
        "schedule_form": schedule_form,
        "departments": Department.objects.filter(hospital=request.hospital),
        "schedules": DoctorSchedule.objects.filter(hospital=request.hospital).select_related("doctor__user", "department"),
        "leave_form": leave_form,
        # past leave is kept for the record but not listed; each row counts the patients still booked in it
        "leaves": [(leave, leave.waiting_visits().count()) for leave in DoctorLeave.objects.filter(
            hospital=request.hospital, end_date__gte=timezone.localdate()).select_related("doctor__user", "created_by")],
    })


@require_perm("opd.setup")
@require_POST
def leave_delete(request, pk):
    """Withdraw leave entered by mistake or cut short; booking on those dates opens again."""
    leave = get_object_or_404(DoctorLeave, pk=pk, hospital=request.hospital)
    AuditEvent.record(request, "opd.leave.delete", leave)
    leave.delete()
    return redirect("opd_setup")


@require_perm("opd.own_leave")
@require_http_methods(["GET", "POST"])
def my_leave(request):
    """A doctor's own upcoming leave: add it (always for themselves) or remove it (POST `remove`=<pk>).
    Holidays and other doctors' leave stay with the admin's OPD setup page."""
    if "remove" in request.POST:
        if not request.POST["remove"].isdigit():
            return HttpResponseBadRequest("Unknown leave.")
        leave = get_object_or_404(DoctorLeave, pk=request.POST["remove"], hospital=request.hospital, doctor=request.membership)
        AuditEvent.record(request, "opd.leave.delete", leave)
        leave.delete()
        return redirect("opd_my_leave")
    form = LeaveForm(request.POST or None, hospital=request.hospital, doctor=request.membership)
    if request.method == "POST" and form.is_valid():
        leave = form.save(commit=False)
        leave.hospital, leave.created_by = request.hospital, request.user
        leave.save()
        AuditEvent.record(request, "opd.leave.add", leave)
        return redirect("opd_my_leave")
    leaves = DoctorLeave.objects.filter(hospital=request.hospital, doctor=request.membership, end_date__gte=timezone.localdate())
    return render(request, "opd/my_leave.html", {"form": form, "leaves": [(leave, leave.waiting_visits().count()) for leave in leaves]})


@require_perm("opd.setup")
@require_POST
def department_toggle(request, pk):
    """Deactivate or reactivate; deactivated departments drop out of new schedules (existing rows stay)."""
    department = get_object_or_404(Department, pk=pk, hospital=request.hospital)
    department.is_active = not department.is_active
    department.save(update_fields=["is_active"])
    AuditEvent.record(request, "opd.department.update", department)
    return redirect("opd_setup")


@require_perm("opd.setup")
@require_POST
def schedule_delete(request, pk):
    schedule = get_object_or_404(DoctorSchedule, pk=pk, hospital=request.hospital)
    if schedule.visits.exists():
        return HttpResponseBadRequest("Visits are booked on this sitting, so it cannot be removed.")
    AuditEvent.record(request, "opd.schedule.delete", schedule)
    schedule.delete()
    return redirect("opd_setup")
