from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from .middleware import SESSION_KEY
from .models import Membership


@login_required
def home(request):
    if request.hospital is None:
        return redirect("choose_hospital")
    return redirect("patient_list")


@login_required
@require_http_methods(["GET", "POST"])
def choose_hospital(request):
    memberships = Membership.objects.select_related("hospital").filter(
        user=request.user, is_active=True, hospital__is_active=True,
    ).order_by("hospital__name")
    if request.method == "POST":
        membership = memberships.filter(hospital_id=request.POST.get("hospital")).first()
        if membership is None:
            raise Http404
        request.session[SESSION_KEY] = membership.hospital_id
        return redirect("home")
    return render(request, "hospitals/choose.html", {"memberships": memberships})
