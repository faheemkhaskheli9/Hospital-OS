from django.urls import path

from . import views

urlpatterns = [
    path("tariffs/", views.tariffs, name="billing_tariffs"),
    path("patients/<int:patient_pk>/charges/", views.patient_charges, name="patient_charges"),
    path("invoices/<int:pk>/", views.invoice_detail, name="billing_invoice"),
    path("invoices/<int:pk>/void/", views.invoice_void, name="billing_invoice_void"),
    path("payments/<int:pk>/receipt/", views.payment_receipt, name="billing_receipt"),
    path("cash/",views.cash_report, name="billing_cash_report"),
    path("till/", views.till_close, name="billing_till"),
    path("till/<int:pk>/signoff/", views.till_signoff, name="billing_till_signoff"),
    path("charges/<int:pk>/cancel/", views.charge_cancel, name="billing_charge_cancel"),
    path("reports/", views.reports, name="billing_reports"),
    # kind = visit | admission; kept last so it never shadows the fixed paths above
    path("<str:kind>/<int:pk>/", views.account, name="billing_account"),
    path("<str:kind>/<int:pk>/pay/", views.payment_add, name="billing_payment_add"),
    path("<str:kind>/<int:pk>/invoice/", views.invoice_issue, name="billing_invoice_issue"),
    path("<str:kind>/<int:pk>/service/", views.service_add, name="billing_service_add"),
    path("<str:kind>/<int:pk>/discount/", views.discount_add, name="billing_discount_add"),
]
