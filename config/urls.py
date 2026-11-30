from django.conf import settings
from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import include, path
from django.views.generic import RedirectView

from accounts import views as account_views

from config import ops
from hospitals import views as hospital_views

urlpatterns = [
    path("healthz/", ops.healthz, name="healthz"),
    path("", hospital_views.home, name="home"),
    path("hospital/choose/", hospital_views.choose_hospital, name="choose_hospital"),
    path("staff/", hospital_views.staff_list, name="staff_list"),
    path("staff/<int:pk>/", hospital_views.staff_update, name="staff_update"),
    path("staff/<int:pk>/reset-sign-in/", hospital_views.staff_reset_sign_in, name="staff_reset_sign_in"),
    path("audit/", hospital_views.audit_log, name="audit_log"),
    path("settings/", hospital_views.hospital_settings, name="hospital_settings"),
    path("patients/", include("patients.urls")),
    path("opd/", include("opd.urls")),
    path("ipd/", include("ipd.urls")),
    path("lab/", include("lab.urls")),
    path("pharmacy/", include("pharmacy.urls")),
    path("billing/", include("billing.urls")),
    path("accounts/login/", account_views.SignInView.as_view(), name="login"),
    path("accounts/password_change/", account_views.OwnPasswordChangeView.as_view(), name="password_change"),
    path("accounts/two-factor/", account_views.two_factor, name="two_factor"),
    # No e-mail password reset: staff often have no e-mail, so the hospital admin resets sign-in (/staff/).
    path("accounts/logout/", LogoutView.as_view(), name="logout"),
]

if settings.ADMIN_ENABLED:
    # superusers only; its own login page is bypassed so the throttled sign-in and two-step check apply
    admin.site.has_permission = lambda request: request.user.is_active and request.user.is_superuser
    urlpatterns += [
        path("admin/login/", RedirectView.as_view(pattern_name="login", query_string=True)),
        path("admin/", admin.site.urls),
    ]
