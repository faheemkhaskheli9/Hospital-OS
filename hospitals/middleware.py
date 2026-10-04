from django.db import connection

from .models import Membership

SESSION_KEY = "hospital_id"


class CurrentHospitalMiddleware:
    """Binds request.hospital / request.membership from the session.

    The session value is only trusted if the user still has an active membership in an
    active hospital; otherwise it is dropped. Users with exactly one membership are bound
    to it automatically.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.hospital = request.membership = None
        if request.user.is_authenticated:
            memberships = Membership.objects.select_related("hospital").filter(
                user=request.user, is_active=True, hospital__is_active=True,
            )
            hospital_id = request.session.get(SESSION_KEY)
            membership = memberships.filter(hospital_id=hospital_id).first() if hospital_id else None
            if membership is None:
                candidates = list(memberships[:2])
                if len(candidates) == 1:
                    membership = candidates[0]
                    request.session[SESSION_KEY] = membership.hospital_id
                else:
                    request.session.pop(SESSION_KEY, None)
            if membership is not None:
                request.membership = membership
                request.hospital = membership.hospital
        set_db_hospital(request.hospital.pk if request.hospital else "")
        try:
            return self.get_response(request)
        finally:
            # Connections outlive the request (CONN_MAX_AGE), so never leave the scope behind.
            set_db_hospital("")


def set_db_hospital(hospital_id):
    """Scope PostgreSQL row-level security (hospitals migration 0003) to one hospital; "" lifts it."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.hospital_id', %s, false)", [str(hospital_id)])
