from django.conf import settings
from django.db import models

class StaffAudit(models.Model):
    ACTION_CHOICES = [
        ('create', 'Create'),
        ('update', 'Update'),
        ('delete', 'Delete'),
        ('branch_assign', 'Branch Assignment'),
        ('activate', 'Activate/Deactivate'),
    ]
    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='audit_entries',
    )
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='performed_audits',
    )
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    timestamp = models.DateTimeField(auto_now_add=True)
    details = models.JSONField(blank=True, null=True)

    class Meta:
        ordering = ['-timestamp']
        verbose_name = 'Staff Audit'
        verbose_name_plural = 'Staff Audits'


class ActivityLog(models.Model):
    """
    Comprehensive Admin-only Audit & Activity Log capturing who added, edited,
    toggled, or deleted records across Management, Django Admin, Billing, Products,
    Roles, Goals, and Attendance — with exact Old -> New field change details.
    """
    ACTION_CHOICES = [
        ('create', 'Created'),
        ('update', 'Updated'),
        ('toggle', 'Permission / Status Changed'),
        ('delete', 'Deleted'),
    ]
    CATEGORY_CHOICES = [
        ('staff', 'Staff Account'),
        ('branch', 'Branch'),
        ('role', 'Role & Policy'),
        ('goal', 'Branch Goal'),
        ('product', 'Product / Stock'),
        ('combo', 'Combo Offer'),
        ('bill', 'Bill / Return'),
        ('attendance', 'Attendance / Payroll'),
        ('other', 'Other'),
    ]

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='activity_logs',
        db_index=True,
    )
    actor_username = models.CharField(max_length=150, blank=True, default='')
    actor_name = models.CharField(max_length=200, blank=True, default='')
    actor_role = models.CharField(max_length=80, blank=True, default='')

    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='other', db_index=True)
    action = models.CharField(max_length=20, choices=ACTION_CHOICES, default='update', db_index=True)
    target_type = models.CharField(max_length=80, blank=True, default='')
    target_id = models.CharField(max_length=64, blank=True, default='')
    target_name = models.CharField(max_length=255, blank=True, default='')

    summary = models.CharField(max_length=500, blank=True, default='')
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    path = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = 'Activity Log'
        verbose_name_plural = 'Activity Logs'
        indexes = [
            models.Index(fields=['created_at']),
            models.Index(fields=['actor', 'created_at']),
            models.Index(fields=['category', 'created_at']),
            models.Index(fields=['action', 'created_at']),
        ]

    def __str__(self):
        return f"[{self.created_at:%Y-%m-%d %H:%M}] {self.actor_username} {self.action} {self.target_type}: {self.target_name}"

