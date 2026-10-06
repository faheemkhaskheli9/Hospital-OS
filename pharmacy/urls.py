from django.urls import path

from . import views

urlpatterns = [
    path("medicines/", views.medicines, name="pharmacy_medicines"),
    path("medicines/<int:pk>/", views.medicine_detail, name="pharmacy_medicine"),
    path("medicines/<int:pk>/toggle/", views.medicine_toggle, name="pharmacy_medicine_toggle"),
    path("medicines/<int:pk>/receive/", views.receive, name="pharmacy_receive"),
    path("batches/<int:pk>/adjust/", views.adjust, name="pharmacy_adjust"),
    path("count/", views.stock_count, name="pharmacy_stock_count"),
    path("dispense/", views.dispense_queue, name="pharmacy_dispense_queue"),
    path("dispense/<int:pk>/", views.dispense, name="pharmacy_dispense"),
    path("ward/", views.ward_queue, name="pharmacy_ward_queue"),
    path("ward/<int:pk>/", views.ward_dispense, name="pharmacy_ward_dispense"),
]
