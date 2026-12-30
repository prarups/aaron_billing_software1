from django.test import TestCase
from decimal import Decimal
from core.models import Product, Branch, ComboPrice, ProductRegistry, ComboGroup, ComboTier
from billing.models import Bill, BillItem
from django.contrib.auth import get_user_model

User = get_user_model()

class ComboPricingTestCase(TestCase):
    def setUp(self):
        # Create user and branch
        self.user = User.objects.create_user(username='teststaff', password='password123', role='sales_staff')
        self.branch = Branch.objects.create(name='Test Branch', location='Test Location', invoice_prefix='TB')
        self.user.branches.add(self.branch)
        self.user.active_branch = self.branch
        self.user.save()

        # Create product
        self.product = Product.objects.create(name='Test Apple', barcode='112233', price=500, branch=self.branch)
        
        # Register product to branch
        self.registry = ProductRegistry.objects.create(
            branch=self.branch,
            product=self.product,
            stock_quantity=100,
            low_stock_threshold=10
        )

        # Create combo prices
        # 3 items for ₹1300 (saving 200)
        # 5 items for ₹2000 (saving 500)
        self.combo3 = ComboPrice.objects.create(product=self.product, quantity=3, price=1300)
        self.combo5 = ComboPrice.objects.create(product=self.product, quantity=5, price=2000)

    def test_bill_item_savings_no_combo(self):
        # Create a bill
        bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name='John Doe',
            payment_method='cash',
            total_amount=500
        )
        # Create bill item for 1 quantity (no combo matches, base price is 500)
        item = BillItem.objects.create(
            bill=bill,
            product=self.product,
            quantity=1,
            unit_price=500,
            subtotal=500
        )
        # Check savings
        self.assertEqual(item.regular_total, Decimal('500'))
        self.assertEqual(item.savings, Decimal('0'))
        self.assertEqual(bill.item_savings, Decimal('0'))
        self.assertEqual(bill.total_savings, Decimal('0'))

    def test_bill_item_savings_with_combos(self):
        # Quantity 3 -> Should cost 1300. Regular total is 1500. Saving should be 200.
        bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name='John Doe',
            payment_method='cash',
            total_amount=1300
        )
        item = BillItem.objects.create(
            bill=bill,
            product=self.product,
            quantity=3,
            unit_price=433,  # 1300 / 3 rounded
            subtotal=1300
        )
        self.assertEqual(item.regular_total, Decimal('1500'))
        self.assertEqual(item.savings, Decimal('200'))
        self.assertEqual(bill.item_savings, Decimal('200'))
        self.assertEqual(bill.total_savings, Decimal('200'))

    def test_bill_item_savings_with_combos_and_remainders(self):
        # Quantity 8 -> 1 combo of 5 (₹2000) + 1 combo of 3 (₹1300) = ₹3300.
        # Regular total is 8 * 500 = 4000. Saving should be 700.
        bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name='John Doe',
            payment_method='cash',
            total_amount=3300
        )
        item = BillItem.objects.create(
            bill=bill,
            product=self.product,
            quantity=8,
            unit_price=413,  # 3300 / 8 rounded
            subtotal=3300
        )
        self.assertEqual(item.regular_total, Decimal('4000'))
        self.assertEqual(item.savings, Decimal('700'))
        self.assertEqual(bill.item_savings, Decimal('700'))
        self.assertEqual(bill.total_savings, Decimal('700'))

    def test_bill_item_savings_with_retail_price(self):
        # Quantity 3 (₹1300) + ₹100 retail price adjustment
        bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name='John Doe',
            payment_method='cash',
            total_amount=1400,
            retail_price=100
        )
        item = BillItem.objects.create(
            bill=bill,
            product=self.product,
            quantity=3,
            unit_price=433,
            subtotal=1300
        )
        self.assertEqual(item.regular_total, Decimal('1500'))
        self.assertEqual(item.savings, Decimal('200'))
        self.assertEqual(bill.item_savings, Decimal('200'))
        # Total savings = item savings (200) only, retail price is addition
        self.assertEqual(bill.total_savings, Decimal('200'))

    def test_bill_item_exchange_from_model(self):
        # Create a bill
        bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name='John Doe',
            payment_method='cash',
            total_amount=500
        )
        item = BillItem.objects.create(
            bill=bill,
            product=self.product,
            quantity=1,
            unit_price=500,
            subtotal=500,
            exchange_from="Old Item Barcode"
        )
        self.assertEqual(item.exchange_from, "Old Item Barcode")


class MultiProductComboTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='teststaff2', password='password123', role='sales_staff')
        self.branch = Branch.objects.create(name='Test Branch 2', location='Test Location 2', invoice_prefix='TB2')
        self.user.branches.add(self.branch)
        self.user.active_branch = self.branch
        self.user.save()

        # Create products
        self.p1 = Product.objects.create(name='Apple', barcode='101', price=100, branch=self.branch)
        self.p2 = Product.objects.create(name='Banana', barcode='102', price=150, branch=self.branch)
        
        # Register products
        ProductRegistry.objects.create(branch=self.branch, product=self.p1, stock_quantity=100)
        ProductRegistry.objects.create(branch=self.branch, product=self.p2, stock_quantity=100)

        # Create Combo Group
        self.group = ComboGroup.objects.create(name='Mix & Match Summer Promo', is_active=True)
        self.group.branches.add(self.branch)
        self.group.products.add(self.p1, self.p2)

        # Create Combo Tiers
        # 2 items for ₹180 (regular would be 200/250/300)
        # 5 items for ₹400
        ComboTier.objects.create(combo_group=self.group, quantity=2, price=180)
        ComboTier.objects.create(combo_group=self.group, quantity=5, price=400)

    def test_process_bill_with_combo_group(self):
        from django.urls import reverse
        import json
        self.client.force_login(self.user)

        # Let's add 3 of p1 and 3 of p2 (total 6 items)
        # Expanded prices: 150, 150, 150, 100, 100, 100
        # Optimal cost: 5-Combo (400 on 650 milestone) + proportional discount on 6th item
        # Regular total: 3 * 100 + 3 * 150 = 750
        # Savings: 288 (bill total: 462)
        payload = {
            'items': [
                {'id': self.p1.id, 'quantity': 3},
                {'id': self.p2.id, 'quantity': 3}
            ],
            'customer_name': 'Jane Doe',
            'customer_phone': '1234567890',
            'payment_method': 'cash'
        }

        response = self.client.post(
            reverse('process_bill'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])

        bill = Bill.objects.get(id=data['bill_id'])
        self.assertEqual(bill.total_amount, Decimal('462'))
        self.assertEqual(bill.total_savings, Decimal('288'))
        self.assertEqual(len(list(bill.applied_combos)), 1)
        self.assertEqual(list(bill.applied_combos)[0].combo_id, self.group.combo_id)

    def test_process_bill_with_overlapping_combo_groups_shared_barcode(self):
        from django.urls import reverse
        import json
        self.client.force_login(self.user)

        # Create product p3
        p3 = Product.objects.create(name='Orange', barcode='103', price=200, branch=self.branch)
        ProductRegistry.objects.create(branch=self.branch, product=p3, stock_quantity=100)

        # Combo C: p3 only, milestone 5 -> 700 (min milestone = 5)
        group_c = ComboGroup.objects.create(name='Combo C', is_active=True)
        group_c.branches.add(self.branch)
        group_c.products.add(p3)
        ComboTier.objects.create(combo_group=group_c, quantity=5, price=700)

        # Combo D: p3 only, milestone 3 -> 500 (min milestone = 3)
        group_d = ComboGroup.objects.create(name='Combo D', is_active=True)
        group_d.branches.add(self.branch)
        group_d.products.add(p3)
        ComboTier.objects.create(combo_group=group_d, quantity=3, price=500)

        # Scanned: 3 of p3.
        # If Combo C is evaluated first, eligible qty = 3. Since 3 < 5 (min milestone of C), Combo C must skip processing p3.
        # Then Combo D is evaluated. Eligible qty = 3. Since 3 >= 3 (min milestone of D), Combo D processes p3 and applies milestone price 500.
        payload = {
            'items': [
                {'id': p3.id, 'quantity': 3}
            ],
            'customer_name': 'Jane Doe',
            'customer_phone': '1234567890',
            'payment_method': 'cash'
        }

        response = self.client.post(
            reverse('process_bill'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])

        bill = Bill.objects.get(id=data['bill_id'])
        self.assertEqual(bill.total_amount, Decimal('500'))

    def test_process_bill_with_optional_customer_details(self):
        from django.urls import reverse
        import json
        self.client.force_login(self.user)

        payload = {
            'items': [
                {'id': self.p1.id, 'quantity': 1}
            ],
            'customer_name': '',
            'customer_phone': '',
            'payment_method': 'cash'
        }

        response = self.client.post(
            reverse('process_bill'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])

        bill = Bill.objects.get(id=data['bill_id'])
        self.assertEqual(bill.customer_name, '')
        self.assertEqual(bill.customer_phone, '')

    def test_process_bill_with_split_payment_validation(self):
        from django.urls import reverse
        import json
        self.client.force_login(self.user)

        # 3 of p1 and 3 of p2 (total 6 items) -> total_amount = 462 under Solution 2
        # Valid split payment matching total: cash_amount=200, online_amount=262
        payload_valid = {
            'items': [
                {'id': self.p1.id, 'quantity': 3},
                {'id': self.p2.id, 'quantity': 3}
            ],
            'customer_name': 'Jane Doe',
            'customer_phone': '1234567890',
            'payment_method': 'split',
            'cash_amount': 200,
            'online_amount': 262
        }

        response = self.client.post(
            reverse('process_bill'),
            data=json.dumps(payload_valid),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])

        bill = Bill.objects.get(id=data['bill_id'])
        self.assertEqual(bill.total_amount, 462)
        self.assertEqual(bill.cash_amount, 200)
        self.assertEqual(bill.online_amount, 262)

        # Invalid split payment not matching total: cash_amount=200, online_amount=261
        payload_invalid = payload_valid.copy()
        payload_invalid['online_amount'] = 261

        response_invalid = self.client.post(
            reverse('process_bill'),
            data=json.dumps(payload_invalid),
            content_type='application/json'
        )
        self.assertEqual(response_invalid.status_code, 400)
        data_invalid = response_invalid.json()
        self.assertIn('error', data_invalid)
        self.assertIn('Split amounts', data_invalid['error'])



class BillDetailNavigationTestCase(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(name='Test Branch', location='Test Location', invoice_prefix='TB')
        self.staff_user = User.objects.create_user(username='teststaff', password='password123', role='sales_staff', active_branch=self.branch)
        self.staff_user.branches.add(self.branch)
        self.staff_user.save()

        self.owner_user = User.objects.create_user(username='testowner', password='password123', role='owner', active_branch=self.branch)
        self.owner_user.branches.add(self.branch)
        self.owner_user.save()

        self.bill = Bill.objects.create(
            branch=self.branch,
            staff=self.owner_user,
            customer_name='John Doe',
            payment_method='cash',
            total_amount=500
        )

    def test_bill_detail_close_button_as_owner(self):
        self.client.force_login(self.owner_user)
        from django.urls import reverse
        url = reverse('bill_detail', args=[self.bill.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # Verify close X button falls back to owner_bill_list for owners
        self.assertContains(response, 'href="/billing/all-bills/"')
        # Verify Back to Sales Report button is present for owners
        self.assertContains(response, 'Back to Sales Report')

    def test_bill_detail_close_button_as_staff(self):
        self.client.force_login(self.staff_user)
        from django.urls import reverse
        url = reverse('bill_detail', args=[self.bill.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # Verify close X button falls back to staff_activity for staff
        self.assertContains(response, 'href="/billing/activity/"')
        # Verify Back to Daily Sales Activity button is present for staff
        self.assertContains(response, 'Back to Daily Sales Activity')

    def test_bill_detail_whatsapp_link_with_instagram(self):
        self.bill.customer_phone = '9876543210'
        self.bill.save()
        self.client.force_login(self.owner_user)
        from django.urls import reverse
        url = reverse('bill_detail', args=[self.bill.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        wa_link = response.context['wa_link']
        self.assertIsNotNone(wa_link)
        self.assertIn("https://wa.me/919876543210", wa_link)
        import urllib.parse
        self.assertIn("Follow us on Instagram: https://www.instagram.com/aaron_garments?igsh=YWpkdWE0emkyZjNv", urllib.parse.unquote(wa_link))

    def test_public_bill_detail_whatsapp_group_link(self):
        from django.urls import reverse
        url = reverse('public_bill_detail', args=[self.bill.share_id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'https://chat.whatsapp.com/CjsuRAf3g1EHUbzMVU4VpE')
    def test_bill_detail_return_button_conditional(self):
        self.client.force_login(self.owner_user)
        from django.urls import reverse
        # When from_pos is NOT set, the return button is visible
        url = reverse('bill_detail', args=[self.bill.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Return / Exchange Items')

        # When from_pos is set to 'true', the return button is hidden
        url_with_param = f"{url}?from_pos=true"
        response = self.client.get(url_with_param)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Return / Exchange Items')


class ExchangePolicyTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from core.models import Branch, Product, ProductRegistry, ComboGroup
        User = get_user_model()
        self.branch = Branch.objects.create(name="Return Branch", location="Loc", invoice_prefix="RTN")
        self.user = User.objects.create_user(username="retstaff", password="password123", role="sales_staff")
        self.user.branches.add(self.branch)
        self.user.active_branch = self.branch
        self.user.save()

        # Create Products
        self.product_normal = Product.objects.create(branch=self.branch, name="Normal Item", barcode="9999", price=500)
        self.product_normal_cheap = Product.objects.create(branch=self.branch, name="Cheap Normal Item", barcode="9991", price=300)
        self.product_normal_expensive = Product.objects.create(branch=self.branch, name="Expensive Normal Item", barcode="9992", price=600)
        
        self.product_combo1 = Product.objects.create(branch=self.branch, name="Combo Item 1", barcode="8881", price=1000)
        self.product_combo2 = Product.objects.create(branch=self.branch, name="Combo Item 2", barcode="8882", price=1000)
        self.product_other = Product.objects.create(branch=self.branch, name="Non-combo Item", barcode="8883", price=1000)

        # Registries
        ProductRegistry.objects.create(branch=self.branch, product=self.product_normal, stock_quantity=10)
        ProductRegistry.objects.create(branch=self.branch, product=self.product_normal_cheap, stock_quantity=10)
        ProductRegistry.objects.create(branch=self.branch, product=self.product_normal_expensive, stock_quantity=10)
        ProductRegistry.objects.create(branch=self.branch, product=self.product_combo1, stock_quantity=10)
        ProductRegistry.objects.create(branch=self.branch, product=self.product_combo2, stock_quantity=10)
        ProductRegistry.objects.create(branch=self.branch, product=self.product_other, stock_quantity=10)

        # Create ComboGroup
        self.combo_group = ComboGroup.objects.create(name="Summer Mix", is_active=True)
        self.combo_group.branches.add(self.branch)
        self.combo_group.products.add(self.product_combo1, self.product_combo2)
        ComboTier.objects.create(combo_group=self.combo_group, quantity=1, price=900)

        # Create a Bill
        self.bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name="Jane Doe",
            payment_method="cash",
            total_amount=1500
        )
        self.item_normal = BillItem.objects.create(
            bill=self.bill,
            product=self.product_normal,
            quantity=1,
            unit_price=500,
            subtotal=500
        )
        self.item_combo = BillItem.objects.create(
            bill=self.bill,
            product=self.product_combo1,
            quantity=1,
            unit_price=1000,
            subtotal=1000
        )

    def test_normal_item_exchange_validation(self):
        from billing.forms import ReturnCreateForm
        import json

        # Cheaper product exchange should FAIL validation under No Refund Policy
        data_cheap = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Too small',
            'return_items': json.dumps([{
                'id': self.item_normal.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal_cheap.id,
                'replacement_quantity': 1
            }])
        }
        form_cheap = ReturnCreateForm(data=data_cheap)
        self.assertFalse(form_cheap.is_valid())
        self.assertIn('No Refund Policy', form_cheap.errors['__all__'][0])
        self.assertIn('add more replacement items', form_cheap.errors['__all__'][0])

        # Adding multiple cheaper replacement items whose combined total >= returned value should PASS
        data_cheap_multi = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Exchange for 2 cheaper items',
            'return_items': json.dumps([{
                'id': self.item_normal.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal_cheap.id,
                'replacement_quantity': 2
            }])
        }
        form_cheap_multi = ReturnCreateForm(data=data_cheap_multi)
        self.assertTrue(form_cheap_multi.is_valid(), form_cheap_multi.errors)

        # Blank / whitespace reason should fail validation (Reason for Return is mandatory)
        data_no_reason = {
            'invoice_id': self.bill.invoice_number,
            'reason': '   ',
            'return_items': json.dumps([{
                'id': self.item_normal.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal.id,
                'replacement_quantity': 1
            }])
        }
        form_no_reason = ReturnCreateForm(data=data_no_reason)
        self.assertFalse(form_no_reason.is_valid())
        self.assertIn('reason', form_no_reason.errors)

        # Equal price exchange should pass validation
        data_equal = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Too small',
            'return_items': json.dumps([{
                'id': self.item_normal.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal.id,
                'replacement_quantity': 1
            }])
        }
        form_equal = ReturnCreateForm(data=data_equal)
        self.assertTrue(form_equal.is_valid())

        # More expensive exchange should pass validation
        data_expensive = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Too small',
            'return_items': json.dumps([{
                'id': self.item_normal.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal_expensive.id,
                'replacement_quantity': 1
            }])
        }
        form_expensive = ReturnCreateForm(data=data_expensive)
        self.assertTrue(form_expensive.is_valid())

    def test_same_product_exchange_zero_stock(self):
        from billing.forms import ReturnCreateForm
        from core.models import ProductRegistry
        import json

        # Set stock of self.product_normal to 0
        registry = ProductRegistry.objects.get(product=self.product_normal, branch=self.branch)
        registry.stock_quantity = 0
        registry.save()

        # Exchange with same product normal (GOOD condition) should fail validation because shelf stock is 0
        data_same_zero_stock = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Size exchange',
            'return_items': json.dumps([{
                'id': self.item_normal.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal.id,
                'replacement_quantity': 1
            }])
        }
        form = ReturnCreateForm(data=data_same_zero_stock)
        self.assertFalse(form.is_valid())
        self.assertIn('Insufficient stock for replacement product', form.errors['__all__'][0])

    def test_combo_item_exchange_validation(self):
        from billing.forms import ReturnCreateForm
        import json

        # Exchanging combo item for non-combo item is now allowed (calculates price difference)
        data_non_combo = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Wrong shade',
            'return_items': json.dumps([{
                'id': self.item_combo.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_other.id,
                'replacement_quantity': 1
            }])
        }
        form_non_combo = ReturnCreateForm(data=data_non_combo)
        self.assertTrue(form_non_combo.is_valid())

        # Exchanging combo item for something inside combo group should pass validation with 0 price diff
        data_valid = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Wrong shade',
            'return_items': json.dumps([{
                'id': self.item_combo.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_combo2.id,
                'replacement_quantity': 1
            }])
        }
        form_valid = ReturnCreateForm(data=data_valid)
        self.assertTrue(form_valid.is_valid())

    def test_exchange_stock_movements_and_fields(self):
        from billing.forms import ReturnCreateForm
        from core.models import ProductRegistry, StockTransaction
        import json

        # Process a good exchange
        data = {
            'invoice_id': self.bill.invoice_number,
            'reason': 'Fit issues',
            'return_items': json.dumps([{
                'id': self.item_normal.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal_expensive.id,
                'replacement_quantity': 1
            }])
        }
        form = ReturnCreateForm(data=data)
        self.assertTrue(form.is_valid())

        # Save return
        returns = form.save(self.user)
        self.assertEqual(len(returns), 1)
        ret = returns[0]

        # Verify ReturnRequest record
        self.assertEqual(ret.replacement_product, self.product_normal_expensive)
        self.assertEqual(ret.price_difference, 100) # 600 - 500 = 100

        # Verify Bill/BillItem fields
        self.item_normal.refresh_from_db()
        self.assertEqual(self.item_normal.returned_quantity, 1)
        self.bill.refresh_from_db()
        self.assertTrue(self.bill.has_returns)

        # Check stock registry updates:
        # Returned item (GOOD): stock should be +1 (10 -> 11)
        self.assertEqual(ProductRegistry.objects.get(branch=self.branch, product=self.product_normal).stock_quantity, 11)
        # Replacement item: stock should be -1 (10 -> 9)
        self.assertEqual(ProductRegistry.objects.get(branch=self.branch, product=self.product_normal_expensive).stock_quantity, 9)

        # Check Stock transactions logged:
        tx_in = StockTransaction.objects.filter(product=self.product_normal, transaction_type='IN')
        self.assertTrue(tx_in.exists())
        tx_out = StockTransaction.objects.filter(product=self.product_normal_expensive, transaction_type='OUT')
        self.assertTrue(tx_out.exists())

    def test_combo_return_same_product_and_extra_piece_use_combo_rate(self):
        from billing.forms import ReturnCreateForm
        from billing.return_views import _get_bill_items_data
        from core.models import ComboPrice
        import json

        # 1. Multi-product ComboGroup bill: 2x product_combo1 (MRP 1000) billed at combo rate 900/pc (subtotal 1800)
        combo_bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name="Combo Buyer",
            payment_method="cash",
            total_amount=1800
        )
        combo_item = BillItem.objects.create(
            bill=combo_bill,
            product=self.product_combo1,
            quantity=2,
            unit_price=900,
            subtotal=1800,
            combo_group=self.combo_group
        )

        # Verify UI payload returns combo rate (900) instead of MRP (1000)
        items_data, _ = _get_bill_items_data(combo_bill)
        self.assertEqual(len(items_data), 1)
        self.assertTrue(items_data[0]['is_combo'])
        eligible_by_id = {ep['id']: ep for ep in items_data[0]['combo_eligible_products']}
        self.assertEqual(eligible_by_id[self.product_combo1.id]['price'], 900)
        self.assertEqual(eligible_by_id[self.product_combo1.id]['mrp'], 1000)
        self.assertEqual(eligible_by_id[self.product_combo2.id]['price'], 900)

        # Return 1 pc and take 2 pcs of the SAME combo product (1 direct swap = ₹0, 1 extra piece = ₹900 combo rate, NOT ₹1000 MRP)
        form = ReturnCreateForm(data={
            'invoice_id': combo_bill.invoice_number,
            'reason': 'Need 1 extra piece',
            'payment_method': 'cash',
            'return_items': json.dumps([
                {
                    'id': combo_item.id,
                    'quantity': 1,
                    'condition': 'GOOD',
                    'replacement_product_id': self.product_combo1.id,
                    'replacement_quantity': 1,
                },
                {
                    'id': None,
                    'quantity': 0,
                    'condition': 'GOOD',
                    'replacement_product_id': self.product_combo1.id,
                    'replacement_quantity': 1,
                },
            ])
        })
        self.assertTrue(form.is_valid(), form.errors)
        returns = form.save(self.user)
        self.assertEqual(len(returns), 2)
        self.assertEqual(returns[0].price_difference, 0)
        self.assertEqual(returns[1].price_difference, 900)  # Combo rate, NOT 1000 MRP!

        # 2. Single-Product ComboPrice bill: 2x product_normal (MRP 500) at 2 for 800 (unit_price 400)
        ComboPrice.objects.create(product=self.product_normal, branch=self.branch, quantity=2, price=800)
        single_combo_bill = Bill.objects.create(
            branch=self.branch,
            staff=self.user,
            customer_name="Single Combo Buyer",
            payment_method="cash",
            total_amount=800
        )
        single_combo_item = BillItem.objects.create(
            bill=single_combo_bill,
            product=self.product_normal,
            quantity=2,
            unit_price=400,
            subtotal=800
        )
        sc_items_data, _ = _get_bill_items_data(single_combo_bill)
        self.assertTrue(sc_items_data[0]['is_combo'])
        self.assertEqual(sc_items_data[0]['combo_eligible_products'][0]['price'], 400)

        sc_form = ReturnCreateForm(data={
            'invoice_id': single_combo_bill.invoice_number,
            'reason': 'Defect swap same product',
            'return_items': json.dumps([{
                'id': single_combo_item.id,
                'quantity': 1,
                'condition': 'GOOD',
                'replacement_product_id': self.product_normal.id,
                'replacement_quantity': 1,
            }])
        })
        self.assertTrue(sc_form.is_valid(), sc_form.errors)
        sc_returns = sc_form.save(self.user)
        self.assertEqual(sc_returns[0].price_difference, 0)  # Must be ₹0, NOT +₹100 (500 - 400)


from django.utils import timezone
from django.urls import reverse

class OwnerBillListFilterTestCase(TestCase):
    def setUp(self):
        self.branch1 = Branch.objects.create(name='Branch 1', location='Loc 1', invoice_prefix='B1')
        self.branch2 = Branch.objects.create(name='Branch 2', location='Loc 2', invoice_prefix='B2')
        self.owner = User.objects.create_user(username='owner_user', password='password123', role='owner')
        self.owner.branches.add(self.branch1, self.branch2)
        self.owner.active_branch = self.branch1
        self.owner.save()

        # Create some bills on different dates and for different branches/payment methods
        # Today's bill for branch1 cash
        self.bill_today_b1_cash = Bill.objects.create(
            branch=self.branch1,
            staff=self.owner,
            customer_name='Cust 1',
            payment_method='cash',
            total_amount=100
        )
        
        # Today's bill for branch2 online
        self.bill_today_b2_online = Bill.objects.create(
            branch=self.branch2,
            staff=self.owner,
            customer_name='Cust 2',
            payment_method='online',
            total_amount=200
        )

        # Yesterday's bill for branch1 cash
        yesterday = timezone.now() - timezone.timedelta(days=1)
        self.bill_yesterday_b1_cash = Bill.objects.create(
            branch=self.branch1,
            staff=self.owner,
            customer_name='Cust 3',
            payment_method='cash',
            total_amount=300
        )
        # Manually override created_at since auto_now_add is set
        Bill.objects.filter(id=self.bill_yesterday_b1_cash.id).update(created_at=yesterday)
        self.bill_yesterday_b1_cash.refresh_from_db()

    def test_default_filter_shows_today_only(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('owner_bill_list'))
        self.assertEqual(response.status_code, 200)
        # Should include both today's bills, but not yesterday's
        bills = response.context['page_obj'].object_list
        self.assertIn(self.bill_today_b1_cash, bills)
        self.assertIn(self.bill_today_b2_online, bills)
        self.assertNotIn(self.bill_yesterday_b1_cash, bills)

    def test_branch_filter_shows_today_bills_only_by_default(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('owner_bill_list'), {'branch': self.branch1.id})
        self.assertEqual(response.status_code, 200)
        # Should include branch1's today's bill, but NOT branch1's yesterday's bill
        bills = response.context['page_obj'].object_list
        self.assertIn(self.bill_today_b1_cash, bills)
        self.assertNotIn(self.bill_yesterday_b1_cash, bills)
        self.assertNotIn(self.bill_today_b2_online, bills)

    def test_payment_filter_shows_today_bills_only_by_default(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('owner_bill_list'), {'payment_method': 'cash'})
        self.assertEqual(response.status_code, 200)
        # Should include today's cash bill, but NOT yesterday's cash bill
        bills = response.context['page_obj'].object_list
        self.assertIn(self.bill_today_b1_cash, bills)
        self.assertNotIn(self.bill_yesterday_b1_cash, bills)
        self.assertNotIn(self.bill_today_b2_online, bills)

    def test_date_filter_overrides_today_default(self):
        self.client.force_login(self.owner)
        # Filter for yesterday
        yesterday_str = (timezone.now() - timezone.timedelta(days=1)).date().isoformat()
        response = self.client.get(reverse('owner_bill_list'), {
            'start_date': yesterday_str,
            'end_date': yesterday_str
        })
        self.assertEqual(response.status_code, 200)
        # Should include yesterday's bill only
        bills = response.context['page_obj'].object_list
        self.assertIn(self.bill_yesterday_b1_cash, bills)
        self.assertNotIn(self.bill_today_b1_cash, bills)
        self.assertNotIn(self.bill_today_b2_online, bills)

    def test_date_and_branch_filter(self):
        self.client.force_login(self.owner)
        yesterday_str = (timezone.now() - timezone.timedelta(days=1)).date().isoformat()
        response = self.client.get(reverse('owner_bill_list'), {
            'branch': self.branch1.id,
            'start_date': yesterday_str,
            'end_date': yesterday_str
        })
        self.assertEqual(response.status_code, 200)
        bills = response.context['page_obj'].object_list
        self.assertIn(self.bill_yesterday_b1_cash, bills)
        self.assertNotIn(self.bill_today_b1_cash, bills)


class AdminBillEditTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(name="Test Branch", location="Test Location", invoice_prefix="TB")
        self.owner = User.objects.create_user(username="admin_owner", password="password", role="owner", active_branch=self.branch)
        self.staff = User.objects.create_user(username="sales_staff", password="password", role="sales_staff", active_branch=self.branch)
        
        self.product = Product.objects.create(name="Shirt", barcode="12345", price=Decimal("500"), branch=self.branch)
        ProductRegistry.objects.create(product=self.product, branch=self.branch, stock_quantity=20)
        
        self.bill = Bill.objects.create(
            branch=self.branch,
            staff=self.staff,
            customer_name="John Doe",
            customer_phone="9876543210",
            total_amount=500,
            payment_method="cash",
            cash_amount=500,
            online_amount=0
        )
        self.bill_item = BillItem.objects.create(
            bill=self.bill,
            product=self.product,
            quantity=1,
            unit_price=500,
            subtotal=Decimal("500")
        )
        # Set bill created_at to yesterday to simulate editing after creation
        self.bill.created_at = timezone.now() - timezone.timedelta(days=1)
        self.bill.save()

    def test_admin_can_edit_bill_after_creation(self):
        self.client.force_login(self.owner)
        # Check bill detail view
        detail_res = self.client.get(reverse('bill_detail', args=[self.bill.id]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertTrue(detail_res.context['allow_edit'])

        # Access edit_bill_back view
        edit_res = self.client.get(reverse('edit_bill_back', args=[self.bill.id]))
        self.assertEqual(edit_res.status_code, 302)  # Redirects to pos_index
        self.assertIn('pos_edit_cart', self.client.session)
        cart_data = self.client.session['pos_edit_cart']
        self.assertEqual(cart_data['editing_bill_id'], self.bill.id)

    def test_sales_staff_cannot_edit_past_bill_after_creation(self):
        self.client.force_login(self.staff)
        # Check bill detail view
        detail_res = self.client.get(reverse('bill_detail', args=[self.bill.id]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertFalse(detail_res.context['allow_edit'])

        # Access edit_bill_back view should be forbidden
        edit_res = self.client.get(reverse('edit_bill_back', args=[self.bill.id]))
        self.assertEqual(edit_res.status_code, 403)

    def test_bill_edit_stock_reversion_and_export_calculations(self):
        import json
        from django.urls import reverse
        from core.models import StockTransaction

        # Create Product A and Product B
        prod_a = Product.objects.create(name="Item A", barcode="11111", price=Decimal("100"), branch=self.branch)
        reg_a = ProductRegistry.objects.create(product=prod_a, branch=self.branch, stock_quantity=50)

        prod_b = Product.objects.create(name="Item B", barcode="22222", price=Decimal("300"), branch=self.branch)
        reg_b = ProductRegistry.objects.create(product=prod_b, branch=self.branch, stock_quantity=30)

        # 1. Process initial bill with Item A (Qty: 2) -> Total ₹200 (Cash)
        self.client.force_login(self.owner)
        initial_payload = {
            'items': [{'id': prod_a.id, 'quantity': 2}],
            'customer_name': 'Original Customer',
            'customer_phone': '9999999999',
            'payment_method': 'cash',
            'cash_amount': 200,
            'online_amount': 0,
            'retail_price': 0,
        }
        res = self.client.post(reverse('process_bill'), data=json.dumps(initial_payload), content_type='application/json')
        self.assertEqual(res.status_code, 200)
        bill_id = res.json()['bill_id']
        bill = Bill.objects.get(id=bill_id)

        # Verify initial stock: Item A stock reduced from 50 to 48
        reg_a.refresh_from_db()
        self.assertEqual(reg_a.stock_quantity, 48)
        reg_b.refresh_from_db()
        self.assertEqual(reg_b.stock_quantity, 30)

        # Verify initial StockTransaction created for Item A
        tx_a = StockTransaction.objects.filter(product=prod_a, reference=f"Bill {bill.invoice_number}")
        self.assertEqual(tx_a.count(), 1)
        self.assertEqual(tx_a.first().quantity, 2)

        # 2. Edit the bill: replace Item A with Item B (Qty: 3), change payment to Online -> Total ₹900
        edit_payload = {
            'editing_bill_id': bill.id,
            'items': [{'id': prod_b.id, 'quantity': 3}],
            'customer_name': 'Updated Customer',
            'customer_phone': '8888888888',
            'payment_method': 'online',
            'cash_amount': 0,
            'online_amount': 900,
            'retail_price': 0,
        }
        res_edit = self.client.post(reverse('process_bill'), data=json.dumps(edit_payload), content_type='application/json')
        self.assertEqual(res_edit.status_code, 200)

        # 3. Verify Stock Reversion & Deduction
        reg_a.refresh_from_db()
        self.assertEqual(reg_a.stock_quantity, 50)  # Reverted back from 48 to 50!
        reg_b.refresh_from_db()
        self.assertEqual(reg_b.stock_quantity, 27)  # Deducted 3 from 30 -> 27!

        # 4. Verify StockTransactions
        self.assertFalse(StockTransaction.objects.filter(product=prod_a, reference=f"Bill {bill.invoice_number}").exists())
        tx_b = StockTransaction.objects.filter(product=prod_b, reference=f"Bill {bill.invoice_number}")
        self.assertEqual(tx_b.count(), 1)
        self.assertEqual(tx_b.first().quantity, 3)

        # 5. Verify Bill & Dashboard / CSV Export Calculations
        bill.refresh_from_db()
        self.assertEqual(bill.total_amount, 900)
        self.assertEqual(bill.payment_method, 'online')
        self.assertEqual(bill.online_amount, 900)
        self.assertEqual(bill.cash_amount, 0)
        self.assertEqual(bill.customer_name, 'Updated Customer')

        # Check Sales Report List View Dashboard stats
        yesterday_iso = (timezone.now() - timezone.timedelta(days=1)).date().isoformat()
        today_iso = timezone.now().date().isoformat()
        list_res = self.client.get(reverse('owner_bill_list'), {'start_date': yesterday_iso, 'end_date': today_iso})
        self.assertEqual(list_res.status_code, 200)
        stats = list_res.context['stats']
        self.assertEqual(stats['total_online'], 900)
        self.assertEqual(stats['total_cash'], 500) # from self.bill created yesterday in setUp

        # Check CSV Export content contains updated customer & item info
        csv_res = self.client.get(reverse('export_sales_csv'))
        self.assertEqual(csv_res.status_code, 200)
        csv_content = csv_res.content.decode('utf-8')
        self.assertIn('Updated Customer', csv_content)
        self.assertIn('Item B', csv_content)
        self.assertNotIn('Original Customer', csv_content)


class RegionalManagerSalesReportBranchFilterTests(TestCase):
    def setUp(self):
        self.branch1 = Branch.objects.create(name='Branch Alpha', location='Loc 1', invoice_prefix='BA')
        self.branch2 = Branch.objects.create(name='Branch Beta', location='Loc 2', invoice_prefix='BB')
        self.rm = User.objects.create_user(
            username='rm_user',
            password='password123',
            role='regional_manager',
            active_branch=self.branch1,
        )
        self.bill_b1 = Bill.objects.create(
            branch=self.branch1,
            staff=self.rm,
            customer_name='Alpha Customer',
            payment_method='cash',
            total_amount=500,
            cash_amount=500,
        )
        self.bill_b2 = Bill.objects.create(
            branch=self.branch2,
            staff=self.rm,
            customer_name='Beta Customer',
            payment_method='online',
            total_amount=700,
            online_amount=700,
        )

    def test_regional_manager_can_select_branch_and_switch_back_to_all_branches(self):
        self.client.force_login(self.rm)

        # 1. Select a specific branch
        res_b1 = self.client.get(reverse('owner_bill_list'), {'branch': str(self.branch1.id)})
        self.assertEqual(res_b1.status_code, 200)
        self.assertEqual(res_b1.context['selected_branch'], str(self.branch1.id))
        bills_b1 = res_b1.context['page_obj'].object_list
        self.assertIn(self.bill_b1, bills_b1)
        self.assertNotIn(self.bill_b2, bills_b1)

        # 2. Switch back to "All Branches" (branch="")
        res_all = self.client.get(reverse('owner_bill_list'), {'branch': ''})
        self.assertEqual(res_all.status_code, 200)
        self.assertEqual(res_all.context['selected_branch'], '')
        bills_all = res_all.context['page_obj'].object_list
        self.assertIn(self.bill_b1, bills_all)
        self.assertIn(self.bill_b2, bills_all)
        self.assertContains(res_all, '<option value="" selected>All Branches</option>')

    def test_regional_manager_all_branches_csv_exports(self):
        self.client.force_login(self.rm)

        sales_csv = self.client.get(reverse('export_sales_csv'), {'branch': ''})
        self.assertEqual(sales_csv.status_code, 200)
        self.assertIn('Sales_Report_All_Branches_', sales_csv['Content-Disposition'])
        content = sales_csv.content.decode('utf-8')
        self.assertIn('Alpha Customer', content)
        self.assertIn('Beta Customer', content)

        gst_csv = self.client.get(reverse('export_gst_mis_csv'), {'branch': ''})
        self.assertEqual(gst_csv.status_code, 200)
        self.assertIn('GST_MIS_All_Branches_', gst_csv['Content-Disposition'])
        gst_content = gst_csv.content.decode('utf-8')
        self.assertIn('Branch Alpha', gst_content)
        self.assertIn('Branch Beta', gst_content)

    def test_regional_manager_all_branches_active_branch_not_overwritten(self):
        self.rm.active_branch = None
        self.rm.save(update_fields=['active_branch'])
        self.client.force_login(self.rm)

        res = self.client.get(reverse('owner_bill_list'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['selected_branch'], '')
        self.rm.refresh_from_db()
        self.assertIsNone(self.rm.active_branch)


class RolePosAndBillEditRightsEnforcementTestCase(TestCase):
    """Regression tests ensuring CustomRole POS Access & Bill Edit Rights toggles are strictly enforced."""

    def setUp(self):
        from users.models import CustomRole, RoleShiftPolicy

        self.branch = Branch.objects.create(name="KCL Branch", code=20001, invoice_prefix="KCL-1")
        self.owner = User.objects.create_user(
            username="sys_owner_perm",
            password="password123",
            role="owner",
            is_staff=True,
            active_branch=self.branch,
        )
        self.custom_role = CustomRole.objects.create(
            name="reginal maneger",
            code="reginal_maneger",
            dashboard_access="owner",
            has_pos_access=True,
            has_attendance_access=True,
            has_all_branches_access=True,
            has_product_rights=False,
            has_bill_edit_rights=True,
        )
        self.policy = RoleShiftPolicy.get_policy_for_role(self.custom_role.code)

        self.rm_user = User.objects.create_user(
            username="rm_test_staff",
            password="password123",
            role=self.custom_role.code,
            active_branch=self.branch,
        )
        self.rm_user.branches.add(self.branch)

        self.product = Product.objects.create(
            name="Test Polo",
            barcode="POLO99",
            price=Decimal("400"),
            branch=self.branch,
        )
        ProductRegistry.objects.create(product=self.product, branch=self.branch, stock_quantity=25)

        self.existing_bill = Bill.objects.create(
            branch=self.branch,
            staff=self.owner,
            customer_name="Existing Customer",
            customer_phone="9876543210",
            total_amount=400,
            payment_method="cash",
            cash_amount=400,
            online_amount=0,
        )
        BillItem.objects.create(
            bill=self.existing_bill,
            product=self.product,
            quantity=1,
            unit_price=400,
            subtotal=Decimal("400"),
        )

    def _update_role_toggles(self, *, pos_access, bill_edit, dashboard_access="owner"):
        self.client.force_login(self.owner)
        payload = {
            "policy_id": self.policy.id,
            "shift_start_time": "09:00:00",
            "shift_end_time": "17:00:00",
            "monthly_off_count": 4,
            "dashboard_access": dashboard_access,
            "has_attendance_access": "on",
            "has_all_branches_access": "on",
        }
        if pos_access:
            payload["has_pos_access"] = "on"
        if bill_edit:
            payload["has_bill_edit_rights"] = "on"
        res = self.client.post(reverse("update_role_shift_policy"), payload)
        self.assertEqual(res.status_code, 302)

    def test_disabling_pos_and_bill_edit_blocks_custom_role_completely(self):
        import json
        # Step 1-2: Disable both POS Access and Bill Edit Rights on the custom role
        self._update_role_toggles(pos_access=False, bill_edit=False, dashboard_access="owner")
        self.rm_user.refresh_from_db()
        self.assertFalse(self.rm_user.can_access_pos)
        self.assertFalse(self.rm_user.can_edit_bills)

        # Step 3: Log in as staff member assigned to that role
        self.client.force_login(self.rm_user)

        # Portal choice hides Billing & POS card
        portal_res = self.client.get(reverse("portal_choice"))
        self.assertEqual(portal_res.status_code, 200)
        self.assertNotContains(portal_res, reverse("select_portal", args=["billing"]))

        # Portal entry & billing_redirect block access
        self.assertRedirects(
            self.client.get(reverse("select_portal", args=["billing"])),
            reverse("portal_choice"),
        )
        self.assertRedirects(
            self.client.get(reverse("billing_redirect")),
            reverse("portal_choice"),
        )

        # Step 4: Cannot open POS or create a new bill
        self.assertRedirects(
            self.client.get(reverse("pos_index")),
            reverse("portal_choice"),
        )
        self.assertEqual(self.client.get(reverse("search_products"), {"q": "Polo"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("get_product_by_barcode"), {"barcode": "POLO99"}).status_code, 403)

        bills_before = Bill.objects.count()
        create_res = self.client.post(
            reverse("process_bill"),
            data=json.dumps({
                "items": [{"id": self.product.id, "quantity": 1}],
                "customer_name": "Blocked New",
                "customer_phone": "9999999999",
                "payment_method": "cash",
                "cash_amount": 400,
                "online_amount": 0,
            }),
            content_type="application/json",
        )
        self.assertEqual(create_res.status_code, 403)
        self.assertEqual(Bill.objects.count(), bills_before)

        # Step 5: Cannot see Edit button or edit existing bill (even same-day with ?from_pos=true)
        list_res = self.client.get(reverse("owner_bill_list"))
        self.assertEqual(list_res.status_code, 200)
        self.assertNotContains(list_res, reverse("edit_bill_back", args=[self.existing_bill.id]))

        detail_res = self.client.get(reverse("bill_detail", args=[self.existing_bill.id]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertFalse(detail_res.context["allow_edit"])

        self.assertEqual(
            self.client.get(reverse("edit_bill_back", args=[self.existing_bill.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(f"{reverse('edit_bill_back', args=[self.existing_bill.id])}?from_pos=true").status_code,
            403,
        )

        edit_res = self.client.post(
            reverse("process_bill"),
            data=json.dumps({
                "editing_bill_id": self.existing_bill.id,
                "items": [{"id": self.product.id, "quantity": 2}],
                "customer_name": "Tampered",
                "customer_phone": "9876543210",
                "payment_method": "cash",
                "cash_amount": 800,
                "online_amount": 0,
            }),
            content_type="application/json",
        )
        self.assertEqual(edit_res.status_code, 403)
        self.existing_bill.refresh_from_db()
        self.assertEqual(self.existing_bill.customer_name, "Existing Customer")

    def test_enabling_pos_only_allows_new_bill_but_still_blocks_bill_edit(self):
        import json
        self._update_role_toggles(pos_access=True, bill_edit=False, dashboard_access="regional_manager")
        self.rm_user.refresh_from_db()
        self.assertTrue(self.rm_user.can_access_pos)
        self.assertFalse(self.rm_user.can_edit_bills)

        self.client.force_login(self.rm_user)

        # Can open POS and generate a new bill
        self.assertEqual(self.client.get(reverse("pos_index")).status_code, 200)
        create_res = self.client.post(
            reverse("process_bill"),
            data=json.dumps({
                "items": [{"id": self.product.id, "quantity": 1}],
                "customer_name": "Allowed New",
                "customer_phone": "9999999999",
                "payment_method": "cash",
                "cash_amount": 400,
                "online_amount": 0,
            }),
            content_type="application/json",
        )
        self.assertEqual(create_res.status_code, 200)

        # Still cannot edit an existing bill
        list_res = self.client.get(reverse("owner_bill_list"))
        self.assertNotContains(list_res, reverse("edit_bill_back", args=[self.existing_bill.id]))
        self.assertEqual(
            self.client.get(reverse("edit_bill_back", args=[self.existing_bill.id])).status_code,
            403,
        )

        # Re-enabling Bill Edit Rights immediately restores editing (cache invalidated cleanly)
        self._update_role_toggles(pos_access=True, bill_edit=True, dashboard_access="regional_manager")
        self.client.force_login(self.rm_user)
        self.assertEqual(
            self.client.get(reverse("edit_bill_back", args=[self.existing_bill.id])).status_code,
            302,
        )

    def test_builtin_manager_bill_edit_toggle_grants_and_revokes_edit_access(self):
        import json
        manager = User.objects.create_user(
            username="branch_mgr_toggle_test",
            password="password123",
            role="manager",
            active_branch=self.branch,
            has_pos_access=True,
            has_bill_edit_rights=False,
        )
        manager.branches.add(self.branch)

        # 1. With Bill Edit OFF: Manager cannot see Edit button or edit existing bill
        self.client.force_login(manager)
        list_res = self.client.get(reverse("owner_bill_list"))
        self.assertNotContains(list_res, reverse("edit_bill_back", args=[self.existing_bill.id]))
        self.assertEqual(
            self.client.get(reverse("edit_bill_back", args=[self.existing_bill.id])).status_code,
            403,
        )

        # 2. Owner sees Edit toggle for Manager in Staff tab, but NOT for Sales Staff
        sales_staff = User.objects.create_user(
            username="sales_staff_no_edit_toggle",
            password="password123",
            role="sales_staff",
            active_branch=self.branch,
            has_pos_access=True,
        )
        sales_staff.branches.add(self.branch)
        self.assertFalse(sales_staff.can_edit_bills)

        self.client.force_login(self.owner)
        staff_page = self.client.get(f"{reverse('branch_staff_management')}?tab=staff")
        self.assertEqual(staff_page.status_code, 200)
        self.assertContains(staff_page, f'id="billEditSwitch{manager.id}"')
        self.assertNotContains(staff_page, f'id="billEditSwitch{sales_staff.id}"')

        toggle_on = self.client.post(
            reverse("toggle_bill_edit_rights", args=[manager.id]),
            data=json.dumps({"has_bill_edit_rights": True, "sync_product_rights": True}),
            content_type="application/json",
        )
        self.assertEqual(toggle_on.status_code, 200)
        self.assertTrue(toggle_on.json()["has_bill_edit_rights"])
        self.assertTrue(toggle_on.json()["has_product_rights"])

        # 3. Manager can now see Edit button, edit existing bill, AND access Product Create
        self.client.force_login(manager)
        list_res_on = self.client.get(reverse("owner_bill_list"))
        self.assertContains(list_res_on, reverse("edit_bill_back", args=[self.existing_bill.id]))
        self.assertEqual(
            self.client.get(reverse("edit_bill_back", args=[self.existing_bill.id])).status_code,
            302,
        )
        self.assertEqual(self.client.get(reverse("product_create")).status_code, 200)

        # 4. Owner toggles single Edit switch OFF -> BOTH bill edit & product rights immediately revoked
        self.client.force_login(self.owner)
        toggle_off = self.client.post(
            reverse("toggle_bill_edit_rights", args=[manager.id]),
            data=json.dumps({"has_bill_edit_rights": False, "sync_product_rights": True}),
            content_type="application/json",
        )
        self.assertEqual(toggle_off.status_code, 200)
        self.assertFalse(toggle_off.json()["has_bill_edit_rights"])
        self.assertFalse(toggle_off.json()["has_product_rights"])

        self.client.force_login(manager)
        self.assertEqual(
            self.client.get(reverse("edit_bill_back", args=[self.existing_bill.id])).status_code,
            403,
        )
        self.assertRedirects(self.client.get(reverse("product_create")), reverse("product_list"))

    def test_custom_regional_manager_sees_all_three_portal_cards_and_management(self):
        # Configure custom role with Regional Manager Dashboard + all 5 access rights enabled
        self._update_role_toggles(pos_access=True, bill_edit=True, dashboard_access="regional_manager")
        self.rm_user.refresh_from_db()
        self.assertTrue(self.rm_user.is_regional_manager)
        self.assertTrue(self.rm_user.can_access_pos)
        self.assertTrue(self.rm_user.can_access_attendance)

        self.client.force_login(self.rm_user)

        # All 3 portal cards must appear on portal selection screen
        portal_res = self.client.get(reverse("portal_choice"))
        self.assertEqual(portal_res.status_code, 200)
        self.assertContains(portal_res, reverse("branch_staff_management"))
        self.assertContains(portal_res, "Enter Management")
        self.assertContains(portal_res, reverse("select_portal", args=["billing"]))
        self.assertContains(portal_res, reverse("select_portal", args=["attendance"]))

        # Can actually open Branch & Staff Management portal (defaults to Staff tab for Regional Manager)
        mgmt_res = self.client.get(reverse("branch_staff_management"))
        self.assertEqual(mgmt_res.status_code, 200)
        self.assertEqual(mgmt_res.context["active_tab"], "staff")

        # Can open Billing & POS (redirects to owner_dashboard multi-branch view)
        self.assertRedirects(
            self.client.get(reverse("billing_redirect")),
            reverse("owner_dashboard"),
        )


class SalesAnalyticsTestCase(TestCase):
    """Tests for strictly System Admin-only Sales Analytics & Smart Suggestions page."""

    def setUp(self):
        from users.models import CustomRole

        self.branch_a = Branch.objects.create(name="Nellore Main", code=40001, invoice_prefix="NM")
        self.branch_b = Branch.objects.create(name="Guntur Hub", code=40002, invoice_prefix="GH")

        self.owner = User.objects.create_user(
            username="analytics_owner", password="password123", role="owner", is_staff=True, active_branch=self.branch_a
        )
        self.rm = User.objects.create_user(
            username="analytics_rm", password="password123", role="regional_manager", active_branch=self.branch_a
        )
        self.custom_owner_role = CustomRole.objects.create(
            name="Analytics Exec", code="analytics_exec", dashboard_access="owner",
            has_pos_access=True, has_attendance_access=True, has_all_branches_access=True,
        )
        self.custom_owner = User.objects.create_user(
            username="analytics_custom_owner", password="password123", role=self.custom_owner_role.code, active_branch=self.branch_a
        )
        self.staff = User.objects.create_user(
            username="analytics_staff", password="password123", role="sales_staff", active_branch=self.branch_a
        )

        self.fast_prod = Product.objects.create(name="Fast Cotton Shirt", barcode="FAST01", price=Decimal("500"), branch=self.branch_a)
        self.slow_prod = Product.objects.create(name="Slow Winter Jacket", barcode="SLOW01", price=Decimal("1200"), branch=self.branch_a)
        ProductRegistry.objects.create(product=self.fast_prod, branch=self.branch_a, stock_quantity=3, low_stock_threshold=10)
        ProductRegistry.objects.create(product=self.slow_prod, branch=self.branch_a, stock_quantity=40, low_stock_threshold=10)

        bill = Bill.objects.create(
            branch=self.branch_a,
            staff=self.owner,
            total_amount=2500,
            payment_method="cash",
            cash_amount=2500,
            online_amount=0,
        )
        BillItem.objects.create(
            bill=bill, product=self.fast_prod, quantity=5, unit_price=500, subtotal=Decimal("2500")
        )

    def test_sales_analytics_strictly_system_admin_only(self):
        url = reverse("sales_analytics")
        for non_admin in [self.rm, self.custom_owner, self.staff]:
            self.client.force_login(non_admin)
            res = self.client.get(url)
            self.assertEqual(res.status_code, 302)

        self.client.force_login(self.owner)
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Sales Analytics")
        self.assertContains(res, "salesTrendChart")

    def test_sales_analytics_aggregations_filters_and_smart_suggestions(self):
        import json

        self.client.force_login(self.owner)
        res = self.client.get(reverse("sales_analytics"), {"preset": "week", "group_by": "daily"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["total_sales"], 2500.0)
        self.assertEqual(res.context["total_bills"], 1)
        self.assertEqual(res.context["total_items_sold"], 5)

        chart_data = json.loads(res.context["chart_data_json"])
        self.assertEqual(chart_data["top_products"]["by_qty"]["labels"][0], "Fast Cotton Shirt")
        self.assertEqual(chart_data["top_products"]["by_qty"]["values"][0], 5)
        self.assertEqual(chart_data["branches"]["labels"][0], "Nellore Main")

        sug_titles = [s["title"] for s in res.context["suggestions"]]
        self.assertTrue(any("Restock" in t for t in sug_titles))
        self.assertTrue(any("Slow-Moving" in t for t in sug_titles))

        # Branch filter to empty branch B returns 0 sales cleanly (supports both branch & branch_id)
        res_b = self.client.get(reverse("sales_analytics"), {"preset": "monthly", "branch_id": str(self.branch_b.id)})
        self.assertEqual(res_b.status_code, 200)
        self.assertEqual(res_b.context["total_sales"], 0.0)
        self.assertEqual(res_b.context["selected_branch_obj"].id, self.branch_b.id)

    def test_top_products_csv_export_branch_wise_and_admin_only(self):
        url = reverse("sales_analytics")
        # Non-admin blocked from CSV export
        self.client.force_login(self.rm)
        res_blocked = self.client.get(url, {"export": "top_products_csv"})
        self.assertEqual(res_blocked.status_code, 302)

        # Admin gets UTF-8 CSV with Branch & Branch Rank columns for Excel filtering
        self.client.force_login(self.owner)
        res_csv = self.client.get(url, {"export": "top_products_csv", "preset": "30d", "sort": "qty"})
        self.assertEqual(res_csv.status_code, 200)
        self.assertIn("text/csv", res_csv["Content-Type"])
        body = res_csv.content.decode("utf-8-sig")
        self.assertIn("Overall Rank,Branch Rank,Branch,Product Name", body)
        self.assertIn("Nellore Main,Fast Cotton Shirt,FAST01,N/A,500,3,5,2500,1", body)


class ReturnNegativeQuantityValidationTestCase(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(name="Ret Branch", code="40001", invoice_prefix="RB")
        self.owner = User.objects.create_user(
            username="ret_qty_owner", password="password123", role="owner", active_branch=self.branch
        )
        self.prod = Product.objects.create(name="Denim Shirt", barcode="DEN01", price=Decimal("800"), branch=self.branch)
        ProductRegistry.objects.create(product=self.prod, branch=self.branch, stock_quantity=10)
        self.bill = Bill.objects.create(
            branch=self.branch, staff=self.owner, total_amount=1600, payment_method="cash", cash_amount=1600, online_amount=0
        )
        self.bill_item = BillItem.objects.create(
            bill=self.bill, product=self.prod, quantity=2, unit_price=800, subtotal=Decimal("1600")
        )
        self.client.force_login(self.owner)

    def test_blocks_negative_and_zero_return_or_exchange_quantities(self):
        import json
        from billing.forms import ReturnCreateForm

        # 1. Negative return quantity -> invalid
        form_neg_ret = ReturnCreateForm(
            data={
                "invoice_id": self.bill.invoice_number,
                "reason": "Size issue",
                "return_items": json.dumps([{
                    "id": self.bill_item.id,
                    "quantity": -1,
                    "condition": "GOOD",
                    "action_type": "EXCHANGE",
                    "replacement_product_id": self.prod.id,
                    "replacement_quantity": 1,
                }]),
            },
            user=self.owner,
        )
        self.assertFalse(form_neg_ret.is_valid())
        self.assertIn("Return quantity must be at least 1", str(form_neg_ret.errors))

        # 2. Negative exchange/replacement quantity -> invalid
        form_neg_exch = ReturnCreateForm(
            data={
                "invoice_id": self.bill.invoice_number,
                "reason": "Size issue",
                "return_items": json.dumps([{
                    "id": self.bill_item.id,
                    "quantity": 1,
                    "condition": "GOOD",
                    "action_type": "EXCHANGE",
                    "replacement_product_id": self.prod.id,
                    "replacement_quantity": -2,
                }]),
            },
            user=self.owner,
        )
        self.assertFalse(form_neg_exch.is_valid())
        self.assertIn("Exchange / replacement quantity must be at least 1", str(form_neg_exch.errors))

        # 3. Zero exchange/replacement quantity -> invalid
        form_zero_exch = ReturnCreateForm(
            data={
                "invoice_id": self.bill.invoice_number,
                "reason": "Size issue",
                "return_items": json.dumps([{
                    "id": self.bill_item.id,
                    "quantity": 1,
                    "condition": "GOOD",
                    "action_type": "EXCHANGE",
                    "replacement_product_id": self.prod.id,
                    "replacement_quantity": 0,
                }]),
            },
            user=self.owner,
        )
        self.assertFalse(form_zero_exch.is_valid())
        self.assertIn("Exchange / replacement quantity must be at least 1", str(form_zero_exch.errors))







