from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

from .models import Membership

Role = Membership.Role
ROLE_PERMISSIONS = {
    Role.ADMIN: {"patient.view", "patient.register", "staff.manage", "opd.setup", "opd.book", "opd.queue",
                 "ipd.setup", "ipd.board", "ipd.bed_status", "ipd.admit", "lab.setup", "pharmacy.catalogue",
                 "billing.tariffs", "billing.view", "billing.report", "billing.adjust", "billing.discount_over_cap", "billing.till_signoff", "audit.view",
                 "hospital.settings"},
    Role.RECEPTIONIST: {"patient.view", "patient.register", "opd.book", "opd.queue", "ipd.board", "ipd.admit", "billing.view",
                        "billing.collect"},
    Role.DOCTOR: {"patient.view", "allergy.record", "opd.queue", "opd.own_leave", "opd.consult", "opd.prescribe", "consultation.view", "ipd.board",
                  "ipd.admit", "ipd.transfer", "ipd.discharge", "ipd.chart", "ipd.med_order", "lab.order", "lab.cancel", "lab.report", "lab.critical",
                  "lab.amended"},
    Role.NURSE: {"patient.view", "allergy.record", "opd.queue", "consultation.view", "ipd.board", "ipd.bed_status", "ipd.transfer",
                 "ipd.chart", "ipd.mar", "lab.collect", "lab.report", "lab.critical"},
    Role.LAB_TECH: {"patient.view", "lab.collect", "lab.work", "lab.cancel", "lab.report"},
    Role.PHARMACIST: {"patient.view", "pharmacy.catalogue", "pharmacy.stock", "pharmacy.dispense"},
    Role.BILLING: {"patient.view", "billing.view", "billing.collect", "billing.report", "billing.adjust", "billing.till_signoff"},
}


def has_perm(membership, perm):
    return membership is not None and perm in ROLE_PERMISSIONS.get(membership.role, set())


def require_perm(perm):
    """View needs a logged-in user, a bound hospital, and `perm` for their role there."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if request.hospital is None:
                return redirect("choose_hospital")
            if not has_perm(request.membership, perm):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        wrapper.required_perm = perm  # read by the permission-matrix test
        return wrapper

    return decorator
