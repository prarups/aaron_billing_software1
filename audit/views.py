import csv
import datetime
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from .models import ActivityLog


def _parse_date(date_str):
    if not date_str:
        return None
    try:
        return datetime.datetime.strptime(date_str.strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _get_filtered_activity_queryset(request):
    from_date_str = request.GET.get('from_date', '').strip()
    to_date_str = request.GET.get('to_date', '').strip()
    person_id = request.GET.get('person', '').strip()
    category = request.GET.get('category', '').strip()
    action = request.GET.get('action', '').strip()
    q = request.GET.get('q', '').strip()

    from_date = _parse_date(from_date_str)
    to_date = _parse_date(to_date_str)

    # Zero JOINs by default: actor_username, actor_name, actor_role are denormalized on ActivityLog
    qs = ActivityLog.objects.only(
        'id', 'actor_username', 'actor_name', 'actor_role',
        'category', 'action', 'target_type', 'target_name',
        'summary', 'changes', 'ip_address', 'path', 'created_at',
    )

    if from_date:
        start_dt = timezone.make_aware(datetime.datetime.combine(from_date, datetime.time.min))
        qs = qs.filter(created_at__gte=start_dt)
    if to_date:
        end_dt = timezone.make_aware(datetime.datetime.combine(to_date, datetime.time.max))
        qs = qs.filter(created_at__lte=end_dt)

    if person_id:
        if person_id.isdigit():
            qs = qs.filter(actor_id=int(person_id))
        else:
            qs = qs.filter(actor_username__iexact=person_id)

    if category:
        qs = qs.filter(category=category)

    if action:
        qs = qs.filter(action=action)

    if q:
        qs = qs.filter(
            Q(actor_username__icontains=q)
            | Q(actor_name__icontains=q)
            | Q(actor__employee_id__icontains=q)
            | Q(target_name__icontains=q)
            | Q(target_type__icontains=q)
            | Q(summary__icontains=q)
        )

    filters = {
        'from_date': from_date_str if from_date else '',
        'to_date': to_date_str if to_date else '',
        'person': person_id,
        'category': category,
        'action': action,
        'q': q,
    }
    return qs, filters


@login_required
def activity_log_list(request):
    """Strictly System Admin-only, ultra-fast simple Activity Log page (2 indexed queries)."""
    if not request.user.is_system_admin:
        messages.error(request, "Access denied. Only System Admin can view Activity Logs.")
        return redirect('portal_choice')

    qs, filters = _get_filtered_activity_queryset(request)

    total_logs = qs.count()
    paginator = Paginator(qs, 10)
    paginator.__dict__['count'] = total_logs
    page_obj = paginator.get_page(request.GET.get('page', 1))
    elided_page_range = list(
        paginator.get_elided_page_range(page_obj.number, on_each_side=2, on_ends=1)
    )

    today = timezone.localdate()
    context = {
        'page_obj': page_obj,
        'total_logs': total_logs,
        'elided_page_range': elided_page_range,
        'ellipsis': paginator.ELLIPSIS,
        'filters': filters,
        'category_choices': ActivityLog.CATEGORY_CHOICES,
        'action_choices': ActivityLog.ACTION_CHOICES,
        'today_iso': today.strftime('%Y-%m-%d'),
        'week_ago_iso': (today - datetime.timedelta(days=6)).strftime('%Y-%m-%d'),
        'month_start_iso': today.replace(day=1).strftime('%Y-%m-%d'),
        'active_tab': 'activity_logs',
    }
    return render(request, 'audit/activity_log.html', context)


@login_required
def export_activity_logs_csv(request):
    """Admin-only CSV export of filtered Activity Logs."""
    if not request.user.is_system_admin:
        return HttpResponse("Unauthorized. System Admin access required.", status=403)

    qs, _ = _get_filtered_activity_queryset(request)

    today_str = timezone.localdate().strftime('%Y-%m-%d')
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="activity_logs_{today_str}.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Date', 'Time', 'Person', 'Username', 'Role',
        'Section', 'Action', 'Target', 'Details', 'IP'
    ])

    for log in qs.iterator(chunk_size=500):
        local_dt = timezone.localtime(log.created_at)
        changes_parts = []
        if isinstance(log.changes, dict):
            for field, diff in log.changes.items():
                if isinstance(diff, dict):
                    changes_parts.append(f"{field}: {diff.get('old', '—')} -> {diff.get('new', '—')}")
                else:
                    changes_parts.append(f"{field}: {diff}")
        writer.writerow([
            local_dt.strftime('%Y-%m-%d'),
            local_dt.strftime('%I:%M:%S %p'),
            log.actor_name or log.actor_username,
            log.actor_username,
            log.actor_role,
            log.get_category_display(),
            log.get_action_display(),
            log.target_name,
            " | ".join(changes_parts) if changes_parts else (log.summary or "-"),
            log.ip_address or "-",
        ])

    return response
