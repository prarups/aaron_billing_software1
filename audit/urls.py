from django.urls import path
from . import views

urlpatterns = [
    path('logs/', views.activity_log_list, name='audit_activity_log'),
    path('logs/export/', views.export_activity_logs_csv, name='audit_activity_log_export'),
]
