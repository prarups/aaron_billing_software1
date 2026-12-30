from django.db import models
from django.conf import settings
from decimal import Decimal
class Attendance(models.Model):
    STATUS_CHOICES = (
        ('checked_in', 'Checked In'),
        ('present', 'Present'),
        ('absent', 'Absent'),
        ('late', 'Late'),
        ('half_day', 'Half Day'),
        ('on_leave', 'On Leave'),
        ('week_off', 'Week Off'),
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='attendances')
    branch = models.ForeignKey('core.Branch', on_delete=models.CASCADE)
    date = models.DateField(db_index=True)
    
    # 1. Check-In Details
    check_in = models.DateTimeField(null=True, blank=True)
    check_in_photo = models.ImageField(upload_to='attendance_photos/check_in/', null=True, blank=True)
    check_in_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    check_in_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    
    # 2. Mid-Day Verification (2nd Capture)
    mid_day_time = models.DateTimeField(null=True, blank=True)
    mid_day_photo = models.ImageField(upload_to='attendance_photos/mid_day/', null=True, blank=True)
    mid_day_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    mid_day_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    
    # 3. Check-Out Details
    check_out = models.DateTimeField(null=True, blank=True)
    check_out_photo = models.ImageField(upload_to='attendance_photos/check_out/', null=True, blank=True)
    check_out_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    check_out_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='present', db_index=True)
    notes = models.TextField(blank=True, null=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='edited_attendances')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('user', 'date')
        ordering = ['-date']
        indexes = [
            models.Index(fields=['date', 'status']),
            models.Index(fields=['branch', 'date']),
        ]

    def __str__(self):
        return f"{self.user.username} - {self.date} - {self.status}"

    def recalculate_status(self):
        """
        Calculates and returns the appropriate status for an Attendance record based on:
        - Approved Leave Requests
        - User / Role Shift timings (shift_start_time & shift_end_time)
        - Check-in delay vs grace period (Permission Requests)
        - Check-out / worked duration vs shift length (Half Day / Absent / Present)
        """
        from attendance.models import LeaveRequest, PermissionRequest, GlobalPermissionPolicy
        from users.models import RoleShiftPolicy
        import datetime
        from django.utils import timezone

        # 1. Get User / Role Shift Timings
        shift_start = self.user.shift_start_time
        shift_end = self.user.shift_end_time
        if not shift_start or not shift_end:
            try:
                policy = RoleShiftPolicy.get_policy_for_role(self.user.role)
                shift_start = shift_start or policy.shift_start_time
                shift_end = shift_end or policy.shift_end_time
            except Exception:
                pass
        
        if not shift_start:
            shift_start = datetime.time(9, 0)
        elif isinstance(shift_start, str):
            shift_start = datetime.time.fromisoformat(shift_start)
        if not shift_end:
            shift_end = datetime.time(17, 0)
        elif isinstance(shift_end, str):
            shift_end = datetime.time.fromisoformat(shift_end)

        global_policy = GlobalPermissionPolicy.get_policy()
        grace_mins = global_policy.grace_period_minutes or 15

        # 2. Fetch approved permissions for this user & date (excuses late check-in & adjusts required hours)
        approved_perms = list(PermissionRequest.objects.filter(
            user=self.user,
            date=self.date,
            status='approved'
        ))
        has_approved_perm = bool(approved_perms)
        approved_perm_mins = 0.0
        for perm in approved_perms:
            p_start = datetime.datetime.combine(self.date, perm.start_time)
            p_end = datetime.datetime.combine(self.date, perm.end_time)
            if p_end > p_start:
                approved_perm_mins += (p_end - p_start).total_seconds() / 60.0

        # 3. Check-In Late Evaluation
        is_late_check_in = False
        if self.check_in:
            check_in_local = timezone.localtime(self.check_in)
            shift_datetime = timezone.make_aware(
                datetime.datetime.combine(self.date, shift_start),
                timezone.get_current_timezone()
            )
            delay_mins = (check_in_local - shift_datetime).total_seconds() / 60.0

            if delay_mins > grace_mins and not has_approved_perm:
                is_late_check_in = True

        # 4. Check-Out / Worked Duration Evaluation
        today = timezone.localdate()
        if not self.check_in and not self.check_out:
            if self.status not in ('week_off', 'on_leave'):
                self.status = 'absent'
            return self.status

        if self.check_in and self.check_out:
            worked_mins = (self.check_out - self.check_in).total_seconds() / 60.0
            if worked_mins < 0:
                worked_mins += 24 * 60  # Overnight shift where check_out was stored on same date
            
            start_mins = shift_start.hour * 60 + shift_start.minute
            end_mins = shift_end.hour * 60 + shift_end.minute
            if end_mins == start_mins:
                shift_duration_mins = 8 * 60  # Fallback to standard 8-hour shift if start == end
            else:
                if end_mins < start_mins:
                    end_mins += 24 * 60  # Overnight shift
                shift_duration_mins = end_mins - start_mins

            effective_shift_mins = max(60.0, shift_duration_mins - approved_perm_mins)
            half_day_threshold_mins = effective_shift_mins / 2.0
            full_day_tolerance_mins = max(float(grace_mins), 30.0)
            full_day_threshold_mins = max(half_day_threshold_mins, effective_shift_mins - full_day_tolerance_mins)

            # Check whether employee stayed until shift end (within tolerance)
            shift_end_dt = timezone.make_aware(
                datetime.datetime.combine(self.date, shift_end),
                timezone.get_current_timezone()
            )
            if end_mins > 24 * 60:
                shift_end_dt += datetime.timedelta(days=1)
            check_out_local = timezone.localtime(self.check_out)
            stayed_till_shift_end = check_out_local >= (shift_end_dt - datetime.timedelta(minutes=full_day_tolerance_mins))

            if worked_mins < 15:
                self.status = 'absent'
            elif worked_mins >= full_day_threshold_mins:
                self.status = 'late' if is_late_check_in else 'present'
            elif is_late_check_in and stayed_till_shift_end and worked_mins >= (effective_shift_mins * 0.75):
                # Arrived late but completed the rest of the shift (>= 75% of shift duration) until shift end
                self.status = 'late'
            elif worked_mins < half_day_threshold_mins:
                self.status = 'half_day'
            else:
                self.status = 'half_day'
        elif self.check_in and self.date < today:
            # Past date record where employee missed Check-Out (Smart 3-Step Rule):
            # - Check-In + Mid-Day done, Check-Out missed -> Half Day (proof of mid-day presence)
            # - Check-In only (NO Mid-Day & NO Check-Out) -> Absent (Admin can regularize via Manual Entry)
            if self.mid_day_time:
                self.status = 'half_day'
            else:
                self.status = 'absent'
        else:
            # Active check-in for current day (checkout not logged yet)
            # Show status as 'checked_in'; calculate final status (present/late/half_day/absent) after checkout or day end
            self.status = 'checked_in'

        return self.status



class AttendanceAuditLog(models.Model):
    attendance = models.ForeignKey(Attendance, on_delete=models.CASCADE, related_name='audit_logs')
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='attendance_edits')
    timestamp = models.DateTimeField(auto_now_add=True)
    old_status = models.CharField(max_length=50, blank=True, null=True)
    new_status = models.CharField(max_length=50)
    old_check_in_time = models.TimeField(null=True, blank=True)
    new_check_in_time = models.TimeField(null=True, blank=True)
    old_check_out_time = models.TimeField(null=True, blank=True)
    new_check_out_time = models.TimeField(null=True, blank=True)
    notes = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['-timestamp']
        verbose_name = 'Attendance Audit Log'
        verbose_name_plural = 'Attendance Audit Logs'
        indexes = [
            models.Index(fields=['-timestamp']),
        ]

    def __str__(self):
        return f"{self.attendance.user.username} - {self.attendance.date} edited by {self.edited_by.username if self.edited_by else 'System'}"



class LeaveRequest(models.Model):
    LEAVE_TYPES = (
        ('emergency', 'Emergency Leave'),
    )
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='leaves')
    leave_type = models.CharField(max_length=20, choices=LEAVE_TYPES)
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_leaves')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'status']),
            models.Index(fields=['start_date', 'end_date']),
        ]

    def __str__(self):
        return f"{self.user.username} - {self.leave_type} ({self.start_date} to {self.end_date}) - {self.status}"


class PermissionRequest(models.Model):
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='permissions')
    date = models.DateField(db_index=True)
    start_time = models.TimeField()
    end_time = models.TimeField()
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_permissions')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'date', 'status']),
            models.Index(fields=['status', 'date']),
        ]

    def __str__(self):
        return f"{self.user.username} - Permission on {self.date} ({self.start_time} - {self.end_time}) - {self.status}"


def format_duration_display(hours_val):
    try:
        hours = float(hours_val)
        h = int(hours)
        m = int(round((hours - h) * 60))
        if h > 0 and m > 0:
            return f"{h} Hour{'s' if h > 1 else ''} {m} Mins"
        elif h > 0:
            return f"{h} Hour{'s' if h > 1 else ''}"
        elif m > 0:
            return f"{m} Mins"
        return f"{hours} Hours"
    except Exception:
        return f"{hours_val} Hours"


class GlobalPermissionPolicy(models.Model):
    max_permissions_per_month = models.IntegerField(default=2, help_text="Maximum permission requests allowed per month for all employees")
    max_hours_per_permission = models.DecimalField(max_digits=4, decimal_places=2, default=2.00, help_text="Maximum hours allowed per permission request for all employees")
    late_threshold_for_half_day_deduction = models.IntegerField(default=1, help_text="Number of late check-ins per month that trigger half-day salary deduction")
    grace_period_minutes = models.IntegerField(default=15, help_text="Global grace period in minutes before marked Late")
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        verbose_name = "Global Permission Policy"
        verbose_name_plural = "Global Permission Policies"

    def __str__(self):
        return f"Global Policy: {self.max_permissions_per_month} per month, max {self.formatted_max_hours}"

    @property
    def formatted_max_hours(self):
        return format_duration_display(self.max_hours_per_permission)

    _cached_policy = None

    @classmethod
    def get_policy(cls):
        if cls._cached_policy is None:
            policy, _ = cls.objects.get_or_create(id=1, defaults={
                'max_permissions_per_month': 2,
                'max_hours_per_permission': 2.00,
                'late_threshold_for_half_day_deduction': 1,
                'grace_period_minutes': 15,
            })
            cls._cached_policy = policy
        return cls._cached_policy

    def save(self, *args, **kwargs):
        GlobalPermissionPolicy._cached_policy = None
        super().save(*args, **kwargs)


class SalaryConfig(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='salary_config')
    monthly_base_salary = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    late_deduction_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00) # Deduction per late check-in
    lop_deduction_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00) # Deduction per LOP day (e.g. Base Salary / days in month)
    max_permissions_per_month = models.IntegerField(default=2, help_text="Maximum permission requests allowed per month")
    max_hours_per_permission = models.DecimalField(max_digits=4, decimal_places=2, default=2.00, help_text="Maximum hours allowed per permission request")

    def get_dynamic_rates(self, year=None, month=None):
        import calendar
        from django.utils import timezone
        today = timezone.localdate()
        y = year or today.year
        m = month or today.month
        days_in_month = calendar.monthrange(y, m)[1]
        base = self.monthly_base_salary or Decimal('0.00')
        if base > 0 and days_in_month > 0:
            lop_rate = (base / Decimal(str(days_in_month))).quantize(Decimal('0.01'))
            late_rate = (lop_rate / Decimal('2')).quantize(Decimal('0.01'))
        else:
            lop_rate = self.lop_deduction_amount or Decimal('0.00')
            late_rate = self.late_deduction_amount or Decimal('0.00')
        return lop_rate, late_rate, days_in_month

    @property
    def calculated_lop_rate(self):
        lop_rate, _, _ = self.get_dynamic_rates()
        return lop_rate

    @property
    def calculated_late_rate(self):
        _, late_rate, _ = self.get_dynamic_rates()
        return late_rate

    def __str__(self):
        return f"{self.user.username} - Base: {self.monthly_base_salary}"


class MonthlyPayroll(models.Model):
    STATUS_CHOICES = (
        ('draft', 'Draft'),
        ('paid', 'Paid'),
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='payrolls')
    month = models.IntegerField() # 1-12
    year = models.IntegerField()
    present_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'))
    absent_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'))
    late_days = models.IntegerField(default=0)
    approved_leaves = models.IntegerField(default=0)
    unapproved_leaves = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'))
    
    base_salary = models.DecimalField(max_digits=10, decimal_places=2)
    allowances = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    deductions = models.DecimalField(max_digits=10, decimal_places=2, default=0.00) # LOP and Late mark cuts
    net_salary = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    processed_at = models.DateTimeField(auto_now_add=True)
    processed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='processed_payrolls')

    class Meta:
        unique_together = ('user', 'month', 'year')
        ordering = ['-year', '-month']
        indexes = [
            models.Index(fields=['month', 'year', 'status']),
            models.Index(fields=['year', 'month', 'status', 'user']),
        ]

    @property
    def late_deduction_amount(self):
        import calendar
        from decimal import Decimal
        if not self.late_days:
            return Decimal('0.00')
        days_in_month = calendar.monthrange(self.year, self.month)[1] if (self.year and self.month) else 30
        per_day_rate = self.base_salary / Decimal(str(days_in_month)) if (self.base_salary > 0 and days_in_month > 0) else Decimal('0')
        half_day_rate = per_day_rate / Decimal('2')
        global_policy = GlobalPermissionPolicy.get_policy()
        late_thresh = max(1, global_policy.late_threshold_for_half_day_deduction or 1)
        late_half_days = Decimal(str(self.late_days // late_thresh))
        return (late_half_days * half_day_rate).quantize(Decimal('0.01'))

    @property
    def lop_days(self):
        return float(self.unapproved_leaves or 0)

    @property
    def lop_deduction_amount(self):
        return max(Decimal('0.00'), self.deductions - self.late_deduction_amount)

    @property
    def payable_days(self):
        import calendar
        days_in_month = calendar.monthrange(self.year, self.month)[1] if (self.year and self.month) else 31
        return max(0.0, float(days_in_month) - float(self.lop_days or 0))

    @property
    def total_days_in_month(self):
        import calendar
        if self.year and self.month:
            return calendar.monthrange(self.year, self.month)[1]
        return 31

    def __str__(self):
        return f"{self.user.username} - {self.month}/{self.year} - Net: {self.net_salary} ({self.status})"


class SalaryAdvance(models.Model):
    PAYMENT_MODES = (
        ('cash', 'Cash'),
        ('upi', 'UPI'),
        ('bank', 'Bank Transfer'),
    )
    STATUS_CHOICES = (
        ('pending', 'Pending Settlement'),
        ('partially_settled', 'Partially Settled'),
        ('settled', 'Settled'),
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='salary_advances')
    month = models.IntegerField()  # 1-12 (strictly same-month settlement)
    year = models.IntegerField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    settled_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    date_given = models.DateField()
    payment_mode = models.CharField(max_length=20, choices=PAYMENT_MODES, default='cash')
    notes = models.TextField(blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_salary_advances')
    created_at = models.DateTimeField(auto_now_add=True)
    settled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='settled_salary_advances')
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-year', '-month', '-date_given', '-created_at']
        indexes = [
            models.Index(fields=['user', 'year', 'month', 'status']),
            models.Index(fields=['year', 'month', 'status']),
        ]

    @property
    def remaining_amount(self):
        return max(Decimal('0.00'), (self.amount or Decimal('0.00')) - (self.settled_amount or Decimal('0.00')))

    def __str__(self):
        return f"{self.user.username} - Rs.{self.amount} (Settled: Rs.{self.settled_amount}) ({self.month}/{self.year}) - {self.status}"
