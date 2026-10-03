from django.contrib import admin
from django.urls import include, path

from hospitals import views as hospital_views

urlpatterns = [
    path("", hospital_views.home, name="home"),
    path("hospital/choose/", hospital_views.choose_hospital, name="choose_hospital"),
    path("patients/", include("patients.urls")),
    path("accounts/", include("django.contrib.auth.urls")),
    path("admin/", admin.site.urls),
]
