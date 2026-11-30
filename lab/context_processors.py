from hospitals.permissions import has_perm

from .models import UNACKNOWLEDGED_CRITICAL, LabOrderItem, unseen_amendments_for


def critical_results(request):
    """Count of unacknowledged critical results for the header, shown to doctors and nurses only."""
    if not has_perm(getattr(request, "membership", None), "lab.critical"):
        return {}
    count = LabOrderItem.objects.filter(UNACKNOWLEDGED_CRITICAL, order__hospital=request.hospital).count()
    return {"critical_count": count, "show_critical": True}


def amended_results(request):
    """Count of amended results the signed-in doctor has not read yet, for the header."""
    if not has_perm(getattr(request, "membership", None), "lab.amended"):
        return {}
    return {"amended_count": unseen_amendments_for(request.hospital, request.user).count(), "show_amended": True}
