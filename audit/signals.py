import datetime
from decimal import Decimal
from django.apps import apps
from django.db.models.signals import pre_save, post_save, post_delete, m2m_changed
from .context import get_audit_context


# Model tracking configuration:
# (app_label, model_name): (category, label, watched_fields_tuple, watched_fields_set, log_on_create, log_on_update, log_on_delete)
_RAW_TRACKED_MODELS = {
    ('users', 'User'): (
        'staff',
        'Staff Account',
        (
            'username', 'first_name', 'last_name', 'email', 'role', 'dashboard_access',
            'employee_id', 'designation', 'mobile_number', 'address',
            'date_of_joining', 'date_of_exit', 'bank_name', 'account_number', 'ifsc_code',
            'is_active', 'is_staff', 'is_superuser',
            'has_pos_access', 'has_attendance_access', 'has_product_rights', 'has_bill_edit_rights',
            'shift_start_time', 'shift_end_time', 'monthly_off_count', 'grace_period_minutes',
            'password',
        ),
        True, True, True,
    ),
    ('users', 'CustomRole'): (
        'role',
        'Custom Role',
        (
            'name', 'code', 'dashboard_access',
            'has_pos_access', 'has_attendance_access', 'has_all_branches_access',
            'has_product_rights', 'has_bill_edit_rights',
        ),
        True, True, True,
    ),
    ('users', 'RoleShiftPolicy'): (
        'role',
        'Role Shift Policy',
        ('role_name', 'shift_start_time', 'shift_end_time', 'monthly_off_count'),
        False, True, True,
    ),
    ('core', 'Branch'): (
        'branch',
        'Branch',
        ('name', 'code', 'location', 'contact_number', 'invoice_prefix'),
        True, True, True,
    ),
    ('billing', 'BranchGoal'): (
        'goal',
        'Branch Goal',
        ('branch_id', 'start_date', 'end_date', 'target_sales'),
        True, True, True,
    ),
    ('core', 'Product'): (
        'product',
        'Product',
        ('name', 'barcode', 'price', 'size', 'branch_id'),
        True, True, True,
    ),
    ('core', 'ProductRegistry'): (
        'product',
        'Product Stock',
        ('stock_quantity', 'damaged_qty', 'low_stock_threshold'),
        False, True, True,
    ),
    ('core', 'ComboGroup'): (
        'combo',
        'Combo Offer',
        ('combo_id', 'name', 'is_active'),
        True, True, True,
    ),
    ('billing', 'Bill'): (
        'bill',
        'Bill',
        ('invoice_number', 'customer_name', 'customer_phone', 'total_amount', 'payment_method', 'cash_amount', 'online_amount', 'has_returns'),
        False, True, True,
    ),
    ('billing', 'ReturnRequest'): (
        'bill',
        'Return / Exchange',
        ('status', 'action_type', 'quantity', 'price_difference', 'cash_amount', 'online_amount', 'reason'),
        True, True, True,
    ),
    ('attendance', 'SalaryConfig'): (
        'attendance',
        'Salary Config',
        ('base_salary', 'full_day_hours', 'half_day_hours', 'max_hours_per_permission', 'free_permissions_per_month'),
        True, True, True,
    ),
    ('attendance', 'SalaryAdvance'): (
        'attendance',
        'Salary Advance',
        ('amount', 'settled_amount', 'status', 'month', 'year', 'reason'),
        True, True, True,
    ),
    ('attendance', 'MonthlyPayroll'): (
        'attendance',
        'Monthly Payroll',
        ('status', 'net_salary', 'deductions', 'advance_deduction'),
        False, True, True,
    ),
    ('attendance', 'AttendanceAuditLog'): (
        'attendance',
        'Attendance Edit',
        ('old_status', 'new_status', 'old_check_in_time', 'new_check_in_time', 'reason'),
        True, False, False,
    ),
}

TRACKED_MODELS = {
    key: (cat, lbl, fields, frozenset(fields), lc, lu, ld)
    for key, (cat, lbl, fields, lc, lu, ld) in _RAW_TRACKED_MODELS.items()
}

FIELD_LABELS = {
    'username': 'Username',
    'first_name': 'First Name',
    'last_name': 'Last Name',
    'email': 'Email',
    'role': 'Role',
    'dashboard_access': 'Dashboard Access',
    'employee_id': 'Employee ID',
    'designation': 'Designation',
    'mobile_number': 'Mobile',
    'address': 'Address',
    'date_of_joining': 'Joining Date',
    'date_of_exit': 'Exit Date',
    'bank_name': 'Bank Name',
    'account_number': 'Account No',
    'ifsc_code': 'IFSC',
    'is_active': 'Active Status',
    'is_staff': 'Admin Staff',
    'is_superuser': 'Superuser',
    'has_pos_access': 'POS Access',
    'has_attendance_access': 'Attendance Access',
    'has_all_branches_access': 'All Branches Access',
    'has_product_rights': 'Product Rights',
    'has_bill_edit_rights': 'Bill Edit Rights',
    'shift_start_time': 'Shift Start',
    'shift_end_time': 'Shift End',
    'monthly_off_count': 'Monthly Offs',
    'grace_period_minutes': 'Grace Minutes',
    'password': 'Password',
    'name': 'Name',
    'code': 'Code',
    'location': 'Location',
    'contact_number': 'Contact',
    'invoice_prefix': 'Invoice Prefix',
    'start_date': 'From Date',
    'end_date': 'To Date',
    'target_sales': 'Target Sales',
    'barcode': 'Barcode',
    'price': 'Price',
    'size': 'Size',
    'stock_quantity': 'Stock Qty',
    'damaged_qty': 'Damaged Qty',
    'low_stock_threshold': 'Low Stock Alert',
    'combo_id': 'Combo ID',
    'invoice_number': 'Invoice #',
    'customer_name': 'Customer',
    'customer_phone': 'Phone',
    'total_amount': 'Total Amount',
    'payment_method': 'Payment Method',
    'cash_amount': 'Cash',
    'online_amount': 'Online',
    'has_returns': 'Has Returns',
    'status': 'Status',
    'action_type': 'Action Type',
    'quantity': 'Qty',
    'price_difference': 'Price Diff',
    'reason': 'Reason',
    'base_salary': 'Base Salary',
    'amount': 'Amount',
    'settled_amount': 'Settled Amount',
    'net_salary': 'Net Salary',
    'deductions': 'Deductions',
    'advance_deduction': 'Advance Deduction',
}

PERMISSION_FIELDS = frozenset({
    'is_active', 'has_pos_access', 'has_attendance_access',
    'has_all_branches_access', 'has_product_rights', 'has_bill_edit_rights',
})


def _fmt_value(field, val):
    if field == 'password':
        return '(updated)'
    if val is None or val == '':
        return '—'
    if isinstance(val, bool):
        return 'ON' if val else 'OFF'
    if isinstance(val, Decimal):
        return f"{val:.2f}".rstrip('0').rstrip('.')
    if isinstance(val, datetime.datetime):
        return val.strftime('%Y-%m-%d %H:%M')
    if isinstance(val, datetime.date):
        return val.strftime('%Y-%m-%d')
    if isinstance(val, datetime.time):
        return val.strftime('%H:%M')
    return str(val)[:180]


def _cached_fk(instance, field_name):
    """Return related object ONLY if already loaded in Django fields_cache (zero extra SQL queries)."""
    return instance._state.fields_cache.get(field_name)


def _target_display_name(instance):
    cls_name = instance.__class__.__name__
    if cls_name == 'User':
        full = f"{instance.first_name} {instance.last_name}".strip()
        label = f"{full} (@{instance.username})" if full else f"@{instance.username}"
        if getattr(instance, 'employee_id', None):
            label = f"{label} [{instance.employee_id}]"
        return label[:255]
    if cls_name == 'Branch':
        return f"{instance.name} (#{instance.code})" if getattr(instance, 'code', None) else str(instance.name)[:255]
    if cls_name == 'CustomRole':
        return str(instance.name)[:255]
    if cls_name == 'RoleShiftPolicy':
        return str(instance.role_name or instance.role)[:255]
    if cls_name == 'BranchGoal':
        br = _cached_fk(instance, 'branch')
        bname = br.name if br is not None else f"Branch #{instance.branch_id}"
        return f"{bname} ({instance.start_date} to {instance.end_date})"[:255]
    if cls_name == 'Product':
        return f"{instance.name} ({instance.barcode})"[:255]
    if cls_name == 'ProductRegistry':
        prod = _cached_fk(instance, 'product')
        br = _cached_fk(instance, 'branch')
        pname = prod.name if prod is not None else f"Product #{instance.product_id}"
        bname = br.name if br is not None else f"Branch #{instance.branch_id}"
        return f"{pname} @ {bname}"[:255]
    if cls_name == 'ComboGroup':
        cid = getattr(instance, 'combo_id', '')
        return f"{instance.name} ({cid})" if cid else str(instance.name)[:255]
    if cls_name == 'Bill':
        return str(instance.invoice_number or f"Bill #{instance.pk}")[:255]
    if cls_name == 'ReturnRequest':
        inv_obj = _cached_fk(instance, 'invoice')
        inv = inv_obj.invoice_number if inv_obj is not None else f"#{instance.invoice_id}"
        return f"Return on {inv}"[:255]
    if cls_name == 'AttendanceAuditLog':
        att = _cached_fk(instance, 'attendance')
        u = _cached_fk(att, 'user') if att is not None else None
        uname = u.username if u is not None else f"Att #{instance.attendance_id}"
        d = getattr(att, 'date', '') if att is not None else ''
        return f"@{uname} ({d})" if d else f"@{uname}"
    if cls_name in ('SalaryConfig', 'SalaryAdvance', 'MonthlyPayroll'):
        u = _cached_fk(instance, 'user')
        uname = u.username if u is not None else f"User #{getattr(instance, 'user_id', '')}"
        return f"@{uname}"[:255]
    return f"{cls_name} #{instance.pk}"[:255]


def create_activity_log(*, category, action, target_type, target_id='', target_name='', summary='', changes=None, actor=None, ip_address=None, path=''):
    """Safely record an ActivityLog entry using either explicit actor or active request context."""
    try:
        from .models import ActivityLog

        ctx = get_audit_context() or {}
        if actor is None:
            actor = ctx.get('user')
        if not actor or not getattr(actor, 'is_authenticated', False):
            return None

        if ip_address is None:
            ip_address = ctx.get('ip_address')
        if not path:
            path = ctx.get('path', '')

        actor_full = f"{getattr(actor, 'first_name', '')} {getattr(actor, 'last_name', '')}".strip()
        actor_role = getattr(actor, 'role_display', '') or getattr(actor, 'role', '')

        return ActivityLog.objects.create(
            actor=actor,
            actor_username=getattr(actor, 'username', '')[:150],
            actor_name=(actor_full or getattr(actor, 'username', ''))[:200],
            actor_role=str(actor_role)[:80],
            category=category,
            action=action,
            target_type=str(target_type)[:80],
            target_id=str(target_id)[:64],
            target_name=str(target_name)[:255],
            summary=str(summary)[:500],
            changes=changes or {},
            ip_address=ip_address,
            path=(path or '')[:255],
        )
    except Exception:
        return None


def _handle_pre_save(sender, instance, **kwargs):
    # Fast-exit before ANY DB query when outside a request, creating a new row, or raw fixture
    if kwargs.get('raw') or not instance.pk:
        return
    ctx = get_audit_context()
    if not ctx or not ctx.get('user') or not getattr(ctx['user'], 'is_authenticated', False):
        return

    meta_key = (sender._meta.app_label, sender.__name__)
    cfg = TRACKED_MODELS.get(meta_key)
    if not cfg or not cfg[5]:  # log_on_update is False -> no pre-save snapshot needed
        return

    # Skip POS billing stock deductions completely before hitting DB
    path = ctx.get('path', '')
    if sender.__name__ == 'ProductRegistry' and 'process-bill' in path:
        instance._audit_old_values = None
        return

    watched, watched_set = cfg[2], cfg[3]
    update_fields = kwargs.get('update_fields')
    if update_fields is not None:
        # Zero-query fast exit for noise updates (last_login, last_activity, active_branch, etc.)
        fields_to_check = [f for f in update_fields if f in watched_set]
        if not fields_to_check:
            instance._audit_old_values = None
            return
    else:
        fields_to_check = watched

    try:
        instance._audit_old_values = sender.objects.filter(pk=instance.pk).values(*fields_to_check).first()
    except Exception:
        instance._audit_old_values = None


def _handle_post_save(sender, instance, created, **kwargs):
    if kwargs.get('raw'):
        return
    ctx = get_audit_context()
    if not ctx or not ctx.get('user') or not getattr(ctx['user'], 'is_authenticated', False):
        return

    meta_key = (sender._meta.app_label, sender.__name__)
    cfg = TRACKED_MODELS.get(meta_key)
    if not cfg:
        return

    category, label, watched, _, log_create, log_update, _ = cfg

    if created:
        if not log_create:
            return
        target_name = _target_display_name(instance)
        details = {}
        for f in watched:
            if f == 'password':
                continue
            val = getattr(instance, f, None)
            if val not in (None, '', False):
                details[FIELD_LABELS.get(f, f)] = {'old': '—', 'new': _fmt_value(f, val)}
        create_activity_log(
            category=category,
            action='create',
            target_type=label,
            target_id=instance.pk,
            target_name=target_name,
            summary=f"Created {label}: {target_name}",
            changes=details,
        )
        return

    if not log_update:
        return

    old_values = getattr(instance, '_audit_old_values', None)
    if not old_values:
        return

    changes = {}
    changed_field_names = set()
    for f, old_v in old_values.items():
        new_v = getattr(instance, f, None)
        if old_v != new_v:
            changed_field_names.add(f)
            if f == 'password':
                changes['Password'] = {'old': '••••••', 'new': 'Changed'}
            else:
                changes[FIELD_LABELS.get(f, f)] = {
                    'old': _fmt_value(f, old_v),
                    'new': _fmt_value(f, new_v),
                }

    if not changes:
        return

    target_name = _target_display_name(instance)
    action = 'toggle' if changed_field_names.issubset(PERMISSION_FIELDS) else 'update'
    changed_summary = ", ".join(list(changes.keys())[:4])
    if len(changes) > 4:
        changed_summary += f" (+{len(changes) - 4} more)"

    create_activity_log(
        category=category,
        action=action,
        target_type=label,
        target_id=instance.pk,
        target_name=target_name,
        summary=f"Updated {label} ({target_name}): {changed_summary}",
        changes=changes,
    )


def _handle_post_delete(sender, instance, **kwargs):
    ctx = get_audit_context()
    if not ctx or not ctx.get('user') or not getattr(ctx['user'], 'is_authenticated', False):
        return
    meta_key = (sender._meta.app_label, sender.__name__)
    cfg = TRACKED_MODELS.get(meta_key)
    if not cfg or not cfg[6]:
        return

    category, label = cfg[0], cfg[1]
    target_name = _target_display_name(instance)
    create_activity_log(
        category=category,
        action='delete',
        target_type=label,
        target_id=instance.pk,
        target_name=target_name,
        summary=f"Deleted {label}: {target_name}",
        changes={},
    )


def _handle_user_branches_m2m(sender, instance, action, pk_set, **kwargs):
    if action not in ('post_add', 'post_remove', 'post_clear'):
        return
    ctx = get_audit_context()
    if not ctx or not ctx.get('user') or not getattr(ctx['user'], 'is_authenticated', False):
        return
    path = ctx.get('path', '')
    if 'switch-branch' in path or 'login' in path:
        return
    try:
        Branch = apps.get_model('core', 'Branch')
        if action == 'post_add' and pk_set:
            added = list(Branch.objects.filter(pk__in=pk_set).values_list('name', flat=True))
            change_map = {'Branches Added': {'old': '—', 'new': ', '.join(added) or '—'}}
        elif action == 'post_remove' and pk_set:
            removed = list(Branch.objects.filter(pk__in=pk_set).values_list('name', flat=True))
            change_map = {'Branches Removed': {'old': ', '.join(removed) or '—', 'new': '—'}}
        else:
            change_map = {'Assigned Branches': {'old': 'Previous', 'new': 'Cleared'}}

        target_name = _target_display_name(instance)
        create_activity_log(
            category='staff',
            action='update',
            target_type='Staff Account',
            target_id=instance.pk,
            target_name=target_name,
            summary=f"Updated branch assignment for {target_name}",
            changes=change_map,
        )
    except Exception:
        pass


_signals_connected = False


def connect_audit_signals():
    global _signals_connected
    if _signals_connected:
        return
    _signals_connected = True

    for app_label, model_name in TRACKED_MODELS:
        try:
            model_cls = apps.get_model(app_label, model_name)
        except LookupError:
            continue
        uid_base = f"audit_{app_label}_{model_name}"
        pre_save.connect(_handle_pre_save, sender=model_cls, dispatch_uid=f"{uid_base}_pre_save")
        post_save.connect(_handle_post_save, sender=model_cls, dispatch_uid=f"{uid_base}_post_save")
        post_delete.connect(_handle_post_delete, sender=model_cls, dispatch_uid=f"{uid_base}_post_delete")

    try:
        User = apps.get_model('users', 'User')
        m2m_changed.connect(
            _handle_user_branches_m2m,
            sender=User.branches.through,
            dispatch_uid='audit_user_branches_m2m',
        )
    except LookupError:
        pass
