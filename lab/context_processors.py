from hospitals.permissions import has_perm

from .models import UNACKNOWLEDGED_CRITICAL, LabOrderItem


def critical_results(request):
    """Count of unacknowledged critical results for the header, shown to doctors and nurses only."""
    if not has_perm(getattr(request, "membership", None), "lab.critical"):
        return {}
    count = LabOrderItem.objects.filter(UNACKNOWLEDGED_CRITICAL, order__hospital=request.hospital).count()
    return {"critical_count": count, "show_critical": True}
