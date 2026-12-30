import base64
import json
import csv
from io import BytesIO
from PIL import Image
import logging

logger = logging.getLogger(__name__)
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.utils import timezone
from django.contrib import messages
from django.http import JsonResponse, HttpResponse, Http404
from django.core.files.base import ContentFile
from django.db.models import Count, Exists, F, Min, OuterRef, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.conf import settings
from users.models import User
from core.models import Branch
from .models import Attendance, LeaveRequest, PermissionRequest, SalaryConfig, MonthlyPayroll, GlobalPermissionPolicy, AttendanceAuditLog, SalaryAdvance
import datetime
import calendar
from decimal import Decimal
from django.db import transaction

_last_auto_update_time = None

def get_file_from_base64(base64_str, filename):
    if not base64_str:
        return None
    try:
        if ';base64,' in base64_str:
            format, imgstr = base64_str.split(';base64,')
            img_data = base64.b64decode(imgstr)
            
            # Load with Pillow to resize and compress
            img = Image.open(BytesIO(img_data))
            
            # Convert to RGB mode if RGBA/PNG
            if img.mode != 'RGB':
                img = img.convert('RGB')
            
            # Resize if dimensions exceed 480px for fast upload & minimal Cloudinary latency
            max_size = 480
            if img.width > max_size or img.height > max_size:
                img.thumbnail((max_size, max_size), Image.Resampling.BILINEAR)
            
            # Compress and save to buffer as JPEG
            output = BytesIO()
            img.save(output, format='JPEG', quality=65)
            output.seek(0)
            
            return ContentFile(output.read(), name=f"{filename}.jpg")
    except Exception as e:
        logger.error(f"Error parsing/compressing base64 image: {e}")
    return None

def _build_staff_search_q(query, prefix='', include_branch=False):
    """Build a Q filter matching single terms AND multi-word full names (e.g. 'Aarav Reddy')."""
    tokens = [t for t in (query or '').strip().split() if t]
    if not tokens:
        return Q()

    combined = Q()
    for token in tokens:
        clean_tok = token.lstrip('@') if token.startswith('@') and len(token) > 1 else token
        token_q = (
            Q(**{f'{prefix}first_name__icontains': clean_tok}) |
            Q(**{f'{prefix}last_name__icontains': clean_tok}) |
            Q(**{f'{prefix}username__icontains': clean_tok}) |
            Q(**{f'{prefix}employee_id__icontains': clean_tok})
        )
        if include_branch:
            token_q |= Q(**{f'{prefix}active_branch__name__icontains': clean_tok})
        combined &= token_q
    return combined


def is_owner(user):
    if not user or not user.is_authenticated:
        return False
    return user.is_owner()

def is_manager_or_owner(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_owner() or user.is_regional_manager:
        return True
    return user.is_manager()

def auto_update_past_attendance_statuses():
    global _last_auto_update_time
    import time
    now_ts = time.time()
    if _last_auto_update_time and (now_ts - _last_auto_update_time) < 600:
        return
    _last_auto_update_time = now_ts
    try:
        today = timezone.localdate()
        recent_past_cutoff = today - datetime.timedelta(days=7)
        past_records = list(Attendance.objects.filter(
            date__gte=recent_past_cutoff,
            date__lt=today,
            status='checked_in'
        ).select_related('user', 'branch'))
        if not past_records:
            return
            
        updated_atts = []
        for att in past_records:
            att.recalculate_status()
            updated_atts.append(att)
        if updated_atts:
            Attendance.objects.bulk_update(updated_atts, ['status'])
    except Exception as e:
        logger.error(f"Error auto updating past attendance statuses: {e}")

@login_required
def attendance_dashboard(request):
    auto_update_past_attendance_statuses()
    today = timezone.localdate()
    # Single query for recent history (past 10 days) — also gives today's record without a duplicate query
    recent_attendance = list(
        Attendance.objects.filter(user=request.user).select_related('branch').order_by('-date')[:10]
    )
    attendance = next((r for r in recent_attendance if r.date == today), None)
    
    is_owner_or_manager = is_manager_or_owner(request.user)
    
    context = {
        'attendance': attendance,
        'recent_attendance': recent_attendance,
        'today': today,
        'is_owner_or_manager': is_owner_or_manager,
    }
    
    if is_owner_or_manager:
        # Fetch Admin/Manager Overview Statistics
        if is_owner(request.user):
            branch_users = User.objects.filter(is_active=True)
            branches = None
        else:
            branches = list(request.user.get_accessible_branches())
            branch_users = User.objects.filter(
                Q(branches__in=branches) | Q(active_branch__in=branches),
                is_active=True
            ).distinct()
            
        total_staff_count = branch_users.count()
        
        # Today's checkins (single aggregate query instead of 4 separate COUNT queries)
        today_records = Attendance.objects.filter(date=today)
        if not is_owner(request.user):
            today_records = today_records.filter(
                Q(branch__in=branches) | Q(user__branches__in=branches) | Q(user__active_branch__in=branches)
            ).distinct()
            
        today_stats = today_records.aggregate(
            checked_in_cnt=Count('id', filter=Q(check_in__isnull=False)),
            late_cnt=Count('id', filter=Q(status='late')),
            half_day_cnt=Count('id', filter=Q(status='half_day')),
            leave_cnt=Count('id', filter=Q(status='on_leave')),
        )
        checked_in_count = today_stats['checked_in_cnt'] or 0
        late_count = today_stats['late_cnt'] or 0
        half_day_count = today_stats['half_day_cnt'] or 0
        leave_count = today_stats['leave_cnt'] or 0
        absent_count = max(0, total_staff_count - (checked_in_count + leave_count))
            
        # Pending approvals - ONLY FOR ADMIN (OWNER)
        if is_owner(request.user):
            pending_perms_qs = PermissionRequest.objects.filter(status='pending').select_related('user')
            pending_permissions_list = list(pending_perms_qs[:5])
            pending_permissions_count = (
                pending_perms_qs.count() if len(pending_permissions_list) == 5 else len(pending_permissions_list)
            )
        else:
            pending_permissions_list = []
            pending_permissions_count = 0
            
        context.update({
            'total_staff_count': total_staff_count,
            'checked_in_count': checked_in_count,
            'late_count': late_count,
            'half_day_count': half_day_count,
            'leave_count': leave_count,
            'absent_count': absent_count,
            'pending_leaves_count': 0,
            'pending_permissions_count': pending_permissions_count,
            'pending_leaves': [],
            'pending_permissions': pending_permissions_list,
        })
    else:
        # Fetch Staff Personal Dashboard Statistics (for current month)
        start_of_month = today.replace(day=1)
        personal_month_atts = Attendance.objects.filter(
            user=request.user, 
            date__range=(start_of_month, today)
        )
        
        present_cnt = personal_month_atts.filter(status='present').count()
        late_cnt = personal_month_atts.filter(status='late').count()
        half_day_cnt = personal_month_atts.filter(status='half_day').count()
        leave_cnt = personal_month_atts.filter(status='on_leave').count()
        
        # Calculate absent days in this month up to today
        total_days_passed = (today - start_of_month).days + 1
        recorded_days = personal_month_atts.count()
        
        unrecorded_leaves = 0
        
        absent_cnt = total_days_passed - recorded_days - unrecorded_leaves
        if absent_cnt < 0:
            absent_cnt = 0
            
        # Recent personal payslips (only valid periods from joining up to current month)
        start_y, start_m = _get_user_payroll_start_period(request.user)
        payslips = MonthlyPayroll.objects.filter(
            user=request.user
        ).filter(
            Q(year__lt=today.year) | Q(year=today.year, month__lte=today.month)
        ).filter(
            Q(year__gt=start_y) | Q(year=start_y, month__gte=start_m)
        ).order_by('-year', '-month')[:6]
        
        # Salary config
        sal_config = SalaryConfig.objects.filter(user=request.user).first()
        
        context.update({
            'present_cnt': present_cnt,
            'late_cnt': late_cnt,
            'half_day_cnt': half_day_cnt,
            'leave_cnt': leave_cnt,
            'absent_cnt': absent_cnt,
            'payslips': payslips,
            'sal_config': sal_config,
        })
        
    return render(request, 'attendance/dashboard.html', context)

def _parse_coord(val):
    if val is None or val == '':
        return None
    try:
        return Decimal(str(round(float(val), 6)))
    except (ValueError, TypeError, Exception):
        return None

@login_required
def check_in(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            photo_data = data.get('photo')
            lat = _parse_coord(data.get('lat'))
            lng = _parse_coord(data.get('lng'))
            
            today = timezone.localdate()
            
            # Check if already checked in
            existing = Attendance.objects.filter(user=request.user, date=today).first()
            if existing and existing.check_in:
                return JsonResponse({'success': False, 'message': 'Already checked in for today.'})
            
            # Parse photo file
            photo_file = get_file_from_base64(photo_data, f"{request.user.username}_checkin_{today}")
            if not photo_file:
                return JsonResponse({'success': False, 'message': 'Photo capture is required.'})
            
            # Check if user has active branch
            branch = request.user.active_branch
            if not branch:
                # If active_branch is not set, use the first branch assigned to them
                branch = request.user.branches.first()
                if not branch and (is_owner(request.user) or getattr(request.user, 'has_all_branches', False)):
                    branch = Branch.objects.first()
                if not branch:
                    return JsonResponse({'success': False, 'message': 'No branch assigned to user. Please contact admin.'})
            
            # Check-in time threshold for late mark (using user's specific shift and grace period)
            now = timezone.localtime(timezone.now())
            # Tiered late / half-day / absent status evaluation
            shift_start = request.user.shift_start_time or datetime.time(9, 0)
            global_policy = GlobalPermissionPolicy.get_policy()
            grace_mins = global_policy.grace_period_minutes
            
            local_shift_datetime = timezone.make_aware(
                datetime.datetime.combine(today, shift_start),
                timezone.get_current_timezone()
            )
            
            delay_minutes = (now - local_shift_datetime).total_seconds() / 60.0

            status = 'checked_in'
            on_leave = False
            if on_leave:
                status = 'on_leave'

            try:
                if existing:
                    existing.check_in = timezone.now()
                    existing.check_in_photo = photo_file
                    existing.check_in_lat = lat
                    existing.check_in_lng = lng
                    existing.status = status
                    existing.save()
                    att = existing
                else:
                    att = Attendance.objects.create(
                        user=request.user,
                        branch=branch,
                        date=today,
                        check_in=timezone.now(),
                        check_in_photo=photo_file,
                        check_in_lat=lat,
                        check_in_lng=lng,
                        status=status
                    )
            except Exception as save_err:
                logger.error(f"Error saving check-in photo to storage: {save_err}")
                if existing:
                    existing.check_in = timezone.now()
                    existing.check_in_lat = lat
                    existing.check_in_lng = lng
                    existing.status = status
                    existing.save()
                    att = existing
                else:
                    att = Attendance.objects.create(
                        user=request.user,
                        branch=branch,
                        date=today,
                        check_in=timezone.now(),
                        check_in_lat=lat,
                        check_in_lng=lng,
                        status=status
                    )
                
            return JsonResponse({
                'success': True, 
                'message': 'Checked in successfully!', 
                'status': att.status,
                'time': timezone.localtime(att.check_in).strftime('%I:%M %p')
            })
        except Exception as e:
            logger.error(f"Check-in error: {e}")
            return JsonResponse({'success': False, 'message': str(e)})
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})

@login_required
def mid_day_check(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            photo_data = data.get('photo')
            lat = _parse_coord(data.get('lat'))
            lng = _parse_coord(data.get('lng'))
            
            today = timezone.localdate()
            
            # Fetch existing attendance record
            attendance = Attendance.objects.filter(user=request.user, date=today).first()
            if not attendance:
                return JsonResponse({'success': False, 'message': 'Please check-in first before mid-day verification.'})
            
            if attendance.mid_day_time:
                return JsonResponse({'success': False, 'message': 'Mid-day verification already completed.'})
            
            photo_file = get_file_from_base64(photo_data, f"{request.user.username}_midday_{today}")
            if not photo_file:
                return JsonResponse({'success': False, 'message': 'Photo capture is required.'})
                
            now_dt = timezone.now()
            attendance.mid_day_time = now_dt
            attendance.mid_day_photo = photo_file
            attendance.mid_day_lat = lat
            attendance.mid_day_lng = lng
            
            # If a manual edit had previously set check_out prior to this mid-day verification, clear it
            if attendance.check_out and attendance.check_out <= now_dt:
                attendance.check_out = None
                attendance.check_out_photo = None
                attendance.check_out_lat = None
                attendance.check_out_lng = None
                attendance.recalculate_status()
                
            try:
                attendance.mid_day_photo = photo_file
                attendance.save()
            except Exception as save_err:
                logger.error(f"Error saving mid-day photo to storage: {save_err}")
                attendance.mid_day_photo = None
                attendance.save()
            
            return JsonResponse({
                'success': True, 
                'message': 'Mid-day verification completed successfully!', 
                'time': timezone.localtime(attendance.mid_day_time).strftime('%I:%M %p')
            })
        except Exception as e:
            logger.error(f"Mid-day check error: {e}")
            return JsonResponse({'success': False, 'message': str(e)})
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})

@login_required
def check_out(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            photo_data = data.get('photo')
            lat = _parse_coord(data.get('lat'))
            lng = _parse_coord(data.get('lng'))
            
            today = timezone.localdate()
            
            # Fetch existing attendance record
            attendance = Attendance.objects.filter(user=request.user, date=today).first()
            if not attendance:
                return JsonResponse({'success': False, 'message': 'Please check-in first before checking out.'})
            
            if attendance.check_out:
                return JsonResponse({'success': False, 'message': 'Already checked out for today.'})
            
            photo_file = get_file_from_base64(photo_data, f"{request.user.username}_checkout_{today}")
            if not photo_file:
                return JsonResponse({'success': False, 'message': 'Photo capture is required.'})
                
            now_dt = timezone.now()
            attendance.check_out = now_dt
            attendance.check_out_photo = photo_file
            attendance.check_out_lat = lat
            attendance.check_out_lng = lng

            # Automatically calculate attendance status based on shift & worked duration
            attendance.recalculate_status()
            try:
                attendance.check_out_photo = photo_file
                attendance.save()
            except Exception as save_err:
                logger.error(f"Error saving check-out photo to storage: {save_err}")
                attendance.check_out_photo = None
                attendance.save()
            
            return JsonResponse({
                'success': True, 
                'message': 'Checked out successfully!', 
                'time': timezone.localtime(attendance.check_out).strftime('%I:%M %p')
            })
        except Exception as e:
            logger.error(f"Check-out error: {e}")
            return JsonResponse({'success': False, 'message': str(e)})
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})


# --- Leave Views (Disabled) ---

@login_required
def leave_list(request):
    raise Http404("Leave management is disabled.")

@login_required
def leave_request(request):
    raise Http404("Leave management is disabled.")

@login_required
def leave_approve(request, pk, action):
    raise Http404("Leave management is disabled.")


# --- Permission Views ---

@login_required
def permission_list(request):
    user = request.user
    my_permissions = list(PermissionRequest.objects.filter(user=user).order_by('-created_at'))
    
    pending_perms = []
    past_perms_page = None
    
    # Get user's accessible branches (and cache for sidebar)
    branches = list(user.get_accessible_branches())
    if user.is_superuser or user.has_all_branches or user.is_owner():
        user._accessible_branches_list_cache = branches
    
    # Filter variables for past permissions
    q_perm = request.GET.get('q_perm', '').strip()
    branch_perm = request.GET.get('branch_perm', '').strip()
    
    if is_owner(user):
        pending_perms = list(PermissionRequest.objects.filter(status='pending').exclude(user=user).select_related('user', 'approved_by'))
        past_perms_qs = PermissionRequest.objects.exclude(status='pending').exclude(user=user).select_related('user', 'approved_by')
    else:
        pending_perms = []
        past_perms_qs = PermissionRequest.objects.none()

    # Apply search/filters
    if q_perm:
        past_perms_qs = past_perms_qs.filter(_build_staff_search_q(q_perm, prefix='user__'))
    if branch_perm:
        past_perms_qs = past_perms_qs.filter(user__branches__id=branch_perm)
        
    past_perms_qs = past_perms_qs.order_by('-created_at')
    
    # Pagination for past permissions
    from django.core.paginator import Paginator
    paginator = Paginator(past_perms_qs, 10)
    page_number = request.GET.get('page')
    past_perms_page = paginator.get_page(page_number)
    
    # Load global permission policy limits
    global_policy = GlobalPermissionPolicy.get_policy()
    max_permissions = global_policy.max_permissions_per_month
    max_hours = global_policy.max_hours_per_permission

    # Count how many permissions the user has requested/approved in the current month (computed in-memory from my_permissions)
    now_local = timezone.localtime()
    today_date = now_local.date()
    _, last_day = calendar.monthrange(today_date.year, today_date.month)
    current_month_start = today_date.replace(day=1).strftime('%Y-%m-%d')
    current_month_end = today_date.replace(day=last_day).strftime('%Y-%m-%d')
    current_month_name = today_date.strftime('%B %Y')

    # Auto-default start/end time & AM/PM from current local time (rounded up to next 5-min slot)
    now_total_mins = now_local.hour * 60 + now_local.minute
    rounded_start_mins = min(((now_total_mins + 4) // 5) * 5, 23 * 60 + 55)
    rounded_end_mins = min(rounded_start_mins + 60, 23 * 60 + 55)

    def _split_12h(total_m):
        h24, m = divmod(total_m, 60)
        period = 'PM' if h24 >= 12 else 'AM'
        h12 = h24 % 12 or 12
        return f'{h12:02d}', f'{m:02d}', period, f'{h24:02d}:{m:02d}'

    def_sh, def_sm, def_sp, def_s_hhmm = _split_12h(rounded_start_mins)
    def_eh, def_em, def_ep, def_e_hhmm = _split_12h(rounded_end_mins)

    permissions_used_this_month = sum(
        1 for p in my_permissions
        if p.date.year == today_date.year and p.date.month == today_date.month and p.status != 'rejected'
    )
        
    context = {
        'my_permissions': my_permissions,
        'pending_perms': pending_perms,
        'past_perms': past_perms_page,
        'branches': branches,
        'q_perm': q_perm,
        'selected_branch_id': branch_perm,
        'global_policy': global_policy,
        'max_permissions': max_permissions,
        'max_hours': max_hours,
        'permissions_used_this_month': permissions_used_this_month,
        'today_date_str': today_date.strftime('%Y-%m-%d'),
        'current_month_start': current_month_start,
        'current_month_end': current_month_end,
        'current_month_name': current_month_name,
        'default_start_hour': def_sh,
        'default_start_min': def_sm,
        'default_start_period': def_sp,
        'default_start_hhmm': def_s_hhmm,
        'default_end_hour': def_eh,
        'default_end_min': def_em,
        'default_end_period': def_ep,
        'default_end_hhmm': def_e_hhmm,
        'server_now_total_mins': now_total_mins,
        'is_owner': is_owner(user),
        'is_owner_or_manager': is_manager_or_owner(user),
    }
    return render(request, 'attendance/permission_list.html', context)

@login_required
def update_global_permission_policy(request):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access: Admin privilege required.')
        return redirect('attendance:permission_list')
        
    if request.method == 'POST':
        try:
            max_perms = int(request.POST.get('max_permissions_per_month', 2))
            max_hours = Decimal(request.POST.get('max_hours_per_permission', '2.00'))
            grace_mins = int(request.POST.get('grace_period_minutes', 15))
            late_thresh = int(request.POST.get('late_threshold_for_half_day_deduction', 1))
            
            if max_perms < 1:
                messages.error(request, 'Max permissions per month must be at least 1.')
                return redirect('attendance:permission_list')
            if max_hours <= 0:
                messages.error(request, 'Max hours per permission must be greater than 0.')
                return redirect('attendance:permission_list')
            if grace_mins < 0:
                messages.error(request, 'Grace period minutes cannot be negative.')
                return redirect('attendance:permission_list')
            if late_thresh < 1:
                messages.error(request, 'Late threshold must be at least 1.')
                return redirect('attendance:permission_list')
                
            policy = GlobalPermissionPolicy.get_policy()
            policy.max_permissions_per_month = max_perms
            policy.max_hours_per_permission = max_hours
            policy.grace_period_minutes = grace_mins
            policy.late_threshold_for_half_day_deduction = late_thresh
            policy.updated_by = request.user
            policy.save()
            
            # Sync all User objects so global grace period applies everywhere
            User.objects.all().update(grace_period_minutes=grace_mins)
            
            # Sync all SalaryConfig objects so that user defaults stay aligned
            SalaryConfig.objects.all().update(
                max_permissions_per_month=max_perms,
                max_hours_per_permission=max_hours
            )
            
            from .models import format_duration_display
            policy_dur_str = format_duration_display(max_hours)
            
            messages.success(
                request,
                f'Global policy updated! Grace period: {grace_mins} mins, {max_perms} perms/month ({policy_dur_str} max), {late_thresh} Lates = 0.5 Day Cut.'
            )
        except Exception as e:
            messages.error(request, f'Failed to update global permission policy: {e}')
            
    return redirect('attendance:permission_list')

@login_required
def permission_request(request):
    if request.method == 'POST':
        date_str = request.POST.get('date')
        start_time_str = request.POST.get('start_time')
        end_time_str = request.POST.get('end_time')
        reason = request.POST.get('reason')
        
        try:
            date_val = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
            start_time = datetime.datetime.strptime(start_time_str, '%H:%M').time()
            end_time = datetime.datetime.strptime(end_time_str, '%H:%M').time()
            
            # 0. Validate that date is within current month and not in the past
            now_local = timezone.localtime()
            today_date = now_local.date()
            if date_val.year != today_date.year or date_val.month != today_date.month:
                messages.error(
                    request,
                    f'Failed to submit request: Permission can only be applied for dates within the current month ({today_date.strftime("%B %Y")}).'
                )
                return redirect('attendance:permission_list')

            if date_val < today_date:
                messages.error(
                    request,
                    'Time is already passed. Please select from the present and future time only.'
                )
                return redirect('attendance:permission_list')

            # 1. Calculate duration and validate start time & hourly limit
            start_dt = datetime.datetime.combine(date_val, start_time)
            end_dt = datetime.datetime.combine(date_val, end_time)
            start_dt_aware = timezone.make_aware(start_dt, timezone.get_current_timezone())
            if start_dt_aware < now_local.replace(second=0, microsecond=0):
                messages.error(
                    request,
                    'Time is already passed. Please select from the present and future time only.'
                )
                return redirect('attendance:permission_list')

            if end_dt <= start_dt:
                messages.error(request, 'Failed to submit request: End time must be after start time.')
                return redirect('attendance:permission_list')
                
            duration_hours = Decimal(str((end_dt - start_dt).total_seconds() / 3600.0))
            
            global_policy = GlobalPermissionPolicy.get_policy()
            max_hours = global_policy.max_hours_per_permission
            max_perms = global_policy.max_permissions_per_month
                
            if duration_hours > max_hours:
                from .models import format_duration_display
                req_dur_str = format_duration_display(duration_hours)
                limit_dur_str = format_duration_display(max_hours)
                messages.error(
                    request,
                    f'Failed to submit request: Duration ({req_dur_str}) '
                    f'exceeds your permitted limit of {limit_dur_str} per request.'
                )
                return redirect('attendance:permission_list')
                
            # 2. Validate duplicate/overlapping slots & monthly quota atomically (prevents double-submit races)
            with transaction.atomic():
                # Lock user row so concurrent double-clicks serialize cleanly
                User.objects.select_for_update().filter(pk=request.user.pk).exists()

                overlapping = PermissionRequest.objects.filter(
                    user=request.user,
                    date=date_val,
                    start_time__lt=end_time,
                    end_time__gt=start_time,
                ).exclude(status='rejected').first()

                if overlapping:
                    existing_slot = f"{overlapping.start_time.strftime('%I:%M %p')} - {overlapping.end_time.strftime('%I:%M %p')}"
                    messages.error(
                        request,
                        f'Duplicate or overlapping permission request: You already have a {overlapping.get_status_display().lower()} '
                        f'permission on {date_val.strftime("%d-%m-%Y")} for {existing_slot}. Please choose a different time slot.'
                    )
                    return redirect('attendance:permission_list')

                existing_perms_count = PermissionRequest.objects.filter(
                    user=request.user,
                    date__year=date_val.year,
                    date__month=date_val.month
                ).exclude(status='rejected').count()
                
                if existing_perms_count >= max_perms:
                    messages.error(
                        request,
                        f'Failed to submit request: You have already used your quota of '
                        f'{existing_perms_count} / {max_perms} permissions for the month of {date_val.strftime("%B %Y")}.'
                    )
                    return redirect('attendance:permission_list')
                
                PermissionRequest.objects.create(
                    user=request.user,
                    date=date_val,
                    start_time=start_time,
                    end_time=end_time,
                    reason=reason,
                    status='pending'
                )
            messages.success(request, 'Short permission request submitted successfully.')
        except ValueError as e:
            messages.error(request, f'Invalid date or time formats: {e}')
        except Exception as e:
            messages.error(request, f'Failed to submit permission request: {e}')
            
        return redirect('attendance:permission_list')
    return redirect('attendance:permission_list')

@login_required
def permission_approve(request, pk, action):
    next_url = request.GET.get('next') or request.POST.get('next') or request.META.get('HTTP_REFERER') or 'attendance:permission_list'
    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.GET.get('ajax') == '1'
    
    if not is_owner(request.user):
        msg = 'Unauthorized access. Only Admin can approve or reject permission requests.'
        if is_ajax:
            return JsonResponse({'success': False, 'message': msg}, status=403)
        messages.error(request, msg)
        return redirect(next_url)
        
    perm = get_object_or_404(PermissionRequest, pk=pk)
            
    try:
        if action == 'approve':
            perm.status = 'approved'
            perm.approved_by = request.user
            perm.save()
            msg = f'Permission for {perm.user.username} approved.'
            if not is_ajax:
                messages.success(request, msg)
        elif action == 'reject':
            perm.status = 'rejected'
            perm.approved_by = request.user
            perm.save()
            msg = f'Permission for {perm.user.username} rejected.'
            if not is_ajax:
                messages.success(request, msg)
        else:
            msg = 'Invalid action.'
            if is_ajax:
                return JsonResponse({'success': False, 'message': msg}, status=400)
            messages.error(request, msg)
            return redirect(next_url)

        if is_ajax:
            return JsonResponse({'success': True, 'action': action, 'message': msg, 'pk': pk})
    except Exception as e:
        msg = f'Error processing permission approval: {e}'
        if is_ajax:
            return JsonResponse({'success': False, 'message': msg}, status=500)
        messages.error(request, msg)
        
    return redirect(next_url)


# --- Reports Views ---

@login_required
def attendance_staff_search(request):
    """Fast AJAX employee search for Attendance Reports filter (top 25 matches)."""
    if not is_manager_or_owner(request.user):
        return JsonResponse({'results': []}, status=403)

    q = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status_filter', 'active').strip()
    selected_branch = request.GET.get('branch', '').strip()

    if is_owner(request.user):
        qs = User.objects.all()
    else:
        branches = request.user.get_accessible_branches()
        qs = User.objects.filter(
            Q(branches__in=branches) | Q(active_branch__in=branches)
        ).distinct()

    if status_filter == 'active':
        qs = qs.filter(is_active=True)
    elif status_filter == 'inactive':
        qs = qs.filter(is_active=False)

    if selected_branch:
        qs = qs.filter(Q(branches__id=selected_branch) | Q(active_branch__id=selected_branch)).distinct()

    if q:
        qs = qs.filter(_build_staff_search_q(q))

    order_fields = ('employee_id', 'username') if status_filter in ('active', 'inactive') else ('-is_active', 'employee_id', 'username')
    rows = list(
        qs.values('id', 'username', 'first_name', 'last_name', 'employee_id', 'is_active')
        .order_by(*order_fields)[:25]
    )
    results = []
    for r in rows:
        full_name = f"{r['first_name'] or ''} {r['last_name'] or ''}".strip() or r['username']
        results.append({
            'id': r['id'],
            'name': full_name,
            'username': r['username'],
            'emp_id': r['employee_id'] or '',
            'is_active': bool(r['is_active']),
        })
    return JsonResponse({'results': results})


@login_required
def attendance_reports(request):
    auto_update_past_attendance_statuses()
    if not is_manager_or_owner(request.user):
        messages.error(request, 'Unauthorized access.')
        return redirect('attendance:dashboard')

    from django.core.paginator import Paginator
    status_filter = request.GET.get('status_filter', 'active').strip()
    selected_branch = request.GET.get('branch', '').strip()
    selected_user = request.GET.get('user', '').strip()
    start_date_str = request.GET.get('start_date', '').strip()
    end_date_str = request.GET.get('end_date', '').strip()
    audit_q = request.GET.get('audit_q', '').strip()
    export_type = request.GET.get('export', '').strip()

    active_tab = request.GET.get('tab', 'grid').strip()
    if active_tab not in ('grid', 'logs', 'audit'):
        active_tab = 'grid'

    today = timezone.localdate()
    start_date = today - datetime.timedelta(days=30)
    end_date = today
    if start_date_str:
        try:
            start_date = datetime.datetime.strptime(start_date_str, '%Y-%m-%d').date()
        except ValueError:
            pass
    if end_date_str:
        try:
            end_date = datetime.datetime.strptime(end_date_str, '%Y-%m-%d').date()
        except ValueError:
            pass

    grid_month = int(request.GET.get('grid_month', today.month))
    grid_year = int(request.GET.get('grid_year', today.year))
    days_in_month = calendar.monthrange(grid_year, grid_month)[1]
    day_numbers = list(range(1, days_in_month + 1))

    owner_flag = is_owner(request.user)
    branches_qs = Branch.objects.only('id', 'name').order_by('name') if (request.user.is_superuser or request.user.has_all_branches or owner_flag) else request.user.get_accessible_branches().only('id', 'name')
    branches_list = list(branches_qs)
    if request.user.is_superuser or request.user.has_all_branches or owner_flag:
        request.user._accessible_branches_list_cache = branches_list

    def _base_users_qs():
        if owner_flag:
            qs = User.objects.all()
        else:
            qs = User.objects.filter(
                Q(branches__in=branches_list) | Q(active_branch__in=branches_list)
            ).distinct()
        if status_filter == 'active':
            qs = qs.filter(is_active=True)
        elif status_filter == 'inactive':
            qs = qs.filter(is_active=False)
        return qs

    page_obj = None
    grid_data = []
    grid_page_obj = None
    audit_page_obj = None
    users_preload_json = '[]'
    selected_user_label = ''

    # ── TAB 2 / CSV: Detailed Daily Logs (only queried when on logs tab or exporting csv) ──
    if active_tab == 'logs' or export_type == 'csv':
        records = Attendance.objects.filter(date__range=(start_date, end_date)).select_related('user', 'branch')
        if not owner_flag:
            records = records.filter(
                Q(branch__in=branches_list) | Q(user__branches__in=branches_list) | Q(user__active_branch__in=branches_list)
            ).distinct()
        if selected_branch:
            records = records.filter(
                Q(branch_id=selected_branch) | Q(user__branches__id=selected_branch) | Q(user__active_branch__id=selected_branch)
            ).distinct()
        if selected_user:
            records = records.filter(user_id=selected_user)
        records = records.order_by('-date', 'user__employee_id', 'user__username')

        if export_type == 'csv':
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="attendance_report_{start_date}_{end_date}.csv"'
            writer = csv.writer(response)
            writer.writerow(['Date', 'Employee ID', 'Username', 'Branch', 'Check In', 'Check Out', 'Mid Day Check', 'Status', 'Notes'])
            for r in records:
                check_in_time = timezone.localtime(r.check_in).strftime('%I:%M %p') if r.check_in else '-'
                check_out_time = timezone.localtime(r.check_out).strftime('%I:%M %p') if r.check_out else '-'
                mid_day = timezone.localtime(r.mid_day_time).strftime('%I:%M %p') if r.mid_day_time else '-'
                branch_name = r.branch.name if r.branch else ''
                writer.writerow([
                    r.date,
                    r.user.employee_id or '',
                    r.user.username,
                    branch_name,
                    check_in_time,
                    check_out_time,
                    mid_day,
                    r.get_status_display(),
                    r.notes or ''
                ])
            return response

        records = records.only(
            'id', 'date', 'status', 'notes',
            'check_in', 'check_in_photo', 'check_in_lat', 'check_in_lng',
            'mid_day_time', 'mid_day_photo', 'mid_day_lat', 'mid_day_lng',
            'check_out', 'check_out_photo', 'check_out_lat', 'check_out_lng',
            'user__id', 'user__username', 'user__first_name', 'user__last_name',
            'user__employee_id', 'user__role', 'user__shift_start_time', 'user__shift_end_time',
            'user__date_of_joining', 'branch__id', 'branch__name',
        )
        paginator = Paginator(records, 20)
        page_obj = paginator.get_page(request.GET.get('page'))

        # Preload only top 25 staff for searchable employee picker (rest fetched via AJAX staff-search)
        base_u = _base_users_qs()
        if selected_branch:
            base_u = base_u.filter(Q(branches__id=selected_branch) | Q(active_branch__id=selected_branch)).distinct()
        u_order = ('employee_id', 'username') if status_filter in ('active', 'inactive') else ('-is_active', 'employee_id', 'username')
        top_u = list(base_u.values('id', 'username', 'first_name', 'last_name', 'employee_id', 'is_active').order_by(*u_order)[:25])
        preload_list = [
            {
                'id': r['id'],
                'name': f"{r['first_name'] or ''} {r['last_name'] or ''}".strip() or r['username'],
                'username': r['username'],
                'emp_id': r['employee_id'] or '',
                'is_active': bool(r['is_active']),
            }
            for r in top_u
        ]
        if selected_user:
            sel_match = next((x for x in preload_list if str(x['id']) == selected_user), None)
            if not sel_match:
                sel_row = User.objects.filter(id=selected_user).values('id', 'username', 'first_name', 'last_name', 'employee_id', 'is_active').first()
                if sel_row:
                    sel_match = {
                        'id': sel_row['id'],
                        'name': f"{sel_row['first_name'] or ''} {sel_row['last_name'] or ''}".strip() or sel_row['username'],
                        'username': sel_row['username'],
                        'emp_id': sel_row['employee_id'] or '',
                        'is_active': bool(sel_row['is_active']),
                    }
                    preload_list.insert(0, sel_match)
            if sel_match:
                selected_user_label = f"{sel_match['name']} (@{sel_match['username']})"
        users_preload_json = json.dumps(preload_list)

    # ── TAB 1 / GRID CSV: Visual Monthly Grid (only queried when on grid tab or exporting grid_csv) ──
    if active_tab == 'grid' or export_type == 'grid_csv':
        is_grid_csv = export_type == 'grid_csv'
        grid_users_qs = _base_users_qs().order_by('employee_id', 'username')
        if selected_branch:
            grid_users_qs = grid_users_qs.filter(
                Q(branches__id=selected_branch) | Q(active_branch__id=selected_branch)
            ).distinct()
        if selected_user:
            grid_users_qs = grid_users_qs.filter(id=selected_user)

        if is_grid_csv:
            grid_users_qs = grid_users_qs.only(
                'id', 'username', 'first_name', 'last_name', 'employee_id',
                'shift_start_time', 'shift_end_time', 'date_of_joining',
                'monthly_off_count', 'role', 'dashboard_access', 'is_superuser'
            ).prefetch_related('branches')
            grid_users = list(grid_users_qs)
            grid_page_obj = None
        else:
            grid_users_qs = grid_users_qs.only(
                'id', 'username', 'first_name', 'last_name', 'employee_id',
                'shift_start_time', 'shift_end_time', 'date_of_joining',
                'monthly_off_count'
            )
            grid_paginator = Paginator(grid_users_qs, 10)
            grid_page_obj = grid_paginator.get_page(request.GET.get('grid_page', 1))
            grid_users = list(grid_page_obj.object_list)

        grid_users.sort(key=lambda u: (u.employee_id or '', u.username or ''))
        grid_user_ids = [u.id for u in grid_users]

        month_start = datetime.date(grid_year, grid_month, 1)
        month_end = datetime.date(grid_year, grid_month, days_in_month)
        all_grid_atts = Attendance.objects.filter(
            user_id__in=grid_user_ids,
            date__range=(month_start, month_end)
        ).only('id', 'user_id', 'date', 'status', 'notes', 'check_in', 'check_out') if grid_user_ids else []
        atts_dict = {(att.user_id, att.date.day): att for att in all_grid_atts}

        # Precompute day dates, ISO strings, and status badge metadata once (cuts 250KB -> ~65KB & removes 310 template branches)
        day_meta = [(d, datetime.date(grid_year, grid_month, d), f"{grid_year}-{grid_month:02d}-{d:02d}") for d in day_numbers]
        status_badge_meta = {
            'checked_in': ('ag-in', 'IN', 'Checked In (Active Shift)', 'checked_in'),
            'present': ('ag-p', 'P', 'Present', 'present'),
            'late': ('ag-l', 'L', 'Late Check-in', 'late'),
            'half_day': ('ag-h', 'H', 'Half Day', 'half_day'),
            'week_off': ('ag-wo', 'WO', 'Week Off (Role Monthly Allowance)', 'week_off'),
            'on_leave': ('ag-v', 'V', 'On Leave', 'on_leave'),
            'absent': ('ag-a', 'A', 'Absent / Unrecorded', 'absent'),
            'not_joined': ('ag-nj', '-', '', 'absent'),
        }

        for u in grid_users:
            u_days = []
            p_cnt = l_cnt = a_cnt = lv_cnt = h_cnt = wo_cnt = 0
            u_doj = u.date_of_joining
            u_doj_display = u_doj.strftime('%d %b %Y') if u_doj else ''
            for d, d_date, d_iso in day_meta:
                att = atts_dict.get((u.id, d))
                check_in_str = ''
                check_out_str = ''
                if att:
                    status = att.status
                    rec_id = att.id
                    notes = att.notes or ''
                    if att.check_in:
                        check_in_str = timezone.localtime(att.check_in).strftime('%H:%M')
                    if att.check_out:
                        check_out_str = timezone.localtime(att.check_out).strftime('%H:%M')
                    if status in ('present', 'checked_in'): p_cnt += 1
                    elif status == 'late': l_cnt += 1
                    elif status == 'half_day': h_cnt += 1
                    elif status == 'on_leave': lv_cnt += 1
                    elif status == 'week_off': wo_cnt += 1
                    elif status == 'absent': a_cnt += 1
                else:
                    rec_id = None
                    notes = ''
                    if u_doj and d_date < u_doj:
                        status = 'not_joined'
                    elif d_date > today:
                        status = 'future'
                    else:
                        status = 'absent'
                        a_cnt += 1

                meta = status_badge_meta.get(status)
                if meta:
                    b_cls, b_label, def_title, modal_st = meta
                    if status == 'not_joined':
                        cell_title = f"Not Joined Yet (Joining Date: {u_doj_display})"
                    elif notes:
                        cell_title = f"Note: {notes}"
                    else:
                        cell_title = def_title
                else:
                    b_cls = b_label = cell_title = modal_st = ''

                u_days.append({
                    'day': d,
                    'iso_date': d_iso,
                    'status': status,
                    'modal_status': modal_st,
                    'record_id': rec_id or 0,
                    'notes': notes,
                    'check_in_time': check_in_str,
                    'check_out_time': check_out_str,
                    'badge_cls': b_cls,
                    'badge_label': b_label,
                    'cell_title': cell_title,
                })

            grid_data.append({
                'user': u,
                'shift_start_str': u.shift_start_time.strftime('%H:%M') if u.shift_start_time else '09:00',
                'shift_end_str': u.shift_end_time.strftime('%H:%M') if u.shift_end_time else '17:00',
                'doj_iso': u_doj.strftime('%Y-%m-%d') if u_doj else '',
                'doj_display': u_doj_display,
                'days': u_days,
                'summary': {
                    'present': p_cnt,
                    'late': l_cnt,
                    'absent': a_cnt,
                    'leave': lv_cnt,
                    'half_day': h_cnt,
                    'week_off': wo_cnt,
                }
            })

        if is_grid_csv:
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="monthly_attendance_grid_{grid_month}_{grid_year}.csv"'
            writer = csv.writer(response)
            header = ['Employee ID', 'Employee Name', 'Username', 'Branch'] + [f"Day {d}" for d in day_numbers] + ['Present (P)', 'Late (L)', 'Half Day (H)', 'Leave (V)', 'Absent (A)']
            writer.writerow(header)
            status_map = {
                'checked_in': 'IN', 'present': 'P', 'late': 'L', 'half_day': 'H',
                'on_leave': 'V', 'week_off': 'WO', 'absent': 'A', 'not_joined': 'N/A', 'future': '-'
            }
            total_branches_count = len(branches_list) if owner_flag else Branch.objects.count()
            for item in grid_data:
                u = item['user']
                emp_name = f"{u.first_name} {u.last_name}".strip() or u.username
                user_branches = list(u.branches.all())
                u_b_cnt = len(user_branches)
                if getattr(u, 'has_all_branches', False) or u.is_owner() or u.role in ['owner', 'admin', 'regional_manager'] or getattr(u, 'dashboard_access', '') in ['owner', 'regional_manager'] or (total_branches_count > 0 and u_b_cnt >= total_branches_count):
                    branches_str = "All Branches"
                elif u_b_cnt > 0:
                    branches_str = ", ".join([b.name for b in user_branches])
                else:
                    branches_str = "-"
                day_cols = [status_map.get(d['status'], '-') for d in item['days']]
                summary = item['summary']
                writer.writerow([
                    u.employee_id or '', emp_name, u.username, branches_str
                ] + day_cols + [
                    summary['present'], summary['late'], summary['half_day'], summary['leave'], summary['absent']
                ])
            return response

    # ── TAB 3 / AUDIT CSV: Audit History Logs (only queried when on audit tab or exporting audit_csv) ──
    if active_tab == 'audit' or export_type == 'audit_csv':
        audit_logs_qs = AttendanceAuditLog.objects.select_related(
            'attendance', 'attendance__user', 'attendance__branch', 'edited_by'
        ).order_by('-timestamp')
        if selected_branch:
            audit_logs_qs = audit_logs_qs.filter(attendance__branch_id=selected_branch)
        if start_date_str:
            audit_logs_qs = audit_logs_qs.filter(attendance__date__gte=start_date)
        if end_date_str:
            audit_logs_qs = audit_logs_qs.filter(attendance__date__lte=end_date)
        if audit_q:
            audit_logs_qs = audit_logs_qs.filter(
                _build_staff_search_q(audit_q, prefix='attendance__user__') |
                _build_staff_search_q(audit_q, prefix='edited_by__')
            ).distinct()

        if export_type == 'audit_csv':
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="attendance_audit_logs_{today}.csv"'
            writer = csv.writer(response)
            writer.writerow([
                'Timestamp', 'Employee ID', 'Employee Name', 'Username', 'Attendance Date', 'Branch', 'Edited By',
                'Old Status', 'New Status',
                'Old Check-In Time', 'New Check-In Time',
                'Old Check-Out Time', 'New Check-Out Time',
                'Correction Notes'
            ])
            for log in audit_logs_qs:
                u = log.attendance.user
                emp_name = f"{u.first_name} {u.last_name}".strip() or u.username
                branch_name = log.attendance.branch.name if log.attendance.branch else ''
                edited_by = log.edited_by.username if log.edited_by else 'System'
                edited_time = timezone.localtime(log.timestamp).strftime('%Y-%m-%d %I:%M %p') if log.timestamp else ''
                old_in = log.old_check_in_time.strftime('%I:%M %p') if log.old_check_in_time else '-'
                new_in = log.new_check_in_time.strftime('%I:%M %p') if log.new_check_in_time else '-'
                old_out = log.old_check_out_time.strftime('%I:%M %p') if log.old_check_out_time else '-'
                new_out = log.new_check_out_time.strftime('%I:%M %p') if log.new_check_out_time else '-'
                writer.writerow([
                    edited_time, u.employee_id or '', emp_name, u.username,
                    log.attendance.date, branch_name, edited_by,
                    log.old_status or 'absent', log.new_status,
                    old_in, new_in, old_out, new_out, log.notes or ''
                ])
            return response

        audit_logs_qs = audit_logs_qs.only(
            'id', 'timestamp', 'old_status', 'new_status',
            'old_check_in_time', 'new_check_in_time',
            'old_check_out_time', 'new_check_out_time', 'notes',
            'attendance__id', 'attendance__date',
            'attendance__user__id', 'attendance__user__username',
            'attendance__user__first_name', 'attendance__user__last_name', 'attendance__user__employee_id',
            'attendance__branch__id', 'attendance__branch__name',
            'edited_by__id', 'edited_by__username',
        )
        audit_paginator = Paginator(audit_logs_qs, 20)
        audit_page_obj = audit_paginator.get_page(request.GET.get('audit_page', 1))

    context = {
        'page_obj': page_obj,
        'audit_page_obj': audit_page_obj,
        'branches': branches_list,
        'users_preload_json': users_preload_json,
        'selected_user_label': selected_user_label,
        'selected_branch': selected_branch,
        'selected_user': selected_user,
        'status_filter': status_filter,
        'audit_q': audit_q,
        'start_date_val': start_date.strftime('%Y-%m-%d'),
        'end_date_val': end_date.strftime('%Y-%m-%d'),
        'active_tab': active_tab,

        # Grid parameters
        'grid_data': grid_data,
        'grid_page_obj': grid_page_obj,
        'day_numbers': day_numbers,
        'grid_month': grid_month,
        'grid_year': grid_year,
        'months': range(1, 13),
        'years': range(today.year - 2, today.year + 1),
        'is_owner': owner_flag,
    }
    return render(request, 'attendance/reports.html', context)


@login_required
def select_my_week_offs(request):
    """
    Allows logged-in employee to select and update their own monthly Week Off dates.
    Enforces monthly_off_count limit for the current month only.
    """
    user = request.user
    today = timezone.localdate()
    month = today.month
    year = today.year
    
    if request.method == 'GET':
        import calendar
        num_days = calendar.monthrange(year, month)[1]
        
        monthly_quota = getattr(user, 'monthly_off_count', 4) or 4
        start_date = datetime.date(year, month, 1)
        end_date = datetime.date(year, month, num_days)
        
        existing_week_offs = set(
            Attendance.objects.filter(
                user=user,
                date__range=(start_date, end_date),
                status='week_off'
            ).values_list('date', flat=True)
        )
        
        existing_week_off_strs = [d.strftime('%Y-%m-%d') for d in existing_week_offs]
        
        return JsonResponse({
            'status': 'success',
            'month': month,
            'year': year,
            'monthly_quota': monthly_quota,
            'selected_count': len(existing_week_offs),
            'remaining_quota': max(0, monthly_quota - len(existing_week_offs)),
            'week_offs': existing_week_off_strs
        })
        
    elif request.method == 'POST':
        try:
            data = json.loads(request.body)
            date_strs = data.get('dates', [])
        except Exception as e:
            return JsonResponse({'status': 'error', 'message': f'Invalid request data: {str(e)}'}, status=400)
            
        import calendar
        num_days = calendar.monthrange(year, month)[1]
        start_date = datetime.date(year, month, 1)
        end_date = datetime.date(year, month, num_days)
        
        monthly_quota = getattr(user, 'monthly_off_count', 4) or 4
        
        valid_dates = []
        for ds in date_strs:
            try:
                d = datetime.datetime.strptime(ds, '%Y-%m-%d').date()
                if d.month == month and d.year == year:
                    valid_dates.append(d)
            except ValueError:
                continue
                
        valid_dates = sorted(list(set(valid_dates)))
        
        if len(valid_dates) > monthly_quota:
            return JsonResponse({
                'status': 'error',
                'message': f'You can select at most {monthly_quota} week offs for this month (you selected {len(valid_dates)}).'
            }, status=400)
            
        branch = user.active_branch or user.get_accessible_branches().first()
        if not branch:
            from core.models import Branch
            branch = Branch.objects.first()
            
        current_offs = Attendance.objects.filter(
            user=user,
            date__range=(start_date, end_date),
            status='week_off'
        )
        for att in current_offs:
            if att.date not in valid_dates:
                if not att.check_in and not att.check_out:
                    att.delete()
                else:
                    att.recalculate_status()
                    att.save()
                    
        for d in valid_dates:
            att, created = Attendance.objects.get_or_create(
                user=user,
                date=d,
                defaults={'branch': branch, 'status': 'week_off'}
            )
            if not created and not att.check_in and not att.check_out:
                att.status = 'week_off'
                att.save(update_fields=['status'])
                
        return JsonResponse({
            'status': 'success',
            'message': f'Successfully saved your Week Offs for {calendar.month_name[month]} {year}!',
            'selected_count': len(valid_dates),
            'remaining_quota': max(0, monthly_quota - len(valid_dates))
        })


# --- Salary/Payroll Views ---

@login_required
def salary_list(request):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access to salary configs.')
        return redirect('attendance:dashboard')
        
    status_filter = request.GET.get('status_filter', 'active').strip()
    users = User.objects.all()
    if status_filter == 'active':
        users = users.filter(is_active=True)
    elif status_filter == 'inactive':
        users = users.filter(is_active=False)

    q_staff = request.GET.get('q_staff', '').strip()
    branch_staff = request.GET.get('branch_staff', '').strip()
    
    if q_staff:
        users = users.filter(_build_staff_search_q(q_staff))
    if branch_staff:
        users = users.filter(branches__id=branch_staff).distinct()

    order_fields = ('employee_id', 'username') if status_filter in ('active', 'inactive') else ('-is_active', 'employee_id', 'username')
    users = (
        users.select_related('salary_config', 'active_branch')
        .prefetch_related('branches')
        .only(
            'id', 'username', 'first_name', 'last_name', 'employee_id', 'is_active',
            'role', 'dashboard_access', 'is_superuser', 'active_branch_id',
            'active_branch__id', 'active_branch__name',
            'salary_config__id', 'salary_config__user_id',
            'salary_config__monthly_base_salary', 'salary_config__lop_deduction_amount',
            'salary_config__late_deduction_amount',
        )
        .order_by(*order_fields)
    )
    
    from django.core.paginator import Paginator
    paginator = Paginator(users, 10)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    page_users = list(page_obj.object_list)

    # Ensure SalaryConfig exists only for the 10 users on this page (avoids full-table LEFT JOIN scan on every GET)
    missing_page_users = []
    for u in page_users:
        try:
            _ = u.salary_config
        except SalaryConfig.DoesNotExist:
            missing_page_users.append(u)
    if missing_page_users:
        created_cfgs = SalaryConfig.objects.bulk_create([
            SalaryConfig(user_id=u.id, monthly_base_salary=Decimal('0.00'))
            for u in missing_page_users
        ])
        cfg_by_uid = {c.user_id: c for c in created_cfgs}
        for u in missing_page_users:
            u.salary_config = cfg_by_uid[u.id]
    
    branches = list(Branch.objects.only('id', 'name').order_by('name'))
    if request.user.is_superuser or request.user.has_all_branches or request.user.is_owner():
        request.user._accessible_branches_list_cache = branches
    
    today = timezone.localdate()
    
    global_policy = GlobalPermissionPolicy.get_policy()
    
    context = {
        'page_obj': page_obj,
        'users': page_users,
        'branches': branches,
        'q_staff': q_staff,
        'status_filter': status_filter,
        'selected_branch_id': branch_staff,
        'months': range(1, 13),
        'years': range(today.year - 2, today.year + 1),
        'current_month': today.month,
        'current_year': today.year,
        'current_month_name': calendar.month_name[today.month],
        'global_policy': global_policy,
    }
    return render(request, 'attendance/payroll.html', context)


def _get_user_payroll_start_period(user):
    """
    Returns (start_year, start_month) for the earliest valid payroll period for a user.
    Uses date_of_joining when set; otherwise falls back to the earliest of
    date_joined and the user's first recorded Attendance date.
    """
    today = timezone.localdate()
    if user.date_of_joining:
        return (user.date_of_joining.year, user.date_of_joining.month)
    candidates = []
    if user.date_joined:
        candidates.append(timezone.localtime(user.date_joined).date())
    first_att_date = Attendance.objects.filter(user=user).order_by('date').values_list('date', flat=True).first()
    if first_att_date:
        candidates.append(first_att_date)
    if candidates:
        earliest = min(candidates)
        return (earliest.year, earliest.month)
    return (today.year, today.month)


def ensure_monthly_payrolls(month, year, request_user=None, force_recalculate=False, target_user_id=None, target_user_ids=None):
    today = timezone.localdate()
    # Never auto-generate or recalculate payslips for future months/years
    if (year, month) > (today.year, today.month):
        return

    user_qs = User.objects.filter(is_active=True)
    if target_user_id is not None:
        user_qs = user_qs.filter(id=target_user_id)
    elif target_user_ids is not None:
        if not target_user_ids:
            return
        user_qs = user_qs.filter(id__in=target_user_ids)

    if force_recalculate:
        # Process users whose payroll for THIS exact (month, year) is missing or still in 'draft'
        user_qs = user_qs.filter(
            ~Exists(MonthlyPayroll.objects.filter(user_id=OuterRef('pk'), month=month, year=year, status='paid'))
        )
    else:
        user_qs = user_qs.filter(
            ~Exists(MonthlyPayroll.objects.filter(user_id=OuterRef('pk'), month=month, year=year))
        )
        # Fast anti-join index check: when 0 users are missing (99.9% of requests), skip hydrating User objects
        if not user_qs.exists():
            return

    users_to_process = list(
        user_qs.only('id', 'username', 'date_of_joining', 'date_joined', 'monthly_off_count').order_by('id')
    )

    if not users_to_process:
        return

    # Skip users who had not joined yet in (year, month)
    proc_candidate_ids = [u.id for u in users_to_process]
    first_att_by_user = {
        row['user_id']: row['min_date']
        for row in Attendance.objects.filter(user_id__in=proc_candidate_ids)
        .values('user_id')
        .annotate(min_date=Min('date'))
    }
    eligible_users = []
    for u in users_to_process:
        if u.date_of_joining:
            start_period = (u.date_of_joining.year, u.date_of_joining.month)
        else:
            cands = []
            if u.date_joined:
                cands.append(timezone.localtime(u.date_joined).date())
            if u.id in first_att_by_user and first_att_by_user[u.id]:
                cands.append(first_att_by_user[u.id])
            earliest = min(cands) if cands else today
            start_period = (earliest.year, earliest.month)
        if (year, month) >= start_period:
            eligible_users.append(u)

    users_to_process = eligible_users
    if not users_to_process:
        return

    first_day = datetime.date(year, month, 1)
    days_in_month = calendar.monthrange(year, month)[1]
    last_day = datetime.date(year, month, days_in_month)
    proc_user_ids = [u.id for u in users_to_process]

    # 1. Bulk get or create SalaryConfigs
    salary_configs = {sc.user_id: sc for sc in SalaryConfig.objects.filter(user_id__in=proc_user_ids)}
    new_configs = []
    for u in users_to_process:
        if u.id not in salary_configs:
            new_configs.append(SalaryConfig(user=u, monthly_base_salary=Decimal('0.00')))
    if new_configs:
        SalaryConfig.objects.bulk_create(new_configs)
        salary_configs = {sc.user_id: sc for sc in SalaryConfig.objects.filter(user_id__in=proc_user_ids)}

    # 2. Bulk fetch Attendance records into dictionary: {(user_id, date): att_obj}
    all_att = Attendance.objects.filter(user_id__in=proc_user_ids, date__range=(first_day, last_day))
    att_dict = {(att.user_id, att.date): att for att in all_att}

    # 3. Bulk fetch Approved Permission dates into dictionary: {user_id: set(dates)}
    all_perms = PermissionRequest.objects.filter(
        user_id__in=proc_user_ids,
        date__range=(first_day, last_day),
        status='approved'
    ).values_list('user_id', 'date')
    perm_dict = {}
    for uid, pdate in all_perms:
        perm_dict.setdefault(uid, set()).add(pdate)

    global_policy = GlobalPermissionPolicy.get_policy()
    late_thresh = max(1, global_policy.late_threshold_for_half_day_deduction or 1)

    existing_payrolls = {p.user_id: p for p in MonthlyPayroll.objects.filter(month=month, year=year, user_id__in=proc_user_ids)}
    to_create = []
    to_update = []

    for user in users_to_process:
        config = salary_configs.get(user.id)
        base_salary = config.monthly_base_salary if config else Decimal('0.00')

        user_perm_dates = perm_dict.get(user.id, set())

        present_days = 0
        absent_days = 0
        late_days = 0
        approved_leaves = 0
        manual_absent_days = 0
        unpunched_days = 0

        current_date = first_day
        while current_date <= last_day:
            att_rec = att_dict.get((user.id, current_date))

            if att_rec:
                if att_rec.status in ['present', 'checked_in']:
                    present_days += 1
                elif att_rec.status == 'late':
                    if current_date not in user_perm_dates:
                        late_days += 1
                    present_days += 1
                elif att_rec.status == 'half_day':
                    present_days += 0.5
                    absent_days += 0.5
                    manual_absent_days += 0.5
                elif att_rec.status in ['week_off', 'on_leave']:
                    absent_days += 1
                    approved_leaves += 1
                else: # 'absent'
                    absent_days += 1
                    manual_absent_days += 1
            else:
                absent_days += 1
                unpunched_days += 1

            current_date += datetime.timedelta(days=1)

        unapproved_leaves = manual_absent_days + unpunched_days
        allowed_offs = getattr(user, 'monthly_off_count', 4)
        if present_days == 0:
            lop_days_to_deduct = Decimal(str(unapproved_leaves))
        else:
            remaining_allowed_offs = max(0, allowed_offs - approved_leaves)
            unpunched_lop = max(0, unpunched_days - remaining_allowed_offs)
            lop_days_to_deduct = Decimal(str(manual_absent_days + unpunched_lop))
        per_day_rate = base_salary / Decimal(str(days_in_month)) if (base_salary > 0 and days_in_month > 0) else Decimal('0')
        half_day_rate = per_day_rate / Decimal('2')

        lop_deduction = lop_days_to_deduct * per_day_rate
        late_half_days = Decimal(str(late_days // late_thresh))
        late_deduction = late_half_days * half_day_rate

        total_deductions = late_deduction + lop_deduction
        net_salary = max(Decimal('0.00'), base_salary - total_deductions)
        
        payroll_data = {
            'present_days': Decimal(str(present_days)),
            'absent_days': Decimal(str(absent_days)),
            'late_days': late_days,
            'approved_leaves': approved_leaves,
            'unapproved_leaves': lop_days_to_deduct,
            'base_salary': base_salary,
            'deductions': total_deductions,
            'net_salary': net_salary,
            'processed_by': request_user if (request_user and request_user.is_authenticated) else None,
            'status': 'draft',
        }
        
        if user.id in existing_payrolls:
            p = existing_payrolls[user.id]
            for field, val in payroll_data.items():
                setattr(p, field, val)
            to_update.append(p)
        else:
            to_create.append(MonthlyPayroll(user=user, month=month, year=year, **payroll_data))

    if to_create:
        MonthlyPayroll.objects.bulk_create(to_create)
    if to_update:
        MonthlyPayroll.objects.bulk_update(to_update, [
            'present_days', 'absent_days', 'late_days', 'approved_leaves',
            'unapproved_leaves', 'base_salary', 'deductions', 'net_salary',
            'processed_by', 'status'
        ])


def _sync_stale_draft_payrolls(month, year, request_user=None, target_user_id=None):
    """Recalculate only draft MonthlyPayroll rows whose base_salary differs from SalaryConfig."""
    stale_qs = MonthlyPayroll.objects.filter(
        month=month,
        year=year,
        status='draft',
        user__is_active=True,
        user__salary_config__isnull=False,
    ).exclude(base_salary=F('user__salary_config__monthly_base_salary'))
    if target_user_id is not None:
        stale_qs = stale_qs.filter(user_id=target_user_id)
    stale_user_ids = list(stale_qs.values_list('user_id', flat=True))
    if stale_user_ids:
        ensure_monthly_payrolls(
            month, year, request_user,
            force_recalculate=True,
            target_user_ids=stale_user_ids,
        )


@login_required
def pay_slips_view(request):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access.')
        return redirect('attendance:dashboard')
        
    today = timezone.localdate()
    selected_month = int(request.GET.get('month', today.month))
    selected_year = int(request.GET.get('year', today.year))
    is_current_month = (selected_year, selected_month) == (today.year, today.month)
    is_historical_period = (selected_year, selected_month) < (today.year, today.month)
    
    # Only auto-ensure/sync payroll records for the PRESENT month.
    # For past months/years (explicitly selected via date filter), only display existing saved records — never auto-generate new past drafts.
    if is_current_month:
        ensure_monthly_payrolls(selected_month, selected_year, request.user, force_recalculate=False)
        _sync_stale_draft_payrolls(selected_month, selected_year, request.user)
        raw_month_payrolls = MonthlyPayroll.objects.filter(month=selected_month, year=selected_year, user__is_active=True).select_related('user')
    elif is_historical_period:
        raw_month_payrolls = MonthlyPayroll.objects.filter(month=selected_month, year=selected_year, user__is_active=True).select_related('user')
    else:
        raw_month_payrolls = MonthlyPayroll.objects.none()
    
    aggs = raw_month_payrolls.aggregate(
        base=Sum('base_salary'),
        deductions=Sum('deductions'),
        net=Sum('net_salary'),
        paid=Count('id', filter=Q(status='paid')),
        draft=Count('id', filter=Q(status='draft')),
        total=Count('id')
    )
    total_base = aggs['base'] or Decimal('0.00')
    total_deductions = aggs['deductions'] or Decimal('0.00')
    total_net = aggs['net'] or Decimal('0.00')
    paid_count = aggs['paid'] or 0
    draft_count = aggs['draft'] or 0
    total_staff_payrolls = aggs['total'] or 0

    payrolls = raw_month_payrolls
    q_payroll = request.GET.get('q_payroll', '').strip()
    branch_payroll = request.GET.get('branch_payroll', '').strip()
    status_payroll = request.GET.get('status_payroll', '').strip()

    if q_payroll:
        payrolls = payrolls.filter(_build_staff_search_q(q_payroll, prefix='user__'))
    if branch_payroll:
        payrolls = payrolls.filter(user__branches__id=branch_payroll).distinct()
    if status_payroll and status_payroll in ['draft', 'paid']:
        payrolls = payrolls.filter(status=status_payroll)

    payrolls = payrolls.order_by('user__employee_id', 'user__username')

    # CSV Export
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="pay_slips_{selected_month}_{selected_year}.csv"'
        writer = csv.writer(response)
        writer.writerow([
            'Employee ID', 'Username', 'Full Name', 'Month', 'Year',
            'Present Days', 'Late Days', 'LOP Days',
            'Base Salary (Rs)', 'Late Cut (Rs)', 'Total Deductions (Rs)', 'Net Salary (Rs)', 'Status'
        ])
        for p in payrolls:
            emp_id = getattr(p.user, 'employee_id', None) or p.user.id
            full_name = p.user.get_full_name() or p.user.username
            writer.writerow([
                emp_id,
                p.user.username,
                full_name,
                p.month,
                p.year,
                p.present_days,
                p.late_days,
                p.lop_days,
                f"{p.base_salary:.2f}",
                f"{p.late_deduction_amount:.2f}",
                f"{p.deductions:.2f}",
                f"{p.net_salary:.2f}",
                p.status.upper()
            ])
        return response

    # 10-Row Server-Side Pagination for Pay Slips
    from django.core.paginator import Paginator
    payrolls_page_qs = payrolls.only(
        'id', 'user_id', 'month', 'year', 'present_days', 'absent_days',
        'late_days', 'approved_leaves', 'unapproved_leaves',
        'base_salary', 'deductions', 'net_salary', 'status',
        'user__id', 'user__username', 'user__first_name', 'user__last_name',
        'user__employee_id', 'user__designation', 'user__role',
        'user__date_of_joining', 'user__bank_name', 'user__account_number', 'user__ifsc_code',
    )
    paginator = Paginator(payrolls_page_qs, 10)
    if not q_payroll and not branch_payroll and not (status_payroll and status_payroll in ['draft', 'paid']):
        paginator.__dict__['count'] = total_staff_payrolls
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    total_advances_month = SalaryAdvance.objects.filter(
        month=selected_month,
        year=selected_year,
        user__is_active=True
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    # Attach internal advance, carryover due, balance payout & shortfall for UI display only (official pay slip stays untouched)
    page_payrolls = list(page_obj.object_list)
    page_user_ids = [p.user_id for p in page_payrolls]
    adv_map = {}
    prior_due_map = {}
    if page_user_ids:
        if total_advances_month > 0:
            for row in SalaryAdvance.objects.filter(
                user_id__in=page_user_ids,
                month=selected_month,
                year=selected_year
            ).values('user_id').annotate(
                total=Sum('amount'),
                settled=Sum('settled_amount')
            ):
                tot = row['total'] or Decimal('0.00')
                set_amt = row['settled'] or Decimal('0.00')
                adv_map[row['user_id']] = {
                    'total': tot,
                    'settled': set_amt,
                    'unsettled': max(Decimal('0.00'), tot - set_amt),
                }
        for row in SalaryAdvance.objects.filter(
            user_id__in=page_user_ids,
            status__in=['pending', 'partially_settled'],
        ).filter(
            Q(year__lt=selected_year) | Q(year=selected_year, month__lt=selected_month)
        ).values('user_id').annotate(
            total=Sum('amount'),
            settled=Sum('settled_amount')
        ):
            rem = max(Decimal('0.00'), (row['total'] or Decimal('0.00')) - (row['settled'] or Decimal('0.00')))
            if rem > 0:
                prior_due_map[row['user_id']] = rem
    # Precompute per-row display metrics once in Python (avoids 40+ redundant policy/calendar property calls in template)
    days_in_sel_month = calendar.monthrange(selected_year, selected_month)[1] if (1 <= selected_month <= 12) else 30
    global_policy = GlobalPermissionPolicy.get_policy()
    late_thresh = max(1, global_policy.late_threshold_for_half_day_deduction or 1)
    for p in page_payrolls:
        adv_info = adv_map.get(p.user_id, {'total': Decimal('0.00'), 'settled': Decimal('0.00'), 'unsettled': Decimal('0.00')})
        same_month_adv = adv_info['total']
        prior_due = prior_due_map.get(p.user_id, Decimal('0.00')) if p.status == 'draft' else Decimal('0.00')
        effective_adv = same_month_adv + prior_due
        payable_net = max(Decimal('0.00'), p.net_salary or Decimal('0.00'))

        p.advance_amount = effective_adv
        p.prior_advance_amount = prior_due
        p.balance_payout = max(Decimal('0.00'), payable_net - effective_adv)
        if p.status == 'paid':
            p.advance_settled_amount = adv_info['settled']
            p.advance_unsettled = adv_info['unsettled']
            p.advance_shortfall = adv_info['unsettled']
        else:
            p.advance_settled_amount = min(payable_net, effective_adv)
            p.advance_shortfall = max(Decimal('0.00'), effective_adv - payable_net)
            p.advance_unsettled = p.advance_shortfall
        lop_d = float(p.unapproved_leaves or 0)
        p.lop_days_val = lop_d
        p.payable_days_val = max(0.0, float(days_in_sel_month) - lop_d)
        p.total_days_val = days_in_sel_month
        if p.late_days and p.base_salary > 0 and days_in_sel_month > 0:
            per_day = p.base_salary / Decimal(str(days_in_sel_month))
            late_ded = (Decimal(str(p.late_days // late_thresh)) * (per_day / Decimal('2'))).quantize(Decimal('0.01'))
        else:
            late_ded = Decimal('0.00')
        p.late_ded_val = late_ded
        p.lop_ded_val = max(Decimal('0.00'), p.deductions - late_ded)

    branches = list(Branch.objects.only('id', 'name').order_by('name'))
    if request.user.is_superuser or request.user.has_all_branches or request.user.is_owner():
        request.user._accessible_branches_list_cache = branches

    try:
        branch_payroll_int = int(branch_payroll) if branch_payroll else None
    except ValueError:
        branch_payroll_int = None

    context = {
        'page_obj': page_obj,
        'payrolls': page_payrolls,
        'selected_month': selected_month,
        'selected_year': selected_year,
        'selected_month_name': calendar.month_name[selected_month] if 1 <= selected_month <= 12 else '',
        'curr_month': today.month,
        'curr_year': today.year,
        'curr_month_name': calendar.month_name[today.month],
        'is_current_month': is_current_month,
        'is_historical_period': is_historical_period,
        'months': range(1, 13),
        'years': range(today.year - 2, today.year + 1),
        'branches': branches,
        'q_payroll': q_payroll,
        'branch_payroll': branch_payroll,
        'branch_payroll_int': branch_payroll_int,
        'status_payroll': status_payroll,
        'total_base': total_base,
        'total_deductions': total_deductions,
        'total_net': total_net,
        'total_advances_month': total_advances_month,
        'paid_count': paid_count,
        'draft_count': draft_count,
        'total_staff_payrolls': paginator.count,
    }
    return render(request, 'attendance/pay_slips.html', context)

@login_required
def salary_config_view(request, user_id):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access.')
        return redirect('attendance:dashboard')
        
    user_obj = get_object_or_404(User, pk=user_id)
    config, created = SalaryConfig.objects.get_or_create(user=user_obj)
    global_policy = GlobalPermissionPolicy.get_policy()
    today = timezone.localdate()
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    
    if request.method == 'POST':
        try:
            base = Decimal(request.POST.get('monthly_base_salary', '0') or '0')
            config.monthly_base_salary = base
            lop_rate, late_rate, _ = config.get_dynamic_rates(today.year, today.month)
            config.lop_deduction_amount = lop_rate
            config.late_deduction_amount = late_rate
            config.save()

            # Recalculate all existing draft payslips for this employee (plus current month if not paid)
            draft_periods = set(
                MonthlyPayroll.objects.filter(user=user_obj, status='draft')
                .values_list('year', 'month')
            )
            draft_periods.add((today.year, today.month))
            for py, pm in sorted(draft_periods):
                if (py, pm) <= (today.year, today.month):
                    ensure_monthly_payrolls(pm, py, request.user, force_recalculate=True, target_user_id=user_obj.id)
            
            messages.success(request, f'Monthly Base Salary updated for {user_obj.username} and draft pay slips recalculated.')
            return redirect('attendance:payroll_list')
        except (ValueError, TypeError, Exception) as e:
            messages.error(request, f'Failed to update configuration: {e}')

    lop_rate, late_rate, _ = config.get_dynamic_rates(today.year, today.month)
    context = {
        'employee': user_obj,
        'config': config,
        'global_policy': global_policy,
        'days_in_month': days_in_month,
        'lop_rate': lop_rate,
        'late_rate': late_rate,
    }
    return render(request, 'attendance/salary_config.html', context)

@login_required
def generate_payroll(request):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized.')
        return redirect('attendance:dashboard')
        
    if request.method == 'POST':
        try:
            month = int(request.POST.get('month'))
            year = int(request.POST.get('year'))
            today = timezone.localdate()
            if (year, month) < (today.year, today.month):
                messages.error(
                    request,
                    f"Cannot generate or recalculate payroll for a past period ({calendar.month_name[month]} {year}). "
                    f"Only the present month ({calendar.month_name[today.month]} {today.year}) can be processed."
                )
                return redirect('attendance:payroll_list')
            if (year, month) > (today.year, today.month):
                messages.error(request, "Cannot generate payroll for a future month.")
                return redirect('attendance:pay_slips')
            
            ensure_monthly_payrolls(month, year, request.user, force_recalculate=True)
            
            count = MonthlyPayroll.objects.filter(month=month, year=year, user__is_active=True).count()
            messages.success(request, f"Payroll generated successfully for all {count} active staff members.")
            return redirect(f"{reverse('attendance:pay_slips')}?month={month}&year={year}")
        except Exception as e:
            messages.error(request, f"Error generating payroll: {e}")
            return redirect('attendance:pay_slips')
            
    return redirect('attendance:pay_slips')

def _settle_advances_for_payroll(payroll, settled_by, prefetched_advances=None, deferred_updates=None):
    """
    Settle unsettled (pending / partially_settled) salary advances for `payroll.user`
    up to `(payroll.year, payroll.month)` against `max(0, payroll.net_salary)` in FIFO order.
    Never marks an advance as fully 'settled' unless the employee's payable salary covers
    the full remaining balance; otherwise records the covered portion in `settled_amount`
    and marks it 'partially_settled' (or keeps 'pending' when payable salary is Rs.0).
    """
    available = max(Decimal('0.00'), payroll.net_salary or Decimal('0.00'))
    now = timezone.now()

    if prefetched_advances is not None:
        unsettled_advances = prefetched_advances
    else:
        unsettled_advances = list(
            SalaryAdvance.objects.select_for_update().filter(
                user=payroll.user,
                status__in=['pending', 'partially_settled'],
            ).filter(
                Q(year__lt=payroll.year) | Q(year=payroll.year, month__lte=payroll.month)
            ).order_by('year', 'month', 'date_given', 'created_at', 'id')
        )

    settled_this_run = Decimal('0.00')
    unsettled_remaining = Decimal('0.00')
    fully_settled_count = 0
    partially_settled_count = 0
    still_pending_count = 0

    for adv in unsettled_advances:
        already_settled = adv.settled_amount or Decimal('0.00')
        rem = max(Decimal('0.00'), adv.amount - already_settled)
        if rem <= 0:
            adv.settled_amount = adv.amount
            adv.status = 'settled'
            adv.settled_by = adv.settled_by or settled_by
            adv.settled_at = adv.settled_at or now
            if deferred_updates is not None:
                deferred_updates.append(adv)
            else:
                adv.save(update_fields=['settled_amount', 'status', 'settled_by', 'settled_at'])
            fully_settled_count += 1
            continue

        apply_amt = min(available, rem)
        if apply_amt > 0:
            adv.settled_amount = (already_settled + apply_amt).quantize(Decimal('0.01'))
            available -= apply_amt
            settled_this_run += apply_amt
            adv.settled_by = settled_by
            adv.settled_at = now
            if adv.settled_amount >= adv.amount:
                adv.settled_amount = adv.amount
                adv.status = 'settled'
                fully_settled_count += 1
            else:
                adv.status = 'partially_settled'
                partially_settled_count += 1
                unsettled_remaining += (adv.amount - adv.settled_amount)
            if deferred_updates is not None:
                deferred_updates.append(adv)
            else:
                adv.save(update_fields=['settled_amount', 'status', 'settled_by', 'settled_at'])
        else:
            if already_settled > 0:
                if adv.status != 'partially_settled':
                    adv.status = 'partially_settled'
                    if deferred_updates is not None:
                        deferred_updates.append(adv)
                    else:
                        adv.save(update_fields=['status'])
                partially_settled_count += 1
            else:
                still_pending_count += 1
            unsettled_remaining += rem

    return {
        'settled_this_run': settled_this_run,
        'unsettled_remaining': unsettled_remaining,
        'fully_settled_count': fully_settled_count,
        'partially_settled_count': partially_settled_count,
        'still_pending_count': still_pending_count,
    }


@login_required
def mark_payroll_paid(request, payroll_id):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized.')
        return redirect('attendance:dashboard')
        
    with transaction.atomic():
        payroll = get_object_or_404(MonthlyPayroll.objects.select_for_update().select_related('user'), pk=payroll_id)
        if payroll.status == 'paid':
            messages.info(request, f"Salary for {payroll.user.username} ({payroll.month}/{payroll.year}) is already marked as PAID.")
            return redirect(f"{reverse('attendance:pay_slips')}?month={payroll.month}&year={payroll.year}")
        payroll.status = 'paid'
        payroll.save(update_fields=['status'])
        summary = _settle_advances_for_payroll(payroll, request.user)

    if summary['unsettled_remaining'] > 0:
        if summary['settled_this_run'] > 0:
            messages.warning(
                request,
                f"Salary of Rs.{payroll.net_salary:.2f} for {payroll.user.username} marked as PAID. "
                f"Salary advance was only PARTIALLY settled: Rs.{summary['settled_this_run']:.2f} adjusted against payable salary; "
                f"Rs.{summary['unsettled_remaining']:.2f} remains unsettled (balance due)."
            )
        else:
            messages.warning(
                request,
                f"Salary of Rs.{payroll.net_salary:.2f} for {payroll.user.username} marked as PAID. "
                f"Rs.{summary['unsettled_remaining']:.2f} salary advance could not be settled against Rs.{payroll.net_salary:.2f} payable salary and remains pending."
            )
    else:
        messages.success(request, f"Salary of Rs.{payroll.net_salary} for {payroll.user.username} marked as PAID.")
    return redirect(f"{reverse('attendance:pay_slips')}?month={payroll.month}&year={payroll.year}")

@login_required
def mark_all_payrolls_paid(request):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized.')
        return redirect('attendance:dashboard')
        
    if request.method == 'POST':
        month = request.POST.get('month')
        year = request.POST.get('year')
        if month and year:
            with transaction.atomic():
                draft_payrolls = list(
                    MonthlyPayroll.objects.select_for_update().select_related('user').filter(
                        month=month,
                        year=year,
                        user__is_active=True,
                        status='draft'
                    )
                )
                updated_count = len(draft_payrolls)
                partial_staff_count = 0
                total_shortfall = Decimal('0.00')
                if draft_payrolls:
                    payroll_ids = [p.id for p in draft_payrolls]
                    user_ids = [p.user_id for p in draft_payrolls]
                    payroll_year = draft_payrolls[0].year
                    payroll_month = draft_payrolls[0].month

                    MonthlyPayroll.objects.filter(id__in=payroll_ids).update(status='paid')

                    all_unsettled_advances = list(
                        SalaryAdvance.objects.select_for_update().filter(
                            user_id__in=user_ids,
                            status__in=['pending', 'partially_settled'],
                        ).filter(
                            Q(year__lt=payroll_year) | Q(year=payroll_year, month__lte=payroll_month)
                        ).order_by('year', 'month', 'date_given', 'created_at', 'id')
                    )
                    advances_by_user = {}
                    for adv in all_unsettled_advances:
                        advances_by_user.setdefault(adv.user_id, []).append(adv)

                    changed_advances = []
                    for payroll in draft_payrolls:
                        payroll.status = 'paid'
                        summary = _settle_advances_for_payroll(
                            payroll,
                            request.user,
                            prefetched_advances=advances_by_user.get(payroll.user_id, []),
                            deferred_updates=changed_advances,
                        )
                        if summary['unsettled_remaining'] > 0:
                            partial_staff_count += 1
                            total_shortfall += summary['unsettled_remaining']

                    if changed_advances:
                        SalaryAdvance.objects.bulk_update(
                            changed_advances,
                            ['settled_amount', 'status', 'settled_by', 'settled_at']
                        )

            messages.success(request, f"Successfully marked all {updated_count} draft pay slips as PAID for {month}/{year}.")
            if partial_staff_count > 0:
                messages.warning(
                    request,
                    f"{partial_staff_count} employee(s) had salary advances exceeding net payable salary; "
                    f"Rs.{total_shortfall:.2f} remains unsettled (partially settled / pending recovery)."
                )
            return redirect(f"{reverse('attendance:pay_slips')}?month={month}&year={year}")
            
    return redirect('attendance:pay_slips')


# --- Salary Advance Views (Same-Month Settlement, Internal UI Only — Not on Official Pay Slip) ---

def _compute_eligible_salary_for_month(base_salary, date_of_joining, date_of_exit, month, year):
    """
    Calculate prorated maximum advance-eligible salary for an employee in (year, month)
    based on date_of_joining (and date_of_exit if set).
    Example: Joined Nov 25 in a 30-day month with Rs.30,000 base -> 6/30 days = Rs.6,000.00.
    Returns (eligible_salary, eligible_days, days_in_month, is_prorated, is_not_joined).
    """
    days_in_month = calendar.monthrange(year, month)[1]
    month_start = datetime.date(year, month, 1)
    month_end = datetime.date(year, month, days_in_month)

    if date_of_joining and date_of_joining > month_end:
        return (Decimal('0.00'), 0, days_in_month, True, True)

    eff_start = max(month_start, date_of_joining) if date_of_joining else month_start
    eff_end = min(month_end, date_of_exit) if date_of_exit else month_end

    if eff_start > eff_end:
        return (Decimal('0.00'), 0, days_in_month, True, False)

    eligible_days = (eff_end - eff_start).days + 1
    if eligible_days < days_in_month and base_salary > 0:
        eligible_salary = (base_salary * Decimal(str(eligible_days)) / Decimal(str(days_in_month))).quantize(Decimal('0.01'))
        return (eligible_salary, eligible_days, days_in_month, True, False)

    return (base_salary, days_in_month, days_in_month, False, False)


def _build_advance_staff_payload(staff_rows, selected_month, selected_year):
    """Build advance eligibility payload for a small slice of staff (e.g. 25 rows) in 3 tiny IN-queries."""
    if not staff_rows:
        return []
    uids = [u['id'] for u in staff_rows]
    month_adv_totals = {
        row['user_id']: (row['total'] or Decimal('0.00'))
        for row in SalaryAdvance.objects.filter(
            user_id__in=uids,
            month=selected_month,
            year=selected_year,
        ).values('user_id').annotate(total=Sum('amount'))
    }
    prior_pending_rows = SalaryAdvance.objects.filter(
        user_id__in=uids,
        status__in=['pending', 'partially_settled'],
    ).filter(
        Q(year__lt=selected_year) | Q(year=selected_year, month__lt=selected_month)
    ).values('user_id', 'year', 'month').annotate(
        total_amt=Sum('amount'),
        total_settled=Sum('settled_amount'),
    ).order_by('year', 'month')

    prior_unsettled_map = {}
    for row in prior_pending_rows:
        uid = row['user_id']
        amt = max(Decimal('0.00'), (row['total_amt'] or Decimal('0.00')) - (row['total_settled'] or Decimal('0.00')))
        if amt <= 0:
            continue
        y, m = row['year'], row['month']
        entry = prior_unsettled_map.setdefault(uid, {
            'total': Decimal('0.00'),
            'periods': [],
            'oldest_year': y,
            'oldest_month': m,
        })
        entry['total'] += amt
        entry['periods'].append(f"{calendar.month_abbr[m]} {y}")

    paid_month_user_ids = set(
        MonthlyPayroll.objects.filter(
            user_id__in=uids,
            month=selected_month,
            year=selected_year,
            status='paid',
        ).values_list('user_id', flat=True)
    )

    staff_directory = []
    for u in staff_rows:
        uid = u['id']
        full_name = f"{u['first_name'] or ''} {u['last_name'] or ''}".strip() or u['username']
        base_sal = u['salary_config__monthly_base_salary'] or Decimal('0.00')
        elig_sal, elig_days, month_days, is_prorated, is_not_joined = _compute_eligible_salary_for_month(
            base_sal, u['date_of_joining'], u['date_of_exit'], selected_month, selected_year
        )
        taken = month_adv_totals.get(uid, Decimal('0.00'))
        remaining = max(Decimal('0.00'), elig_sal - taken)
        is_paid = uid in paid_month_user_ids
        prior_info = prior_unsettled_map.get(uid)
        has_prior_unsettled = prior_info is not None and prior_info['total'] > 0
        prior_amt = float(prior_info['total']) if has_prior_unsettled else 0.0
        prior_label = ', '.join(prior_info['periods']) if has_prior_unsettled else ''
        prior_m = prior_info['oldest_month'] if has_prior_unsettled else selected_month
        prior_y = prior_info['oldest_year'] if has_prior_unsettled else selected_year
        doj_str = u['date_of_joining'].strftime('%d %b %Y') if u['date_of_joining'] else ''

        staff_directory.append({
            'id': uid,
            'name': full_name,
            'username': u['username'] or '',
            'emp_id': u['employee_id'] or '',
            'branch': u['active_branch__name'] or '',
            'base_salary': float(base_sal),
            'eligible_salary': float(elig_sal),
            'eligible_days': elig_days,
            'days_in_month': month_days,
            'is_prorated': is_prorated,
            'is_not_joined': is_not_joined,
            'doj': doj_str,
            'already_taken': float(taken),
            'remaining': float(remaining),
            'is_paid': is_paid,
            'has_prior_unsettled': has_prior_unsettled,
            'prior_unsettled_amount': prior_amt,
            'prior_unsettled_label': prior_label,
            'prior_unsettled_month': prior_m,
            'prior_unsettled_year': prior_y,
        })
    return staff_directory


@login_required
def salary_advance_staff_search(request):
    """Fast AJAX search endpoint for Salary Advances employee picker (top 25 matches)."""
    if not is_owner(request.user):
        return JsonResponse({'results': []}, status=403)
    today = timezone.localdate()
    q = request.GET.get('q', '').strip()
    try:
        selected_month = int(request.GET.get('month', today.month))
        selected_year = int(request.GET.get('year', today.year))
    except (ValueError, TypeError):
        selected_month, selected_year = today.month, today.year

    qs = User.objects.filter(is_active=True)
    if q:
        qs = qs.filter(_build_staff_search_q(q, include_branch=True))
    rows = list(
        qs.values(
            'id', 'username', 'first_name', 'last_name', 'employee_id',
            'date_of_joining', 'date_of_exit',
            'active_branch__name', 'salary_config__monthly_base_salary'
        ).order_by('employee_id', 'username')[:25]
    )
    return JsonResponse({'results': _build_advance_staff_payload(rows, selected_month, selected_year)})


@login_required
def salary_advance_list(request):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access.')
        return redirect('attendance:dashboard')

    today = timezone.localdate()
    if today.month == 1:
        prev_month, prev_year = 12, today.year - 1
    else:
        prev_month, prev_year = today.month - 1, today.year

    selected_month = int(request.GET.get('month', today.month))
    selected_year = int(request.GET.get('year', today.year))
    if (selected_year, selected_month) > (today.year, today.month):
        selected_month, selected_year = today.month, today.year

    q_adv = request.GET.get('q_adv', '').strip()
    branch_adv = request.GET.get('branch_adv', '').strip()
    status_adv = request.GET.get('status_adv', '').strip()

    advances_qs = SalaryAdvance.objects.filter(
        month=selected_month,
        year=selected_year
    ).select_related('user', 'user__active_branch', 'created_by', 'settled_by').prefetch_related('user__branches')

    aggs = advances_qs.aggregate(
        total=Sum('amount'),
        settled=Sum('settled_amount'),
        cnt=Count('id')
    )
    total_given_val = aggs['total'] or Decimal('0.00')
    total_settled_val = aggs['settled'] or Decimal('0.00')
    total_pending_val = max(Decimal('0.00'), total_given_val - total_settled_val)

    if q_adv:
        advances_qs = advances_qs.filter(_build_staff_search_q(q_adv, prefix='user__'))
    if branch_adv:
        advances_qs = advances_qs.filter(
            Q(user__branches__id=branch_adv) | Q(user__active_branch__id=branch_adv)
        ).distinct()
    if status_adv in ('pending', 'partially_settled', 'settled'):
        advances_qs = advances_qs.filter(status=status_adv)

    advances_qs = advances_qs.order_by('-date_given', '-created_at')

    from django.core.paginator import Paginator
    paginator = Paginator(advances_qs, 15)
    if not q_adv and not branch_adv and status_adv not in ('pending', 'partially_settled', 'settled'):
        paginator.__dict__['count'] = aggs['cnt'] or 0
    page_obj = paginator.get_page(request.GET.get('page', 1))
    page_advances = list(page_obj.object_list)
    page_adv_user_ids = {a.user_id for a in page_advances}
    paid_user_ids_month = set(
        MonthlyPayroll.objects.filter(
            user_id__in=page_adv_user_ids,
            month=selected_month,
            year=selected_year,
            status='paid'
        ).values_list('user_id', flat=True)
    ) if page_adv_user_ids else set()

    # Preload only the first 25 active staff (rest fetched instantly via AJAX staff-search endpoint — cuts ~800KB HTML!)
    initial_staff_rows = list(
        User.objects.filter(is_active=True)
        .values(
            'id', 'username', 'first_name', 'last_name', 'employee_id',
            'date_of_joining', 'date_of_exit',
            'active_branch__name', 'salary_config__monthly_base_salary'
        )
        .order_by('employee_id', 'username')[:25]
    )
    staff_directory = _build_advance_staff_payload(initial_staff_rows, selected_month, selected_year)

    # Lightweight aggregate for any unsettled (pending or partially settled) advances from earlier months
    prior_pending_qs = SalaryAdvance.objects.filter(
        status__in=['pending', 'partially_settled'],
        user__is_active=True
    ).filter(
        Q(year__lt=selected_year) | Q(year=selected_year, month__lt=selected_month)
    )
    prior_agg = prior_pending_qs.aggregate(
        staff_cnt=Count('user_id', distinct=True),
        total_amt=Sum('amount'),
        total_settled=Sum('settled_amount'),
    )
    prior_unsettled_staff_count = prior_agg['staff_cnt'] or 0
    prior_unsettled_total = max(
        Decimal('0.00'),
        (prior_agg['total_amt'] or Decimal('0.00')) - (prior_agg['total_settled'] or Decimal('0.00'))
    )
    prior_oldest_ym = None
    if prior_unsettled_staff_count > 0:
        oldest_row = prior_pending_qs.order_by('year', 'month').values_list('year', 'month').first()
        if oldest_row:
            prior_oldest_ym = oldest_row

    is_historical_period = (selected_year, selected_month) < (today.year, today.month)
    can_record_advance = (
        (selected_year, selected_month) == (today.year, today.month) or
        (today.day <= 20 and (selected_year, selected_month) == (prev_year, prev_month))
    )

    branches = list(Branch.objects.only('id', 'name').order_by('name'))
    if request.user.is_superuser or request.user.has_all_branches or request.user.is_owner():
        request.user._accessible_branches_list_cache = branches
    context = {
        'page_obj': page_obj,
        'advances': page_advances,
        'paid_user_ids_month': paid_user_ids_month,
        'staff_directory_json': json.dumps(staff_directory),
        'branches': branches,
        'selected_month': selected_month,
        'selected_year': selected_year,
        'selected_month_name': calendar.month_name[selected_month],
        'is_historical_period': is_historical_period,
        'can_record_advance': can_record_advance,
        'prev_month': prev_month,
        'prev_year': prev_year,
        'prev_month_name': calendar.month_name[prev_month],
        'curr_month': today.month,
        'curr_year': today.year,
        'curr_month_name': calendar.month_name[today.month],
        'today_date_str': today.strftime('%Y-%m-%d'),
        'months': range(1, 13),
        'years': range(today.year - 2, today.year + 1),
        'q_adv': q_adv,
        'branch_adv': branch_adv,
        'status_adv': status_adv,
        'total_given': total_given_val,
        'total_pending': total_pending_val,
        'total_settled': total_settled_val,
        'total_count': aggs['cnt'] or 0,
        'prior_unsettled_staff_count': prior_unsettled_staff_count,
        'prior_unsettled_total': prior_unsettled_total,
        'prior_unsettled_oldest_month': prior_oldest_ym[1] if prior_oldest_ym else prev_month,
        'prior_unsettled_oldest_year': prior_oldest_ym[0] if prior_oldest_ym else prev_year,
        'prior_unsettled_oldest_label': f"{calendar.month_name[prior_oldest_ym[1]]} {prior_oldest_ym[0]}" if prior_oldest_ym else '',
    }
    return render(request, 'attendance/salary_advances.html', context)


@login_required
def salary_advance_create(request):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access.')
        return redirect('attendance:dashboard')

    if request.method == 'POST':
        today = timezone.localdate()
        try:
            user_id = request.POST.get('user_id')
            month = int(request.POST.get('month', today.month))
            year = int(request.POST.get('year', today.year))
            amount = Decimal(request.POST.get('amount', '0') or '0').quantize(Decimal('0.01'))
            date_given_str = request.POST.get('date_given', today.strftime('%Y-%m-%d'))
            payment_mode = request.POST.get('payment_mode', 'cash')
            notes = request.POST.get('notes', '').strip()

            redirect_url = f"{reverse('attendance:salary_advance_list')}?month={month}&year={year}"

            if (year, month) > (today.year, today.month):
                messages.error(request, 'Cannot record a salary advance for a future month.')
                return redirect('attendance:salary_advance_list')

            prev_month, prev_year = (12, today.year - 1) if today.month == 1 else (today.month - 1, today.year)
            is_allowed_period = (
                (year, month) == (today.year, today.month) or
                (today.day <= 20 and (year, month) == (prev_year, prev_month))
            )
            if not is_allowed_period:
                messages.error(
                    request,
                    f"Cannot record a salary advance for a closed past period ({calendar.month_name[month]} {year}). "
                    f"Advances can only be recorded for the present month ({calendar.month_name[today.month]} {today.year})."
                )
                return redirect('attendance:salary_advance_list')

            if amount <= 0:
                messages.error(request, 'Advance amount must be greater than Rs. 0.')
                return redirect(redirect_url)

            if payment_mode not in ('cash', 'upi', 'bank'):
                payment_mode = 'cash'

            target_user = get_object_or_404(User, pk=user_id, is_active=True)
            date_given = datetime.datetime.strptime(date_given_str, '%Y-%m-%d').date()

            # Block if this month's payroll is already marked PAID for this employee
            if MonthlyPayroll.objects.filter(user=target_user, month=month, year=year, status='paid').exists():
                messages.error(
                    request,
                    f"Payroll for {calendar.month_name[month]} {year} is already marked PAID for {target_user.username}. Advances must be recorded before settlement."
                )
                return redirect(redirect_url)

            # Block recording a new advance if employee still has any unsettled (pending or partially settled) advance from an earlier month
            prior_pending = list(
                SalaryAdvance.objects.filter(user=target_user, status__in=['pending', 'partially_settled'])
                .filter(Q(year__lt=year) | Q(year=year, month__lt=month))
                .values('year', 'month')
                .annotate(
                    total_amt=Sum('amount'),
                    total_settled=Sum('settled_amount'),
                )
                .order_by('year', 'month')
            )
            prior_unsettled_items = []
            for r in prior_pending:
                rem = max(Decimal('0.00'), (r['total_amt'] or Decimal('0.00')) - (r['total_settled'] or Decimal('0.00')))
                if rem > 0:
                    prior_unsettled_items.append((r['year'], r['month'], rem))
            if prior_unsettled_items:
                prior_total = sum((item[2] for item in prior_unsettled_items), Decimal('0.00'))
                prior_periods = ', '.join(f"{calendar.month_name[item[1]]} {item[0]}" for item in prior_unsettled_items)
                messages.error(
                    request,
                    f"Cannot record a new advance for {calendar.month_name[month]} {year}: {target_user.username} still has "
                    f"an unsettled advance balance of Rs.{prior_total:.2f} from {prior_periods}. Please settle or recover the previous advance first."
                )
                return redirect(redirect_url)

            # Enforce strict same-month prorated salary cap (based on Date of Joining / Date of Exit)
            sal_config = SalaryConfig.objects.filter(user=target_user).first()
            base_salary = sal_config.monthly_base_salary if sal_config else Decimal('0.00')
            if base_salary <= 0:
                messages.error(
                    request,
                    f"Please configure Monthly Base Salary for {target_user.username} in Salary Configs before recording an advance."
                )
                return redirect(redirect_url)

            eligible_salary, eligible_days, days_in_month, is_prorated, is_not_joined = _compute_eligible_salary_for_month(
                base_salary, target_user.date_of_joining, target_user.date_of_exit, month, year
            )
            if is_not_joined:
                messages.error(
                    request,
                    f"Cannot record an advance for {calendar.month_name[month]} {year}: {target_user.username} "
                    f"joined on {target_user.date_of_joining.strftime('%d %b %Y')}."
                )
                return redirect(redirect_url)
            if eligible_salary <= 0:
                messages.error(
                    request,
                    f"{target_user.username} has Rs.0.00 eligible salary for {calendar.month_name[month]} {year}."
                )
                return redirect(redirect_url)

            already_taken = SalaryAdvance.objects.filter(
                user=target_user,
                month=month,
                year=year
            ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

            remaining_limit = max(Decimal('0.00'), eligible_salary - already_taken)
            if amount > remaining_limit:
                if is_prorated:
                    doj_text = f"Joined {target_user.date_of_joining.strftime('%d %b %Y')}, " if target_user.date_of_joining else ""
                    messages.error(
                        request,
                        f"Advance exceeds prorated {calendar.month_name[month]} {year} salary limit for {target_user.username}! "
                        f"({doj_text}{eligible_days}/{days_in_month} eligible days) -> Prorated Cap: Rs.{eligible_salary:.2f} "
                        f"(Monthly Base: Rs.{base_salary:.2f}), Already Taken: Rs.{already_taken:.2f}, Max Eligible: Rs.{remaining_limit:.2f}."
                    )
                else:
                    messages.error(
                        request,
                        f"Advance exceeds {calendar.month_name[month]} {year} salary limit for {target_user.username}! "
                        f"Base Salary: Rs.{base_salary:.2f}, Already Taken: Rs.{already_taken:.2f}, Max Eligible: Rs.{remaining_limit:.2f}. "
                        f"Advances must settle within the same month."
                    )
                return redirect(redirect_url)

            SalaryAdvance.objects.create(
                user=target_user,
                month=month,
                year=year,
                amount=amount,
                date_given=date_given,
                payment_mode=payment_mode,
                notes=notes,
                status='pending',
                created_by=request.user
            )
            messages.success(
                request,
                f"Salary advance of Rs.{amount:.2f} recorded for {target_user.username} ({calendar.month_name[month]} {year})."
            )
            return redirect(redirect_url)
        except Exception as e:
            messages.error(request, f"Failed to record salary advance: {e}")

    return redirect('attendance:salary_advance_list')


@login_required
def salary_advance_delete(request, pk):
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access.')
        return redirect('attendance:dashboard')

    adv = get_object_or_404(SalaryAdvance, pk=pk)
    redirect_url = f"{reverse('attendance:salary_advance_list')}?month={adv.month}&year={adv.year}"
    if request.method == 'POST':
        if adv.status != 'pending' or (adv.settled_amount or Decimal('0.00')) > 0:
            messages.error(request, 'Cannot delete an advance that has already been partially or fully settled.')
            return redirect(redirect_url)
        uname = adv.user.username
        amt = adv.amount
        adv.delete()
        messages.success(request, f"Pending advance of Rs.{amt:.2f} for {uname} deleted.")
    return redirect(redirect_url)


@login_required
def salary_advance_settle_balance(request, pk):
    """Manually mark the remaining unsettled balance of an advance as recovered/settled."""
    if not is_owner(request.user):
        messages.error(request, 'Unauthorized access.')
        return redirect('attendance:dashboard')

    adv = get_object_or_404(SalaryAdvance, pk=pk)
    redirect_url = f"{reverse('attendance:salary_advance_list')}?month={adv.month}&year={adv.year}"
    if request.method == 'POST':
        with transaction.atomic():
            adv = get_object_or_404(SalaryAdvance.objects.select_for_update().select_related('user'), pk=pk)
            remaining = adv.remaining_amount
            if adv.status == 'settled' or remaining <= 0:
                messages.info(request, f"Advance for {adv.user.username} is already fully settled.")
                return redirect(redirect_url)
            recovery_note = f"Balance Rs.{remaining:.2f} recovered directly on {timezone.localdate().strftime('%d %b %Y')}"
            adv.notes = f"{adv.notes} | {recovery_note}" if adv.notes else recovery_note
            adv.settled_amount = adv.amount
            adv.status = 'settled'
            adv.settled_by = request.user
            adv.settled_at = timezone.now()
            adv.save(update_fields=['notes', 'settled_amount', 'status', 'settled_by', 'settled_at'])
        messages.success(
            request,
            f"Remaining balance of Rs.{remaining:.2f} for {adv.user.username} marked as recovered & fully settled."
        )
    return redirect(redirect_url)

@login_required
def edit_attendance_ajax(request, pk):
    if not is_owner(request.user):
        return JsonResponse({'success': False, 'message': 'Unauthorized access. Only Admin can edit attendance records.'})
        
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            status = data.get('status')
            notes = data.get('notes', '')
            user_id = data.get('user_id')
            date_str = data.get('date')
            check_in_time_str = data.get('check_in_time')
            check_out_time_str = data.get('check_out_time')
            
            old_status = None
            created = False
            if pk and int(pk) > 0:
                att = get_object_or_404(Attendance, pk=pk)
                if att.user.date_of_joining and att.date < att.user.date_of_joining:
                    user_name = att.user.get_full_name() or att.user.username
                    doj_display = att.user.date_of_joining.strftime('%d %b %Y')
                    return JsonResponse({
                        'success': False,
                        'message': f"Employee not joined yet (Joining Date: {doj_display}). Attendance is not applicable for {user_name} on {att.date.strftime('%d %b %Y')}."
                    })
                old_status = att.status
            else:
                if not user_id or not date_str:
                    return JsonResponse({'success': False, 'message': 'User ID and Date are required for creating new attendance entries.'})
                target_user = get_object_or_404(User, pk=user_id)
                att_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
                if target_user.date_of_joining and att_date < target_user.date_of_joining:
                    user_name = target_user.get_full_name() or target_user.username
                    doj_display = target_user.date_of_joining.strftime('%d %b %Y')
                    return JsonResponse({
                        'success': False,
                        'message': f"Employee not joined yet (Joining Date: {doj_display}). Attendance is not applicable for {user_name} on {att_date.strftime('%d %b %Y')}."
                    })
                # Prevent creating an empty 'absent' row if Auto is selected with no times
                has_raw_time = bool(check_in_time_str and str(check_in_time_str).strip()) or bool(check_out_time_str and str(check_out_time_str).strip())
                if (not status or status == 'auto') and not has_raw_time:
                    return JsonResponse({
                        'success': False,
                        'message': 'Please enter Check-In and Check-Out times for Auto calculation, or select a specific status (Present / Half Day / Week Off / Absent).'
                    })
                branch = target_user.active_branch or target_user.branches.first()
                if not branch:
                    from core.models import Branch
                    branch = Branch.objects.first()
                att, created = Attendance.objects.get_or_create(
                    user=target_user,
                    date=att_date,
                    defaults={'branch': branch}
                )
                old_status = 'absent' if created else att.status

            old_in_t_obj = timezone.localtime(att.check_in).time() if att.check_in else None
            old_out_t_obj = timezone.localtime(att.check_out).time() if att.check_out else None
            old_in_t = timezone.localtime(att.check_in).strftime('%I:%M %p') if att.check_in else '-'
            old_out_t = timezone.localtime(att.check_out).strftime('%I:%M %p') if att.check_out else '-'

            has_explicit_time_input = False

            # Handle Manual Check-In Time entry by Admin
            if check_in_time_str is not None:
                time_clean = str(check_in_time_str).strip()
                if time_clean == '':
                    att.check_in = None
                else:
                    try:
                        if 'AM' in time_clean.upper() or 'PM' in time_clean.upper():
                            t_obj = datetime.datetime.strptime(time_clean, '%I:%M %p').time()
                        elif len(time_clean.split(':')) == 3:
                            t_obj = datetime.datetime.strptime(time_clean, '%H:%M:%S').time()
                        else:
                            t_obj = datetime.datetime.strptime(time_clean, '%H:%M').time()
                        
                        combined_in = datetime.datetime.combine(att.date, t_obj)
                        att.check_in = timezone.make_aware(combined_in, timezone.get_current_timezone())
                        has_explicit_time_input = True
                    except Exception as ex:
                        pass

            # Handle Manual Check-Out Time entry by Admin
            if check_out_time_str is not None:
                time_clean = str(check_out_time_str).strip()
                if time_clean == '':
                    att.check_out = None
                else:
                    try:
                        if 'AM' in time_clean.upper() or 'PM' in time_clean.upper():
                            t_obj = datetime.datetime.strptime(time_clean, '%I:%M %p').time()
                        elif len(time_clean.split(':')) == 3:
                            t_obj = datetime.datetime.strptime(time_clean, '%H:%M:%S').time()
                        else:
                            t_obj = datetime.datetime.strptime(time_clean, '%H:%M').time()
                        
                        combined_out = datetime.datetime.combine(att.date, t_obj)
                        out_dt = timezone.make_aware(combined_out, timezone.get_current_timezone())
                        if att.check_in and out_dt < att.check_in:
                            out_dt += datetime.timedelta(days=1)
                        att.check_out = out_dt
                        has_explicit_time_input = True
                    except Exception as ex:
                        pass

            # If admin entered working times while status dropdown stayed on 'absent',
            # auto-calculate status instead of discarding the entered times.
            if status == 'absent' and has_explicit_time_input:
                status = 'auto'

            if not status or status == 'auto':
                if not att.check_in and not att.check_out:
                    if created:
                        att.delete()
                    return JsonResponse({
                        'success': False,
                        'message': 'Please enter Check-In and Check-Out times for Auto calculation, or select a specific status (Present / Half Day / Week Off / Absent).'
                    })
                if att.check_in and att.check_out and att.check_in == att.check_out:
                    if created:
                        att.delete()
                    return JsonResponse({
                        'success': False,
                        'message': 'Check-Out time must be after Check-In time.'
                    })

            if status and status != 'auto':
                if status == 'week_off' and old_status != 'week_off':
                    allowed_off_limit = getattr(att.user, 'monthly_off_count', 4) or 4
                    existing_wo_count = Attendance.objects.filter(
                        user=att.user,
                        date__year=att.date.year,
                        date__month=att.date.month,
                        status='week_off'
                    ).exclude(pk=att.pk).count()

                    if existing_wo_count >= allowed_off_limit:
                        user_name = att.user.get_full_name() or att.user.username
                        return JsonResponse({
                            'success': False,
                            'message': f"Cannot assign Week Off. {user_name} has already reached the maximum allowed monthly week-offs ({allowed_off_limit} days/month)."
                        })

                att.status = status
                # If marked Present/Late/Half Day directly without times, fill standard shift times dynamically from user role policy
                shift_in = att.user.shift_start_time or datetime.time(9, 0)
                shift_out = att.user.shift_end_time or datetime.time(17, 0)
                
                in_mins = shift_in.hour * 60 + shift_in.minute
                out_mins = shift_out.hour * 60 + shift_out.minute
                if out_mins <= in_mins:
                    out_mins += 24 * 60
                
                if status == 'present' and not att.check_in:
                    combined_in = datetime.datetime.combine(att.date, shift_in)
                    att.check_in = timezone.make_aware(combined_in, timezone.get_current_timezone())
                    combined_out = datetime.datetime.combine(att.date, shift_out)
                    if combined_out <= combined_in:
                        combined_out += datetime.timedelta(days=1)
                    att.check_out = timezone.make_aware(combined_out, timezone.get_current_timezone())
                elif status == 'half_day' and not att.check_in:
                    combined_in = datetime.datetime.combine(att.date, shift_in)
                    att.check_in = timezone.make_aware(combined_in, timezone.get_current_timezone())
                    half_out_mins = in_mins + ((out_mins - in_mins) // 2)
                    half_out_time = datetime.time((half_out_mins // 60) % 24, half_out_mins % 60)
                    combined_out = datetime.datetime.combine(att.date, half_out_time)
                    if combined_out <= combined_in:
                        combined_out += datetime.timedelta(days=1)
                    att.check_out = timezone.make_aware(combined_out, timezone.get_current_timezone())
                elif status in ['absent', 'week_off', 'on_leave']:
                    att.check_in = None
                    att.check_out = None
            else:
                att.recalculate_status()

            att.updated_by = request.user
            if notes:
                att.notes = notes
            att.save()
            ensure_monthly_payrolls(att.date.month, att.date.year, request.user, force_recalculate=True, target_user_id=att.user_id)

            new_in_t = timezone.localtime(att.check_in).time() if att.check_in else None
            new_out_t = timezone.localtime(att.check_out).time() if att.check_out else None

            # Create Audit Log record with changed time info
            AttendanceAuditLog.objects.create(
                attendance=att,
                edited_by=request.user,
                old_status=old_status,
                new_status=att.status,
                old_check_in_time=old_in_t_obj,
                new_check_in_time=new_in_t,
                old_check_out_time=old_out_t_obj,
                new_check_out_time=new_out_t,
                notes=notes or att.notes or f'Manual Time Entry (In: {old_in_t} -> {timezone.localtime(att.check_in).strftime("%I:%M %p") if att.check_in else "-"}, Out: {old_out_t} -> {timezone.localtime(att.check_out).strftime("%I:%M %p") if att.check_out else "-"})'
            )
            return JsonResponse({
                'success': True, 
                'message': f'Attendance updated successfully! Status evaluated to: {att.get_status_display()}'
            })
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)})
            
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})

@login_required
def my_summary_view(request):
    auto_update_past_attendance_statuses()
    today = timezone.localdate()
    month = int(request.GET.get('month', today.month))
    year = int(request.GET.get('year', today.year))

    start_year, start_month = _get_user_payroll_start_period(request.user)
    is_current_month = (year, month) == (today.year, today.month)

    sal_config = SalaryConfig.objects.filter(user=request.user).first()
    selected_month_payroll = MonthlyPayroll.objects.filter(
        user=request.user,
        month=month,
        year=year
    ).first()

    # Only auto-ensure/sync monthly payroll for the PRESENT month when missing or stale (saves 2-3 queries on steady-state loads)
    if is_current_month and (year, month) >= (start_year, start_month):
        if selected_month_payroll is None:
            ensure_monthly_payrolls(month, year, request.user, force_recalculate=False, target_user_id=request.user.id)
            selected_month_payroll = MonthlyPayroll.objects.filter(user=request.user, month=month, year=year).first()
            if sal_config is None:
                sal_config = SalaryConfig.objects.filter(user=request.user).first()
        elif (
            selected_month_payroll.status == 'draft'
            and sal_config is not None
            and selected_month_payroll.base_salary != sal_config.monthly_base_salary
        ):
            _sync_stale_draft_payrolls(month, year, request.user, target_user_id=request.user.id)
            selected_month_payroll = MonthlyPayroll.objects.filter(user=request.user, month=month, year=year).first()

    # Calculate days in month
    days_in_month = calendar.monthrange(year, month)[1]
    day_numbers = list(range(1, days_in_month + 1))
    
    # Fetch all records for the logged-in user in this month (single query; compile counts in Python)
    records = list(Attendance.objects.filter(
        user=request.user,
        date__year=year,
        date__month=month
    ).order_by('date'))
    
    records_by_day = {r.date.day: r for r in records}
    
    # Compile stats in memory (saves 3 extra COUNT queries)
    present_cnt = sum(1 for r in records if r.status in ('present', 'checked_in'))
    late_cnt = sum(1 for r in records if r.status == 'late')
    half_day_cnt = sum(1 for r in records if r.status == 'half_day')
    leave_cnt = 0
    
    # Build day list
    day_list = []
    for d in day_numbers:
        d_date = datetime.date(year, month, d)
        rec = records_by_day.get(d, None)
        status = rec.status if rec else ''
        
        if not rec:
            if request.user.date_of_joining and d_date < request.user.date_of_joining:
                status = 'not_joined'
            elif d_date > today:
                status = 'future'
            else:
                status = 'absent'
                    
        day_list.append({
            'day': d,
            'date': d_date,
            'record': rec,
            'status': status
        })

    absent_cnt = sum(1 for item in day_list if item['status'] == 'absent')
        
    # Personal payslips: reuse selected_month_payroll directly (eliminates duplicate MonthlyPayroll query)
    if selected_month_payroll and (start_year, start_month) <= (year, month) <= (today.year, today.month):
        payslips = [selected_month_payroll]
    else:
        payslips = []
    global_policy = GlobalPermissionPolicy.get_policy()
    if sal_config:
        effective_lop_rate, effective_late_rate, _ = sal_config.get_dynamic_rates(year, month)
    else:
        effective_lop_rate, effective_late_rate = Decimal('0.00'), Decimal('0.00')

    # Same-month salary advances for My Summary UI only (never shown on Official Pay Slip)
    my_advances = list(
        SalaryAdvance.objects.filter(
            user=request.user,
            month=month,
            year=year
        ).order_by('-date_given', '-created_at')
    )
    my_advance_total = sum((a.amount for a in my_advances), Decimal('0.00'))
    my_advance_settled = sum((a.settled_amount or Decimal('0.00') for a in my_advances), Decimal('0.00'))
    my_advance_remaining = max(Decimal('0.00'), my_advance_total - my_advance_settled)
    my_balance_payout = (
        max(Decimal('0.00'), max(Decimal('0.00'), selected_month_payroll.net_salary) - my_advance_total)
        if selected_month_payroll else Decimal('0.00')
    )
    my_advance_shortfall = (
        my_advance_remaining
        if (selected_month_payroll and selected_month_payroll.status == 'paid')
        else (
            max(Decimal('0.00'), my_advance_total - max(Decimal('0.00'), selected_month_payroll.net_salary))
            if selected_month_payroll else Decimal('0.00')
        )
    )
    
    min_year = min(start_year, today.year)
    context = {
        'day_list': day_list,
        'present_cnt': present_cnt,
        'late_cnt': late_cnt,
        'half_day_cnt': half_day_cnt,
        'leave_cnt': leave_cnt,
        'absent_cnt': absent_cnt,
        'payslips': payslips,
        'sal_config': sal_config,
        'effective_lop_rate': effective_lop_rate,
        'effective_late_rate': effective_late_rate,
        'global_policy': global_policy,
        'my_advances': my_advances,
        'my_advance_total': my_advance_total,
        'my_advance_settled': my_advance_settled,
        'my_advance_remaining': my_advance_remaining,
        'my_advance_shortfall': my_advance_shortfall,
        'selected_month_payroll': selected_month_payroll,
        'my_balance_payout': my_balance_payout,
        'selected_month': month,
        'selected_year': year,
        'selected_month_name': calendar.month_name[month] if 1 <= month <= 12 else '',
        'is_current_month': is_current_month,
        'months': range(1, 13),
        'years': range(min_year, today.year + 1),
    }
    return render(request, 'attendance/my_summary.html', context)

@login_required
def management_overview_view(request):
    auto_update_past_attendance_statuses()
    if not is_manager_or_owner(request.user):
        messages.error(request, 'Unauthorized access to Management Overview.')
        return redirect('attendance:dashboard')
        
    today = timezone.localdate()
    
    # 1. Date Filter
    date_str = request.GET.get('date', '').strip()
    selected_date = today
    if date_str:
        try:
            import datetime as dt_mod
            selected_date = dt_mod.datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            selected_date = today

    # 2. Branch Filter
    selected_branch_id = request.GET.get('branch', '').strip()
    branches = request.user.get_accessible_branches()
    
    if selected_branch_id:
        # Find users who checked in at this specific branch on selected_date
        checked_in_user_ids = Attendance.objects.filter(
            date=selected_date,
            branch_id=selected_branch_id,
            check_in__isnull=False
        ).values_list('user_id', flat=True)
        
        # Primary Main Branch filter: Include active staff whose active_branch matches, or who checked in here
        branch_users = User.objects.filter(
            (
                Q(active_branch_id=selected_branch_id) |
                Q(active_branch__isnull=True, branches__id=selected_branch_id) |
                Q(id__in=checked_in_user_ids)
            ),
            is_active=True
        ).distinct()
    else:
        if is_owner(request.user) or request.user.has_all_branches:
            branch_users = User.objects.filter(is_active=True)
        else:
            branch_users = User.objects.filter(
                (Q(branches__in=branches) | Q(active_branch__in=branches)),
                is_active=True
            ).distinct()
            
    total_staff_count = branch_users.count()
    
    # 3. Selected Date's checkins
    date_records = Attendance.objects.filter(date=selected_date)
    if selected_branch_id:
        date_records = date_records.filter(
            Q(branch__id=selected_branch_id) | Q(user__branches__id=selected_branch_id)
        ).distinct()
    elif not (is_owner(request.user) or request.user.has_all_branches):
        date_records = date_records.filter(
            Q(branch__in=branches) | Q(user__branches__in=branches) | Q(user__active_branch__in=branches)
        ).distinct()
        
    stats = date_records.aggregate(
        checked_in_cnt=Count('id', filter=Q(check_in__isnull=False)),
        late_cnt=Count('id', filter=Q(status='late')),
        half_day_cnt=Count('id', filter=Q(status='half_day')),
        leave_cnt=Count('id', filter=Q(status='on_leave'))
    )
    checked_in_count = stats['checked_in_cnt'] or 0
    late_count = stats['late_cnt'] or 0
    half_day_count = stats['half_day_cnt'] or 0
    leave_count = stats['leave_cnt'] or 0
    absent_count = total_staff_count - (checked_in_count + leave_count)
    if absent_count < 0:
        absent_count = 0
        
    # Pending approvals - ONLY FOR ADMIN (OWNER)
    pending_leaves = []
    if is_owner(request.user):
        pending_permissions_qs = PermissionRequest.objects.filter(status='pending').select_related('user')
        if selected_branch_id:
            pending_permissions_qs = pending_permissions_qs.filter(
                Q(user__branches__id=selected_branch_id) | Q(user__active_branch__id=selected_branch_id)
            ).distinct()
        pending_permissions = list(pending_permissions_qs)
    else:
        pending_permissions = []

    # 4. Status Filter & Search Query (pushed into SQL before pagination)
    status_filter = request.GET.get('status', '').strip()
    q_search = request.GET.get('q', '').strip()

    filtered_users = branch_users
    if q_search:
        filtered_users = filtered_users.filter(_build_staff_search_q(q_search))

    if status_filter:
        if status_filter == 'checked_in':
            filtered_users = filtered_users.filter(
                id__in=date_records.filter(check_in__isnull=False).values('user_id')
            )
        elif status_filter in ('late', 'half_day', 'on_leave', 'week_off'):
            filtered_users = filtered_users.filter(
                id__in=date_records.filter(status=status_filter).values('user_id')
            )
        elif status_filter == 'absent':
            absent_record_uids = date_records.filter(status='absent').values('user_id')
            if selected_date > today:
                filtered_users = filtered_users.filter(id__in=absent_record_uids)
            else:
                any_record_uids = date_records.values('user_id')
                filtered_users = filtered_users.filter(
                    Q(id__in=absent_record_uids) |
                    (
                        ~Q(id__in=any_record_uids) &
                        (Q(date_of_joining__isnull=True) | Q(date_of_joining__lte=selected_date))
                    )
                )

    filtered_users = filtered_users.order_by('employee_id', 'username')

    def _build_staff_status_rows(staff_list, records_map):
        rows = []
        for staff in staff_list:
            rec = records_map.get(staff.id)
            if rec:
                st = rec.status
            else:
                if staff.date_of_joining and selected_date < staff.date_of_joining:
                    st = 'not_joined'
                elif selected_date > today:
                    st = 'future'
                else:
                    st = 'absent'
            rows.append({
                'user': staff,
                'record': rec,
                'status': st
            })
        return rows

    # 5. CSV Export Handler (loads full filtered dataset only on CSV download)
    if request.GET.get('export') == 'csv':
        export_users = list(filtered_users.select_related('active_branch'))
        export_user_ids = [u.id for u in export_users]
        date_records_map = {
            rec.user_id: rec
            for rec in date_records.filter(user_id__in=export_user_ids).select_related('branch')
        }
        staff_today_status = _build_staff_status_rows(export_users, date_records_map)

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="management_overview_{selected_date.strftime("%Y%m%d")}.csv"'
        writer = csv.writer(response)
        writer.writerow(['Employee ID', 'Employee Name', 'Username', 'Role', 'Branch', 'Date', 'Status', 'Check-In Time', 'Mid-Day Check', 'Check-Out Time', 'Notes'])
        
        for item in staff_today_status:
            user = item['user']
            rec = item['record']
            status_display = item['status'].replace('_', ' ').title()
            
            full_name = f"{user.first_name} {user.last_name}".strip() or user.username
            branch_name = rec.branch.name if (rec and rec.branch) else (user.active_branch.name if user.active_branch else "All Branches")
            
            check_in_time = timezone.localtime(rec.check_in).strftime('%I:%M %p') if (rec and rec.check_in) else "-"
            mid_day_time = timezone.localtime(rec.mid_day_time).strftime('%I:%M %p') if (rec and rec.mid_day_time) else "-"
            check_out_time = timezone.localtime(rec.check_out).strftime('%I:%M %p') if (rec and rec.check_out) else "-"
            notes = rec.notes if (rec and rec.notes) else "-"
            
            writer.writerow([
                user.employee_id or '-',
                full_name,
                user.username,
                user.get_role_display() if hasattr(user, 'get_role_display') else getattr(user, 'role', '-'),
                branch_name,
                selected_date.strftime('%Y-%m-%d'),
                status_display,
                check_in_time,
                mid_day_time,
                check_out_time,
                notes
            ])
        return response

    # 10-Row Server-Side SQL Pagination for Staff Log (fetches only 10 users + needed columns + their attendance)
    from django.core.paginator import Paginator
    paginated_users_qs = (
        filtered_users.select_related('active_branch')
        .prefetch_related('branches')
        .only(
            'id', 'username', 'first_name', 'last_name', 'employee_id',
            'role', 'dashboard_access', 'is_superuser',
            'active_branch_id', 'active_branch__id', 'active_branch__name',
            'shift_start_time', 'shift_end_time', 'date_of_joining',
        )
    )
    paginator = Paginator(paginated_users_qs, 10)
    if not status_filter and not q_search:
        paginator.__dict__['count'] = total_staff_count
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    page_users = list(page_obj.object_list)
    page_user_ids = [u.id for u in page_users]
    date_records_map = {
        rec.user_id: rec
        for rec in date_records.filter(user_id__in=page_user_ids).select_related('branch')
    } if page_user_ids else {}
    staff_today_status = _build_staff_status_rows(page_users, date_records_map)

    branches_list = list(
        Branch.objects.only('id', 'name').order_by('name')
        if (request.user.is_superuser or request.user.has_all_branches or request.user.is_owner())
        else branches.only('id', 'name')
    )
    if request.user.is_superuser or request.user.has_all_branches or request.user.is_owner():
        request.user._accessible_branches_list_cache = branches_list
        
    context = {
        'page_obj': page_obj,
        'staff_today_status': staff_today_status,
        'today': today,
        'selected_date': selected_date,
        'selected_date_str': selected_date.strftime('%Y-%m-%d'),
        'branches': branches_list,
        'selected_branch_id': selected_branch_id,
        'status_filter': status_filter,
        'q_search': q_search,
        'total_staff_count': total_staff_count,
        'checked_in_count': checked_in_count,
        'late_count': late_count,
        'half_day_count': half_day_count,
        'leave_count': leave_count,
        'absent_count': absent_count,
        'pending_leaves_count': 0,
        'pending_permissions_count': len(pending_permissions),
        'pending_leaves': pending_leaves,
        'pending_permissions': pending_permissions,
        'is_owner': is_owner(request.user),
    }
    return render(request, 'attendance/management_overview.html', context)


@login_required
def update_bank_details_ajax(request, user_id):
    if not is_owner(request.user):
        return JsonResponse({'success': False, 'message': 'Unauthorized'}, status=403)
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            user = get_object_or_404(User, id=user_id)
            acc_no = (data.get('account_number') or '').strip()
            if not acc_no:
                return JsonResponse({'success': False, 'message': 'Account number is required and cannot be left blank.'}, status=400)
            if not acc_no.isdigit():
                return JsonResponse({'success': False, 'message': 'Account number can accept only numbers (no letters or special characters).'}, status=400)
            if len(acc_no) < 8 or len(acc_no) > 20:
                return JsonResponse({'success': False, 'message': 'Account number must be between 8 and 20 digits long.'}, status=400)
            user.account_number = acc_no

            ifsc = data.get('ifsc_code')
            if ifsc is not None:
                ifsc = ifsc.strip().upper()
                if ifsc and not ifsc.isalnum():
                    return JsonResponse({'success': False, 'message': 'IFSC code can accept only numbers and capital letters.'}, status=400)
                if ifsc and len(ifsc) != 11:
                    return JsonResponse({'success': False, 'message': 'IFSC code must be exactly 11 characters long (e.g., SBIN0001234).'}, status=400)
                user.ifsc_code = ifsc

            user.designation = data.get('designation', user.designation)
            user.bank_name = data.get('bank_name', user.bank_name)
            doj_str = data.get('date_of_joining')
            if doj_str:
                try:
                    user.date_of_joining = datetime.datetime.strptime(doj_str, '%Y-%m-%d').date()
                except Exception:
                    pass
            user.save(update_fields=['designation', 'bank_name', 'account_number', 'ifsc_code', 'date_of_joining'])
            return JsonResponse({'success': True, 'message': 'Bank & Employee details updated successfully!'})
        except Exception as ex:
            return JsonResponse({'success': False, 'message': str(ex)})
    return JsonResponse({'success': False, 'message': 'Invalid request'})
