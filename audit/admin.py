from django.contrib import admin
from .models import StaffAudit, ActivityLog


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'actor_username', 'actor_role', 'category', 'action', 'target_type', 'target_name', 'ip_address')
    list_filter = ('category', 'action', 'created_at')
    search_fields = ('actor_username', 'actor_name', 'target_name', 'summary', 'path')
    readonly_fields = [f.name for f in ActivityLog._meta.fields]
    date_hierarchy = 'created_at'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StaffAudit)
class StaffAuditAdmin(admin.ModelAdmin):
    list_display = ('timestamp', 'staff', 'performed_by', 'action')
    list_filter = ('action', 'timestamp')
    readonly_fields = ('staff', 'performed_by', 'action', 'timestamp', 'details')
