from django.urls import path

from . import views

urlpatterns = [
    path("setup/", views.setup, name="lab_setup"),
    path("tests/<int:pk>/", views.test_edit, name="lab_test_edit"),
    path("tests/<int:pk>/toggle/", views.test_toggle, name="lab_test_toggle"),
]
