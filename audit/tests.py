import json
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from core.models import Branch
from users.models import CustomRole
from audit.models import ActivityLog

User = get_user_model()


class AdminActivityLogTestCase(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(name="Main Store", code=30001, invoice_prefix="MS")
        self.admin_user = User.objects.create_user(
            username="sysadmin_audit",
            password="password123",
            role="owner",
            is_staff=True,
            first_name="Main",
            last_name="Admin",
            active_branch=self.branch,
        )
        self.rm_user = User.objects.create_user(
            username="rm_audit",
            password="password123",
            role="regional_manager",
            first_name="Raju",
            last_name="RM",
            active_branch=self.branch,
        )
        self.custom_owner_role = CustomRole.objects.create(
            name="Executive Custom",
            code="executive_custom",
            dashboard_access="owner",
            has_pos_access=True,
            has_attendance_access=True,
            has_all_branches_access=True,
            has_product_rights=True,
            has_bill_edit_rights=True,
        )
        self.custom_owner_user = User.objects.create_user(
            username="exec_custom_user",
            password="password123",
            role=self.custom_owner_role.code,
            active_branch=self.branch,
        )
        self.manager_user = User.objects.create_user(
            username="mgr_audit",
            password="password123",
            role="manager",
            active_branch=self.branch,
        )
        self.staff_user = User.objects.create_user(
            username="staff_audit",
            password="password123",
            role="sales_staff",
            active_branch=self.branch,
        )

    def test_activity_log_page_and_csv_strictly_system_admin_only(self):
        log_url = reverse("audit_activity_log")
        csv_url = reverse("audit_activity_log_export")

        # Non-system-admin users must be blocked (including Regional Manager & CustomRole with owner dashboard)
        for user in [self.rm_user, self.custom_owner_user, self.manager_user, self.staff_user]:
            self.client.force_login(user)
            res = self.client.get(log_url)
            self.assertRedirects(res, reverse("portal_choice"))
            csv_res = self.client.get(csv_url)
            self.assertEqual(csv_res.status_code, 403)

        # System Admin can access both the page and CSV export
        self.client.force_login(self.admin_user)
        res = self.client.get(log_url)
        self.assertEqual(res.status_code, 200)
        csv_res = self.client.get(csv_url)
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("text/csv", csv_res["Content-Type"])

    def test_person_added_and_edited_captured_and_filterable_date_and_person_wise(self):
        # 1. Regional Manager adds a new staff person
        self.client.force_login(self.rm_user)
        add_res = self.client.post(
            reverse("staff_create"),
            {
                "username": "new_hire_audit",
                "first_name": "Kiran",
                "last_name": "Kumar",
                "role": "manager",
                "mobile_number": "9876501234",
                "branches": [self.branch.id],
                "is_active": "on",
                "has_pos_access": "on",
                "has_attendance_access": "on",
            },
        )
        self.assertEqual(add_res.status_code, 302)
        new_user = User.objects.get(username="new_hire_audit")

        create_log = ActivityLog.objects.filter(
            actor=self.rm_user, category="staff", action="create", target_id=str(new_user.id)
        ).first()
        self.assertIsNotNone(create_log)
        self.assertIn("new_hire_audit", create_log.target_name)

        # 2. System Admin toggles Edit Rights (Bill & Product) for that manager
        self.client.force_login(self.admin_user)
        toggle_res = self.client.post(
            reverse("toggle_bill_edit_rights", args=[new_user.id]),
            data=json.dumps({"has_bill_edit_rights": True, "sync_product_rights": True}),
            content_type="application/json",
        )
        self.assertEqual(toggle_res.status_code, 200)

        toggle_log = ActivityLog.objects.filter(
            actor=self.admin_user, category="staff", action="toggle", target_id=str(new_user.id)
        ).first()
        self.assertIsNotNone(toggle_log)
        self.assertEqual(toggle_log.changes.get("Bill Edit Rights"), {"old": "OFF", "new": "ON"})
        self.assertEqual(toggle_log.changes.get("Product Rights"), {"old": "OFF", "new": "ON"})

        # 3. Filter Activity Log page person-wise (Raju RM only) & date-wise (today)
        today_str = timezone.localdate().strftime("%Y-%m-%d")
        res_rm = self.client.get(
            reverse("audit_activity_log"),
            {"person": str(self.rm_user.id), "from_date": today_str, "to_date": today_str},
        )
        self.assertEqual(res_rm.status_code, 200)
        self.assertContains(res_rm, "new_hire_audit")
        self.assertEqual(res_rm.context["total_logs"], ActivityLog.objects.filter(actor=self.rm_user).count())

        # 4. CSV export contains actor & exact Old -> New details
        csv_res = self.client.get(
            reverse("audit_activity_log_export"),
            {"person": str(self.admin_user.id), "from_date": today_str, "to_date": today_str},
        )
        self.assertEqual(csv_res.status_code, 200)
        csv_text = csv_res.content.decode("utf-8")
        self.assertIn("sysadmin_audit", csv_text)
        self.assertIn("Bill Edit Rights: OFF -> ON", csv_text)
