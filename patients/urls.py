from django.urls import path

from . import views

urlpatterns = [
    path("", views.patient_list, name="patient_list"),
    path("register/", views.patient_register, name="patient_register"),
    path("<int:pk>/", views.patient_detail, name="patient_detail"),
    path("<int:pk>/allergies/", views.allergy_add, name="allergy_add"),
    path("<int:pk>/allergies/none/", views.allergy_none, name="allergy_none"),
    path("allergies/<int:pk>/remove/", views.allergy_remove, name="allergy_remove"),
]
