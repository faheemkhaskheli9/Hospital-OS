from django import forms
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from hospitals.models import AuditEvent
from hospitals.permissions import require_perm
from ipd.models import Ward
from lab.models import LabTest
from opd.models import Department
from patients.models import Patient
from pharmacy.models import Medicine

# tariff kind -> (catalogue model, price field, heading)
TARIFFS = {
    "department": (Department, "consultation_fee", "OPD consultation fee per department"),
    "ward": (Ward, "bed_day_rate", "Bed rate per night, by ward"),
    "lab_test": (LabTest, "price", "Lab test prices"),
    "medicine": (Medicine, "unit_price", "Medicine price per unit"),
}
price_field = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0)


@require_perm("billing.tariffs")
@require_http_methods(["GET", "POST"])
def tariffs(request):
    """Every chargeable item of the hospital with its current price. A price change only affects
    charges posted after it; existing charges keep the price they were posted at."""
    if request.method == "POST":
        kind = request.POST.get("kind")
        if kind not in TARIFFS:
            return HttpResponseBadRequest("Unknown tariff.")
        model, field, _ = TARIFFS[kind]
        obj = get_object_or_404(model, pk=request.POST.get("pk"), hospital=request.hospital)
        try:
            price = price_field.clean(request.POST.get("price"))
        except forms.ValidationError as e:
            return HttpResponseBadRequest(f"Invalid price: {' '.join(e.messages)}")
        setattr(obj, field, price)
        obj.save(update_fields=[field])
        AuditEvent.record(request, "billing.tariff.update", obj)
        return redirect(f"{request.path}#{kind}")
    sections = [
        {"kind": kind, "title": title, "rows": [(o, getattr(o, field)) for o in model.objects.filter(hospital=request.hospital)]}
        for kind, (model, field, title) in TARIFFS.items()
    ]
    return render(request, "billing/tariffs.html", {"sections": sections})


@require_perm("billing.view")
def patient_charges(request, patient_pk):
    """A patient's charges from every module, oldest first, with the total still payable before invoicing."""
    patient = get_object_or_404(Patient, pk=patient_pk, hospital=request.hospital)
    charges = list(patient.charges.select_related("visit", "admission", "created_by", "cancelled_by"))
    AuditEvent.record(request, "billing.charges.view", patient)
    return render(request, "billing/charges.html", {
        "patient": patient, "charges": charges,
        "total": sum((c.amount for c in charges if c.cancelled_at is None), 0),
    })
