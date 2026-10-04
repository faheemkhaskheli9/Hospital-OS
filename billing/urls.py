from django.urls import path

from . import views

urlpatterns = [
    path("tariffs/", views.tariffs, name="billing_tariffs"),
    path("patients/<int:patient_pk>/charges/", views.patient_charges, name="patient_charges"),
]
