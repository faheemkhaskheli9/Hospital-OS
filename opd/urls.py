from django.urls import path

from . import views

urlpatterns = [
    path("setup/", views.setup, name="opd_setup"),
    path("departments/<int:pk>/toggle/", views.department_toggle, name="department_toggle"),
    path("schedules/<int:pk>/delete/", views.schedule_delete, name="schedule_delete"),
]
