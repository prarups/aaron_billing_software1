import csv
import datetime
import json
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import ExtractHour, ExtractWeekDay, TruncDate, TruncMonth, TruncWeek
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from core.models import Branch, ProductRegistry
from users.views import _get_branch_goals_progress_map
from .models import Bill, BillItem
from .return_models import ReturnRequest


WEEKDAY_LABELS = {
    1: 'Sun',
    2: 'Mon',
    3: 'Tue',
    4: 'Wed',
    5: 'Thu',
    6: 'Fri',
    7: 'Sat',
}


def _parse_date(val):
    if not val:
        return None
    try:
        return datetime.datetime.strptime(val.strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _format_inr(amount):
    try:
        val = int(round(float(amount or 0)))
    except (ValueError, TypeError):
        val = 0
    return f"₹{val:,}"


def _format_hour_label(hour):
    h = int(hour) % 24
    if h == 0:
        return "12 AM"
    if h < 12:
        return f"{h} AM"
    if h == 12:
        return "12 PM"
    return f"{h - 12} PM"


@login_required
def sales_analytics(request):
    """
    Strictly System Admin-only Sales Analytics & Smart Suggestions page.
    All metrics are computed with fast DB-level SQL aggregations (GROUP BY / SUM / COUNT)
    so the page loads quickly without iterating over Bill or BillItem rows in Python.
    """
    if not request.user.is_system_admin:
        messages.error(request, "Access denied. Only System Admin can view Sales Analytics.")
        return redirect('billing_redirect' if request.user.can_access_pos else 'portal_choice')

    today = timezone.localdate()
    preset = request.GET.get('preset', '').strip()
    from_str = request.GET.get('from_date', '').strip()
    to_str = request.GET.get('to_date', '').strip()
    group_by = request.GET.get('group_by', 'auto').strip() or 'auto'
    selected_branch_id = (request.GET.get('branch_id') or request.GET.get('branch') or '').strip()

    from_date = _parse_date(from_str)
    to_date = _parse_date(to_str)

    if from_date and to_date and preset in ('', 'custom'):
        if to_date < from_date:
            from_date, to_date = to_date, from_date
        if not preset:
            preset = 'custom'
    else:
        if not preset:
            preset = '30d'
        if preset == 'today':
            from_date = today
            to_date = today
        elif preset in ('week', 'weekly'):
            from_date = today - datetime.timedelta(days=6)
            to_date = today
        elif preset in ('month', 'monthly'):
            from_date = today.replace(day=1)
            to_date = today
        elif preset == '6m':
            from_date = today - datetime.timedelta(days=179)
            to_date = today
        else:
            preset = '30d'
            from_date = today - datetime.timedelta(days=29)
            to_date = today

    span_days = (to_date - from_date).days + 1
    if group_by not in ('auto', 'daily', 'weekly', 'monthly'):
        group_by = 'auto'

    effective_group = group_by
    if group_by == 'auto':
        if span_days <= 35:
            effective_group = 'daily'
        elif span_days <= 120:
            effective_group = 'weekly'
        else:
            effective_group = 'monthly'

    start_dt = timezone.make_aware(datetime.datetime.combine(from_date, datetime.time.min))
    end_dt = timezone.make_aware(datetime.datetime.combine(to_date, datetime.time.max))

    # Previous equal-length period for growth comparison
    prev_to_date = from_date - datetime.timedelta(days=1)
    prev_from_date = prev_to_date - datetime.timedelta(days=span_days - 1)
    prev_start_dt = timezone.make_aware(datetime.datetime.combine(prev_from_date, datetime.time.min))
    prev_end_dt = timezone.make_aware(datetime.datetime.combine(prev_to_date, datetime.time.max))

    branches = list(Branch.objects.all().order_by(F('code').asc(nulls_last=True), 'id'))
    request.user._accessible_branches_list_cache = branches
    branch_map = {b.id: b for b in branches}

    valid_branch_id = None
    if selected_branch_id and selected_branch_id.isdigit() and int(selected_branch_id) in branch_map:
        valid_branch_id = int(selected_branch_id)
    else:
        selected_branch_id = ''

    # Base filtered querysets
    bills_qs = Bill.objects.filter(created_at__range=(start_dt, end_dt))
    prev_bills_qs = Bill.objects.filter(created_at__range=(prev_start_dt, prev_end_dt))
    items_qs = BillItem.objects.filter(bill__created_at__range=(start_dt, end_dt))
    returns_qs = ReturnRequest.objects.filter(
        invoice__created_at__range=(start_dt, end_dt),
        status=ReturnRequest.Status.APPROVED,
    )
    prev_returns_qs = ReturnRequest.objects.filter(
        invoice__created_at__range=(prev_start_dt, prev_end_dt),
        status=ReturnRequest.Status.APPROVED,
    )
    reg_qs = ProductRegistry.objects.select_related('product', 'branch')

    if valid_branch_id:
        bills_qs = bills_qs.filter(branch_id=valid_branch_id)
        prev_bills_qs = prev_bills_qs.filter(branch_id=valid_branch_id)
        items_qs = items_qs.filter(bill__branch_id=valid_branch_id)
        returns_qs = returns_qs.filter(invoice__branch_id=valid_branch_id)
        prev_returns_qs = prev_returns_qs.filter(invoice__branch_id=valid_branch_id)
        reg_qs = reg_qs.filter(branch_id=valid_branch_id)

    # Fast CSV Export for Top Selling Products (with Branch column for Excel filtering)
    if request.GET.get('export') == 'top_products_csv':
        sort_mode = (request.GET.get('sort') or 'qty').strip().lower()
        order_fields = ('-revenue', '-qty_sold') if sort_mode == 'rev' else ('-qty_sold', '-revenue')

        csv_rows = list(
            items_qs.values(
                'bill__branch_id',
                'bill__branch__name',
                'product_id',
                'product__name',
                'product__barcode',
                'product__size',
                'product__price',
            )
            .annotate(
                qty_sold=Sum('quantity'),
                revenue=Sum('subtotal'),
                bills_count=Count('bill_id', distinct=True),
            )
            .order_by(*order_fields)
        )

        # Optional top_n limit if explicitly requested (numeric); blank/all exports everything
        raw_top_n = (request.GET.get('top_n') or '').strip()
        if raw_top_n.isdigit() and int(raw_top_n) > 0:
            csv_rows = csv_rows[:int(raw_top_n)]

        # Bulk-fetch current stock per (branch_id, product_id) in 1 query (zero N+1)
        stock_map = {
            (r['branch_id'], r['product_id']): r['stock_quantity']
            for r in reg_qs.values('branch_id', 'product_id', 'stock_quantity')
        }

        def _csv_safe(val):
            s = '' if val is None else str(val)
            if s and s[0] in ('=', '+', '-', '@'):
                return "'" + s
            return s

        scope_slug = (
            branch_map[valid_branch_id].name.lower().replace(' ', '_')
            if valid_branch_id
            else 'all_branches'
        )
        filename = f"top_selling_products_{scope_slug}_{from_date.strftime('%Y%m%d')}_to_{to_date.strftime('%Y%m%d')}.csv"

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        response.write('\ufeff')  # UTF-8 BOM for clean Excel opening
        writer = csv.writer(response)
        writer.writerow([
            'Overall Rank',
            'Branch Rank',
            'Branch',
            'Product Name',
            'Barcode',
            'Size',
            'Unit Price (INR)',
            'Current Stock',
            'Qty Sold',
            'Total Revenue (INR)',
            'Bills Count',
            'Date Range',
        ])

        branch_rank_counter = {}
        date_range_label = f"{from_date.strftime('%Y-%m-%d')} to {to_date.strftime('%Y-%m-%d')}"
        for idx, row in enumerate(csv_rows, start=1):
            b_id = row['bill__branch_id']
            b_name = row['bill__branch__name'] or 'Unknown Branch'
            branch_rank_counter[b_id] = branch_rank_counter.get(b_id, 0) + 1
            curr_stock = stock_map.get((b_id, row['product_id']), 0)
            writer.writerow([
                idx,
                branch_rank_counter[b_id],
                _csv_safe(b_name),
                _csv_safe(row['product__name'] or ''),
                _csv_safe(row['product__barcode'] or ''),
                _csv_safe(row['product__size'] or 'N/A'),
                int(round(float(row['product__price'] or 0))),
                int(curr_stock or 0),
                int(row['qty_sold'] or 0),
                int(round(float(row['revenue'] or 0))),
                int(row['bills_count'] or 0),
                date_range_label,
            ])
        return response

    # 1. Summary KPIs + Payment Breakdown (1 single aggregate query)
    bill_agg = bills_qs.aggregate(
        bill_sales=Sum('total_amount'),
        bill_cash=Sum('cash_amount'),
        bill_online=Sum('online_amount'),
        bill_count=Count('id'),
        cash_count=Count('id', filter=Q(payment_method='cash')),
        online_count=Count('id', filter=Q(payment_method='online')),
        split_count=Count('id', filter=Q(payment_method='split')),
        cash_mode_rev=Sum('total_amount', filter=Q(payment_method='cash')),
        online_mode_rev=Sum('total_amount', filter=Q(payment_method='online')),
        split_mode_rev=Sum('total_amount', filter=Q(payment_method='split')),
    )
    ret_agg = returns_qs.aggregate(
        ret_cash=Sum('cash_amount'),
        ret_online=Sum('online_amount'),
        ret_count=Count('id'),
    )
    total_cash = float((bill_agg['bill_cash'] or 0) + (ret_agg['ret_cash'] or 0))
    total_online = float((bill_agg['bill_online'] or 0) + (ret_agg['ret_online'] or 0))
    total_sales = float((bill_agg['bill_sales'] or 0) + (ret_agg['ret_cash'] or 0) + (ret_agg['ret_online'] or 0))
    total_bills = int(bill_agg['bill_count'] or 0)
    avg_bill_value = round(total_sales / total_bills, 0) if total_bills > 0 else 0

    # Previous period comparison
    prev_bill_sales = prev_bills_qs.aggregate(s=Sum('total_amount'))['s'] or 0
    prev_ret = prev_returns_qs.aggregate(c=Sum('cash_amount'), o=Sum('online_amount'))
    prev_total_sales = float(prev_bill_sales + (prev_ret['c'] or 0) + (prev_ret['o'] or 0))
    if prev_total_sales > 0:
        growth_pct = round(((total_sales - prev_total_sales) / prev_total_sales) * 100, 1)
    elif total_sales > 0:
        growth_pct = 100.0
    else:
        growth_pct = 0.0

    # 2. Sales Trend Chart (Daily / Weekly / Monthly)
    if effective_group == 'monthly':
        trunc_fn = TruncMonth('created_at')
    elif effective_group == 'weekly':
        trunc_fn = TruncWeek('created_at')
    else:
        trunc_fn = TruncDate('created_at')

    trend_rows = list(
        bills_qs.annotate(period=trunc_fn)
        .values('period')
        .annotate(
            revenue=Sum('total_amount'),
            cash=Sum('cash_amount'),
            online=Sum('online_amount'),
            bills=Count('id'),
        )
        .order_by('period')
    )
    trend_labels = []
    trend_revenue = []
    trend_cash = []
    trend_online = []
    trend_bills = []
    for row in trend_rows:
        p = row['period']
        if not p:
            continue
        if effective_group == 'monthly':
            lbl = p.strftime('%b %Y')
        elif effective_group == 'weekly':
            lbl = f"Wk {p.strftime('%d %b')}"
        else:
            lbl = p.strftime('%d %b')
        trend_labels.append(lbl)
        trend_revenue.append(float(row['revenue'] or 0))
        trend_cash.append(float(row['cash'] or 0))
        trend_online.append(float(row['online'] or 0))
        trend_bills.append(int(row['bills'] or 0))

    # 3. Top Selling Products (1 single query -> full list for custom Top 1..N range slider)
    sold_products_rows = list(
        items_qs.values('product__name', 'product__barcode')
        .annotate(qty_sold=Sum('quantity'), revenue=Sum('subtotal'))
        .order_by('-qty_sold', '-revenue')
    )
    total_sold_products = len(sold_products_rows)
    top_by_qty = sold_products_rows[:500]
    top_by_rev = sorted(
        sold_products_rows,
        key=lambda r: (float(r['revenue'] or 0), int(r['qty_sold'] or 0)),
        reverse=True,
    )[:500]

    # 4. Branch-Wise Sales & Goal Performance
    branch_sales_rows = list(
        bills_qs.values('branch_id')
        .annotate(revenue=Sum('total_amount'), bills=Count('id'))
        .order_by('-revenue')[:15]
    )
    goal_map = _get_branch_goals_progress_map([b.id for b in branches])
    branch_labels = []
    branch_revenues = []
    branch_goals = []
    branch_bills_counts = []
    for row in branch_sales_rows:
        b = branch_map.get(row['branch_id'])
        if not b:
            continue
        branch_labels.append(b.name[:18])
        branch_revenues.append(float(row['revenue'] or 0))
        branch_bills_counts.append(int(row['bills'] or 0))
        gp = goal_map.get(b.id)
        branch_goals.append(float(gp['target']) if gp else 0.0)

    # 5. Weekday & Peak Hours Distribution
    weekday_rows = list(
        bills_qs.annotate(wd=ExtractWeekDay('created_at'))
        .values('wd')
        .annotate(revenue=Sum('total_amount'), bills=Count('id'))
    )
    wd_rev_map = {int(r['wd']): float(r['revenue'] or 0) for r in weekday_rows if r['wd']}
    wd_cnt_map = {int(r['wd']): int(r['bills'] or 0) for r in weekday_rows if r['wd']}
    ordered_wds = [2, 3, 4, 5, 6, 7, 1]  # Mon -> Sun
    weekday_labels = [WEEKDAY_LABELS[w] for w in ordered_wds]
    weekday_revenues = [wd_rev_map.get(w, 0.0) for w in ordered_wds]
    weekday_bills = [wd_cnt_map.get(w, 0) for w in ordered_wds]

    hour_rows = list(
        bills_qs.annotate(hr=ExtractHour('created_at'))
        .values('hr')
        .annotate(revenue=Sum('total_amount'), bills=Count('id'))
        .order_by('hr')
    )
    hour_labels = [_format_hour_label(r['hr']) for r in hour_rows if r['hr'] is not None]
    hour_revenues = [float(r['revenue'] or 0) for r in hour_rows if r['hr'] is not None]
    hour_bills = [int(r['bills'] or 0) for r in hour_rows if r['hr'] is not None]

    # 6. Combo Offers vs Regular Sales Impact
    combo_agg = items_qs.aggregate(
        combo_rev=Sum('subtotal', filter=Q(combo_group__isnull=False)),
        regular_rev=Sum('subtotal', filter=Q(combo_group__isnull=True)),
        combo_qty=Sum('quantity', filter=Q(combo_group__isnull=False)),
        regular_qty=Sum('quantity', filter=Q(combo_group__isnull=True)),
        total_items_qty=Sum('quantity'),
    )
    combo_rev = float(combo_agg['combo_rev'] or 0)
    regular_rev = float(combo_agg['regular_rev'] or 0)
    total_items_sold = int(combo_agg['total_items_qty'] or 0)

    # 7. Smart Actionable Business Suggestions (rule-based, fast SQL)
    suggestions = []

    # 7a. Growth vs Previous Period
    if prev_total_sales > 0 or total_sales > 0:
        if growth_pct >= 5:
            suggestions.append({
                'tone': 'success',
                'icon': 'bi-graph-up-arrow',
                'title': f'Strong Sales Growth (+{growth_pct}%)',
                'text': f"Sales reached {_format_inr(total_sales)} vs {_format_inr(prev_total_sales)} in the previous {span_days}-day period. Keep top sellers stocked!",
            })
        elif growth_pct <= -5:
            suggestions.append({
                'tone': 'danger',
                'icon': 'bi-graph-down-arrow',
                'title': f'Sales Dip Alert ({growth_pct}%)',
                'text': f"Revenue dropped from {_format_inr(prev_total_sales)} to {_format_inr(total_sales)} vs previous {span_days} days. Consider launching a weekend Combo Offer.",
            })
        else:
            suggestions.append({
                'tone': 'info',
                'icon': 'bi-activity',
                'title': 'Steady Sales Pace',
                'text': f"Sales are steady at {_format_inr(total_sales)} ({growth_pct:+.1f}% vs previous {span_days} days) across {total_bills} bills (avg {_format_inr(avg_bill_value)}/bill).",
            })

    # 7b. Urgent Restock for Top Sellers
    top_barcodes = [p['product__barcode'] for p in top_by_qty[:8] if p.get('product__barcode')]
    if top_barcodes:
        low_top_regs = list(
            reg_qs.filter(
                product__barcode__in=top_barcodes,
                stock_quantity__lte=F('low_stock_threshold'),
            ).order_by('stock_quantity')[:4]
        )
        if low_top_regs:
            items_txt = ", ".join(
                f"{r.product.name} ({r.stock_quantity} left at {r.branch.name})" for r in low_top_regs
            )
            suggestions.append({
                'tone': 'warning',
                'icon': 'bi-exclamation-triangle-fill',
                'title': 'Restock Fast-Moving Products',
                'text': f"Your top sellers are running low: {items_txt}. Restock early to avoid missed sales.",
            })

    # 7c. Slow / Dead Stock Opportunity
    sold_product_ids = list(items_qs.values_list('product_id', flat=True).distinct()[:500])
    slow_regs = list(
        reg_qs.filter(stock_quantity__gte=15)
        .exclude(product_id__in=sold_product_ids)
        .order_by('-stock_quantity')[:3]
    )
    if slow_regs:
        slow_txt = ", ".join(f"{r.product.name} ({r.stock_quantity} pcs)" for r in slow_regs)
        suggestions.append({
            'tone': 'purple',
            'icon': 'bi-tags-fill',
            'title': 'Slow-Moving Stock Opportunity',
            'text': f"High stock with 0 sales in this period: {slow_txt}. Bundle them into a Combo Offer to clear inventory faster.",
        })

    # 7d. Branch Highlight & Goal Lag
    if not valid_branch_id and branch_sales_rows:
        best_b = branch_map.get(branch_sales_rows[0]['branch_id'])
        if best_b:
            suggestions.append({
                'tone': 'primary',
                'icon': 'bi-trophy-fill',
                'title': f'Top Branch: {best_b.name}',
                'text': f"{best_b.name} led with {_format_inr(branch_sales_rows[0]['revenue'])} across {branch_sales_rows[0]['bills']} bills in the selected period.",
            })
        lagging = [
            (branch_map[bid].name, gp['percent_exact'])
            for bid, gp in goal_map.items()
            if bid in branch_map and gp['target'] > 0 and not gp['is_upcoming'] and gp['percent_exact'] < 50
        ]
        lagging.sort(key=lambda x: x[1])
        if lagging:
            lag_txt = ", ".join(f"{name} ({pct}%)" for name, pct in lagging[:3])
            suggestions.append({
                'tone': 'warning',
                'icon': 'bi-bullseye',
                'title': 'Branches Behind Sales Goal',
                'text': f"Focus attention on branches under 50% of active goal: {lag_txt}.",
            })

    # 7e. Peak Day & Peak Hours Staffing Tip
    if any(r > 0 for r in weekday_revenues) and hour_revenues:
        best_wd_idx = max(range(len(weekday_revenues)), key=lambda i: weekday_revenues[i])
        best_hr_idx = max(range(len(hour_revenues)), key=lambda i: hour_revenues[i])
        suggestions.append({
            'tone': 'teal',
            'icon': 'bi-clock-history',
            'title': f"Peak Rush: {weekday_labels[best_wd_idx]} around {hour_labels[best_hr_idx]}",
            'text': f"Highest sales happen on {weekday_labels[best_wd_idx]} ({_format_inr(weekday_revenues[best_wd_idx])}) and peak billing hour is {hour_labels[best_hr_idx]} ({hour_bills[best_hr_idx]} bills). Keep counters fully staffed then.",
        })

    # 7f. High Return Alert
    top_returns = list(
        returns_qs.values('product__name')
        .annotate(ret_cnt=Count('id'), ret_qty=Sum('quantity'))
        .filter(ret_cnt__gte=2)
        .order_by('-ret_cnt')[:3]
    )
    if top_returns:
        ret_txt = ", ".join(f"{r['product__name']} ({r['ret_cnt']} returns)" for r in top_returns)
        suggestions.append({
            'tone': 'danger',
            'icon': 'bi-arrow-return-left',
            'title': 'High Return Activity Detected',
            'text': f"Frequent returns noticed on: {ret_txt}. Review sizing/quality with supplier.",
        })

    chart_payload = {
        'trend': {
            'labels': trend_labels,
            'revenue': trend_revenue,
            'cash': trend_cash,
            'online': trend_online,
            'bills': trend_bills,
            'group': effective_group,
        },
        'top_products': {
            'by_qty': {
                'labels': [p['product__name'][:24] for p in top_by_qty],
                'values': [int(p['qty_sold'] or 0) for p in top_by_qty],
                'revenues': [float(p['revenue'] or 0) for p in top_by_qty],
            },
            'by_rev': {
                'labels': [p['product__name'][:24] for p in top_by_rev],
                'values': [float(p['revenue'] or 0) for p in top_by_rev],
                'qtys': [int(p['qty_sold'] or 0) for p in top_by_rev],
            },
        },
        'branches': {
            'labels': branch_labels,
            'revenue': branch_revenues,
            'goals': branch_goals,
            'bills': branch_bills_counts,
        },
        'payment': {
            'labels': ['Cash', 'Online', 'Split'],
            'revenue': [
                float(bill_agg['cash_mode_rev'] or 0),
                float(bill_agg['online_mode_rev'] or 0),
                float(bill_agg['split_mode_rev'] or 0),
            ],
            'counts': [
                int(bill_agg['cash_count'] or 0),
                int(bill_agg['online_count'] or 0),
                int(bill_agg['split_count'] or 0),
            ],
        },
        'weekday': {
            'labels': weekday_labels,
            'revenue': weekday_revenues,
            'bills': weekday_bills,
        },
        'hours': {
            'labels': hour_labels,
            'revenue': hour_revenues,
            'bills': hour_bills,
        },
        'combo': {
            'labels': ['Regular Sales', 'Combo Offer Sales'],
            'revenue': [regular_rev, combo_rev],
            'qty': [int(combo_agg['regular_qty'] or 0), int(combo_agg['combo_qty'] or 0)],
        },
    }

    selected_branch_obj = branch_map.get(valid_branch_id) if valid_branch_id else None
    selected_branch_goal = goal_map.get(valid_branch_id) if valid_branch_id else None

    chart_payload['selected_branch'] = {
        'is_single': bool(selected_branch_obj),
        'name': selected_branch_obj.name if selected_branch_obj else 'All Branches',
        'goal_target': float(selected_branch_goal['target']) if selected_branch_goal else 0.0,
        'goal_sales': float(selected_branch_goal['sales']) if selected_branch_goal else total_sales,
        'goal_percent': float(selected_branch_goal['percent_exact']) if selected_branch_goal else 0.0,
        'goal_period': selected_branch_goal['period_label'] if selected_branch_goal else '',
    }

    context = {
        'branches': branches,
        'selected_branch_id': selected_branch_id,
        'selected_branch_obj': selected_branch_obj,
        'selected_branch_goal': selected_branch_goal,
        'preset': preset,
        'from_date': from_date.strftime('%Y-%m-%d'),
        'to_date': to_date.strftime('%Y-%m-%d'),
        'group_by': group_by,
        'effective_group': effective_group,
        'span_days': span_days,
        'total_sales': total_sales,
        'total_cash': total_cash,
        'total_online': total_online,
        'total_bills': total_bills,
        'total_items_sold': total_items_sold,
        'total_sold_products': total_sold_products,
        'avg_bill_value': avg_bill_value,
        'growth_pct': growth_pct,
        'suggestions': suggestions,
        'chart_data_json': json.dumps(chart_payload),
    }
    return render(request, 'billing/sales_analytics.html', context)
