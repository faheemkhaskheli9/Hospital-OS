from django.urls import path

from . import views

urlpatterns = [
    path("setup/", views.setup, name="opd_setup"),
    path("departments/<int:pk>/toggle/", views.department_toggle, name="department_toggle"),
    path("schedules/<int:pk>/delete/", views.schedule_delete, name="schedule_delete"),
    path("leave/<int:pk>/delete/", views.leave_delete, name="leave_delete"),
    path("my-leave/", views.my_leave, name="opd_my_leave"),
    path("book/<int:patient_pk>/", views.visit_book, name="visit_book"),
    path("queue/", views.queue, name="opd_queue"),
    path("visits/<int:pk>/status/", views.visit_status, name="visit_status"),
    path("visits/<int:pk>/call/", views.visit_call, name="visit_call"),
    path("visits/<int:pk>/consultation/", views.consultation, name="consultation"),
    path("visits/<int:pk>/prescribe/", views.prescribe, name="prescribe"),
    path("prescriptions/<int:pk>/", views.prescription_print, name="prescription_print"),
    path("prescriptions/<int:pk>/cancel/", views.prescription_cancel, name="prescription_cancel"),
]
