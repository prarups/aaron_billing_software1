from django.urls import path
from . import views

app_name = 'attendance'

urlpatterns = [
    path('dashboard/', views.attendance_dashboard, name='dashboard'),
    path('check-in/', views.check_in, name='check_in'),
    path('mid-day/', views.mid_day_check, name='mid_day'),
    path('check-out/', views.check_out, name='check_out'),
    

    
    path('permissions/', views.permission_list, name='permission_list'),
    path('permissions/request/', views.permission_request, name='permission_request'),
    path('permissions/approve/<int:pk>/<str:action>/', views.permission_approve, name='permission_approve'),
    path('permissions/update-policy/', views.update_global_permission_policy, name='update_global_policy'),
    
    path('reports/', views.attendance_reports, name='reports'),
    path('staff-search/', views.attendance_staff_search, name='staff_search'),
    path('my-summary/', views.my_summary_view, name='my_summary'),
    path('my-week-offs/', views.select_my_week_offs, name='my_week_offs'),
    path('management/', views.management_overview_view, name='management'),
    path('management-overview/', views.management_overview_view, name='management_overview'),
    
    path('salaries/', views.salary_list, name='payroll_list'),
    path('advances/', views.salary_advance_list, name='salary_advance_list'),
    path('advances/staff-search/', views.salary_advance_staff_search, name='salary_advance_staff_search'),
    path('advances/add/', views.salary_advance_create, name='salary_advance_create'),
    path('advances/settle/<int:pk>/', views.salary_advance_settle_balance, name='salary_advance_settle_balance'),
    path('advances/delete/<int:pk>/', views.salary_advance_delete, name='salary_advance_delete'),
    path('pay-slips/', views.pay_slips_view, name='pay_slips'),
    path('salaries/config/<int:user_id>/', views.salary_config_view, name='salary_config'),
    path('salaries/payroll/generate/', views.generate_payroll, name='generate_payroll'),
    path('salaries/payroll/pay/<int:payroll_id>/', views.mark_payroll_paid, name='mark_payroll_paid'),
    path('salaries/payroll/pay-all/', views.mark_all_payrolls_paid, name='mark_all_payrolls_paid'),
    path('edit-ajax/<int:pk>/', views.edit_attendance_ajax, name='edit_attendance_ajax'),
    path('update-bank-ajax/<int:user_id>/', views.update_bank_details_ajax, name='update_bank_details_ajax'),
]
