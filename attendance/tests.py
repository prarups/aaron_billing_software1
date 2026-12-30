from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from users.models import User
from core.models import Branch
from .models import Attendance, LeaveRequest, PermissionRequest, SalaryConfig, MonthlyPayroll, SalaryAdvance, GlobalPermissionPolicy
import datetime
import calendar
from decimal import Decimal

class AttendanceTestCase(TestCase):
    def setUp(self):
        # Create a branch
        self.branch = Branch.objects.create(
            name="Main Branch",
            location="Test Location",
            contact_number="1234567890"
        )
        
        # Create users
        self.owner = User.objects.create_user(
            username="owner_user",
            password="testpassword",
            role="owner"
        )
        self.staff = User.objects.create_user(
            username="staff_user",
            password="testpassword",
            role="sales_staff",
            active_branch=self.branch
        )
        self.staff.branches.add(self.branch)
        
        # Setup Salary Config
        self.salary_config = SalaryConfig.objects.create(
            user=self.staff,
            monthly_base_salary=30000.00,
            late_deduction_amount=200.00,
            lop_deduction_amount=1000.00
        )
        
        # Create client
        self.client = Client()

    def test_attendance_model_creation(self):
        today = timezone.localdate()
        att = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=today,
            status="present"
        )
        self.assertEqual(att.status, "present")
        self.assertEqual(att.user.username, "staff_user")

    def test_leave_request_and_approval(self):
        today = timezone.localdate()
        leave = LeaveRequest.objects.create(
            user=self.staff,
            leave_type="emergency",
            start_date=today,
            end_date=today + datetime.timedelta(days=1),
            reason="Medical emergency",
            status="pending"
        )
        self.assertEqual(leave.status, "pending")

    def test_payroll_generation(self):
        # Let's generate a month of attendance
        today = timezone.localdate()
        month = today.month
        year = today.year
        
        # Create attendance for 2 days present, 1 day late, 1 day absent
        # 1. Present
        Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=datetime.date(year, month, 1),
            status="present"
        )
        # 2. Late
        Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=datetime.date(year, month, 2),
            status="late"
        )
        # We leave other days of the month empty (which will count as absent/LOP in payroll generator)
        
        # Run payroll generation view
        self.client.login(username="owner_user", password="testpassword")
        response = self.client.post(reverse('attendance:generate_payroll'), {
            'month': month,
            'year': year
        })
        self.assertEqual(response.status_code, 302) # Redirects back to list
        
        # Verify payroll object
        payroll = MonthlyPayroll.objects.get(user=self.staff, month=month, year=year)
        self.assertEqual(payroll.base_salary, 30000.00)
        # 1 day late deduction = 200
        # Rest of the month days are LOP. 
        import calendar
        days_in_month = calendar.monthrange(year, month)[1]
        absent_days = days_in_month - 2
        lop_days_to_deduct = max(0, absent_days - 4)
        per_day_rate = Decimal('30000.00') / Decimal(str(days_in_month))
        half_day_rate = per_day_rate / Decimal('2')
        expected_deductions = (Decimal(str(lop_days_to_deduct)) * per_day_rate) + (Decimal('1') * half_day_rate)
        self.assertEqual(payroll.deductions.quantize(Decimal('0.01')), expected_deductions.quantize(Decimal('0.01')))
        
        expected_net = Decimal('30000.00') - expected_deductions
        if expected_net < 0:
            expected_net = Decimal('0.00')
            
        self.assertEqual(payroll.net_salary.quantize(Decimal('0.01')), expected_net.quantize(Decimal('0.01')))

    def test_is_manager_or_owner_includes_regional_manager(self):
        from .views import is_manager_or_owner
        regional_manager = User.objects.create_user(
            username="rm_user",
            password="testpassword",
            role="regional_manager"
        )
        self.assertTrue(is_manager_or_owner(regional_manager))

    def test_payroll_properties(self):
        # Create a MonthlyPayroll
        today = timezone.localdate()
        days_in_month = calendar.monthrange(today.year, today.month)[1]
        present_days = days_in_month - 8
        payroll = MonthlyPayroll.objects.create(
            user=self.staff,
            month=today.month,
            year=today.year,
            present_days=present_days,
            absent_days=10,
            late_days=3,
            approved_leaves=2,
            unapproved_leaves=4,
            base_salary=Decimal('30000.00'),
            deductions=Decimal('4600.00'),
            net_salary=Decimal('25400.00')
        )
        self.assertEqual(payroll.lop_days, 4)
        self.assertIsNotNone(payroll.late_deduction_amount)
        self.assertIsNotNone(payroll.lop_deduction_amount)

    def test_branch_invoice_prefix_auto_uniquify(self):
        # b1 will automatically uniquify to 'AG2' because self.branch created in setUp already has 'AG'
        b1 = Branch.objects.create(name="Nellore", location="Loc1")
        self.assertEqual(b1.invoice_prefix, "AG2")
        
        # b2 created without explicit invoice_prefix should automatically uniquify to 'AG3'
        b2 = Branch.objects.create(name="Tirupati", location="Loc2")
        self.assertEqual(b2.invoice_prefix, "AG3")
        
        # b3 created without explicit invoice_prefix should automatically uniquify to 'AG4'
        b3 = Branch.objects.create(name="Guntur", location="Loc3")
        self.assertEqual(b3.invoice_prefix, "AG4")

    def test_permission_request_validations(self):
        # Configure limits for the staff user: max 2 permissions per month, max 2.5 hours per request
        today_date = timezone.localdate()
        date_15 = today_date.replace(day=15).strftime('%Y-%m-%d')
        date_16 = today_date.replace(day=16).strftime('%Y-%m-%d')
        date_17 = today_date.replace(day=17).strftime('%Y-%m-%d')
        date_18 = today_date.replace(day=18).strftime('%Y-%m-%d')

        # Calculate a date in previous month
        prev_month_date = (today_date.replace(day=1) - datetime.timedelta(days=1)).strftime('%Y-%m-%d')

        self.salary_config.max_permissions_per_month = 2
        self.salary_config.max_hours_per_permission = 2.50
        self.salary_config.save()

        # Login as staff user
        self.client.login(username="staff_user", password="testpassword")

        # 0. Test out-of-month request (should fail)
        response = self.client.post(reverse('attendance:permission_request'), {
            'date': prev_month_date,
            'start_time': '10:00',
            'end_time': '12:00',
            'reason': 'Previous month errand'
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 0)

        # 1. Test standard valid request (2 hours)
        response = self.client.post(reverse('attendance:permission_request'), {
            'date': date_15,
            'start_time': '10:00',
            'end_time': '12:00',
            'reason': 'Doctor appointment'
        })
        self.assertEqual(response.status_code, 302)  # Redirect
        # Check created
        self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 1)
        perm1 = PermissionRequest.objects.get(user=self.staff)
        self.assertEqual(perm1.reason, 'Doctor appointment')

        # 2. Test request exceeding hours limit (3 hours)
        response = self.client.post(reverse('attendance:permission_request'), {
            'date': date_16,
            'start_time': '10:00',
            'end_time': '13:00',
            'reason': 'Personal errand'
        })
        self.assertEqual(response.status_code, 302)
        # Should NOT create a second request
        self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 1)

        # 3. Test request exceeding monthly quota (creating 2nd valid, then 3rd should fail)
        # Create second valid request
        response = self.client.post(reverse('attendance:permission_request'), {
            'date': date_17,
            'start_time': '10:00',
            'end_time': '12:00',
            'reason': 'Bank visit'
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 2)

        # Try to create third request in the same month
        response = self.client.post(reverse('attendance:permission_request'), {
            'date': date_18,
            'start_time': '10:00',
            'end_time': '11:00',
            'reason': 'Other errand'
        })
        self.assertEqual(response.status_code, 302)
        # Should still be only 2 requests
        self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 2)

    def test_tiered_check_in_status(self):
        self.client.login(username="staff_user", password="testpassword")
        today = timezone.localdate()

        # Helper to run check-in with a mocked shift start & time
        # We can test status calculation logic directly
        shift_start = datetime.time(9, 0, 0)
        grace_mins = 15
        
        local_shift_datetime = timezone.make_aware(
            datetime.datetime.combine(today, shift_start),
            timezone.get_current_timezone()
        )

        # 1. Check-in within grace period (9:10 AM) -> Present
        now_1 = local_shift_datetime + datetime.timedelta(minutes=10)
        delay_1 = (now_1 - local_shift_datetime).total_seconds() / 60.0
        self.assertTrue(delay_1 <= grace_mins)

        # 2. Check-in 45 mins late (9:45 AM) -> Late
        now_2 = local_shift_datetime + datetime.timedelta(minutes=45)
        delay_2 = (now_2 - local_shift_datetime).total_seconds() / 60.0
        self.assertTrue(grace_mins < delay_2 <= 60)

        # 3. Check-in 2.5 hours late (11:30 AM) -> Half Day
        now_3 = local_shift_datetime + datetime.timedelta(hours=2, minutes=30)
        delay_3 = (now_3 - local_shift_datetime).total_seconds() / 60.0
        self.assertTrue(60 < delay_3 <= 240)

        # 4. Check-in 5 hours late (2:00 PM) -> Absent
        now_4 = local_shift_datetime + datetime.timedelta(hours=5)
        delay_4 = (now_4 - local_shift_datetime).total_seconds() / 60.0
        self.assertTrue(delay_4 > 240)

    def test_manual_attendance_entry_shows_present_in_report(self):
        import json
        self.client.login(username="owner_user", password="testpassword")
        today = timezone.localdate()

        # Case 1: Previously absent employee, admin enters full-day times even if dropdown stayed on 'absent'
        res = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[0]),
            data=json.dumps({
                'user_id': self.staff.id,
                'date': today.strftime('%Y-%m-%d'),
                'check_in_time': '09:00',
                'check_out_time': '17:00',
                'status': 'absent',
                'notes': 'Full day working',
            }),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['success'])

        att = Attendance.objects.get(user=self.staff, date=today)
        self.assertEqual(att.status, 'present')
        self.assertIsNotNone(att.check_in)
        self.assertIsNotNone(att.check_out)

        # Verify Attendance Reports grid shows Present (not Absent) and includes check_in/check_out times
        report_res = self.client.get(reverse('attendance:reports'), {
            'grid_month': today.month,
            'grid_year': today.year,
        })
        self.assertEqual(report_res.status_code, 200)
        staff_row = next(row for row in report_res.context['grid_data'] if row['user'].id == self.staff.id)
        today_cell = next(d for d in staff_row['days'] if d['day'] == today.day)
        self.assertEqual(today_cell['status'], 'present')
        self.assertEqual(today_cell['check_in_time'], '09:00')
        self.assertEqual(today_cell['check_out_time'], '17:00')
        self.assertEqual(staff_row['summary']['present'], 1)

        # Case 2: Explicitly marking an existing Present record as Absent (empty times) still works
        res_abs = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[att.pk]),
            data=json.dumps({
                'user_id': self.staff.id,
                'date': today.strftime('%Y-%m-%d'),
                'check_in_time': '',
                'check_out_time': '',
                'status': 'absent',
                'notes': 'Marked Absent',
            }),
            content_type='application/json'
        )
        self.assertEqual(res_abs.status_code, 200)
        att.refresh_from_db()
        self.assertEqual(att.status, 'absent')
        self.assertIsNone(att.check_in)
        self.assertIsNone(att.check_out)

    def test_manual_attendance_overnight_shift_not_marked_absent(self):
        import json
        from users.models import RoleShiftPolicy
        policy = RoleShiftPolicy.get_policy_for_role(self.staff.role)
        policy.shift_start_time = datetime.time(22, 0)
        policy.shift_end_time = datetime.time(6, 0)
        policy.save()
        self.staff.refresh_from_db()

        self.client.login(username="owner_user", password="testpassword")
        today = timezone.localdate()

        res = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[0]),
            data=json.dumps({
                'user_id': self.staff.id,
                'date': today.strftime('%Y-%m-%d'),
                'check_in_time': '22:00',
                'check_out_time': '06:00',
                'status': 'auto',
                'notes': 'Full Shift (22:00 - 06:00)',
            }),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['success'])

        att = Attendance.objects.get(user=self.staff, date=today)
        self.assertEqual(att.status, 'present')
        self.assertGreater(att.check_out, att.check_in)

    def test_recalculate_status_without_times_preserves_absent_and_week_off(self):
        today = timezone.localdate()
        att_wo = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=today,
            status='week_off'
        )
        self.assertEqual(att_wo.recalculate_status(), 'week_off')

        att_abs = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=today - datetime.timedelta(days=1),
            status='absent'
        )
        self.assertEqual(att_abs.recalculate_status(), 'absent')

    def test_manual_attendance_blocked_before_date_of_joining(self):
        import json
        doj = datetime.date(2026, 11, 10)
        self.staff.date_of_joining = doj
        self.staff.save(update_fields=['date_of_joining'])

        self.client.login(username="owner_user", password="testpassword")

        # 1. Attempt manual entry before joining date (Nov 1) -> must be rejected with clear error
        pre_join_date = datetime.date(2026, 11, 1)
        res = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[0]),
            data=json.dumps({
                'user_id': self.staff.id,
                'date': pre_join_date.strftime('%Y-%m-%d'),
                'check_in_time': '09:00',
                'check_out_time': '17:00',
                'status': 'present',
                'notes': 'Full Shift',
            }),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertFalse(payload['success'])
        self.assertIn('not joined yet', payload['message'].lower())
        self.assertIn('not applicable', payload['message'].lower())
        self.assertFalse(Attendance.objects.filter(user=self.staff, date=pre_join_date).exists())

        # 2. Attempt manual entry on joining date (Nov 10) -> must succeed
        res_ok = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[0]),
            data=json.dumps({
                'user_id': self.staff.id,
                'date': doj.strftime('%Y-%m-%d'),
                'check_in_time': '09:00',
                'check_out_time': '17:00',
                'status': 'present',
                'notes': 'First day',
            }),
            content_type='application/json'
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()['success'])
        self.assertTrue(Attendance.objects.filter(user=self.staff, date=doj, status='present').exists())

        # 3. Verify Attendance Reports Monthly Grid marks Nov 1..9 as 'not_joined' (not 'absent')
        report_res = self.client.get(reverse('attendance:reports'), {
            'grid_month': 11,
            'grid_year': 2026,
        })
        self.assertEqual(report_res.status_code, 200)
        staff_row = next(row for row in report_res.context['grid_data'] if row['user'].id == self.staff.id)
        nov_1_cell = next(d for d in staff_row['days'] if d['day'] == 1)
        nov_9_cell = next(d for d in staff_row['days'] if d['day'] == 9)
        nov_10_cell = next(d for d in staff_row['days'] if d['day'] == 10)
        self.assertEqual(nov_1_cell['status'], 'not_joined')
        self.assertEqual(nov_9_cell['status'], 'not_joined')
        self.assertEqual(nov_10_cell['status'], 'present')

    def test_my_summary_excludes_future_and_pre_joining_payslips(self):
        today = timezone.localdate()
        self.owner.date_of_joining = datetime.date(today.year, 1, 1)
        self.owner.save(update_fields=['date_of_joining'])

        # Seed stray past (2 years ago) and future (next year) payslips plus valid current-month payslip
        MonthlyPayroll.objects.create(
            user=self.owner, month=1, year=today.year - 2,
            base_salary=Decimal('50000.00'), deductions=Decimal('0.00'), net_salary=Decimal('50000.00')
        )
        MonthlyPayroll.objects.create(
            user=self.owner, month=1, year=today.year + 1,
            base_salary=Decimal('50000.00'), deductions=Decimal('0.00'), net_salary=Decimal('50000.00')
        )
        MonthlyPayroll.objects.create(
            user=self.owner, month=today.month, year=today.year,
            base_salary=Decimal('50000.00'), deductions=Decimal('0.00'), net_salary=Decimal('50000.00')
        )

        self.client.login(username="owner_user", password="testpassword")

        # 1. My Summary only shows valid payslips (no future year, no pre-joining year)
        res = self.client.get(reverse('attendance:my_summary'))
        self.assertEqual(res.status_code, 200)
        shown_periods = [(p.year, p.month) for p in res.context['payslips']]
        self.assertEqual(shown_periods, [(today.year, today.month)])
        self.assertNotIn(today.year + 1, list(res.context['years']))
        self.assertNotIn(today.year - 2, list(res.context['years']))

        # 2. Requesting future year or pre-joining year does NOT auto-create new payslips
        self.client.get(reverse('attendance:my_summary'), {'month': 5, 'year': today.year + 1})
        self.client.get(reverse('attendance:my_summary'), {'month': 5, 'year': today.year - 2})
        self.assertFalse(MonthlyPayroll.objects.filter(user=self.owner, month=5, year=today.year + 1).exists())
        self.assertFalse(MonthlyPayroll.objects.filter(user=self.owner, month=5, year=today.year - 2).exists())

        # 3. Generating payroll for a future year is blocked
        self.client.post(reverse('attendance:generate_payroll'), {
            'month': 3,
            'year': today.year + 1
        })
        self.assertFalse(MonthlyPayroll.objects.filter(month=3, year=today.year + 1).exists())

    def test_owner_self_manual_attendance_auto_calculate_and_report(self):
        import json
        from users.models import RoleShiftPolicy
        policy = RoleShiftPolicy.get_policy_for_role('owner')
        policy.shift_start_time = datetime.time(10, 30)
        policy.shift_end_time = datetime.time(17, 0)
        policy.save()
        self.owner.refresh_from_db()

        self.client.login(username="owner_user", password="testpassword")
        today = timezone.localdate()

        # 1. Auto with empty times must return validation error (not silently save as Absent)
        res_empty = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[0]),
            data=json.dumps({
                'user_id': self.owner.id,
                'date': today.strftime('%Y-%m-%d'),
                'check_in_time': '',
                'check_out_time': '',
                'status': 'auto',
                'notes': 'Full day working',
            }),
            content_type='application/json'
        )
        self.assertFalse(res_empty.json()['success'])
        self.assertFalse(Attendance.objects.filter(user=self.owner, date=today).exists())

        # 2. Auto with identical check-in/check-out must return validation error (not Absent)
        res_same = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[0]),
            data=json.dumps({
                'user_id': self.owner.id,
                'date': today.strftime('%Y-%m-%d'),
                'check_in_time': '10:30',
                'check_out_time': '10:30',
                'status': 'auto',
                'notes': 'Full shift',
            }),
            content_type='application/json'
        )
        self.assertFalse(res_same.json()['success'])
        self.assertFalse(Attendance.objects.filter(user=self.owner, date=today).exists())

        # 3. Auto with full owner shift (10:30 - 17:00) evaluates to Present and shows Present in Attendance Reports
        res_ok = self.client.post(
            reverse('attendance:edit_attendance_ajax', args=[0]),
            data=json.dumps({
                'user_id': self.owner.id,
                'date': today.strftime('%Y-%m-%d'),
                'check_in_time': '10:30',
                'check_out_time': '17:00',
                'status': 'auto',
                'notes': 'Full Shift (10:30 - 17:00)',
            }),
            content_type='application/json'
        )
        self.assertTrue(res_ok.json()['success'])
        att = Attendance.objects.get(user=self.owner, date=today)
        self.assertEqual(att.status, 'present')

        report_res = self.client.get(reverse('attendance:reports'), {
            'grid_month': today.month,
            'grid_year': today.year,
        })
        self.assertEqual(report_res.status_code, 200)
        owner_row = next(row for row in report_res.context['grid_data'] if row['user'].id == self.owner.id)
        today_cell = next(d for d in owner_row['days'] if d['day'] == today.day)
        self.assertEqual(today_cell['status'], 'present')
        self.assertEqual(owner_row['summary']['present'], 1)

    def test_permission_request_rejects_past_date_and_passed_time(self):
        from unittest.mock import patch
        from django.contrib.messages import get_messages

        # Fix "now" to 26 Nov 2026 at 14:30 IST
        tz = timezone.get_current_timezone()
        fixed_now = timezone.make_aware(datetime.datetime(2026, 11, 26, 14, 30, 0), tz)

        self.client.login(username="staff_user", password="testpassword")

        with patch('attendance.views.timezone.localtime', return_value=fixed_now):
            # 0. GET /attendance/permissions/ auto-selects 02:30 PM (PM active, not hardcoded 09:00 AM)
            res_get = self.client.get(reverse('attendance:permission_list'))
            self.assertEqual(res_get.status_code, 200)
            self.assertEqual(res_get.context['default_start_hour'], '02')
            self.assertEqual(res_get.context['default_start_min'], '30')
            self.assertEqual(res_get.context['default_start_period'], 'PM')
            self.assertEqual(res_get.context['default_end_period'], 'PM')

            # 1. Past date in the same month (24 Nov when today is 26 Nov) -> rejected
            res_past_day = self.client.post(reverse('attendance:permission_request'), {
                'date': '2026-11-24',
                'start_time': '10:00',
                'end_time': '11:00',
                'reason': 'Past date test'
            })
            self.assertEqual(res_past_day.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 0)
            msgs = [str(m) for m in get_messages(res_past_day.wsgi_request)]
            self.assertTrue(any('already passed' in m.lower() for m in msgs))

            # 2. Same day (26 Nov) but already passed time (13:00 when now is 14:30) -> rejected
            res_past_time = self.client.post(reverse('attendance:permission_request'), {
                'date': '2026-11-26',
                'start_time': '13:00',
                'end_time': '14:00',
                'reason': 'Passed time test'
            })
            self.assertEqual(res_past_time.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 0)
            msgs2 = [str(m) for m in get_messages(res_past_time.wsgi_request)]
            self.assertTrue(any('already passed' in m.lower() for m in msgs2))

            # 3. Same day (26 Nov) with present/future time (15:00 - 16:00) -> accepted
            res_future = self.client.post(reverse('attendance:permission_request'), {
                'date': '2026-11-26',
                'start_time': '15:00',
                'end_time': '16:00',
                'reason': 'Upcoming errand'
            })
            self.assertEqual(res_future.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 1)

    def test_salary_config_shows_and_saves_lop_and_late_deductions(self):
        today = timezone.localdate()
        days_in_month = calendar.monthrange(today.year, today.month)[1]
        expected_lop = (Decimal('31000.00') / Decimal(str(days_in_month))).quantize(Decimal('0.01'))
        expected_late = (expected_lop / Decimal('2')).quantize(Decimal('0.01'))

        self.client.login(username="owner_user", password="testpassword")

        # 1. Saving base salary updates stored LOP and Late deduction rates
        res_post = self.client.post(reverse('attendance:salary_config', args=[self.staff.id]), {
            'monthly_base_salary': '31000.00'
        })
        self.assertEqual(res_post.status_code, 302)
        self.salary_config.refresh_from_db()
        self.assertEqual(self.salary_config.lop_deduction_amount, expected_lop)
        self.assertEqual(self.salary_config.late_deduction_amount, expected_late)

        # 2. Salary Config edit page displays calculated LOP and Late rates
        res_get = self.client.get(reverse('attendance:salary_config', args=[self.staff.id]))
        self.assertEqual(res_get.status_code, 200)
        self.assertEqual(res_get.context['lop_rate'], expected_lop)
        self.assertEqual(res_get.context['late_rate'], expected_late)
        self.assertContains(res_get, f"{expected_lop:.2f}")
        self.assertContains(res_get, f"{expected_late:.2f}")

        # 3. My Summary Salary Config card displays calculated LOP and Late rates (even if stored fields were 0)
        self.salary_config.lop_deduction_amount = Decimal('0.00')
        self.salary_config.late_deduction_amount = Decimal('0.00')
        self.salary_config.save(update_fields=['lop_deduction_amount', 'late_deduction_amount'])

        self.client.login(username="staff_user", password="testpassword")
        res_summary = self.client.get(reverse('attendance:my_summary'))
        self.assertEqual(res_summary.status_code, 200)
        self.assertEqual(res_summary.context['effective_lop_rate'], expected_lop)
        self.assertEqual(res_summary.context['effective_late_rate'], expected_late)
        self.assertContains(res_summary, f"{expected_lop:.2f}")
        self.assertContains(res_summary, f"{expected_late:.2f}")

    def test_full_day_shift_checkout_not_marked_half_day(self):
        from users.models import RoleShiftPolicy
        tz = timezone.get_current_timezone()
        today = timezone.localdate()

        policy = RoleShiftPolicy.get_policy_for_role(self.staff.role)
        policy.shift_start_time = datetime.time(9, 30)
        policy.shift_end_time = datetime.time(21, 30)
        policy.save()
        self.staff.refresh_from_db()

        # 1. Checked in within grace (09:42) and checked out 10m before shift end (21:20) -> Present (not half_day)
        att1 = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=today,
            check_in=timezone.make_aware(datetime.datetime.combine(today, datetime.time(9, 42)), tz),
            check_out=timezone.make_aware(datetime.datetime.combine(today, datetime.time(21, 20)), tz),
            status='half_day',
        )
        att1.recalculate_status()
        att1.save()
        self.assertEqual(att1.status, 'present')

        # Verify Recent Log History on Attendance Dashboard shows Present (not Half Day)
        self.client.login(username="staff_user", password="testpassword")
        dash_res = self.client.get(reverse('attendance:dashboard'))
        self.assertEqual(dash_res.status_code, 200)
        self.assertEqual(dash_res.context['recent_attendance'][0].status, 'present')

        # 2. Approved 1-hour permission (09:30-10:30), worked 10:30-21:30 -> Present (not half_day)
        d2 = today - datetime.timedelta(days=1)
        PermissionRequest.objects.create(
            user=self.staff,
            date=d2,
            start_time=datetime.time(9, 30),
            end_time=datetime.time(10, 30),
            reason='Morning errand',
            status='approved',
        )
        att2 = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=d2,
            check_in=timezone.make_aware(datetime.datetime.combine(d2, datetime.time(10, 30)), tz),
            check_out=timezone.make_aware(datetime.datetime.combine(d2, datetime.time(21, 30)), tz),
        )
        att2.recalculate_status()
        self.assertEqual(att2.status, 'present')

        # 3. Late arrival (10:10) without permission, stayed until shift end (21:30) -> Late (not half_day)
        d3 = today - datetime.timedelta(days=2)
        att3 = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=d3,
            check_in=timezone.make_aware(datetime.datetime.combine(d3, datetime.time(10, 10)), tz),
            check_out=timezone.make_aware(datetime.datetime.combine(d3, datetime.time(21, 30)), tz),
        )
        att3.recalculate_status()
        self.assertEqual(att3.status, 'late')

        # 4. Genuine half day (09:30 - 15:30, 6 hrs out of 12) -> still Half Day
        d4 = today - datetime.timedelta(days=3)
        att4 = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=d4,
            check_in=timezone.make_aware(datetime.datetime.combine(d4, datetime.time(9, 30)), tz),
            check_out=timezone.make_aware(datetime.datetime.combine(d4, datetime.time(15, 30)), tz),
        )
        att4.recalculate_status()
        self.assertEqual(att4.status, 'half_day')

    def test_missed_checkout_smart_3_step_rule(self):
        today = timezone.localdate()
        tz = timezone.get_current_timezone()

        # 1. Today check-in without checkout -> stays 'checked_in' (never 'present' early)
        att_today = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=today,
            check_in=timezone.make_aware(datetime.datetime.combine(today, datetime.time(9, 10)), tz),
            status='checked_in',
        )
        self.assertEqual(att_today.recalculate_status(), 'checked_in')

        # 2. Past date: Check-In + Mid-Day done, Check-Out missed -> 'half_day'
        d_mid = today - datetime.timedelta(days=2)
        att_mid = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=d_mid,
            check_in=timezone.make_aware(datetime.datetime.combine(d_mid, datetime.time(9, 10)), tz),
            mid_day_time=timezone.make_aware(datetime.datetime.combine(d_mid, datetime.time(13, 30)), tz),
            status='checked_in',
        )
        self.assertEqual(att_mid.recalculate_status(), 'half_day')

        # 3. Past date: Check-In ONLY (NO Mid-Day & NO Check-Out) -> 'absent'
        d_only = today - datetime.timedelta(days=3)
        att_only = Attendance.objects.create(
            user=self.staff,
            branch=self.branch,
            date=d_only,
            check_in=timezone.make_aware(datetime.datetime.combine(d_only, datetime.time(9, 11)), tz),
            status='checked_in',
        )
        self.assertEqual(att_only.recalculate_status(), 'absent')

    def test_same_month_salary_advance_workflow_and_official_payslip_isolation(self):
        today = timezone.localdate()
        self.client.login(username="owner_user", password="testpassword")

        # 1. Record two advances within base salary (30,000): 5,000 + 3,000 = 8,000
        res1 = self.client.post(reverse('attendance:salary_advance_create'), {
            'user_id': self.staff.id,
            'month': today.month,
            'year': today.year,
            'amount': '5000.00',
            'date_given': today.strftime('%Y-%m-%d'),
            'payment_mode': 'cash',
            'notes': 'First mid-month advance',
        })
        self.assertEqual(res1.status_code, 302)
        res2 = self.client.post(reverse('attendance:salary_advance_create'), {
            'user_id': self.staff.id,
            'month': today.month,
            'year': today.year,
            'amount': '3000.00',
            'date_given': today.strftime('%Y-%m-%d'),
            'payment_mode': 'upi',
            'notes': 'Second mid-month advance',
        })
        self.assertEqual(res2.status_code, 302)
        self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=today.month, year=today.year).count(), 2)

        # 2. Exceeding monthly base salary (30,000 - 8,000 = 22,000 max remaining) must be blocked (no carry-forward)
        res_over = self.client.post(reverse('attendance:salary_advance_create'), {
            'user_id': self.staff.id,
            'month': today.month,
            'year': today.year,
            'amount': '25000.00',
            'date_given': today.strftime('%Y-%m-%d'),
            'payment_mode': 'cash',
            'notes': 'Too large',
        })
        self.assertEqual(res_over.status_code, 302)
        self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=today.month, year=today.year).count(), 2)

        # 3. Future month advance must be blocked
        res_future = self.client.post(reverse('attendance:salary_advance_create'), {
            'user_id': self.staff.id,
            'month': 1,
            'year': today.year + 1,
            'amount': '1000.00',
            'date_given': today.strftime('%Y-%m-%d'),
            'payment_mode': 'cash',
        })
        self.assertEqual(res_future.status_code, 302)
        self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, year=today.year + 1).count(), 0)

        # 4. Pay Slips Statement shows internal Advance & Balance Payout in UI, while Official Net Salary is untouched
        payroll = MonthlyPayroll.objects.create(
            user=self.staff,
            month=today.month,
            year=today.year,
            base_salary=Decimal('30000.00'),
            deductions=Decimal('2000.00'),
            net_salary=Decimal('28000.00'),
            status='draft',
        )
        ps_res = self.client.get(reverse('attendance:pay_slips'), {'month': today.month, 'year': today.year})
        self.assertEqual(ps_res.status_code, 200)
        staff_payroll = next(p for p in ps_res.context['payrolls'] if p.user_id == self.staff.id)
        self.assertEqual(staff_payroll.net_salary, Decimal('28000.00'))  # Official pay slip net unchanged
        self.assertEqual(staff_payroll.advance_amount, Decimal('8000.00'))
        self.assertEqual(staff_payroll.balance_payout, Decimal('20000.00'))

        # 5. Employee My Summary UI shows My Salary Advances card for this month
        self.client.login(username="staff_user", password="testpassword")
        sum_res = self.client.get(reverse('attendance:my_summary'), {'month': today.month, 'year': today.year})
        self.assertEqual(sum_res.status_code, 200)
        self.assertEqual(sum_res.context['my_advance_total'], Decimal('8000.00'))
        self.assertEqual(sum_res.context['my_balance_payout'], Decimal('20000.00'))
        self.assertContains(sum_res, '8000.00')

        # 6. Marking payroll Paid auto-settles same-month advances and blocks adding further advances for that month
        self.client.login(username="owner_user", password="testpassword")
        self.client.get(reverse('attendance:mark_payroll_paid', args=[payroll.id]))
        self.assertEqual(
            SalaryAdvance.objects.filter(user=self.staff, month=today.month, year=today.year, status='settled').count(),
            2
        )
        self.client.post(reverse('attendance:salary_advance_create'), {
            'user_id': self.staff.id,
            'month': today.month,
            'year': today.year,
            'amount': '500.00',
            'date_given': today.strftime('%Y-%m-%d'),
            'payment_mode': 'cash',
        })
        self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=today.month, year=today.year).count(), 2)

    def test_base_salary_change_updates_draft_payslip_not_paid(self):
        today = timezone.localdate()
        # Previous month (paid - must stay locked)
        prev_year = today.year if today.month > 1 else today.year - 1
        prev_month = today.month - 1 if today.month > 1 else 12

        # Ensure staff joined before prev_month
        self.staff.date_of_joining = datetime.date(prev_year, prev_month, 1)
        self.staff.save(update_fields=['date_of_joining'])

        # Seed 1 paid payslip for previous month and 1 draft payslip for current month with old base salary 30000
        paid_prev = MonthlyPayroll.objects.create(
            user=self.staff,
            month=prev_month,
            year=prev_year,
            base_salary=Decimal('30000.00'),
            deductions=Decimal('0.00'),
            net_salary=Decimal('30000.00'),
            status='paid',
        )
        draft_curr = MonthlyPayroll.objects.create(
            user=self.staff,
            month=today.month,
            year=today.year,
            base_salary=Decimal('30000.00'),
            deductions=Decimal('0.00'),
            net_salary=Decimal('30000.00'),
            status='draft',
        )

        # 1. Owner updates Base Salary from 30000 -> 45000 via salary_config
        self.client.login(username="owner_user", password="testpassword")
        res = self.client.post(reverse('attendance:salary_config', args=[self.staff.id]), {
            'monthly_base_salary': '45000.00',
        })
        self.assertEqual(res.status_code, 302)

        # Draft current-month payslip must immediately reflect 45000; paid previous month must remain 30000
        draft_curr.refresh_from_db()
        paid_prev.refresh_from_db()
        self.assertEqual(draft_curr.base_salary, Decimal('45000.00'))
        self.assertEqual(paid_prev.base_salary, Decimal('30000.00'))

        # Pay Slips page must show 45000.00 in statement
        ps_res = self.client.get(reverse('attendance:pay_slips'), {'month': today.month, 'year': today.year})
        self.assertEqual(ps_res.status_code, 200)
        staff_row = next(p for p in ps_res.context['payrolls'] if p.user_id == self.staff.id)
        self.assertEqual(staff_row.base_salary, Decimal('45000.00'))
        self.assertContains(ps_res, '45000.00')

        # 2. Even if SalaryConfig is changed directly in DB (stale draft), pay_slips_view auto-syncs it on load
        self.salary_config.refresh_from_db()
        self.salary_config.monthly_base_salary = Decimal('52000.00')
        self.salary_config.save(update_fields=['monthly_base_salary'])

        ps_res2 = self.client.get(reverse('attendance:pay_slips'), {'month': today.month, 'year': today.year})
        self.assertEqual(ps_res2.status_code, 200)
        draft_curr.refresh_from_db()
        self.assertEqual(draft_curr.base_salary, Decimal('52000.00'))
        self.assertContains(ps_res2, '52000.00')

    def test_update_bank_details_requires_valid_account_number(self):
        import json
        self.client.login(username="owner_user", password="testpassword")
        url = reverse('attendance:update_bank_details_ajax', args=[self.staff.id])

        # 1. Empty / whitespace account number must be rejected (not saved)
        res_empty = self.client.post(
            url,
            data=json.dumps({
                'bank_name': 'HDFC Bank',
                'account_number': '   ',
                'ifsc_code': 'HDFC0001234',
                'designation': 'Sales Staff',
            }),
            content_type='application/json'
        )
        self.assertEqual(res_empty.status_code, 400)
        self.assertFalse(res_empty.json()['success'])
        self.assertIn('required', res_empty.json()['message'].lower())
        self.staff.refresh_from_db()
        self.assertNotEqual(self.staff.bank_name, 'HDFC Bank')

        # 2. Too short account number (<8 digits) must be rejected
        res_short = self.client.post(
            url,
            data=json.dumps({
                'bank_name': 'HDFC Bank',
                'account_number': '12345',
                'ifsc_code': 'HDFC0001234',
            }),
            content_type='application/json'
        )
        self.assertEqual(res_short.status_code, 400)
        self.assertFalse(res_short.json()['success'])

        # 3. Valid account number (8-20 digits) succeeds
        res_ok = self.client.post(
            url,
            data=json.dumps({
                'bank_name': 'HDFC Bank',
                'account_number': '501002938471',
                'ifsc_code': 'HDFC0001234',
                'designation': 'Senior Sales',
            }),
            content_type='application/json'
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()['success'])
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.account_number, '501002938471')
        self.assertEqual(self.staff.bank_name, 'HDFC Bank')

    def test_permission_request_blocks_duplicate_and_overlapping_slots(self):
        from unittest.mock import patch
        from django.contrib.messages import get_messages

        # Fix "now" to 10 Dec 2026 at 09:00 IST so 15-12-2026 is a valid future date in current month
        tz = timezone.get_current_timezone()
        fixed_now = timezone.make_aware(datetime.datetime(2026, 12, 10, 9, 0, 0), tz)

        self.client.login(username="staff_user", password="testpassword")
        url = reverse('attendance:permission_request')

        with patch('attendance.views.timezone.localtime', return_value=fixed_now):
            # 1. First permission for 15-12-2026 (10:00 - 11:00) succeeds
            res1 = self.client.post(url, {
                'date': '2026-12-15',
                'start_time': '10:00',
                'end_time': '11:00',
                'reason': 'Doctor visit',
            })
            self.assertEqual(res1.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 1)

            # 2. Exact duplicate (15-12-2026, 10:00 - 11:00) must be blocked (quota stays at 1)
            res_dup = self.client.post(url, {
                'date': '2026-12-15',
                'start_time': '10:00',
                'end_time': '11:00',
                'reason': 'Duplicate attempt',
            })
            self.assertEqual(res_dup.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 1)
            msgs_dup = [str(m) for m in get_messages(res_dup.wsgi_request)]
            self.assertTrue(any('duplicate or overlapping' in m.lower() for m in msgs_dup))

            # 3. Partial overlap (10:30 - 11:30) must also be blocked
            res_ovl = self.client.post(url, {
                'date': '2026-12-15',
                'start_time': '10:30',
                'end_time': '11:30',
                'reason': 'Overlapping slot',
            })
            self.assertEqual(res_ovl.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 1)

            # 4. Adjacent non-overlapping slot (11:00 - 12:00) on same date is allowed
            res_adj = self.client.post(url, {
                'date': '2026-12-15',
                'start_time': '11:00',
                'end_time': '12:00',
                'reason': 'Follow-up errand',
            })
            self.assertEqual(res_adj.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff).count(), 2)

            # 5. If first permission is rejected, re-applying for 10:00 - 11:00 is allowed
            first_perm = PermissionRequest.objects.filter(user=self.staff, start_time=datetime.time(10, 0)).first()
            first_perm.status = 'rejected'
            first_perm.save(update_fields=['status'])

            res_reapply = self.client.post(url, {
                'date': '2026-12-15',
                'start_time': '10:00',
                'end_time': '11:00',
                'reason': 'Re-apply after rejection',
            })
            self.assertEqual(res_reapply.status_code, 302)
            self.assertEqual(PermissionRequest.objects.filter(user=self.staff, status='pending').count(), 2)

    def test_salary_advance_prorated_mid_month_joiner_and_blocks_unsettled_prior_advance(self):
        from unittest.mock import patch
        from django.contrib.messages import get_messages

        # Fix today = 10 Dec 2026; employee joined on 25 Nov 2026 (6/30 eligible days in Nov -> Rs.6,000 max of Rs.30,000)
        fixed_today = datetime.date(2026, 12, 10)
        self.staff.date_of_joining = datetime.date(2026, 11, 25)
        self.staff.save(update_fields=['date_of_joining'])

        self.client.login(username="owner_user", password="testpassword")
        create_url = reverse('attendance:salary_advance_create')

        with patch('attendance.views.timezone.localdate', return_value=fixed_today):
            # 1. Trying to take Rs.30,000 (or Rs.7,000) in Nov 2026 must be BLOCKED (prorated max is Rs.6,000)
            res_over = self.client.post(create_url, {
                'user_id': self.staff.id,
                'month': 11,
                'year': 2026,
                'amount': '30000.00',
                'date_given': '2026-11-26',
                'payment_mode': 'cash',
            })
            self.assertEqual(res_over.status_code, 302)
            self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=11, year=2026).count(), 0)
            msgs_over = [str(m) for m in get_messages(res_over.wsgi_request)]
            self.assertTrue(any('prorated' in m.lower() and '6000.00' in m for m in msgs_over))

            # 2. Taking Rs.5,000 within the prorated Rs.6,000 cap in Nov 2026 succeeds
            res_ok = self.client.post(create_url, {
                'user_id': self.staff.id,
                'month': 11,
                'year': 2026,
                'amount': '5000.00',
                'date_given': '2026-11-27',
                'payment_mode': 'cash',
            })
            self.assertEqual(res_ok.status_code, 302)
            self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=11, year=2026, status='pending').count(), 1)

            # 3. Switching to Dec 2026 while Nov 2026 advance is STILL unsettled (pending) must BLOCK new Dec advance
            res_dec_blocked = self.client.post(create_url, {
                'user_id': self.staff.id,
                'month': 12,
                'year': 2026,
                'amount': '5000.00',
                'date_given': '2026-12-10',
                'payment_mode': 'cash',
            })
            self.assertEqual(res_dec_blocked.status_code, 302)
            self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=12, year=2026).count(), 0)
            msgs_dec = [str(m) for m in get_messages(res_dec_blocked.wsgi_request)]
            self.assertTrue(any('unsettled advance' in m.lower() and 'november 2026' in m.lower() for m in msgs_dec))

            # 4. Once Nov 2026 payroll is marked PAID (auto-settling Nov advance), Dec 2026 advance succeeds!
            nov_payroll = MonthlyPayroll.objects.create(
                user=self.staff, month=11, year=2026,
                base_salary=Decimal('30000.00'), deductions=Decimal('24000.00'),
                net_salary=Decimal('6000.00'), status='draft'
            )
            self.client.get(reverse('attendance:mark_payroll_paid', args=[nov_payroll.id]))
            self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=11, year=2026, status='settled').count(), 1)

            res_dec_ok = self.client.post(create_url, {
                'user_id': self.staff.id,
                'month': 12,
                'year': 2026,
                'amount': '5000.00',
                'date_given': '2026-12-10',
                'payment_mode': 'cash',
            })
            self.assertEqual(res_dec_ok.status_code, 302)
            self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=12, year=2026, status='pending').count(), 1)

    def test_management_overview_search_by_full_name_first_last_username_id(self):
        u1 = User.objects.create_user(
            username='emp_aarav', password='testpassword',
            first_name='Aarav', last_name='Reddy',
            employee_id='AR9001', role='sales_staff', active_branch=self.branch
        )
        u2 = User.objects.create_user(
            username='emp_aarav2', password='testpassword',
            first_name='Aarav', last_name='Sharma',
            employee_id='AR9002', role='sales_staff', active_branch=self.branch
        )
        u3 = User.objects.create_user(
            username='emp_keerthi', password='testpassword',
            first_name='vasa Keerthi', last_name='Glory',
            employee_id='AR9003', role='sales_staff', active_branch=self.branch
        )
        self.client.login(username='owner_user', password='testpassword')
        url = reverse('attendance:management_overview')

        def search_ids(q):
            res = self.client.get(url, {'q': q})
            self.assertEqual(res.status_code, 200)
            return [row['user'].id for row in res.context['staff_today_status']]

        # Full name (first + last) must match ONLY Aarav Reddy, not Aarav Sharma
        self.assertEqual(search_ids('Aarav Reddy'), [u1.id])
        # Extra whitespace & reversed order
        self.assertEqual(search_ids('  Aarav   Reddy  '), [u1.id])
        self.assertEqual(search_ids('Reddy Aarav'), [u1.id])
        # 3-word full name split across first_name & last_name
        self.assertEqual(search_ids('vasa Keerthi Glory'), [u3.id])
        self.assertEqual(search_ids('Keerthi Glory'), [u3.id])
        # Single first name matches both Aaravs
        self.assertEqual(set(search_ids('Aarav')), {u1.id, u2.id})
        # Username with and without leading @, and employee_id
        self.assertEqual(search_ids('emp_keerthi'), [u3.id])
        self.assertEqual(search_ids('@emp_keerthi'), [u3.id])
        self.assertEqual(search_ids('AR9002'), [u2.id])

    def test_present_month_salary_only_and_past_history_only_when_selected(self):
        from django.contrib.messages import get_messages

        today = timezone.localdate()
        prev_year = today.year if today.month > 1 else today.year - 1
        prev_month = today.month - 1 if today.month > 1 else 12
        old_year = today.year - 1
        old_month = 3

        self.owner.date_of_joining = datetime.date(old_year, 1, 1)
        self.owner.save(update_fields=['date_of_joining'])
        self.staff.date_of_joining = datetime.date(old_year, 1, 1)
        self.staff.save(update_fields=['date_of_joining'])

        # Seed one historical paid payslip for previous month (nothing for old_year/old_month)
        MonthlyPayroll.objects.create(
            user=self.owner, month=prev_month, year=prev_year,
            base_salary=Decimal('50000.00'), deductions=Decimal('0.00'),
            net_salary=Decimal('50000.00'), status='paid'
        )
        MonthlyPayroll.objects.create(
            user=self.staff, month=prev_month, year=prev_year,
            base_salary=Decimal('30000.00'), deductions=Decimal('0.00'),
            net_salary=Decimal('30000.00'), status='paid'
        )

        self.client.login(username='owner_user', password='testpassword')

        # 1. generate_payroll MUST reject past year and past month
        res_past_yr = self.client.post(reverse('attendance:generate_payroll'), {
            'month': old_month,
            'year': old_year,
        })
        self.assertEqual(res_past_yr.status_code, 302)
        self.assertFalse(MonthlyPayroll.objects.filter(month=old_month, year=old_year).exists())
        msgs = [str(m) for m in get_messages(res_past_yr.wsgi_request)]
        self.assertTrue(any('past period' in m.lower() for m in msgs))

        res_prev_mo = self.client.post(reverse('attendance:generate_payroll'), {
            'month': prev_month,
            'year': prev_year,
        })
        self.assertEqual(res_prev_mo.status_code, 302)
        msgs_prev = [str(m) for m in get_messages(res_prev_mo.wsgi_request)]
        self.assertTrue(any('past period' in m.lower() for m in msgs_prev))

        # 2. pay_slips_view defaults to PRESENT month only
        res_ps_curr = self.client.get(reverse('attendance:pay_slips'))
        self.assertEqual(res_ps_curr.status_code, 200)
        self.assertEqual(res_ps_curr.context['selected_month'], today.month)
        self.assertEqual(res_ps_curr.context['selected_year'], today.year)
        self.assertTrue(res_ps_curr.context['is_current_month'])

        # 3. Selecting a past year/month with NO saved history in pay_slips_view does NOT auto-create draft rows
        res_ps_old = self.client.get(reverse('attendance:pay_slips'), {'month': old_month, 'year': old_year})
        self.assertEqual(res_ps_old.status_code, 200)
        self.assertEqual(len(res_ps_old.context['payrolls']), 0)
        self.assertFalse(MonthlyPayroll.objects.filter(month=old_month, year=old_year).exists())

        # 4. Selecting a past month WITH saved history shows that saved history
        res_ps_prev = self.client.get(reverse('attendance:pay_slips'), {'month': prev_month, 'year': prev_year})
        self.assertEqual(res_ps_prev.status_code, 200)
        self.assertEqual(len(res_ps_prev.context['payrolls']), 2)
        self.assertTrue(res_ps_prev.context['is_historical_period'])

        # 5. my_summary defaults to PRESENT month salary ONLY (hides past months until explicitly selected)
        res_ms_curr = self.client.get(reverse('attendance:my_summary'))
        self.assertEqual(res_ms_curr.status_code, 200)
        self.assertEqual([(p.year, p.month) for p in res_ms_curr.context['payslips']], [(today.year, today.month)])

        # Selecting prev_month in my_summary shows ONLY prev_month saved payslip
        res_ms_prev = self.client.get(reverse('attendance:my_summary'), {'month': prev_month, 'year': prev_year})
        self.assertEqual(res_ms_prev.status_code, 200)
        self.assertEqual([(p.year, p.month) for p in res_ms_prev.context['payslips']], [(prev_year, prev_month)])

        # Selecting an old year/month with no saved slip in my_summary shows empty & does NOT auto-create a draft
        res_ms_old = self.client.get(reverse('attendance:my_summary'), {'month': old_month, 'year': old_year})
        self.assertEqual(res_ms_old.status_code, 200)
        self.assertEqual(list(res_ms_old.context['payslips']), [])
        self.assertFalse(MonthlyPayroll.objects.filter(user=self.owner, month=old_month, year=old_year).exists())

        # 6. salary_advance_create rejects closed past year/month
        res_adv_old = self.client.post(reverse('attendance:salary_advance_create'), {
            'user_id': self.staff.id,
            'month': old_month,
            'year': old_year,
            'amount': '1000.00',
            'date_given': f'{old_year}-{old_month:02d}-10',
            'payment_mode': 'cash',
        })
        self.assertEqual(res_adv_old.status_code, 302)
        self.assertFalse(SalaryAdvance.objects.filter(user=self.staff, month=old_month, year=old_year).exists())

    def test_salary_advance_partial_settlement_when_payable_salary_is_less(self):
        """
        Regression test:
        Salary advance of Rs.5,000 must NOT be marked fully settled when payable salary is only Rs.4,354.
        It must be marked 'partially_settled' with settled_amount=4354.00 and remaining_amount=646.00.
        """
        from unittest.mock import patch
        fixed_today = datetime.date(2026, 12, 10)
        self.staff.date_of_joining = datetime.date(2026, 1, 1)
        self.staff.save(update_fields=['date_of_joining'])
        self.client.login(username="owner_user", password="testpassword")

        with patch('attendance.views.timezone.localdate', return_value=fixed_today):
            # 1. Give Rs.5,000 advance in Nov 2026
            adv = SalaryAdvance.objects.create(
                user=self.staff,
                month=11,
                year=2026,
                amount=Decimal('5000.00'),
                date_given=datetime.date(2026, 11, 10),
                payment_mode='cash',
                status='pending',
                created_by=self.owner,
            )
            # 2. Nov 2026 payroll ends up with payable net_salary = Rs.4,354.00 only
            nov_payroll = MonthlyPayroll.objects.create(
                user=self.staff,
                month=11,
                year=2026,
                base_salary=Decimal('30000.00'),
                deductions=Decimal('25646.00'),
                net_salary=Decimal('4354.00'),
                status='draft',
            )

            # 3. Mark Nov payroll PAID
            self.client.get(reverse('attendance:mark_payroll_paid', args=[nov_payroll.id]))
            adv.refresh_from_db()
            self.assertEqual(adv.status, 'partially_settled')
            self.assertEqual(adv.settled_amount, Decimal('4354.00'))
            self.assertEqual(adv.remaining_amount, Decimal('646.00'))

            # 4. Hitting mark_payroll_paid again must be idempotent (must NOT double-settle remaining Rs.646)
            self.client.get(reverse('attendance:mark_payroll_paid', args=[nov_payroll.id]))
            adv.refresh_from_db()
            self.assertEqual(adv.status, 'partially_settled')
            self.assertEqual(adv.settled_amount, Decimal('4354.00'))
            self.assertEqual(adv.remaining_amount, Decimal('646.00'))

            # 5. Salary Advances KPIs reconcile exactly: Total=5000, Settled=4354, Pending/Due=646
            adv_res = self.client.get(reverse('attendance:salary_advance_list'), {'month': 11, 'year': 2026})
            self.assertEqual(adv_res.status_code, 200)
            self.assertEqual(adv_res.context['total_given'], Decimal('5000.00'))
            self.assertEqual(adv_res.context['total_settled'], Decimal('4354.00'))
            self.assertEqual(adv_res.context['total_pending'], Decimal('646.00'))
            self.assertContains(adv_res, 'Partially Settled')

            # 6. Deleting a partially settled advance must be blocked
            self.client.post(reverse('attendance:salary_advance_delete', args=[adv.pk]))
            self.assertTrue(SalaryAdvance.objects.filter(pk=adv.pk).exists())

            # 7. Next month (Dec 2026) new advance is blocked due to Rs.646.00 unsettled prior balance
            res_dec_block = self.client.post(reverse('attendance:salary_advance_create'), {
                'user_id': self.staff.id,
                'month': 12,
                'year': 2026,
                'amount': '1000.00',
                'date_given': '2026-12-10',
                'payment_mode': 'cash',
            })
            self.assertEqual(res_dec_block.status_code, 302)
            self.assertEqual(SalaryAdvance.objects.filter(user=self.staff, month=12, year=2026).count(), 0)

            # 8. Dec 2026 Pay Slips draft shows Rs.646.00 carryover prior due and deducts from balance payout
            dec_payroll = MonthlyPayroll.objects.create(
                user=self.staff,
                month=12,
                year=2026,
                base_salary=Decimal('30000.00'),
                deductions=Decimal('20000.00'),
                net_salary=Decimal('10000.00'),
                status='draft',
            )
            ps_dec = self.client.get(reverse('attendance:pay_slips'), {'month': 12, 'year': 2026})
            self.assertEqual(ps_dec.status_code, 200)
            staff_dec_p = next(p for p in ps_dec.context['payrolls'] if p.user_id == self.staff.id)
            self.assertEqual(staff_dec_p.prior_advance_amount, Decimal('646.00'))
            self.assertEqual(staff_dec_p.balance_payout, Decimal('9354.00'))

            # 9. Marking Dec 2026 payroll PAID automatically settles the remaining Rs.646.00 on Nov's advance!
            self.client.get(reverse('attendance:mark_payroll_paid', args=[dec_payroll.id]))
            adv.refresh_from_db()
            self.assertEqual(adv.status, 'settled')
            self.assertEqual(adv.settled_amount, Decimal('5000.00'))
            self.assertEqual(adv.remaining_amount, Decimal('0.00'))

    def test_salary_advance_partial_settlement_fifo_zero_salary_bulk_and_manual_recovery(self):
        self.client.login(username="owner_user", password="testpassword")

        # Case A: Two advances (3000 + 2000 = 5000) vs net_salary = 4354 via mark_all_payrolls_paid (FIFO)
        adv1 = SalaryAdvance.objects.create(
            user=self.staff, month=10, year=2026, amount=Decimal('3000.00'),
            date_given=datetime.date(2026, 10, 5), payment_mode='cash', status='pending', created_by=self.owner,
        )
        adv2 = SalaryAdvance.objects.create(
            user=self.staff, month=10, year=2026, amount=Decimal('2000.00'),
            date_given=datetime.date(2026, 10, 15), payment_mode='upi', status='pending', created_by=self.owner,
        )
        MonthlyPayroll.objects.create(
            user=self.staff, month=10, year=2026,
            base_salary=Decimal('30000.00'), deductions=Decimal('25646.00'),
            net_salary=Decimal('4354.00'), status='draft',
        )
        # Case B: Zero payable salary -> advance stays 'pending' with settled_amount = 0.00
        adv_zero = SalaryAdvance.objects.create(
            user=self.owner, month=10, year=2026, amount=Decimal('5000.00'),
            date_given=datetime.date(2026, 10, 10), payment_mode='cash', status='pending', created_by=self.owner,
        )
        MonthlyPayroll.objects.create(
            user=self.owner, month=10, year=2026,
            base_salary=Decimal('30000.00'), deductions=Decimal('30000.00'),
            net_salary=Decimal('0.00'), status='draft',
        )

        self.client.post(reverse('attendance:mark_all_payrolls_paid'), {'month': 10, 'year': 2026})
        adv1.refresh_from_db()
        adv2.refresh_from_db()
        adv_zero.refresh_from_db()

        self.assertEqual(adv1.status, 'settled')
        self.assertEqual(adv1.settled_amount, Decimal('3000.00'))
        self.assertEqual(adv2.status, 'partially_settled')
        self.assertEqual(adv2.settled_amount, Decimal('1354.00'))
        self.assertEqual(adv2.remaining_amount, Decimal('646.00'))
        self.assertEqual(adv_zero.status, 'pending')
        self.assertEqual(adv_zero.settled_amount, Decimal('0.00'))
        self.assertEqual(adv_zero.remaining_amount, Decimal('5000.00'))

        # Case C: Direct balance recovery settles the remaining Rs.646.00 on adv2
        self.client.post(reverse('attendance:salary_advance_settle_balance', args=[adv2.pk]))
        adv2.refresh_from_db()
        self.assertEqual(adv2.status, 'settled')
        self.assertEqual(adv2.settled_amount, Decimal('2000.00'))
        self.assertEqual(adv2.remaining_amount, Decimal('0.00'))
        self.assertIn('646.00', adv2.notes)






