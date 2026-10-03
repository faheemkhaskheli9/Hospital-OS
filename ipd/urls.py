from django.urls import path

from . import views

urlpatterns = [
    path("setup/", views.setup, name="ipd_setup"),
    path("wards/<int:pk>/toggle/", views.ward_toggle, name="ward_toggle"),
    path("board/", views.board, name="ipd_board"),
    path("beds/<int:pk>/status/", views.bed_status, name="bed_status"),
]
