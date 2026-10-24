from django.contrib import admin
from django.urls import include, path

from hospitals import views as hospital_views

urlpatterns = [
    path("", hospital_views.home, name="home"),
    path("hospital/choose/", hospital_views.choose_hospital, name="choose_hospital"),
    path("staff/", hospital_views.staff_list, name="staff_list"),
    path("staff/<int:pk>/", hospital_views.staff_update, name="staff_update"),
    path("audit/", hospital_views.audit_log, name="audit_log"),
    path("audit/retention/", hospital_views.audit_retention, name="audit_retention"),
    path("audit/retention/<str:name>", hospital_views.audit_archive_download, name="audit_archive_download"),
    path("patients/", include("patients.urls")),
    path("opd/", include("opd.urls")),
    path("ipd/", include("ipd.urls")),
    path("lab/", include("lab.urls")),
    path("pharmacy/", include("pharmacy.urls")),
    path("billing/", include("billing.urls")),
    path("accounts/", include("django.contrib.auth.urls")),
    path("admin/", admin.site.urls),
]
