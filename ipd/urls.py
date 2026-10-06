from django.urls import path

from . import views

urlpatterns = [
    path("setup/", views.setup, name="ipd_setup"),
    path("wards/<int:pk>/toggle/", views.ward_toggle, name="ward_toggle"),
    path("board/", views.board, name="ipd_board"),
    path("beds/<int:pk>/status/", views.bed_status, name="bed_status"),
    path("admit/<int:patient_pk>/", views.admit, name="admit"),
    path("admissions/<int:pk>/", views.admission_detail, name="admission_detail"),
    path("admissions/<int:pk>/transfer/", views.admission_transfer, name="admission_transfer"),
    path("admissions/<int:pk>/chart/", views.admission_chart, name="admission_chart"),
    path("admissions/<int:pk>/medications/", views.medication_order, name="medication_order"),
    path("medications/allergy-review/", views.allergy_review, name="allergy_review"),
    path("medications/<int:pk>/stop/", views.medication_stop, name="medication_stop"),
    path("medications/<int:pk>/administer/", views.medication_administer, name="medication_administer"),
    path("admissions/<int:pk>/attending/", views.admission_attending, name="admission_attending"),
    path("admissions/<int:pk>/discharge/", views.admission_discharge, name="admission_discharge"),
    path("admissions/<int:pk>/summary/", views.discharge_summary, name="discharge_summary"),
]
