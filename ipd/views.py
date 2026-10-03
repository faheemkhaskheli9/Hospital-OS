from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm

from .forms import BedsForm, BedStatusForm, RoomForm, WardForm
from .models import Bed, Room, Ward


@require_perm("ipd.setup")
@require_http_methods(["GET", "POST"])
def setup(request):
    """Wards, rooms and beds of the current hospital. Three forms on one page;
    the submit button's `form` value says which one was posted."""
    posted = request.POST.get("form")
    forms = {
        name: cls(request.POST if posted == name else None, hospital=request.hospital)
        for name, cls in (("ward", WardForm), ("room", RoomForm), ("beds", BedsForm))
    }
    form = forms.get(posted)
    if form is not None and form.is_valid():
        if posted == "beds":
            with transaction.atomic():
                for label in form.cleaned_data["labels"]:
                    bed = Bed.objects.create(hospital=request.hospital, room=form.cleaned_data["room"], label=label)
                    AuditEvent.record(request, "ipd.bed.add", bed)
        else:
            obj = form.save(commit=False)
            obj.hospital = request.hospital
            obj.save()
            AuditEvent.record(request, f"ipd.{posted}.add", obj)
        return redirect("ipd_setup")
    return render(request, "ipd/setup.html", {
        **{f"{name}_form": f for name, f in forms.items()},
        "wards": Ward.objects.filter(hospital=request.hospital).prefetch_related("rooms__beds"),
    })


@require_perm("ipd.setup")
@require_POST
def ward_toggle(request, pk):
    """Deactivate or reactivate; an inactive ward leaves the bed board and takes no new rooms or beds."""
    ward = get_object_or_404(Ward, pk=pk, hospital=request.hospital)
    ward.is_active = not ward.is_active
    ward.save(update_fields=["is_active"])
    AuditEvent.record(request, "ipd.ward.update", ward)
    return redirect("ipd_setup")


@require_perm("ipd.board")
def board(request):
    """Every bed of the hospital's active wards, grouped by ward and room, with per-ward counts."""
    beds = Bed.objects.filter(hospital=request.hospital, room__ward__is_active=True).select_related("room__ward")
    wards = {}
    for bed in beds:
        ward = wards.setdefault(bed.room.ward, {"rooms": {}, "available": 0, "total": 0})
        ward["rooms"].setdefault(bed.room, []).append(bed)
        ward["total"] += 1
        ward["available"] += bed.status == Bed.Status.AVAILABLE
    return render(request, "ipd/board.html", {
        "wards": wards,
        "can_set_status": has_perm(request.membership, "ipd.bed_status"),
        "statuses": Bed.Status.choices,
    })


@require_perm("ipd.bed_status")
@require_POST
def bed_status(request, pk):
    bed = get_object_or_404(Bed, pk=pk, hospital=request.hospital)
    form = BedStatusForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Unknown bed status.")
    if bed.status != form.cleaned_data["status"]:
        bed.status = form.cleaned_data["status"]
        bed.save(update_fields=["status"])
        AuditEvent.record(request, "ipd.bed.status", bed)
    return redirect("ipd_board")
