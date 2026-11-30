from django.urls import path

from . import views

urlpatterns = [
    path("setup/", views.setup, name="lab_setup"),
    path("tests/<int:pk>/", views.test_edit, name="lab_test_edit"),
    path("tests/<int:pk>/toggle/", views.test_toggle, name="lab_test_toggle"),
    path("order/visit/<int:pk>/", views.order, {"source": "visit"}, name="lab_order_visit"),
    path("order/admission/<int:pk>/", views.order, {"source": "admission"}, name="lab_order_admission"),
    path("worklist/", views.worklist, name="lab_worklist"),
    path("items/<int:pk>/collect/", views.item_collect, name="lab_item_collect"),
    path("items/<int:pk>/receive/", views.item_receive, name="lab_item_receive"),
    path("items/<int:pk>/result/", views.item_result, name="lab_item_result"),
    path("items/<int:pk>/amend/", views.item_amend, name="lab_item_amend"),
    path("items/<int:pk>/cancel/", views.item_cancel, name="lab_item_cancel"),
    path("items/<int:pk>/acknowledge/", views.item_acknowledge, name="lab_item_acknowledge"),
    path("critical/", views.critical, name="lab_critical"),
    path("amended/", views.amended, name="lab_amended"),
    path("amendments/<int:pk>/seen/", views.amendment_seen, name="lab_amendment_seen"),
    path("orders/<int:pk>/", views.report, name="lab_report"),
]
