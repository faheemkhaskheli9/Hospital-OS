from django.contrib import admin

from .models import AuditEvent, Hospital, Membership


@admin.register(Hospital)
class HospitalAdmin(admin.ModelAdmin):
    list_display = ["name", "mrn_prefix", "allergy_recheck_months", "is_active", "created_at"]


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ["user", "hospital", "role", "is_active"]
    list_filter = ["hospital", "role", "is_active"]


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ["at", "hospital", "actor", "action", "object_type", "object_id", "ip"]
    list_filter = ["hospital", "action"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
