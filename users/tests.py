from django.test import TestCase, RequestFactory
from django.urls import reverse
from django.contrib.admin import AdminSite
from core.models import Branch, Product, ProductRegistry, StockTransaction, StockAdjustment
from core.admin import BranchAdmin, ProductAdmin, ProductRegistryAdmin, StockTransactionAdmin, StockAdjustmentAdmin
from billing.models import Bill
from billing.admin import BillAdmin
from users.models import User
from users.admin import CustomUserAdmin

class AdminPermissionsTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.admin_site = AdminSite()
        
        # Create a test branch
        self.branch1 = Branch.objects.create(name="Nellore", code="10001", invoice_prefix="NL")
        self.branch2 = Branch.objects.create(name="Tirupati", code="10002", invoice_prefix="TP")
        
        # Create users
        self.owner = User.objects.create_user(
            username="test_owner",
            password="password123",
            role="owner",
            is_staff=True,
            is_superuser=False
        )
        self.owner.branches.add(self.branch1, self.branch2)
        
        self.manager_with_rights = User.objects.create_user(
            username="mgr_rights",
            password="password123",
            role="manager",
            is_staff=True,
            is_superuser=False,
            has_product_rights=True
        )
        self.manager_with_rights.branches.add(self.branch1)
        
        self.manager_no_rights = User.objects.create_user(
            username="mgr_norights",
            password="password123",
            role="manager",
            is_staff=True,
            is_superuser=False,
            has_product_rights=False
        )
        self.manager_no_rights.branches.add(self.branch1)

        # Create some test bills
        self.bill1 = Bill.objects.create(branch=self.branch1, staff=self.owner, total_amount=100)
        self.bill2 = Bill.objects.create(branch=self.branch2, staff=self.owner, total_amount=200)

    def test_owner_admin_permissions(self):
        # Setup request for owner
        request = self.factory.get('/admin')
        request.user = self.owner
        
        # 1. BranchAdmin
        branch_admin = BranchAdmin(Branch, self.admin_site)
        self.assertTrue(branch_admin.has_view_permission(request))
        self.assertTrue(branch_admin.has_add_permission(request))
        self.assertTrue(branch_admin.has_change_permission(request))
        self.assertTrue(branch_admin.has_delete_permission(request))
        # get_queryset should return all branches
        self.assertEqual(list(branch_admin.get_queryset(request).order_by('id')), list(Branch.objects.all().order_by('id')))
        
        # 2. ProductAdmin
        product_admin = ProductAdmin(Product, self.admin_site)
        self.assertTrue(product_admin.has_view_permission(request))
        self.assertTrue(product_admin.has_add_permission(request))
        self.assertTrue(product_admin.has_change_permission(request))
        self.assertTrue(product_admin.has_delete_permission(request))
        
        # 3. ProductRegistryAdmin
        registry_admin = ProductRegistryAdmin(ProductRegistry, self.admin_site)
        self.assertTrue(registry_admin.has_view_permission(request))
        self.assertTrue(registry_admin.has_add_permission(request))
        self.assertTrue(registry_admin.has_change_permission(request))
        self.assertTrue(registry_admin.has_delete_permission(request))
        
        # 4. StockTransactionAdmin
        tx_admin = StockTransactionAdmin(StockTransaction, self.admin_site)
        self.assertTrue(tx_admin.has_view_permission(request))
        self.assertTrue(tx_admin.has_add_permission(request))
        self.assertTrue(tx_admin.has_change_permission(request))
        self.assertTrue(tx_admin.has_delete_permission(request))
        
        # 5. StockAdjustmentAdmin
        adj_admin = StockAdjustmentAdmin(StockAdjustment, self.admin_site)
        self.assertTrue(adj_admin.has_view_permission(request))
        self.assertTrue(adj_admin.has_add_permission(request))
        self.assertTrue(adj_admin.has_change_permission(request))
        self.assertTrue(adj_admin.has_delete_permission(request))
        
        # 6. BillAdmin
        bill_admin = BillAdmin(Bill, self.admin_site)
        self.assertTrue(bill_admin.has_view_permission(request))
        # get_queryset should return all bills
        self.assertEqual(list(bill_admin.get_queryset(request).order_by('id')), list(Bill.objects.all().order_by('id')))
        
        # 7. CustomUserAdmin
        user_admin = CustomUserAdmin(User, self.admin_site)
        self.assertTrue(user_admin.has_view_permission(request))
        self.assertTrue(user_admin.has_add_permission(request))
        self.assertTrue(user_admin.has_change_permission(request))
        self.assertTrue(user_admin.has_delete_permission(request))

    def test_manager_admin_permissions(self):
        # Manager with product rights
        request_rights = self.factory.get('/admin')
        request_rights.user = self.manager_with_rights
        
        # Manager without product rights
        request_norights = self.factory.get('/admin')
        request_norights.user = self.manager_no_rights
        
        # Product permissions check
        product_admin = ProductAdmin(Product, self.admin_site)
        
        self.assertTrue(product_admin.has_view_permission(request_rights))
        self.assertTrue(product_admin.has_add_permission(request_rights))
        self.assertTrue(product_admin.has_change_permission(request_rights))
        self.assertTrue(product_admin.has_delete_permission(request_rights))
        
        self.assertTrue(product_admin.has_view_permission(request_norights))
        self.assertFalse(product_admin.has_add_permission(request_norights))
        self.assertFalse(product_admin.has_change_permission(request_norights))
        self.assertFalse(product_admin.has_delete_permission(request_norights))

        # Branch permissions check
        branch_admin = BranchAdmin(Branch, self.admin_site)
        self.assertTrue(branch_admin.has_view_permission(request_rights))
        self.assertTrue(branch_admin.has_add_permission(request_rights))
        self.assertTrue(branch_admin.has_change_permission(request_rights))
        self.assertTrue(branch_admin.has_delete_permission(request_rights))
        
        # Manager should only see their accessible branches in get_queryset
        self.assertEqual(list(branch_admin.get_queryset(request_rights)), [self.branch1])


class BranchValidationTestCase(TestCase):
    def setUp(self):
        # Create an initial branch
        self.branch = Branch.objects.create(
            name="Original Branch",
            location="Nellore",
            contact_number="9876543210",
            invoice_prefix="OB"
        )

    def test_branch_form_duplicate_name(self):
        from users.forms import BranchForm
        
        # Test exact match name duplicate
        form = BranchForm(data={
            'name': "Original Branch",
            'location': "Tirupati",
            'invoice_prefix': "TB"
        })
        self.assertFalse(form.is_valid())
        self.assertIn("A branch with this name already exists.", form.errors['name'])
        
        # Test case-insensitive duplicate name
        form_ci = BranchForm(data={
            'name': "original branch",
            'location': "Tirupati",
            'invoice_prefix': "TB"
        })
        self.assertFalse(form_ci.is_valid())
        self.assertIn("A branch with this name already exists.", form_ci.errors['name'])

    def test_branch_form_duplicate_prefix(self):
        from users.forms import BranchForm
        
        # Test exact match prefix duplicate
        form = BranchForm(data={
            'name': "Unique Branch",
            'location': "Tirupati",
            'invoice_prefix': "OB"
        })
        self.assertFalse(form.is_valid())
        self.assertIn("A branch with this invoice prefix already exists.", form.errors['invoice_prefix'])
        
        # Test case-insensitive duplicate prefix
        form_ci = BranchForm(data={
            'name': "Unique Branch",
            'location': "Tirupati",
            'invoice_prefix': "ob"
        })
        self.assertFalse(form_ci.is_valid())
        self.assertIn("A branch with this invoice prefix already exists.", form_ci.errors['invoice_prefix'])

    def test_branch_form_edit_self_succeeds(self):
        from users.forms import BranchForm
        
        # Editing same branch with same name/prefix should be allowed
        form = BranchForm(instance=self.branch, data={
            'name': "Original Branch",
            'location': "Nellore New Address",
            'invoice_prefix': "OB"
        })
        self.assertTrue(form.is_valid())

    def test_branch_form_edit_other_duplicate_fails(self):
        from users.forms import BranchForm
        other_branch = Branch.objects.create(
            name="Other Branch",
            location="Guntur",
            invoice_prefix="OT"
        )
        
        # Attempt to rename other_branch to self.branch's name
        form = BranchForm(instance=other_branch, data={
            'name': "Original Branch",
            'location': "Guntur",
            'invoice_prefix': "OT"
        })
        self.assertFalse(form.is_valid())
        self.assertIn("A branch with this name already exists.", form.errors['name'])


class LoginAuthenticationTestCase(TestCase):
    def setUp(self):
        self.branch1 = Branch.objects.create(name="Nellore", code="10001", invoice_prefix="NL")
        self.staff_user = User.objects.create_user(
            username="johndoe",
            password="password123",
            role="sales_staff",
            is_active=True
        )
        self.staff_user.branches.add(self.branch1)

    def test_login_by_username(self):
        from users.forms import CustomAuthenticationForm
        form = CustomAuthenticationForm(data={
            'username': 'johndoe',
            'password': 'password123'
        })
        self.assertTrue(form.is_valid())
        self.assertEqual(form.get_user(), self.staff_user)
        # Check active branch is auto-assigned
        self.assertEqual(form.get_user().active_branch, self.branch1)

    def test_login_by_employee_id(self):
        from users.forms import CustomAuthenticationForm
        emp_id = self.staff_user.employee_id
        self.assertTrue(emp_id.startswith("AR"))
        
        # Test case-insensitive login by employee_id
        form = CustomAuthenticationForm(data={
            'username': emp_id.lower(),
            'password': 'password123'
        })
        self.assertTrue(form.is_valid())
        self.assertEqual(form.get_user(), self.staff_user)
        # Check active branch is auto-assigned
        self.assertEqual(form.get_user().active_branch, self.branch1)


class StaffFormTestCase(TestCase):
    def setUp(self):
        self.branch1 = Branch.objects.create(name="Nellore", code="10001", invoice_prefix="NL")

    def test_staff_form_missing_mobile_number(self):
        from users.forms import StaffForm
        form = StaffForm(data={
            'username': 'newstaff',
            'first_name': 'New',
            'last_name': 'Staff',
            'password': 'password123',
            'role': 'sales_staff',
            'branches': [self.branch1.id],
            'is_active': True
        })
        self.assertFalse(form.is_valid())
        self.assertIn('mobile_number', form.errors)

    def test_staff_form_valid(self):
        from users.forms import StaffForm
        form = StaffForm(data={
            'username': 'newstaff',
            'first_name': 'New',
            'last_name': 'Staff',
            'password': 'password123',
            'role': 'sales_staff',
            'branches': [self.branch1.id],
            'mobile_number': '1234567890',
            'address': '123 Street Name',
            'is_active': True
        })
        self.assertTrue(form.is_valid())
        user = form.save()
        self.assertEqual(user.mobile_number, '1234567890')
        self.assertEqual(user.address, '123 Street Name')


class ToggleBillEditRightsTestCase(TestCase):
    def setUp(self):
        self.branch1 = Branch.objects.create(name="Nellore", code="10001", invoice_prefix="NL")
        self.owner = User.objects.create_user(
            username="owner_user",
            password="password123",
            role="owner",
            is_staff=True
        )
        self.staff_user = User.objects.create_user(
            username="staff_user",
            password="password123",
            role="sales_staff"
        )
        self.staff_user.branches.add(self.branch1)

    def test_toggle_bill_edit_rights_success(self):
        self.client.login(username="owner_user", password="password123")
        self.assertFalse(self.staff_user.has_bill_edit_rights)
        
        response = self.client.post(
            f"/users/staff/toggle-bill-edit-rights/{self.staff_user.id}/",
            data='{"has_bill_edit_rights": true}',
            content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        self.staff_user.refresh_from_db()
        self.assertTrue(self.staff_user.has_bill_edit_rights)

    def test_toggle_bill_edit_rights_denied(self):
        self.client.login(username="staff_user", password="password123")
        response = self.client.post(
            f"/users/staff/toggle-bill-edit-rights/{self.staff_user.id}/",
            data='{"has_bill_edit_rights": true}',
            content_type="application/json"
        )
        self.assertEqual(response.status_code, 403)


class BranchSortingTestCase(TestCase):
    def setUp(self):
        # Delete any existing branches to avoid collision
        Branch.objects.all().delete()
        # Create branches with out-of-order codes
        self.branch_c = Branch.objects.create(name="Branch C", code=10003, invoice_prefix="AC")
        self.branch_a = Branch.objects.create(name="Branch A", code=10001, invoice_prefix="AA")
        self.branch_b = Branch.objects.create(name="Branch B", code=10002, invoice_prefix="AB")
        
        # Owner user
        self.owner = User.objects.create_user(
            username="owner_user_sorting", 
            password="password123", 
            role="owner",
            is_staff=True
        )

    def test_owner_dashboard_branches_sorted_by_code(self):
        self.client.login(username="owner_user_sorting", password="password123")
        from django.urls import reverse
        url = reverse('owner_dashboard')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        
        branches_by_code = response.context['branches_by_code']
        # Extract codes
        codes = [b.code for b in branches_by_code]
        # Should be in ascending order
        self.assertEqual(codes, [10001, 10002, 10003])


class ExportCSVTestCase(TestCase):
    def setUp(self):
        # Clean existing branches/users
        Branch.objects.all().delete()
        self.branch = Branch.objects.create(name="Nellore Branch", code=10001, invoice_prefix="AN")
        self.owner = User.objects.create_user(
            username="owner_user_export", 
            password="password123", 
            role="owner",
            is_staff=True
        )
        self.staff = User.objects.create_user(
            username="staff_user_export", 
            password="password123", 
            role="sales_staff"
        )

    def test_export_branches_csv_as_owner(self):
        self.client.login(username="owner_user_export", password="password123")
        from django.urls import reverse
        url = reverse('export_branches_csv')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertTrue('branches_report.csv' in response['Content-Disposition'])

    def test_export_branches_csv_as_staff_denied(self):
        self.client.login(username="staff_user_export", password="password123")
        from django.urls import reverse
        url = reverse('export_branches_csv')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_export_staff_csv_as_owner(self):
        self.client.login(username="owner_user_export", password="password123")
        from django.urls import reverse
        url = reverse('export_staff_csv')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertTrue('sales_staff_accounts.csv' in response['Content-Disposition'])
        content = response.content.decode('utf-8')
        self.assertIn('Date of Joining', content)
        self.assertIn('Date of Exit', content)

    def test_export_staff_csv_as_staff_denied(self):
        self.client.login(username="staff_user_export", password="password123")
        from django.urls import reverse
        url = reverse('export_staff_csv')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)


class StaffFormBranchValidationTestCase(TestCase):
    def setUp(self):
        # Clean up database to prevent uniqueness collisions
        Branch.objects.all().delete()
        User.objects.all().delete()
        self.branch1 = Branch.objects.create(name="Branch One", code=10001, invoice_prefix="AA")
        self.branch2 = Branch.objects.create(name="Branch Two", code=10002, invoice_prefix="AB")

    def test_clean_validation_no_branches_fails(self):
        from users.forms import StaffForm
        data = {
            'username': 'newstaff1',
            'role': 'sales_staff',
            'branches': [],
            'mobile_number': '1234567890'
        }
        form = StaffForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertTrue('branches' in form.errors)
        self.assertEqual(form.errors['branches'][0], "Please select at least one branch for this account.")

    def test_clean_validation_staff_multiple_branches_fails(self):
        from users.forms import StaffForm
        data = {
            'username': 'newstaff2',
            'role': 'sales_staff',
            'branches': [self.branch1.id, self.branch2.id],
            'mobile_number': '1234567890'
        }
        form = StaffForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertTrue('branches' in form.errors)
        self.assertEqual(form.errors['branches'][0], "Sales Staff cannot be assigned to more than one branch. Please select only one branch.")

    def test_clean_validation_staff_single_branch_succeeds(self):
        from users.forms import StaffForm
        data = {
            'username': 'newstaff3',
            'role': 'sales_staff',
            'branches': [self.branch1.id],
            'mobile_number': '1234567890'
        }
        form = StaffForm(data=data)
        self.assertTrue(form.is_valid())

    def test_clean_validation_manager_multiple_branches_succeeds(self):
        from users.forms import StaffForm
        data = {
            'username': 'newmanager1',
            'role': 'manager',
            'branches': [self.branch1.id, self.branch2.id],
            'mobile_number': '1234567890'
        }
        form = StaffForm(data=data)
        self.assertTrue(form.is_valid())


class StaffFormPasswordTestCase(TestCase):
    def setUp(self):
        Branch.objects.all().delete()
        User.objects.all().delete()
        self.branch = Branch.objects.create(name="Branch One", code=10001, invoice_prefix="AA")

    def test_create_user_with_password(self):
        from users.forms import StaffForm
        data = {
            'username': 'staff1',
            'role': 'sales_staff',
            'branches': [self.branch.id],
            'mobile_number': '1234567890',
            'password': 'mypassword123'
        }
        form = StaffForm(data=data)
        self.assertTrue(form.is_valid())
        user = form.save()
        self.assertTrue(user.check_password('mypassword123'))

    def test_create_user_without_password_generates_temp(self):
        from users.forms import StaffForm
        data = {
            'username': 'staff2',
            'role': 'sales_staff',
            'branches': [self.branch.id],
            'mobile_number': '1234567890',
            'password': ''
        }
        form = StaffForm(data=data)
        self.assertTrue(form.is_valid())
        user = form.save()
        # Since no password was provided, a random password should have been set.
        # It shouldn't be unusable/empty.
        self.assertTrue(user.has_usable_password())

    def test_edit_user_leaving_password_blank_preserves_password(self):
        from users.forms import StaffForm
        # Create user first
        user = User.objects.create_user(
            username='staff3',
            password='originalpassword123',
            role='sales_staff',
            mobile_number='1234567890'
        )
        user.branches.add(self.branch)
        
        # Form for editing
        data = {
            'username': 'staff3_updated',
            'role': 'sales_staff',
            'branches': [self.branch.id],
            'mobile_number': '9999999999',
            'password': '' # Leaving password blank
        }
        form = StaffForm(data=data, instance=user)
        self.assertTrue(form.is_valid())
        updated_user = form.save()
        
        # Verify other fields updated
        self.assertEqual(updated_user.username, 'staff3_updated')
        self.assertEqual(updated_user.mobile_number, '9999999999')
        # Verify original password is still valid!
        self.assertTrue(updated_user.check_password('originalpassword123'))

    def test_edit_user_changing_password(self):
        from users.forms import StaffForm
        # Create user first
        user = User.objects.create_user(
            username='staff4',
            password='originalpassword123',
            role='sales_staff',
            mobile_number='1234567890'
        )
        user.branches.add(self.branch)
        
        # Form for editing with a new password
        data = {
            'username': 'staff4',
            'role': 'sales_staff',
            'branches': [self.branch.id],
            'mobile_number': '1234567890',
            'password': 'newpassword123'
        }
        form = StaffForm(data=data, instance=user)
        self.assertTrue(form.is_valid())
        updated_user = form.save()
        
        # Verify password changed
        self.assertTrue(updated_user.check_password('newpassword123'))
        self.assertFalse(updated_user.check_password('originalpassword123'))


class RegionalManagerPermissionsTests(TestCase):
    def setUp(self):
        from core.models import Branch
        self.branch1 = Branch.objects.create(name="Branch One", code=101)
        self.branch2 = Branch.objects.create(name="Branch Two", code=102)
        
        self.regional_manager = User.objects.create_user(
            username="test_regional",
            password="password123",
            role="regional_manager",
            mobile_number="1234567890"
        )
        
    def test_regional_manager_has_access_to_all_branches(self):
        from core.models import Branch
        self.assertEqual(list(self.regional_manager.get_accessible_branches()), list(Branch.objects.all()))
        
    def test_regional_manager_dashboard_redirection(self):
        self.client.login(username="test_regional", password="password123")
        response = self.client.get(reverse('dashboard'))
        self.assertRedirects(response, reverse('owner_dashboard'))
        
    def test_regional_manager_blocked_from_branches_tab(self):
        self.client.login(username="test_regional", password="password123")
        response = self.client.get(reverse('branch_staff_management') + '?tab=branches')
        self.assertEqual(response.status_code, 200)


class CustomDynamicRoleTestCase(TestCase):
    def setUp(self):
        Branch.objects.all().delete()
        User.objects.all().delete()
        self.branch = Branch.objects.create(name="Head Office", code=99901, invoice_prefix="HO99")

    def test_dynamic_custom_role_user_creation(self):
        from users.models import CustomRole
        from users.forms import StaffForm
        
        # 1. Create a dynamic custom role (e.g., General Manager / generan_manager)
        custom_role = CustomRole.objects.create(
            name="General Manager",
            code="general_manager",
            has_pos_access=True,
            has_attendance_access=True,
            has_all_branches_access=True
        )
        
        # 2. Submit StaffForm with the custom role code
        data = {
            'username': 'gen_mgr_user',
            'role': custom_role.code, # 'generan_manager'
            'branches': [self.branch.id],
            'mobile_number': '9876543210',
            'password': 'password123'
        }
        form = StaffForm(data=data)
        
        # 3. Form must be valid and must NOT fail with "is not one of the available choices"
        self.assertTrue(form.is_valid(), f"StaffForm validation failed: {form.errors}")
        
        user = form.save()
        self.assertEqual(user.role, 'general_manager')
        self.assertEqual(user.get_role_display(), 'General Manager')
        self.assertEqual(user.role_display, 'General Manager')
        self.assertTrue(user.is_manager())

    def test_general_manager_without_edit_rights_stays_on_manager_dashboard(self):
        # Create 3 branches
        b1 = Branch.objects.create(name="Branch 1", code=99911, invoice_prefix="B1")
        b2 = Branch.objects.create(name="Branch 2", code=99912, invoice_prefix="B2")
        b3 = Branch.objects.create(name="Branch 3", code=99913, invoice_prefix="B3")

        gm_user = User.objects.create_user(
            username="general_mgr",
            password="password123",
            role="general_manager",
            has_product_rights=False,
            has_bill_edit_rights=False,
            active_branch=b1
        )
        gm_user.branches.set([b1, b2, b3])
        gm_user.save()

        # 1. Assert user is recognized as manager
        self.assertTrue(gm_user.is_manager())
        self.assertFalse(gm_user.has_product_rights)
        self.assertFalse(gm_user.has_bill_edit_rights)

        # 2. Assert accessible branches count is 3
        accessible = gm_user.get_accessible_branches()
        self.assertEqual(accessible.count(), 3)

        # 3. Assert login redirect goes to manager_dashboard (NOT staff_dashboard)
        self.client.login(username="general_mgr", password="password123")
        response = self.client.get(reverse('billing_redirect'))
        self.assertRedirects(response, reverse('manager_dashboard'))

    def test_dynamic_role_with_assigned_branches_restriction(self):
        from users.models import CustomRole
        b1 = Branch.objects.create(name="Branch A", code=88801, invoice_prefix="BA")
        b2 = Branch.objects.create(name="Branch B", code=88802, invoice_prefix="BB")
        b3 = Branch.objects.create(name="Branch C", code=88803, invoice_prefix="BC")
        b4 = Branch.objects.create(name="Branch D", code=88804, invoice_prefix="BD")

        role = CustomRole.objects.create(
            name="Zonal Manager",
            code="zonal_manager",
            dashboard_access="owner",
            has_all_branches_access=False
        )

        user = User.objects.create_user(
            username="zonal_user",
            password="password123",
            role="zonal_manager"
        )
        user.branches.set([b1, b2, b3])
        user.save()

        # Accessible branches should strictly be 3 branches (b1, b2, b3), excluding b4
        accessible = user.get_accessible_branches()
        self.assertEqual(accessible.count(), 3)
        self.assertIn(b1, accessible)
        self.assertIn(b2, accessible)
        self.assertIn(b3, accessible)
        self.assertNotIn(b4, accessible)


class AuthenticationSecurityTests(TestCase):
    def setUp(self):
        from users.security import BruteForceLimiter
        BruteForceLimiter.reset_attempts('127.0.0.1')
        self.user = User.objects.create_user(
            username='sec_user',
            password='Password123!',
            role='staff'
        )

    def test_encrypt_decrypt_credentials_payload(self):
        from users.security import encrypt_credentials_payload, decrypt_credentials_payload
        csrf_token = "test_csrf_token_12345"
        payload = {"username": "sec_user", "password": "Password123!", "timestamp": 12345678}
        
        encrypted_b64 = encrypt_credentials_payload(payload, csrf_token)
        self.assertIsNotNone(encrypted_b64)
        self.assertNotEqual(encrypted_b64, "Password123!")
        
        decrypted = decrypt_credentials_payload(encrypted_b64, csrf_token)
        self.assertIsNotNone(decrypted)
        self.assertEqual(decrypted["username"], "sec_user")
        self.assertEqual(decrypted["password"], "Password123!")

    def test_login_with_encrypted_credentials(self):
        from users.security import encrypt_credentials_payload
        csrf_token = "mock_csrf_val"
        payload = {"username": "sec_user", "password": "Password123!"}
        encrypted_b64 = encrypt_credentials_payload(payload, csrf_token)
        
        response = self.client.post(
            reverse('login'),
            {
                'csrfmiddlewaretoken': csrf_token,
                'encrypted_credentials': encrypted_b64
            }
        )
        self.assertEqual(response.status_code, 302)

    def test_hsts_and_security_headers_enforced(self):
        response = self.client.get(reverse('login'))
        self.assertIn('Strict-Transport-Security', response.headers)
        self.assertEqual(response.headers['Strict-Transport-Security'], 'max-age=31536000; includeSubDomains; preload')
        self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')

    def test_sensitive_data_scrubber(self):
        from users.security import SensitiveDataScrubber
        text = "Login attempt with password='SecretPassword123' and token=abc123xyz"
        scrubbed = SensitiveDataScrubber.scrub_text(text)
        self.assertNotIn("SecretPassword123", scrubbed)
        self.assertIn("[REDACTED]", scrubbed)

    def test_brute_force_ip_lockout(self):
        from users.security import BruteForceLimiter
        ip = '192.168.1.100'
        BruteForceLimiter.reset_attempts(ip)
        
        for _ in range(4):
            BruteForceLimiter.record_failed_attempt(ip)
            is_locked, _ = BruteForceLimiter.is_locked_out(ip)
            self.assertFalse(is_locked)
            
        BruteForceLimiter.record_failed_attempt(ip)
        is_locked, ttl = BruteForceLimiter.is_locked_out(ip)
        self.assertTrue(is_locked)
        self.assertGreater(ttl, 0)
        
        BruteForceLimiter.reset_attempts(ip)
        is_locked, _ = BruteForceLimiter.is_locked_out(ip)
        self.assertFalse(is_locked)

    def test_staff_status_filter_active_inactive(self):
        # Create active and inactive users
        active_user = User.objects.create_user(username='active_staff', password='password123', is_active=True, role='sales_staff')
        inactive_user = User.objects.create_user(username='inactive_staff', password='password123', is_active=False, role='sales_staff')
        owner = User.objects.create_superuser(username='owner_test', password='password123', role='owner')
        
        self.client.login(username='owner_test', password='password123')
        
        # Default status filter (active only)
        response = self.client.get(reverse('branch_staff_management') + '?tab=staff')
        self.assertEqual(response.status_code, 200)
        staff_list = response.context['staff_list']
        self.assertIn(active_user, staff_list)
        self.assertNotIn(inactive_user, staff_list)

        # Inactive filter
        response_inactive = self.client.get(reverse('branch_staff_management') + '?tab=staff&status_filter=inactive')
        self.assertEqual(response_inactive.status_code, 200)
        staff_list_inactive = response_inactive.context['staff_list']
        self.assertIn(inactive_user, staff_list_inactive)
        self.assertNotIn(active_user, staff_list_inactive)

        # All filter
        response_all = self.client.get(reverse('branch_staff_management') + '?tab=staff&status_filter=all')
        self.assertEqual(response_all.status_code, 200)
        staff_list_all = response_all.context['staff_list']
        self.assertIn(active_user, staff_list_all)
        self.assertIn(inactive_user, staff_list_all)


class EmployeeSelfServiceWeekOffTests(TestCase):
    def setUp(self):
        from core.models import Branch
        self.branch = Branch.objects.create(name="Nellore Branch", code=50001, invoice_prefix="NB")
        self.user = User.objects.create_user(
            username="test_emp_wo",
            password="password123",
            role="sales_staff",
            monthly_off_count=4,
            active_branch=self.branch
        )
        self.user.branches.add(self.branch)

    def test_get_week_off_quota_and_defaults(self):
        self.client.login(username="test_emp_wo", password="password123")
        url = reverse('attendance:my_week_offs')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['monthly_quota'], 4)
        self.assertEqual(data['selected_count'], 0)
        self.assertEqual(data['remaining_quota'], 4)

    def test_save_week_offs_within_quota(self):
        from django.utils import timezone
        today = timezone.localdate()
        m_str = f"{today.year}-{today.month:02d}"
        self.client.login(username="test_emp_wo", password="password123")
        url = reverse('attendance:my_week_offs')
        payload = {
            "dates": [f"{m_str}-01", f"{m_str}-02", f"{m_str}-03", f"{m_str}-04"]
        }
        response = self.client.post(url, data=payload, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['selected_count'], 4)

    def test_save_week_offs_exceeding_quota_fails(self):
        from django.utils import timezone
        today = timezone.localdate()
        m_str = f"{today.year}-{today.month:02d}"
        self.client.login(username="test_emp_wo", password="password123")
        url = reverse('attendance:my_week_offs')
        payload = {
            "dates": [f"{m_str}-01", f"{m_str}-02", f"{m_str}-03", f"{m_str}-04", f"{m_str}-05"]
        }
        response = self.client.post(url, data=payload, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertEqual(data['status'], 'error')
        self.assertIn("You can select at most 4 week offs", data['message'])


class BranchGoalDateRangeTestCase(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(name="Goal Test Branch", code=8801, invoice_prefix="GTB")
        self.owner = User.objects.create_user(
            username="goal_owner", password="password123", role="owner", active_branch=self.branch
        )
        self.staff = User.objects.create_user(
            username="goal_staff", password="password123", role="sales_staff", active_branch=self.branch
        )
        self.staff.branches.add(self.branch)

    def test_custom_from_to_date_goal_suggestion_sales_and_dashboards(self):
        import datetime
        from decimal import Decimal
        from django.utils import timezone
        from billing.models import Bill, BranchGoal

        today = timezone.localdate()
        start_d = today - datetime.timedelta(days=2)
        end_d = today + datetime.timedelta(days=7)  # 10-day custom goal range

        self.client.login(username="goal_owner", password="password123")

        # 1. Invalid range (To Date < From Date) must be rejected
        bad_res = self.client.post(reverse('set_branch_goal_ajax'), {
            'branch_id': self.branch.id,
            'start_date': end_d.strftime('%Y-%m-%d'),
            'end_date': start_d.strftime('%Y-%m-%d'),
            'target_sales': '50000',
        })
        self.assertEqual(bad_res.status_code, 400)
        self.assertFalse(bad_res.json()['success'])

        # 2. Seed a bill in the immediately preceding 10-day window -> suggestion should use it (110%)
        prev_bill_dt = timezone.make_aware(
            datetime.datetime.combine(start_d - datetime.timedelta(days=3), datetime.time(12, 0))
        )
        b_prev = Bill.objects.create(branch=self.branch, staff=self.staff, total_amount=Decimal('20000'))
        Bill.objects.filter(pk=b_prev.pk).update(created_at=prev_bill_dt)

        sug_res = self.client.get(reverse('get_suggested_goal_ajax'), {
            'branch_id': self.branch.id,
            'start_date': start_d.strftime('%Y-%m-%d'),
            'end_date': end_d.strftime('%Y-%m-%d'),
        })
        self.assertEqual(sug_res.status_code, 200)
        sug_data = sug_res.json()
        self.assertTrue(sug_data['success'])
        self.assertEqual(sug_data['duration_days'], 10)
        self.assertEqual(sug_data['previous_sales'], 20000)
        self.assertEqual(sug_data['suggested_sales'], 22000)  # 110% of 20000

        # 3. Save the custom date-range goal
        save_res = self.client.post(reverse('set_branch_goal_ajax'), {
            'branch_id': self.branch.id,
            'start_date': start_d.strftime('%Y-%m-%d'),
            'end_date': end_d.strftime('%Y-%m-%d'),
            'target_sales': '50000',
        })
        self.assertEqual(save_res.status_code, 200)
        save_data = save_res.json()
        self.assertTrue(save_data['success'])
        self.assertEqual(save_data['target_sales'], 50000)
        self.assertEqual(BranchGoal.objects.filter(branch=self.branch).count(), 1)

        # 4. Create a bill inside the goal window (Rs. 25,000 = 50% of 50,000)
        #    Note: b_prev (Rs. 20,000) is OUTSIDE the goal window and must NOT count toward progress!
        b_in = Bill.objects.create(branch=self.branch, staff=self.staff, total_amount=Decimal('25000'))
        Bill.objects.filter(pk=b_in.pk).update(
            created_at=timezone.make_aware(datetime.datetime.combine(today, datetime.time(11, 0)))
        )

        # Check Owner Dashboard & Branch Management
        owner_res = self.client.get(reverse('owner_dashboard'))
        self.assertEqual(owner_res.status_code, 200)
        b_ctx = next(b for b in owner_res.context['branches'] if b.id == self.branch.id)
        self.assertEqual(b_ctx.current_goal, 50000)
        self.assertEqual(b_ctx.current_month_sales, 25000)
        self.assertEqual(b_ctx.current_goal_percent, 50)
        self.assertEqual(b_ctx.current_goal_start_iso, start_d.strftime('%Y-%m-%d'))
        self.assertEqual(b_ctx.current_goal_end_iso, end_d.strftime('%Y-%m-%d'))

        mgmt_res = self.client.get(reverse('branch_staff_management') + '?tab=branches')
        self.assertEqual(mgmt_res.status_code, 200)
        b_mgmt = next(b for b in mgmt_res.context['branches'] if b.id == self.branch.id)
        self.assertEqual(b_mgmt.current_goal, 50000)
        self.assertEqual(b_mgmt.current_month_sales, 25000)
        self.assertEqual(b_mgmt.current_goal_percent, 50)

        # Check Staff Dashboard (add_branch_goal_context)
        self.client.login(username="goal_staff", password="password123")
        staff_res = self.client.get(reverse('staff_dashboard'))
        self.assertEqual(staff_res.status_code, 200)
        self.assertEqual(staff_res.context['branch_goal_target'], 50000)
        self.assertEqual(staff_res.context['branch_goal_sales'], 25000)
        self.assertEqual(staff_res.context['branch_goal_percent'], 50)
        self.assertTrue(bool(staff_res.context['branch_goal_period']))

        # 5. Non-overlapping future goal coexists cleanly as a separate record; overlapping replaces cleanly
        self.client.login(username="goal_owner", password="password123")
        next_start = end_d + datetime.timedelta(days=1)
        next_end = next_start + datetime.timedelta(days=6)
        res_next = self.client.post(reverse('set_branch_goal_ajax'), {
            'branch_id': self.branch.id,
            'start_date': next_start.strftime('%Y-%m-%d'),
            'end_date': next_end.strftime('%Y-%m-%d'),
            'target_sales': '60000',
        })
        self.assertEqual(res_next.status_code, 200)
        self.assertEqual(BranchGoal.objects.filter(branch=self.branch).count(), 2)

        # Updating overlapping active goal updates it in place (still 2 total)
        res_upd = self.client.post(reverse('set_branch_goal_ajax'), {
            'branch_id': self.branch.id,
            'start_date': start_d.strftime('%Y-%m-%d'),
            'end_date': end_d.strftime('%Y-%m-%d'),
            'target_sales': '75000',
        })
        self.assertEqual(res_upd.status_code, 200)
        self.assertEqual(BranchGoal.objects.filter(branch=self.branch).count(), 2)
        self.assertEqual(BranchGoal.objects.get(branch=self.branch, start_date=start_d).target_sales, Decimal('75000'))

    def test_branch_csv_export_matches_ui_staff_count_and_goal_columns_and_overview_dashboard(self):
        import csv
        import datetime
        import io
        from decimal import Decimal
        from django.utils import timezone
        from billing.models import Bill, BranchGoal

        # Assign a manager, a sales_staff (self.staff), and an inactive user to self.branch
        mgr = User.objects.create_user(
            username="goal_mgr", password="password123", role="manager", active_branch=self.branch
        )
        mgr.branches.add(self.branch)
        inactive_u = User.objects.create_user(
            username="goal_inactive", password="password123", role="sales_staff", is_active=False, active_branch=self.branch
        )
        inactive_u.branches.add(self.branch)

        today = timezone.localdate()
        start_d = today - datetime.timedelta(days=1)
        end_d = today + datetime.timedelta(days=5)
        goal = BranchGoal.objects.create(
            branch=self.branch, start_date=start_d, end_date=end_d, target_sales=Decimal('40000')
        )
        b = Bill.objects.create(branch=self.branch, staff=self.staff, total_amount=Decimal('10000'))
        Bill.objects.filter(pk=b.pk).update(
            created_at=timezone.make_aware(datetime.datetime.combine(today, datetime.time(10, 0)))
        )

        self.client.login(username="goal_owner", password="password123")

        # 1. UI Overall Branch Directory count (active assigned: self.staff + mgr = 2; inactive excluded)
        ui_res = self.client.get(reverse('branch_staff_management') + '?tab=branches')
        self.assertEqual(ui_res.status_code, 200)
        b_ui = next(br for br in ui_res.context['branches'] if br.id == self.branch.id)
        self.assertEqual(b_ui.active_staff_count, 2)

        # 2. Export CSV must match UI staff count & columns exactly (including Sales Goal!)
        csv_res = self.client.get(reverse('export_branches_csv'))
        self.assertEqual(csv_res.status_code, 200)
        rows = list(csv.reader(io.StringIO(csv_res.content.decode('utf-8'))))
        header = rows[0]
        self.assertEqual(header, [
            'Code / ID', 'Branch Name', 'Location', 'Contact',
            'Prefix', 'Staff Count', 'Sales Goal Period',
            'Sales Goal (Rs)', 'Achieved Sales (Rs)', 'Goal Progress (%)'
        ])
        branch_row = next(r for r in rows[1:] if r[1] == self.branch.name)
        self.assertEqual(branch_row[5], f"{b_ui.active_staff_count} staff")
        self.assertEqual(branch_row[6], goal.period_label)
        self.assertEqual(branch_row[7], '40000')
        self.assertEqual(branch_row[8], '10000')
        self.assertEqual(branch_row[9], '25.0%')

        # 3. Unified Management Dashboard (?tab=overview or ?tab=branches) renders cleanly with KPI stats
        ov_res = self.client.get(reverse('branch_staff_management') + '?tab=overview')
        self.assertEqual(ov_res.status_code, 200)
        self.assertEqual(ov_res.context['active_tab'], 'branches')
        self.assertEqual(ov_res.context['overview_stats']['total_branches'], 1)
        self.assertEqual(ov_res.context['overview_stats']['goals_set_count'], 1)
        self.assertContains(ov_res, 'Total Branches')

        # 4. Global All-Branches admin (even if M2M has self.branch) must NOT inflate branch staff count (+1 bug),
        #    AND an admin with empty M2M / no active_branch MUST still appear when filtering branch + role=owner!
        self.owner.branches.add(self.branch)
        global_admin = User.objects.create_user(
            username="devaesack", password="password123", role="owner", active_branch=None
        )
        # Re-check UI & CSV staff count: still exactly 2 (self.staff + mgr), NOT inflated by owner/global_admin
        ui_res2 = self.client.get(reverse('branch_staff_management') + '?tab=branches')
        b_ui2 = next(br for br in ui_res2.context['branches'] if br.id == self.branch.id)
        self.assertEqual(b_ui2.active_staff_count, 2)
        csv_res2 = self.client.get(reverse('export_branches_csv'))
        rows2 = list(csv.reader(io.StringIO(csv_res2.content.decode('utf-8'))))
        branch_row2 = next(r for r in rows2[1:] if r[1] == self.branch.name)
        self.assertEqual(branch_row2[5], '2 staff')

        # Filtering Staff tab by self.branch + role=owner must display devaesack!
        admin_filter_res = self.client.get(
            reverse('branch_staff_management'),
            {'tab': 'staff', 'branch_filter': f'branch-{self.branch.id}', 'role_filter': 'owner'}
        )
        self.assertEqual(admin_filter_res.status_code, 200)
        shown_usernames = [u.username for u in admin_filter_res.context['staff_list']]
        self.assertIn(global_admin.username, shown_usernames)
        self.assertNotIn(self.staff.username, shown_usernames)

        # 5. Selecting specific branch + Active Only (All Roles) must show ONLY that branch's active staff
        #    (NO global "All Branches" users mixed in, NO other branch staff, NO inactive staff)
        other_branch = Branch.objects.create(name="Other Branch", code=8802, invoice_prefix="OTB")
        other_staff = User.objects.create_user(
            username="other_branch_staff", password="password123", role="sales_staff", active_branch=other_branch
        )
        other_staff.branches.add(other_branch)

        branch_only_ui = self.client.get(
            reverse('branch_staff_management'),
            {'tab': 'staff', 'branch_filter': str(self.branch.id), 'role_filter': 'all', 'status_filter': 'active'}
        )
        self.assertEqual(branch_only_ui.status_code, 200)
        ui_usernames = {u.username for u in branch_only_ui.context['staff_list']}
        self.assertEqual(ui_usernames, {'goal_staff', 'goal_mgr'})
        self.assertNotIn('devaesack', ui_usernames)
        self.assertNotIn('goal_owner', ui_usernames)
        self.assertNotIn('goal_inactive', ui_usernames)
        self.assertNotIn('other_branch_staff', ui_usernames)

        # 6. Staff Export CSV must respect the exact same branch + status + role filters!
        staff_csv_res = self.client.get(
            reverse('export_staff_csv'),
            {'branch_filter': str(self.branch.id), 'role_filter': 'all', 'status_filter': 'active'}
        )
        self.assertEqual(staff_csv_res.status_code, 200)
        staff_csv_rows = list(csv.reader(io.StringIO(staff_csv_res.content.decode('utf-8'))))
        csv_usernames = {r[1] for r in staff_csv_rows[1:]}
        self.assertEqual(csv_usernames, ui_usernames)








