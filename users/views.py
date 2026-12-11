from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.utils import timezone
from django.db import models
from django.db.models import Sum, Count, F, Q, DecimalField, ExpressionWrapper
from django.views.generic import TemplateView
from django.contrib import messages
from billing.models import Bill, BranchGoal, BillItem
from core.models import Branch, Product, ProductRegistry
from .forms import BranchForm, StaffForm
from .models import User, CustomRole
from django.http import JsonResponse, HttpResponse
import json
import csv
from django.urls import reverse
from django import forms
from django.views.decorators.cache import never_cache
from django.utils.decorators import method_decorator



class RoleForm(forms.ModelForm):
    class Meta:
        model = CustomRole
        fields = ['name', 'dashboard_access', 'has_pos_access', 'has_attendance_access', 'has_all_branches_access', 'has_product_rights', 'has_bill_edit_rights']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Regional Manager, General Manager'}),
            'dashboard_access': forms.Select(choices=[
                ('', '-- Select Dashboard Access Level --'),
                ('owner', 'Owner / Executive Dashboard (Full Analytics)'),
                ('regional_manager', 'Regional Manager Dashboard (Multi-Branch Management)'),
                ('manager', 'Branch Manager Dashboard'),
                ('staff', 'Staff POS Dashboard (Counter Operational)')
            ], attrs={'class': 'form-select'}),
            'has_pos_access': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'has_attendance_access': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'has_all_branches_access': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'has_product_rights': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'has_bill_edit_rights': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_name(self):
        name = self.cleaned_data.get('name')
        if name:
            from django.utils.text import slugify
            code = slugify(name).replace('-', '_')
            qs = CustomRole.objects.filter(models.Q(name__iexact=name) | models.Q(code=code))
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError(f"A custom role with the name '{name}' already exists.")
        return name



def add_branch_goal_context(user, context):
    branch = user.active_branch
    if branch:
        today = timezone.now().date()
        today = timezone.now().date()
        current_month_start = today.replace(day=1)
        import datetime
        import calendar
        current_month_start_dt = timezone.make_aware(datetime.datetime(today.year, today.month, 1, 0, 0, 0))
        _, last_day = calendar.monthrange(today.year, today.month)
        current_month_end_dt = timezone.make_aware(datetime.datetime(today.year, today.month, last_day, 23, 59, 59))
        
        goal = BranchGoal.objects.filter(branch=branch, month=current_month_start).first()
        monthly_sales = Bill.objects.filter(branch=branch, created_at__range=(current_month_start_dt, current_month_end_dt)).aggregate(total=Sum('total_amount'))['total'] or 0
        
        context['branch_goal_target'] = int(goal.target_sales) if goal else 0
        context['branch_goal_sales'] = int(monthly_sales)
        if context['branch_goal_target'] > 0:
            context['branch_goal_percent'] = min(100, int((context['branch_goal_sales'] * 100) / context['branch_goal_target']))
            context['branch_goal_percent_exact'] = round((context['branch_goal_sales'] * 100) / context['branch_goal_target'], 1)
        else:
            context['branch_goal_percent'] = 0
            context['branch_goal_percent_exact'] = 0
    else:
        context['branch_goal_target'] = 0
        context['branch_goal_sales'] = 0
        context['branch_goal_percent'] = 0
        context['branch_goal_percent_exact'] = 0


@login_required
def dashboard_redirect(request):
    """Redirect user to the appropriate dashboard based on role and permissions."""
    if not request.user.has_all_branches and not request.user.is_owner() and request.user.role != 'regional_manager' and request.user.dashboard_access != 'regional_manager':
        accessible = request.user.get_accessible_branches()
        if accessible.exists() and (not request.user.active_branch or not accessible.filter(id=request.user.active_branch.id).exists()):
            request.user.active_branch = accessible.first()
            request.user.save(update_fields=['active_branch'])

    if request.user.has_all_branches or request.user.is_owner() or request.user.role in ['owner', 'admin', 'regional_manager'] or request.user.dashboard_access in ['owner', 'regional_manager']:
        return redirect('owner_dashboard')
    elif request.user.is_manager():
        return redirect('manager_dashboard')
    else:
        return redirect('staff_dashboard')

@login_required
def switch_branch(request):
    """Allows Managers/Owners to switch their active session branch or view all branches."""
    if request.method == 'POST':
        branch_id = request.POST.get('branch_id')
        request.session['branch_selected_manually'] = True
        if branch_id == 'all':
            request.user.active_branch = None
            request.user.save(update_fields=['active_branch'])
        elif branch_id:
            branch = get_object_or_404(Branch, id=branch_id)
            if branch in request.user.get_accessible_branches():
                request.user.active_branch = branch
                request.user.save(update_fields=['active_branch'])
    
    referer = request.META.get('HTTP_REFERER')
    if referer and request.method == 'POST':
        from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
        parts = urlsplit(referer)
        qs_params = parse_qsl(parts.query, keep_blank_values=True)
        if any(k == 'branch' for k, _ in qs_params):
            new_val = '' if branch_id == 'all' else (branch_id or '')
            qs_params = [(k, new_val if k == 'branch' else v) for k, v in qs_params]
            referer = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(qs_params), parts.fragment))
    return redirect(referer or 'dashboard')

@login_required
def role_create(request):
    """Handle creation of a CustomRole.
    POST saves and redirects back to the management page.
    """
    if not request.user.is_owner():
        messages.error(request, "Only admins can create roles.")
        return redirect('branch_staff_management')

    if request.method == "POST":
        post_data = request.POST.copy()
        if not post_data.get('dashboard_access'):
            post_data['dashboard_access'] = 'manager'
        form = RoleForm(post_data)
        if form.is_valid():
            role = form.save()
            messages.success(request, f"✅ Custom role '{role.name}' created successfully!")
        else:
            for field, errors in form.errors.items():
                for err in errors:
                    messages.error(request, f"{field}: {err}")
    return redirect('branch_staff_management')

@method_decorator(never_cache, name='dispatch')
class OwnerDashboardView(TemplateView):
    template_name = 'dashboards/owner.html'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if not (request.user.is_owner() or request.user.role == 'regional_manager' or request.user.is_manager()):
            return redirect('dashboard')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.now().date()
        
        # Get from/to dates from request parameters
        from_date_str = self.request.GET.get('from_date')
        to_date_str = self.request.GET.get('to_date')
        
        is_filtered = False
        if from_date_str and to_date_str:
            try:
                start_date = timezone.datetime.strptime(from_date_str, '%Y-%m-%d').date()
                end_date = timezone.datetime.strptime(to_date_str, '%Y-%m-%d').date()
                is_filtered = True
            except ValueError:
                start_date = today
                end_date = today
        else:
            start_date = today
            end_date = today
            
        context['start_date'] = start_date.strftime('%Y-%m-%d') if start_date else ''
        context['end_date'] = end_date.strftime('%Y-%m-%d') if end_date else ''
        context['is_filtered'] = is_filtered

        accessible_branches = list(self.request.user.get_accessible_branches())
        self.request.user._accessible_branches_list_cache = accessible_branches
        has_all_branches = self.request.user.is_superuser or self.request.user.has_all_branches
        context['branch_count'] = len(accessible_branches)
        
        # Overall Stats (combined with branch-wise aggregates to eliminate duplicate table scans)
        import datetime
        from billing.return_models import ReturnRequest
        if is_filtered:
            start_datetime = timezone.make_aware(datetime.datetime.combine(start_date, datetime.time.min))
            end_datetime = timezone.make_aware(datetime.datetime.combine(end_date, datetime.time.max))
            sold_time_range = (start_datetime, end_datetime)
            context['stats_label'] = f"Sales ({start_date.strftime('%d %b')} - {end_date.strftime('%d %b')})"
            context['trans_label'] = "Transactions (Period)"
        else:
            today_start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
            today_end = timezone.make_aware(datetime.datetime.combine(today, datetime.time.max))
            sold_time_range = (today_start, today_end)
            context['stats_label'] = "Total Sales (Today)"
            context['trans_label'] = "Transactions"

        range_bills = Bill.objects.filter(created_at__range=sold_time_range)
        if not has_all_branches:
            range_bills = range_bills.filter(branch__in=accessible_branches)

        # Single grouped scan of range_bills provides BOTH overall totals AND per-branch breakdown
        branch_sales_data = list(range_bills.values('branch_id').annotate(
            total_sales=Sum('total_amount'),
            total_cash=Sum('cash_amount'),
            total_online=Sum('online_amount'),
            tx_count=Count('id'),
        ))
        branch_sales_map = {item['branch_id']: item for item in branch_sales_data}

        total_bill_sales = sum((item['total_sales'] or 0) for item in branch_sales_data)
        total_bill_cash = sum((item['total_cash'] or 0) for item in branch_sales_data)
        total_bill_online = sum((item['total_online'] or 0) for item in branch_sales_data)
        total_tx_count = sum((item['tx_count'] or 0) for item in branch_sales_data)

        # Add return exchange payments collected in same period (skip query if no bills in range)
        if total_tx_count > 0:
            ret_aggs = ReturnRequest.objects.filter(
                invoice__in=range_bills,
                status=ReturnRequest.Status.APPROVED
            ).aggregate(ret_cash=Sum('cash_amount'), ret_online=Sum('online_amount'))
            ret_cash = ret_aggs['ret_cash'] or 0
            ret_online = ret_aggs['ret_online'] or 0
        else:
            ret_cash = 0
            ret_online = 0

        context['total_sales_today'] = total_bill_sales + ret_cash + ret_online
        context['total_cash_today'] = total_bill_cash + ret_cash
        context['total_online_today'] = total_bill_online + ret_online
        context['transaction_count_today'] = total_tx_count
        context['total_product_count'] = Product.objects.count()
        
        # Single grouped scan of ProductRegistry provides low_stock_count + per-branch stock & product counts
        reg_qs = ProductRegistry.objects.all() if has_all_branches else ProductRegistry.objects.filter(branch__in=accessible_branches)
        stock_by_branch_data = list(reg_qs.values('branch_id').annotate(
            total_stock=Sum('stock_quantity'),
            product_count=Count('product_id', distinct=True),
            low_stock_cnt=Count('id', filter=Q(stock_quantity__lte=F('low_stock_threshold'))),
        ))
        stock_by_branch = {item['branch_id']: item for item in stock_by_branch_data}
        context['low_stock_count'] = sum((item['low_stock_cnt'] or 0) for item in stock_by_branch_data)

        if total_tx_count > 0:
            sold_qs = BillItem.objects.filter(bill__created_at__range=sold_time_range)
            if not has_all_branches:
                sold_qs = sold_qs.filter(bill__branch__in=accessible_branches)
            sold_by_branch_data = list(sold_qs.values('bill__branch_id').annotate(
                total_sold=Sum('quantity')
            ))
            sold_by_branch = {item['bill__branch_id']: item['total_sold'] or 0 for item in sold_by_branch_data}
        else:
            sold_by_branch = {}

        context['total_current_stock'] = sum((item['total_stock'] or 0) for item in stock_by_branch_data)
        context['total_items_sold'] = sum(sold_by_branch.values())

        staff_qs_count = User.objects.filter(is_active=True)
        if not has_all_branches:
            staff_qs_count = staff_qs_count.filter(branches__in=accessible_branches)
        branch_staff_data = list(staff_qs_count.values('branches').annotate(cnt=Count('id')))
        branch_staff_map = {item['branches']: item['cnt'] for item in branch_staff_data if item['branches'] is not None}

        # Attach current month goal and actual monthly sales
        today = timezone.now().date()
        current_month_start = today.replace(day=1)
        import calendar
        current_month_start_dt = timezone.make_aware(datetime.datetime(today.year, today.month, 1, 0, 0, 0))
        _, last_day = calendar.monthrange(today.year, today.month)
        current_month_end_dt = timezone.make_aware(datetime.datetime(today.year, today.month, last_day, 23, 59, 59))

        goals_qs = BranchGoal.objects.filter(month=current_month_start)
        monthly_bills_qs = Bill.objects.filter(created_at__range=(current_month_start_dt, current_month_end_dt))
        if not has_all_branches:
            goals_qs = goals_qs.filter(branch__in=accessible_branches)
            monthly_bills_qs = monthly_bills_qs.filter(branch__in=accessible_branches)

        goals_dict = dict(goals_qs.values_list('branch_id', 'target_sales'))
        monthly_sales_dict = {
            row['branch']: row['total']
            for row in monthly_bills_qs.values('branch').annotate(total=Sum('total_amount'))
        }

        branches_list = list(accessible_branches)
        for b in branches_list:
            bs = branch_sales_map.get(b.id, {})
            b.today_sales = bs.get('total_sales') or 0
            b.today_cash = int(round(bs.get('total_cash') or 0))
            b.today_online = int(round(bs.get('total_online') or 0))
            b.active_staff_count = branch_staff_map.get(b.id, 0)

            stock_info = stock_by_branch.get(b.id, {})
            b.current_stock_qty = int(stock_info.get('total_stock') or 0)
            b.current_product_count = int(stock_info.get('product_count') or 0)
            b.items_sold_qty = int(sold_by_branch.get(b.id, 0))
            b.current_goal = int(goals_dict.get(b.id, 0))
            b.current_month_sales = int(monthly_sales_dict.get(b.id, 0))
            if b.current_goal > 0:
                b.current_goal_percent = min(100, int((b.current_month_sales * 100) / b.current_goal))
                b.current_goal_percent_exact = round((b.current_month_sales * 100) / b.current_goal, 1)
            else:
                b.current_goal_percent = 0
                b.current_goal_percent_exact = 0

        # Sort branches: highest sales first, then by name
        branches_list.sort(key=lambda b: (-b.today_sales, b.name))
        context['branches'] = branches_list
        
        # Filter and sort branches_by_code in memory
        branch_search = self.request.GET.get('branch_search', '').strip()
        if branch_search:
            search_lower = branch_search.lower()
            branches_by_code_list = [
                b for b in branches_list
                if search_lower in b.name.lower() or 
                   (b.location and search_lower in b.location.lower()) or 
                   (b.invoice_prefix and search_lower in b.invoice_prefix.lower()) or 
                   (b.code and str(b.code) == branch_search)
            ]
        else:
            branches_by_code_list = list(branches_list)
            
        branches_by_code_list.sort(key=lambda b: (b.code or 0, b.id))
        context['branches_by_code'] = branches_by_code_list
        context['branch_search'] = branch_search
        
        # Recent bills: prefetch items and products to eliminate N+1 queries in template render
        recent_bills_qs = Bill.objects.all() if has_all_branches else Bill.objects.filter(branch__in=accessible_branches)
        context['recent_bills'] = list(
            recent_bills_qs
            .select_related('branch', 'staff')
            .prefetch_related('items__product')
            .order_by('-created_at')[:5]
        )

        return context

@method_decorator(never_cache, name='dispatch')
class AssistantManagerDashboardView(TemplateView):
    template_name = 'dashboards/assistant_manager.html'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if not (request.user.is_owner() or request.user.is_manager()):
            return redirect('dashboard')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        accessible_branches = user.get_accessible_branches()
        branch = user.active_branch
        today = timezone.now().date()
        import datetime
        today_start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
        today_end = timezone.make_aware(datetime.datetime.combine(today, datetime.time.max))

        if not branch and accessible_branches.exists():
            branch = accessible_branches.first()

        if branch:
            target_branches = accessible_branches.filter(id=branch.id)
            context['current_branch_name'] = branch.name
            context['current_branch_display'] = branch.name
        else:
            target_branches = accessible_branches.none()
            context['current_branch_name'] = "No Branch"
            context['current_branch_display'] = "No Branch"

        branch_bills = Bill.objects.filter(branch__in=target_branches, created_at__range=(today_start, today_end))
        aggs = branch_bills.aggregate(
            sales=Sum('total_amount'),
            cash=Sum('cash_amount'),
            online=Sum('online_amount')
        )
        context['branch_sales_today'] = aggs['sales'] or 0
        context['branch_cash_today'] = aggs['cash'] or 0
        context['branch_online_today'] = aggs['online'] or 0
        context['product_count'] = ProductRegistry.objects.filter(branch__in=target_branches).count()
        context['staff_count'] = User.objects.filter(branches__in=target_branches).distinct().count()
        context['recent_branch_bills'] = Bill.objects.filter(branch__in=target_branches).select_related('staff', 'branch').order_by('-created_at')[:5]
        add_branch_goal_context(user, context)
        return context

@method_decorator(never_cache, name='dispatch')
class ManagerDashboardView(TemplateView):
    template_name = 'dashboards/manager.html'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if not (request.user.is_owner() or request.user.is_manager()):
            return redirect('dashboard')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        accessible_branches = user.get_accessible_branches()
        branch = user.active_branch
        today = timezone.now().date()
        import datetime
        today_start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
        today_end = timezone.make_aware(datetime.datetime.combine(today, datetime.time.max))

        if not branch and accessible_branches.exists():
            branch = accessible_branches.first()

        if branch:
            target_branches = accessible_branches.filter(id=branch.id)
            context['current_branch_name'] = branch.name
            context['current_branch_display'] = branch.name
        else:
            target_branches = accessible_branches.none()
            context['current_branch_name'] = "No Branch"
            context['current_branch_display'] = "No Branch"

        branch_bills = Bill.objects.filter(branch__in=target_branches, created_at__range=(today_start, today_end))
        aggs = branch_bills.aggregate(
            sales=Sum('total_amount'),
            cash=Sum('cash_amount'),
            online=Sum('online_amount')
        )
        context['branch_sales_today'] = aggs['sales'] or 0
        context['branch_cash_today'] = aggs['cash'] or 0
        context['branch_online_today'] = aggs['online'] or 0
        context['product_count'] = ProductRegistry.objects.filter(branch__in=target_branches).count()
        context['staff_count'] = User.objects.filter(branches__in=target_branches).distinct().count()
        context['recent_branch_bills'] = Bill.objects.filter(branch__in=target_branches).select_related('staff', 'branch').order_by('-created_at')[:5]

        # Multi-branch summary performance breakdown (bulk queries to eliminate N+1 overhead)
        branch_ids = [b.id for b in accessible_branches]
        
        # 1. Fetch sales per branch in 1 SQL query
        sales_by_branch_data = Bill.objects.filter(
            branch_id__in=branch_ids,
            created_at__range=(today_start, today_end)
        ).values('branch_id').annotate(total_sales=Sum('total_amount'))
        sales_by_branch = {item['branch_id']: item['total_sales'] or 0 for item in sales_by_branch_data}

        # 2. Fetch staff counts per branch in 1 SQL query
        staff_count_data = User.branches.through.objects.filter(
            branch_id__in=branch_ids,
            user__is_active=True
        ).values('branch_id').annotate(staff_cnt=Count('user_id', distinct=True))
        staff_by_branch = {item['branch_id']: item['staff_cnt'] for item in staff_count_data}

        branch_performances = []
        for b in accessible_branches:
            branch_performances.append({
                'branch': b,
                'sales_today': sales_by_branch.get(b.id, 0),
                'staff_count': staff_by_branch.get(b.id, 0)
            })
        context['branch_performances'] = branch_performances

        add_branch_goal_context(user, context)

        # Staff performance for manager/assistant manager/custom manager roles
        if user.is_owner() or user.is_manager():
            staff_qs = User.objects.filter(branches__in=target_branches, is_active=True).exclude(id=user.id).distinct()
            
            sales_data = Bill.objects.filter(staff__in=staff_qs, created_at__range=(today_start, today_end)).values('staff').annotate(total=Sum('total_amount'))
            staff_sales_dict = {item['staff']: item['total'] or 0 for item in sales_data}

            staff_info = []
            for staff in staff_qs:
                daily_sales = staff_sales_dict.get(staff.id, 0)
                staff_info.append({
                    'employee_id': staff.employee_id,
                    'name': staff.get_full_name() or staff.username,
                    'date_of_joining': staff.date_of_joining,
                    'sales': daily_sales,
                })
            context['my_staff_performance'] = staff_info
        return context


class ManagerStaffPerformanceView(TemplateView):
    template_name = 'dashboards/manager_performance.html'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if not (request.user.is_owner() or request.user.is_manager()):
            return redirect('dashboard')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        # Get date range from query params, default to today
        from_date_str = self.request.GET.get('from')
        to_date_str = self.request.GET.get('to')
        try:
            from datetime import datetime
            from_date = datetime.strptime(from_date_str, '%Y-%m-%d').date() if from_date_str else timezone.now().date()
            to_date = datetime.strptime(to_date_str, '%Y-%m-%d').date() if to_date_str else timezone.now().date()
        except Exception:
            from_date = to_date = timezone.now().date()
        # Ensure proper ordering
        if from_date > to_date:
            from_date, to_date = to_date, from_date
        # Gather staff performance within range
        import datetime
        from_datetime = timezone.make_aware(datetime.datetime.combine(from_date, datetime.time.min))
        to_datetime = timezone.make_aware(datetime.datetime.combine(to_date, datetime.time.max))
        staff_qs = User.objects.filter(branches__in=user.get_accessible_branches(), is_active=True).exclude(id=user.id).distinct()
        
        # Pre-calculate sales for all staff for date range to avoid N+1 queries
        sales_data = Bill.objects.filter(staff__in=staff_qs, created_at__range=(from_datetime, to_datetime)).values('staff').annotate(total=Sum('total_amount'))
        staff_sales_dict = {item['staff']: item['total'] or 0 for item in sales_data}

        staff_info = []
        for staff in staff_qs:
            sales = staff_sales_dict.get(staff.id, 0)
            staff_info.append({
                'employee_id': staff.employee_id,
                'name': staff.get_full_name() or staff.username,
                'designation': staff.get_role_display(),
                'date_of_joining': staff.date_of_joining,
                'sales': sales,
            })
        context['my_staff_performance'] = staff_info
        context['from_date'] = from_date.strftime('%Y-%m-%d')
        context['to_date'] = to_date.strftime('%Y-%m-%d')
        # Summary sales figures
        today = timezone.now().date()
        today_start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
        today_end = timezone.make_aware(datetime.datetime.combine(today, datetime.time.max))
        today_sales = Bill.objects.filter(created_at__range=(today_start, today_end)).aggregate(total=Sum('total_amount'))['total'] or 0
        total_sales = Bill.objects.aggregate(total=Sum('total_amount'))['total'] or 0
        context['today_sales'] = today_sales
        context['total_sales'] = total_sales
        return context

    def render_to_response(self, context, **response_kwargs):
        # CSV export handling
        if self.request.GET.get('format') == 'csv':
            import csv
            from datetime import datetime
            from django.http import HttpResponse
            from django.db.models.functions import TruncDate
            # Determine date range
            from_date_str = context.get('from_date')
            to_date_str = context.get('to_date')
            try:
                start_date = datetime.strptime(from_date_str, '%Y-%m-%d').date() if from_date_str else timezone.now().date()
                end_date = datetime.strptime(to_date_str, '%Y-%m-%d').date() if to_date_str else timezone.now().date()
            except Exception:
                start_date = end_date = timezone.now().date()
            if start_date > end_date:
                start_date, end_date = end_date, start_date
            # Query bills for selected staff within the date range, aggregated per staff per day
            import datetime
            start_datetime = timezone.make_aware(datetime.datetime.combine(start_date, datetime.time.min))
            end_datetime = timezone.make_aware(datetime.datetime.combine(end_date, datetime.time.max))
            staff_qs = User.objects.filter(branches__in=self.request.user.get_accessible_branches()).exclude(id=self.request.user.id).distinct()
            sales_qs = Bill.objects.filter(
                staff__in=staff_qs,
                created_at__range=(start_datetime, end_datetime)
            ).annotate(date=TruncDate('created_at')).values(
                'staff__employee_id', 'staff__username', 'staff__role', 'date'
            ).annotate(daily_sales=Sum('total_amount')).order_by('staff__employee_id', 'date')
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = 'attachment; filename="staff_performance_detail.csv"'
            writer = csv.writer(response)
            writer.writerow(['Emp. ID', 'Name', 'Designation', 'Date', 'Sales'])
            role_display_map = {
                'owner': 'Admin',
                'manager': 'Manager',
                'assistant_manager': 'Assistant Manager',
                'sales_staff': 'Sales Staff'
            }
            for row in sales_qs:
                writer.writerow([
                    row['staff__employee_id'],
                    row['staff__username'],
                    role_display_map.get(row['staff__role'], row['staff__role']),
                    row['date'].strftime('%Y-%m-%d') if row['date'] else '',
                    row['daily_sales'] or 0,
                ])
            return response
        return super().render_to_response(context, **response_kwargs)

# Export CSV for backward compatibility (optional helper view)
def export_manager_performance_csv(request):
    view = ManagerStaffPerformanceView()
    # Reuse the same logic by delegating to the view's render_to_response
    return view.as_view()(request)







    # Reuse the same context as ManagerDashboardView (branch-specific stats)
    def get_context_data(self, **kwargs):
        # Duplicate logic from ManagerDashboardView, adjusting if needed
        context = super().get_context_data(**kwargs)
        branch = self.request.user.active_branch
        if not branch:
            return context
        today = timezone.now().date()
        import datetime
        today_start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
        today_end = timezone.make_aware(datetime.datetime.combine(today, datetime.time.max))
        branch_bills = Bill.objects.filter(branch=branch, created_at__range=(today_start, today_end))
        context['branch_sales_today'] = branch_bills.aggregate(Sum('total_amount'))['total_amount__sum'] or 0
        context['product_count'] = ProductRegistry.objects.filter(branch=branch).count()
        context['staff_count'] = branch.assigned_users.filter(role='sales_staff').count()
        context['recent_branch_bills'] = Bill.objects.filter(branch=branch).order_by('-created_at')[:5]
        return context

    # Duplicate get_context_data removed

@method_decorator(never_cache, name='dispatch')
class StaffDashboardView(TemplateView):
    template_name = 'dashboards/staff.html'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if request.user.is_owner() or request.user.is_manager():
            return redirect('manager_dashboard')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.now().date()
        branch = self.request.user.active_branch
        import datetime
        today_start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
        today_end = timezone.make_aware(datetime.datetime.combine(today, datetime.time.max))
        staff_bills = Bill.objects.filter(staff=self.request.user, branch=branch, created_at__range=(today_start, today_end))
        
        context['my_sales_today'] = staff_bills.aggregate(Sum('total_amount'))['total_amount__sum'] or 0
        context['my_bill_count'] = staff_bills.count()
        context['recent_my_bills'] = staff_bills.order_by('-created_at')[:5]
        context['today_date'] = today.isoformat()
        add_branch_goal_context(self.request.user, context)
        return context


# --- BRANCH CRUD VIEWS ---

@login_required
def branch_create(request):
    if not request.user.is_owner():
        return redirect('dashboard')
    if request.method == 'POST':
        form = BranchForm(request.POST)
        if form.is_valid():
            branch = form.save()
            messages.success(request, f"Branch '{branch.name}' created successfully.")
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                return JsonResponse({'success': True})
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                errors = {field: [err['message'] for err in errs] for field, errs in form.errors.get_json_data().items()}
                return JsonResponse({'success': False, 'errors': errors})
            errors_str = " ".join([f"{k}: {v[0]}" for k, v in form.errors.items()])
            messages.error(request, f"Failed to create branch. {errors_str}")
    return redirect(reverse('branch_staff_management') + '?tab=branches')

@login_required
def branch_edit(request, pk):
    if not request.user.is_owner():
        return redirect('dashboard')
    branch = get_object_or_404(Branch, pk=pk)
    if request.method == 'POST':
        form = BranchForm(request.POST, instance=branch)
        if form.is_valid():
            form.save()
            messages.success(request, f"Branch '{branch.name}' updated successfully.")
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                return JsonResponse({'success': True})
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                errors = {field: [err['message'] for err in errs] for field, errs in form.errors.get_json_data().items()}
                return JsonResponse({'success': False, 'errors': errors})
            errors_str = " ".join([f"{k}: {v[0]}" for k, v in form.errors.items()])
            messages.error(request, f"Failed to update branch. {errors_str}")
    return redirect(reverse('branch_staff_management') + '?tab=branches')

@login_required
def branch_delete(request, pk):
    messages.error(request, "Branch deletion is disabled to protect historical sales data. Please archive or rename instead.")
    return redirect(reverse('branch_staff_management') + '?tab=branches')


@login_required
def set_branch_goal_ajax(request):
    if not request.user.is_owner():
        return JsonResponse({'success': False, 'error': 'Unauthorized'}, status=403)
    if request.method == 'POST':
        branch_id = request.POST.get('branch_id')
        month_str = request.POST.get('month') # expected "YYYY-MM"
        target_sales = request.POST.get('target_sales')
        
        if not branch_id or not month_str or not target_sales:
            return JsonResponse({'success': False, 'error': 'Missing required fields.'}, status=400)
            
        try:
            branch = get_object_or_404(Branch, pk=branch_id)
            # Parse YYYY-MM
            month_date = timezone.datetime.strptime(month_str, '%Y-%m').date()
            # Normalize to first day of the month
            month_date = month_date.replace(day=1)
            target_sales_val = int(float(target_sales))
            
            goal, created = BranchGoal.objects.update_or_create(
                branch=branch,
                month=month_date,
                defaults={'target_sales': target_sales_val}
            )
            return JsonResponse({
                'success': True,
                'branch_id': branch.id,
                'month': month_str,
                'target_sales': int(goal.target_sales)
            })
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Invalid format or values.'}, status=400)
            
    return JsonResponse({'success': False, 'error': 'POST method required.'}, status=405)


@login_required
def get_suggested_goal_ajax(request):
    if not request.user.is_owner():
        return JsonResponse({'success': False, 'error': 'Unauthorized'}, status=403)
        
    branch_id = request.GET.get('branch_id')
    month_str = request.GET.get('month') # expected "YYYY-MM"
    
    if not branch_id or not month_str:
        return JsonResponse({'success': False, 'error': 'Missing required parameters.'}, status=400)
        
    try:
        branch = get_object_or_404(Branch, pk=branch_id)
        month_date = timezone.datetime.strptime(month_str, '%Y-%m').date()
        month_date = month_date.replace(day=1)
        
        # Calculate previous month
        if month_date.month == 1:
            prev_year = month_date.year - 1
            prev_month = 12
        else:
            prev_year = month_date.year
            prev_month = month_date.month - 1
            
        import datetime
        import calendar
        import math
        
        prev_start = timezone.make_aware(datetime.datetime(prev_year, prev_month, 1, 0, 0, 0))
        _, last_day = calendar.monthrange(prev_year, prev_month)
        prev_end = timezone.make_aware(datetime.datetime(prev_year, prev_month, last_day, 23, 59, 59))
        
        previous_sales = Bill.objects.filter(branch=branch, created_at__range=(prev_start, prev_end)).aggregate(total=Sum('total_amount'))['total'] or 0
        
        suggested = int(math.ceil((float(previous_sales) * 1.10) / 1000.0) * 1000)
        if suggested < 10000:
            suggested = 10000
            
        return JsonResponse({
            'success': True,
            'branch_id': branch.id,
            'month': month_str,
            'previous_sales': int(previous_sales),
            'suggested_sales': suggested
        })
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Invalid format.'}, status=400)


# --- STAFF CRUD VIEWS ---

@login_required
def staff_create(request):
    if not (request.user.is_owner() or request.user.is_manager() or request.user.role == 'regional_manager'):
        return redirect('dashboard')
    if request.method == 'POST':
        form = StaffForm(request.POST)
        if form.is_valid():
            user = form.save()
            messages.success(request, f"Staff account '{user.username}' created successfully.")
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                return JsonResponse({'success': True})
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                errors = {field: [err['message'] for err in errs] for field, errs in form.errors.get_json_data().items()}
                return JsonResponse({'success': False, 'errors': errors})
            errors_str = " ".join([f"{k}: {v[0]}" for k, v in form.errors.items()])
            messages.error(request, f"Failed to create staff. {errors_str}")
    return redirect(reverse('branch_staff_management') + '?tab=staff')

@login_required
def staff_edit(request, pk):
    if not (request.user.is_owner() or request.user.is_manager() or request.user.role == 'regional_manager'):
        return redirect('dashboard')
    user = get_object_or_404(User, pk=pk)
    if request.method == 'POST':
        form = StaffForm(request.POST, instance=user)
        if form.is_valid():
            saved_user = form.save()
            if saved_user == request.user:
                from django.contrib.auth import update_session_auth_hash
                update_session_auth_hash(request, saved_user)
            messages.success(request, f"Staff account '{user.username}' updated successfully.")
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                return JsonResponse({'success': True})
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                errors = {field: [err['message'] for err in errs] for field, errs in form.errors.get_json_data().items()}
                return JsonResponse({'success': False, 'errors': errors})
            errors_str = " ".join([f"{k}: {v[0]}" for k, v in form.errors.items()])
            messages.error(request, f"Failed to update staff. {errors_str}")
    return redirect(reverse('branch_staff_management') + '?tab=staff')

@login_required
def staff_delete(request, pk):
    messages.error(request, "Staff account deletion is disabled to protect transaction history. Please toggle their active status to Deactivate instead.")
    return redirect(reverse('branch_staff_management') + '?tab=staff')

# --- TOGGLE STAFF ACTIVE STATUS ---
@login_required
def toggle_staff_active(request, staff_id):
    """AJAX endpoint to toggle a staff member's active status.
    Expects a POST request with a JSON payload containing `is_active` boolean.
    Only owners can perform this action.
    """
    if not (request.user.is_owner() or request.user.is_manager() or request.user.role == 'regional_manager'):
        return JsonResponse({'error': 'Permission denied.'}, status=403)
    staff = get_object_or_404(User, pk=staff_id)
    if staff == request.user:
        return JsonResponse({'error': 'You cannot deactivate your own account.'}, status=400)
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            is_active = data.get('is_active')
            if isinstance(is_active, bool):
                staff.is_active = is_active
                staff.save()
                return JsonResponse({'status': 'success', 'is_active': staff.is_active})
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'error': 'Invalid request.'}, status=400)


@login_required
def toggle_product_rights(request, staff_id):
    """AJAX endpoint to toggle a manager's product edit rights.
    Expects a POST request with a JSON payload containing `has_product_rights` boolean.
    Only owners can perform this action.
    """
    if not request.user.is_owner():
        return JsonResponse({'error': 'Permission denied.'}, status=403)
    staff = get_object_or_404(User, pk=staff_id)
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            has_product_rights = data.get('has_product_rights')
            if isinstance(has_product_rights, bool):
                staff.has_product_rights = has_product_rights
                staff.save()
                return JsonResponse({'status': 'success', 'has_product_rights': staff.has_product_rights})
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'error': 'Invalid request.'}, status=400)


@login_required
def toggle_bill_edit_rights(request, staff_id):
    """AJAX endpoint to toggle a staff member's bill edit rights.
    Expects a POST request with a JSON payload containing `has_bill_edit_rights` boolean.
    Only owners can perform this action.
    """
    if not request.user.is_owner():
        return JsonResponse({'error': 'Permission denied.'}, status=403)
    staff = get_object_or_404(User, pk=staff_id)
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            has_bill_edit_rights = data.get('has_bill_edit_rights')
            if isinstance(has_bill_edit_rights, bool):
                staff.has_bill_edit_rights = has_bill_edit_rights
                staff.save()
                return JsonResponse({'status': 'success', 'has_bill_edit_rights': staff.has_bill_edit_rights})
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'error': 'Invalid request.'}, status=400)


@login_required
def toggle_pos_access(request, staff_id):
    """AJAX endpoint to toggle a staff member's POS portal access."""
    if not request.user.is_owner():
        return JsonResponse({'error': 'Permission denied.'}, status=403)
    staff = get_object_or_404(User, pk=staff_id)
    if staff == request.user:
        return JsonResponse({'error': 'You cannot restrict your own portal access.'}, status=400)
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            has_pos_access = data.get('has_pos_access')
            if isinstance(has_pos_access, bool):
                staff.has_pos_access = has_pos_access
                staff.save()
                return JsonResponse({'status': 'success', 'has_pos_access': staff.has_pos_access})
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'error': 'Invalid request.'}, status=400)


@login_required
def toggle_attendance_access(request, staff_id):
    """AJAX endpoint to toggle a staff member's Attendance portal access."""
    if not request.user.is_owner():
        return JsonResponse({'error': 'Permission denied.'}, status=403)
    staff = get_object_or_404(User, pk=staff_id)
    if staff == request.user:
        return JsonResponse({'error': 'You cannot restrict your own portal access.'}, status=400)
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            has_attendance_access = data.get('has_attendance_access')
            if isinstance(has_attendance_access, bool):
                staff.has_attendance_access = has_attendance_access
                staff.save()
                return JsonResponse({'status': 'success', 'has_attendance_access': staff.has_attendance_access})
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'error': 'Invalid request.'}, status=400)


@login_required
def export_dashboard_sales_csv(request):
    """Exports date-wise and branch-wise total sales amount, items sold, and current stock for the specified date range.
    Only owners and managers are authorized.
    """
    if request.user.role == 'sales_staff':
        from django.http import HttpResponse
        return HttpResponse("Unauthorized", status=403)
        
    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')
    branch_id = request.GET.get('branch_id')
    
    today = timezone.now().date()
    try:
        start_date = timezone.datetime.strptime(from_date_str, '%Y-%m-%d').date() if from_date_str else today
        end_date = timezone.datetime.strptime(to_date_str, '%Y-%m-%d').date() if to_date_str else today
    except ValueError:
        start_date = today
        end_date = today
        
    import csv
    from django.http import HttpResponse
    from django.db.models.functions import TruncDate
    
    accessible_branches = request.user.get_accessible_branches() if hasattr(request.user, 'get_accessible_branches') else Branch.objects.all()
    if branch_id and branch_id != 'None':
        accessible_branches = accessible_branches.filter(id=branch_id)
        
    if accessible_branches.count() == 1:
        target_b = accessible_branches.first()
        import re
        safe_b_name = re.sub(r'[^a-zA-Z0-9_-]', '_', target_b.name)
        b_code = str(target_b.code) if target_b.code else ''
        b_code_str = f"_{b_code}" if b_code else ''
        filename = f"Branch_Performance_{safe_b_name}{b_code_str}_{start_date}_to_{end_date}.csv"
    else:
        filename = f"Branch_Performance_All_Branches_{start_date}_to_{end_date}.csv"
    
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    writer = csv.writer(response)
    writer.writerow([
        'Date', 'Branch Code', 'Branch Name', 'Location', 
        'Total Sales (INR)', 'Cash Sales (INR)', 'Online Sales (INR)',
        'Items Sold (Qty)', 'Current Stock (Qty)', 'Available Products Count'
    ])
    
    # Query date-wise and branch-wise total sales
    import datetime
    start_datetime = timezone.make_aware(datetime.datetime.combine(start_date, datetime.time.min))
    end_datetime = timezone.make_aware(datetime.datetime.combine(end_date, datetime.time.max))

    # 1. Fetch current stock and products count per branch in 1 bulk query
    stock_by_branch_data = ProductRegistry.objects.filter(
        branch__in=accessible_branches
    ).values('branch_id').annotate(
        total_stock=Sum('stock_quantity'),
        product_count=Count('product_id', distinct=True)
    )
    stock_by_branch = {item['branch_id']: item for item in stock_by_branch_data}

    # 2. Fetch items sold per (date, branch) in 1 bulk query
    sold_data = BillItem.objects.filter(
        bill__branch__in=accessible_branches,
        bill__created_at__range=(start_datetime, end_datetime)
    ).annotate(
        date=TruncDate('bill__created_at')
    ).values(
        'date', 'bill__branch_id'
    ).annotate(
        total_qty_sold=Sum('quantity')
    )
    sold_by_date_branch = {(item['date'], item['bill__branch_id']): item['total_qty_sold'] or 0 for item in sold_data}

    sales_data = Bill.objects.filter(
        branch__in=accessible_branches,
        created_at__range=(start_datetime, end_datetime)
    ).annotate(
        date=TruncDate('created_at')
    ).values(
        'date', 'branch__id', 'branch__name', 'branch__code', 'branch__location'
    ).annotate(
        total_sales=Sum('total_amount'),
        cash_sales=Sum('cash_amount'),
        online_sales=Sum('online_amount')
    ).order_by('date', 'branch__name')
    
    if sales_data.exists():
        for row in sales_data:
            b_id = row['branch__id']
            row_date = row['date']
            qty_sold = sold_by_date_branch.get((row_date, b_id), 0)
            stock_info = stock_by_branch.get(b_id, {})
            current_stock = stock_info.get('total_stock', 0) or 0
            prod_count = stock_info.get('product_count', 0) or 0
            
            writer.writerow([
                row['date'].strftime('%Y-%m-%d') if row['date'] else '',
                row['branch__code'] or '',
                row['branch__name'] or '',
                row['branch__location'] or '',
                int(row['total_sales']) if row['total_sales'] is not None else 0,
                int(row['cash_sales']) if row['cash_sales'] is not None else 0,
                int(row['online_sales']) if row['online_sales'] is not None else 0,
                int(qty_sold),
                int(current_stock),
                int(prod_count)
            ])
    else:
        for b in accessible_branches:
            stock_info = stock_by_branch.get(b.id, {})
            current_stock = stock_info.get('total_stock', 0) or 0
            prod_count = stock_info.get('product_count', 0) or 0
            writer.writerow([
                start_date.strftime('%Y-%m-%d'),
                b.code or '',
                b.name,
                b.location or '',
                0,
                0,
                0,
                0,
                int(current_stock),
                int(prod_count)
            ])
        
    return response


@login_required
def export_branches_csv(request):
    if not request.user.is_owner():
        return HttpResponse("Unauthorized", status=403)
        
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="branches_report.csv"'
    
    writer = csv.writer(response)
    writer.writerow([
        'Branch ID / Code', 'Branch Name', 'Location', 'Contact Number', 
        'Invoice Prefix', 'Sales Staff Count', 'Current Stock (Qty)', 'Products Count'
    ])
    
    from core.models import Branch, ProductRegistry
    from django.db.models import Count, Sum
    
    branches = Branch.objects.annotate(
        active_staff_count=Count('assigned_users', filter=models.Q(assigned_users__role__in=['sales_staff', 'assistant_manager']))
    ).order_by('code', 'id')

    stock_by_branch_data = ProductRegistry.objects.values('branch_id').annotate(
        total_stock=Sum('stock_quantity'),
        product_count=Count('product_id', distinct=True)
    )
    stock_dict = {item['branch_id']: item for item in stock_by_branch_data}
    
    for b in branches:
        s_info = stock_dict.get(b.id, {})
        writer.writerow([
            b.code or b.id,
            b.name,
            b.location,
            b.contact_number or '-',
            b.invoice_prefix,
            f"{b.active_staff_count} staff",
            int(s_info.get('total_stock') or 0),
            int(s_info.get('product_count') or 0)
        ])
        
    return response


@login_required
def export_staff_csv(request):
    if not request.user.is_owner():
        return HttpResponse("Unauthorized", status=403)
        
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="sales_staff_accounts.csv"'
    
    writer = csv.writer(response)
    writer.writerow([
        'Employee ID', 'Username', 'First Name', 'Last Name', 'Email', 
        'Role', 'Status', 'Product Rights', 'Bill Edit Rights', 
        'Date of Joining', 'Date of Exit', 'Mobile Number', 'Address', 'Assigned Branches'
    ])
    
    from core.models import Branch
    total_branches_count = Branch.objects.count()
    staff_qs = User.objects.all().prefetch_related('branches').order_by('employee_id', 'username')
    
    for s in staff_qs:
        assigned_count = s.branches.count()
        if getattr(s, 'has_all_branches', False) or s.is_owner() or s.role in ['owner', 'admin', 'regional_manager'] or getattr(s, 'dashboard_access', '') in ['owner', 'regional_manager'] or (total_branches_count > 0 and assigned_count >= total_branches_count):
            branches_str = "All Branches"
        elif assigned_count > 0:
            branches_str = ", ".join([b.name for b in s.branches.all()])
        else:
            branches_str = "-"
            
        status = "Active" if s.is_active else "Inactive"
        prod_rights = "Yes" if s.has_product_rights else "No"
        bill_rights = "Yes" if s.has_bill_edit_rights else "No"
        
        writer.writerow([
            s.employee_id or '-',
            s.username,
            s.first_name,
            s.last_name,
            s.email or '-',
            s.get_role_display(),
            status,
            prod_rights,
            bill_rights,
            s.date_of_joining.strftime('%Y-%m-%d') if s.date_of_joining else '-',
            s.date_of_exit.strftime('%Y-%m-%d') if s.date_of_exit else '-',
            s.mobile_number or '-',
            s.address or '-',
            branches_str
        ])
        
    return response


@login_required
def get_staff_online_status(request):
    """API endpoint to get the online/offline status and details of staff members efficiently."""
    if not (request.user.is_owner() or request.user.is_manager()):
        return JsonResponse({'error': 'Unauthorized'}, status=403)
        
    from django.utils import timezone
    from datetime import timedelta
    from core.models import Branch
    
    # 3-minute cutoff for active online status
    cutoff = timezone.now() - timedelta(seconds=180)
    online_ids_set = set(User.objects.filter(is_active=True, last_activity__gte=cutoff).values_list('id', flat=True))
    
    only_map = request.GET.get('only_map') == '1'
    total_staff_count = User.objects.filter(is_active=True).count()
    online_count = len(online_ids_set)
    offline_count = max(0, total_staff_count - online_count)
    
    status_map = {str(uid): True for uid in online_ids_set}
    
    if only_map:
        return JsonResponse({
            'status_map': status_map,
            'online_count': online_count,
            'offline_count': offline_count
        })
        
    staff_qs = User.objects.filter(is_active=True).select_related('active_branch').prefetch_related('branches')
    total_branches_count = Branch.objects.count()
    
    details = []
    for staff in staff_qs:
        is_online = staff.id in online_ids_set
        
        if staff.has_all_branches or staff.is_owner() or staff.role in ['owner', 'admin', 'regional_manager'] or staff.is_superuser:
            branches_str = 'All Branches'
        elif staff.active_branch:
            branches_str = staff.active_branch.name
        elif staff.branches.exists():
            branches_str = staff.branches.first().name
        else:
            branches_str = 'None'
        
        details.append({
            'id': staff.id,
            'emp_id': staff.employee_id or 'No ID',
            'username': staff.username,
            'name': f"{staff.first_name} {staff.last_name}".strip() or staff.username,
            'role': staff.role_display,
            'branches': branches_str,
            'is_online': is_online
        })
        
    return JsonResponse({
        'status_map': status_map,
        'staff_details': details,
        'online_count': online_count,
        'offline_count': offline_count
    })


@login_required
def portal_choice(request):
    """Render the portal selection screen."""
    return render(request, 'registration/portal_choice.html')


@login_required
def billing_redirect(request):
    """Redirect to the appropriate POS/Billing dashboard depending on role."""
    if request.user.is_owner() or request.user.role == 'regional_manager':
        return redirect('owner_dashboard')
    elif request.user.is_manager():
        return redirect('manager_dashboard')
    else:
        return redirect('staff_dashboard')


@login_required
def select_portal(request, portal_name):
    """Set the active portal in user session and redirect appropriately."""
    if portal_name == 'attendance':
        if not request.user.is_owner() and not request.user.has_attendance_access:
            from django.contrib import messages
            messages.error(request, "You do not have permission to access the HR & Attendance portal.")
            return redirect('portal_choice')
        request.session['active_portal'] = portal_name
        return redirect('attendance:dashboard')
    elif portal_name == 'billing':
        if not request.user.is_owner() and not request.user.is_manager() and not request.user.has_pos_access:
            from django.contrib import messages
            messages.error(request, "You do not have permission to access the Billing & POS portal.")
            return redirect('portal_choice')
        request.session['active_portal'] = portal_name
        return redirect('billing_redirect')
    return redirect('portal_choice')


@login_required
def branch_staff_management(request):
    """Manage branches and sales staff."""
    if not (request.user.is_owner() or request.user.role == 'regional_manager'):
        messages.error(request, "Permission denied.")
        return redirect('dashboard')
    
    active_tab = request.GET.get('tab', 'branches')
    if request.user.role == 'regional_manager':
        active_tab = 'staff'
        
    if active_tab not in ['branches', 'staff']:
        active_tab = 'branches'
    
    from django.db.models import Count, Sum, Q, F
    from django.db.models.functions import Coalesce
    from django.db.models import OuterRef, Subquery
    from core.models import Branch, Product, ProductRegistry
    from billing.models import Bill, BillItem
    from users.models import User
    import datetime
    
    today = timezone.now().date()
    
    if active_tab == 'branches':
        # Single fast GROUP BY instead of 55x correlated subquery
        branch_staff_counts = {
            row['branches']: row['cnt']
            for row in User.objects.values('branches').annotate(cnt=Count('id'))
            if row['branches'] is not None
        }
        branches_list = list(Branch.objects.all().order_by('code', 'id'))
        if request.user.is_superuser or request.user.has_all_branches or request.user.is_owner():
            request.user._accessible_branches_list_cache = branches_list
        
        current_month_start = today.replace(day=1)
        import calendar
        current_month_start_dt = timezone.make_aware(datetime.datetime(today.year, today.month, 1, 0, 0, 0))
        _, last_day = calendar.monthrange(today.year, today.month)
        current_month_end_dt = timezone.make_aware(datetime.datetime(today.year, today.month, last_day, 23, 59, 59))
        
        from billing.models import BranchGoal
        goals_dict = dict(BranchGoal.objects.filter(month=current_month_start).values_list('branch_id', 'target_sales'))
        monthly_sales_dict = {
            row['branch']: row['total']
            for row in Bill.objects.filter(created_at__range=(current_month_start_dt, current_month_end_dt))
            .values('branch')
            .annotate(total=Sum('total_amount'))
        }
        
        for b in branches_list:
            b.active_staff_count = branch_staff_counts.get(b.id, 0)
            b.current_goal = int(goals_dict.get(b.id, 0))
            b.current_month_sales = int(monthly_sales_dict.get(b.id, 0))
            if b.current_goal > 0:
                b.current_goal_percent = min(100, int((b.current_month_sales * 100) / b.current_goal))
                b.current_goal_percent_exact = round((b.current_month_sales * 100) / b.current_goal, 1)
            else:
                b.current_goal_percent = 0
                b.current_goal_percent_exact = 0
                
        branch_search = request.GET.get('branch_search', '').strip()
        if branch_search:
            search_lower = branch_search.lower()
            branches_by_code_list = [
                b for b in branches_list
                if search_lower in b.name.lower() or 
                   (b.location and search_lower in b.location.lower()) or 
                   (b.invoice_prefix and search_lower in b.invoice_prefix.lower()) or 
                   (b.code and str(b.code) == branch_search)
            ]
        else:
            branches_by_code_list = list(branches_list)
            
        staff_qs = []
        page_obj = None
        total_staff_count = 0
        staff_search = ''
        branch_filter = 'all'
        role_filter = 'all'
        status_filter = 'active'
    else:
        branches_list = list(Branch.objects.all().order_by('code', 'id'))
        if request.user.is_superuser or request.user.has_all_branches or request.user.is_owner():
            request.user._accessible_branches_list_cache = branches_list
        branches_by_code_list = branches_list
        branch_search = ''
        
        staff_search = request.GET.get('staff_search', '').strip()
        branch_filter = request.GET.get('branch_filter', 'all').strip()
        role_filter = request.GET.get('role_filter', 'all').strip()
        status_filter = request.GET.get('status_filter', 'active').strip()
        page_number = request.GET.get('page', 1)
        
        qs = User.objects.all().select_related('active_branch').prefetch_related('branches')
        if status_filter == 'active':
            qs = qs.filter(is_active=True)
        elif status_filter == 'inactive':
            qs = qs.filter(is_active=False)

        if staff_search:
            qs = qs.filter(
                Q(username__icontains=staff_search) |
                Q(first_name__icontains=staff_search) |
                Q(last_name__icontains=staff_search) |
                Q(employee_id__icontains=staff_search)
            )
        if branch_filter and branch_filter != 'all':
            b_id = branch_filter.replace('branch-', '')
            qs = qs.filter(Q(branches__id=b_id) | Q(active_branch__id=b_id)).distinct()
        if role_filter and role_filter != 'all':
            qs = qs.filter(role=role_filter)
            
        qs = qs.order_by('-is_active', 'employee_id', 'username')
        
        from django.core.paginator import Paginator
        paginator = Paginator(qs, 10)
        page_obj = paginator.get_page(page_number)
        total_staff_count = paginator.count
        
        staff_qs = list(page_obj.object_list)
        for s in staff_qs:
            s.assigned_branches = list(s.branches.all())
            s.branch_ids_str = ','.join(str(b.id) for b in s.assigned_branches)
        
    custom_roles = list(CustomRole.objects.all())
    role_policies = []

    from users.forms import BranchForm, StaffForm
    branch_form = BranchForm()
    staff_form = StaffForm(custom_roles=custom_roles)
    
    context = {
        'branches': branches_list,
        'branches_by_code': branches_by_code_list,
        'branch_search': branch_search,
        'staff_list': staff_qs,
        'page_obj': page_obj,
        'total_staff_count': total_staff_count,
        'staff_search': staff_search,
        'branch_filter': branch_filter,
        'role_filter': role_filter,
        'status_filter': status_filter,
        'custom_roles': custom_roles,
        'role_policies': role_policies,
        'all_branches': branches_list,
        'branch_form': branch_form,
        'staff_form': staff_form,
        'active_tab': active_tab,
    }
    return render(request, 'dashboards/management.html', context)


@login_required
def role_shift_policy_list(request):
    """Dedicated page to manage Role Shift, Week Off Policies & Custom Role Rights."""
    if not (request.user.is_owner() or request.user.role == 'regional_manager'):
        messages.error(request, "Permission denied.")
        return redirect('dashboard')
    
    from users.models import RoleShiftPolicy, CustomRole
    standard_roles = ['owner', 'regional_manager', 'general_manager', 'manager', 'assistant_manager', 'sales_staff']
    custom_role_codes = set(CustomRole.objects.values_list('code', flat=True))
    valid_codes = set(standard_roles) | custom_role_codes
    RoleShiftPolicy.objects.exclude(role__in=valid_codes).delete()
    
    for rcode in standard_roles:
        RoleShiftPolicy.get_policy_for_role(rcode)
    for crole in CustomRole.objects.all():
        RoleShiftPolicy.get_policy_for_role(crole.code)
        
    role_policies = list(RoleShiftPolicy.objects.all().order_by('id'))
    custom_roles_map = {cr.code: cr for cr in CustomRole.objects.all()}
    for policy in role_policies:
        policy.custom_role = custom_roles_map.get(policy.role)
    
    context = {
        'role_policies': role_policies,
        'active_tab': 'role_policies',
    }
    return render(request, 'dashboards/role_policies.html', context)


@login_required
def update_role_shift_policy(request):
    """AJAX / POST endpoint to update RoleShiftPolicy settings and CustomRole rights."""
    if not (request.user.is_owner() or request.user.role == 'regional_manager'):
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
            return JsonResponse({'success': False, 'message': 'Permission denied.'})
        messages.error(request, 'Permission denied.')
        return redirect('dashboard')
    
    if request.method == 'POST':
        policy_id = request.POST.get('policy_id')
        shift_start = request.POST.get('shift_start_time', '09:00:00')
        shift_end = request.POST.get('shift_end_time', '17:00:00')
        monthly_count = request.POST.get('monthly_off_count', 4)

        try:
            from users.models import RoleShiftPolicy, CustomRole
            policy = get_object_or_404(RoleShiftPolicy, pk=policy_id)
            policy.shift_start_time = shift_start
            policy.shift_end_time = shift_end
            policy.monthly_off_count = int(monthly_count)
            policy.save()

            # If this policy corresponds to a CustomRole, update its rights/permissions
            crole = CustomRole.objects.filter(code=policy.role).first()
            if crole:
                if request.POST.get('dashboard_access'):
                    crole.dashboard_access = request.POST.get('dashboard_access')
                crole.has_pos_access = request.POST.get('has_pos_access') in ['on', 'true', 'True', True]
                crole.has_attendance_access = request.POST.get('has_attendance_access') in ['on', 'true', 'True', True]
                crole.has_all_branches_access = request.POST.get('has_all_branches_access') in ['on', 'true', 'True', True]
                crole.has_product_rights = request.POST.get('has_product_rights') in ['on', 'true', 'True', True]
                crole.has_bill_edit_rights = request.POST.get('has_bill_edit_rights') in ['on', 'true', 'True', True]
                crole.save()

            messages.success(request, f"Policy and Rights for '{policy.role_name or policy.role}' updated successfully.")
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                return JsonResponse({'success': True, 'message': 'Policy and Rights updated successfully.'})
        except Exception as e:
            messages.error(request, f"Error updating policy: {str(e)}")
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == 'true':
                return JsonResponse({'success': False, 'message': str(e)})

    return redirect('role_shift_policy_list')



