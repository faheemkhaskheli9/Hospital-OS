from hospitals.permissions import has_perm

from .models import orders_needing_allergy_review


def allergy_review(request):
    """Count of running orders with an allergy recorded after them, for the header; doctors only (they stop orders)."""
    if not has_perm(getattr(request, "membership", None), "ipd.med_order"):
        return {}
    return {"allergy_review_count": orders_needing_allergy_review(request.hospital).count(), "show_allergy_review": True}
