from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.http import JsonResponse, HttpResponse
from django.contrib.auth.decorators import login_required
from django.db import transaction, models
from django.utils import timezone
from django.db.models import Sum, Count, F, Subquery, OuterRef
from core.models import Product, ProductRegistry, StockTransaction, ComboPrice
from .models import Bill, BillItem
import json
import csv
from decimal import Decimal, ROUND_HALF_UP

@login_required
def pos_index(request):
    is_authorized_edit = request.user.can_edit_bills and 'pos_edit_cart' in request.session
    if not request.user.can_access_pos and not is_authorized_edit:
        messages.error(request, "You do not have permission to access the POS billing interface.")
        return redirect('portal_choice')

    # Auto-initialize active branch if None
    if not request.user.active_branch:
        accessible = request.user.get_accessible_branches()
        if accessible.exists():
            request.user.active_branch = accessible.first()
            request.user.save()

    # Fetch ONLY the first 50 items for initial Quick Select (instantly fast page load!)
    registrations_qs = ProductRegistry.objects.filter(branch=request.user.active_branch)
    total_products_count = registrations_qs.count()
    registrations = registrations_qs.select_related('product').prefetch_related('product__combos')[:50]
    
    # We no longer pre-load all 5000 products into memory on page load.
    # Instead, search is performed dynamically via AJAX.
    products_json = '[]'
    
    # Check for edit cart data in session
    edit_cart_data = request.session.pop('pos_edit_cart', None)
    
    # Fetch active combo groups for this branch so the POS can apply live combo pricing
    from core.models import ComboGroup
    combo_groups_data = []
    if request.user.active_branch:
        active_groups = ComboGroup.objects.filter(
            is_active=True, branches=request.user.active_branch
        ).prefetch_related('products', 'tiers')
        for grp in active_groups:
            tiers = [{'quantity': t.quantity, 'price': int(t.price)} for t in grp.tiers.all()]
            if not tiers:
                continue
            products_all = list(grp.products.all())
            combo_groups_data.append({
                'id': grp.id,
                'combo_id': grp.combo_id,
                'name': grp.name,
                'tiers': tiers,
                'product_ids': [str(p.id) for p in products_all],
                'barcodes': [p.barcode for p in products_all],
            })
    
    return render(request, 'pos/index.html', {
        'registrations': registrations,
        'total_products_count': total_products_count,
        'products_json': products_json,
        'edit_cart_data_json': json.dumps(edit_cart_data) if edit_cart_data else 'null',
        'combo_groups_json': json.dumps(combo_groups_data),
    })

@login_required
def search_products(request):
    """Dynamic AJAX product search for the POS page. Loads matches instantly."""
    if not (request.user.can_access_pos or request.user.can_edit_bills):
        return JsonResponse({'error': 'You do not have POS access permission.'}, status=403)
    from django.db.models import Q
    query = request.GET.get('q', '').strip()
    if not query:
        return JsonResponse([], safe=False)
        
    registrations = ProductRegistry.objects.filter(
        branch=request.user.active_branch
    ).filter(
        Q(product__name__icontains=query) | Q(product__barcode__icontains=query)
    ).select_related('product').prefetch_related('product__combos')[:50]
    
    results = []
    for reg in registrations:
        combos = [{'quantity': c.quantity, 'price': int(c.price)} for c in reg.product.combos.all()]
        results.append({
            'id': reg.product.id,
            'name': reg.product.name,
            'barcode': reg.product.barcode,
            'price': int(reg.product.price),
            'stock': reg.stock_quantity,
            'low_stock_threshold': reg.low_stock_threshold,
            'combos': combos
        })
    return JsonResponse(results, safe=False)

@login_required
def get_product_by_barcode(request):
    if not (request.user.can_access_pos or request.user.can_edit_bills):
        return JsonResponse({'error': 'You do not have POS access permission.'}, status=403)
    barcode = request.GET.get('barcode')
    if not barcode:
        return JsonResponse({'error': 'No barcode provided'}, status=400)
    
    try:
        active_br = request.user.active_branch
        registry = ProductRegistry.objects.filter(
            branch=active_br,
            product__barcode=barcode
        ).select_related('product').prefetch_related('product__combos').first()

        if registry:
            product = registry.product
            stock = registry.stock_quantity
        else:
            product = Product.objects.prefetch_related('combos').get(barcode=barcode, branch=active_br)
            stock = 0

        combos_list = [
            {'quantity': c.quantity, 'price': int(c.price)}
            for c in sorted(product.combos.all(), key=lambda x: x.quantity, reverse=True)
            if c.branch_id == active_br.id or c.branch_id is None
        ]

        return JsonResponse({
            'id': product.id,
            'name': product.name,
            'barcode': product.barcode,
            'price': int(product.price),
            'stock': stock,
            'combos': combos_list,
        })
    except Product.DoesNotExist:
        return JsonResponse({'error': 'Product not found'}, status=404)


@login_required
@transaction.atomic
def process_bill(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            editing_bill_id = data.get('editing_bill_id')
            items = data.get('items', [])
            customer_name = data.get('customer_name', '')
            customer_phone = data.get('customer_phone', '')
            payment_method = data.get('payment_method', 'cash')
            try:
                cash_amount = int(round(float(data.get('cash_amount', 0))))
            except (ValueError, TypeError):
                cash_amount = 0
            try:
                online_amount = int(round(float(data.get('online_amount', 0))))
            except (ValueError, TypeError):
                online_amount = 0
            retail_price = 0
            
            if not items:
                return JsonResponse({'error': 'Cart is empty'}, status=400)
            
            with transaction.atomic():
                if editing_bill_id:
                    # Retrieve existing bill for modification
                    bill = get_object_or_404(Bill, id=editing_bill_id)
                    
                    # Double-check authorization to edit
                    can_edit = request.user.can_edit_bills
                    is_newly_created = request.user.can_access_pos and (request.session.get('newly_created_bill_id') == bill.id)
                    if not (can_edit or is_newly_created):
                        return JsonResponse({'error': 'Unauthorized to edit this bill.'}, status=403)
                    
                    # Revert stock quantities of old items in bulk
                    old_items = list(bill.items.all())
                    if old_items:
                        old_product_ids = [item.product_id for item in old_items]
                        old_registries = ProductRegistry.objects.filter(product_id__in=old_product_ids, branch=bill.branch)
                        old_regs_dict = {r.product_id: r for r in old_registries}
                        
                        regs_to_revert = {}
                        for old_item in old_items:
                            reg = old_regs_dict.get(old_item.product_id)
                            if reg:
                                reg.stock_quantity += old_item.quantity
                                regs_to_revert[reg.id] = reg
                        if regs_to_revert:
                            ProductRegistry.objects.bulk_update(list(regs_to_revert.values()), ['stock_quantity'])

                    # Delete old stock transactions
                    StockTransaction.objects.filter(
                        branch=bill.branch,
                        reference=f"Bill {bill.invoice_number}"
                    ).delete()
                    # Delete old bill items
                    bill.items.all().delete()
                    
                    # Update bill properties
                    bill.staff = request.user
                    bill.customer_name = customer_name
                    bill.customer_phone = customer_phone
                    bill.payment_method = payment_method
                    bill.cash_amount = cash_amount
                    bill.online_amount = online_amount
                    bill.retail_price = 0

                else:
                    if not request.user.can_access_pos:
                        return JsonResponse({'error': 'You do not have POS access to generate new bills.'}, status=403)
                    # Create a new Bill
                    bill = Bill.objects.create(
                        branch=request.user.active_branch,
                        staff=request.user,
                        customer_name=customer_name,
                        customer_phone=customer_phone,
                        total_amount=0,  # Will update after items
                        payment_method=payment_method,
                        cash_amount=cash_amount,
                        online_amount=online_amount,
                        retail_price=0
                    )
                
                subtotal_amount = 0
                # Track the regular (non‑discounted) total for all items before any combo pricing is applied
                regular_total_sum = 0
                resolved_items = []
                
                product_ids = [int(item['id']) for item in items]
                
                # Fetch all products in bulk
                products_dict = Product.objects.in_bulk(product_ids)
                
                # Fetch all registries in bulk
                registries = ProductRegistry.objects.filter(product_id__in=product_ids, branch=bill.branch)
                registries_dict = {r.product_id: r for r in registries}
                
                regs_to_update = {}
                for item in items:
                    pid = int(item['id'])
                    quantity = int(item['quantity'])
                    
                    product = products_dict.get(pid)
                    if not product:
                        raise ValueError(f"Product not found for ID: {pid}")
                        
                    # Stock logic
                    registry = registries_dict.get(pid)
                    if not registry:
                        raise ValueError(f"Stock registry not found for product: {product.name}")
                        
                    if registry.stock_quantity < quantity:
                        raise ValueError(f"Insufficient stock for {product.name} at {bill.branch.name}. Available: {registry.stock_quantity}")
                    
                    # Decrement stock in memory
                    registry.stock_quantity -= quantity
                    regs_to_update[registry.id] = registry
                    
                    resolved_items.append({
                        'product': product,
                        'quantity': quantity,
                    })
                    # Accumulate regular total (price before any combo discount)
                    regular_total_sum += float(product.price) * quantity
                
                # Bulk update registry stock quantities
                if regs_to_update:
                    ProductRegistry.objects.bulk_update(list(regs_to_update.values()), ['stock_quantity'])

                # Now calculate subtotals and unit prices using multi-product combo groups first, then fallback to individual combos
                from core.combo_views import calculate_optimal_combo_price, ComboGroup
                from decimal import Decimal
                
                # Fetch active combo groups for this branch
                active_combo_groups = ComboGroup.objects.filter(is_active=True, branches=bill.branch).prefetch_related('products', 'tiers')
                processed_items = set()
                
                for group in active_combo_groups:
                    group_tiers = [(t.quantity, t.price) for t in group.tiers.all()]
                    if not group_tiers:
                        continue
                    
                    # Cache the barcodes of products in the combo group in memory to avoid N+1 queries
                    group_barcodes = {p.barcode for p in group.products.all()}
                    
                    # Find resolved items belonging to this combo group that haven't been processed
                    group_cart_items = []
                    for r_item in resolved_items:
                        p = r_item['product']
                        if p.id not in processed_items and p.barcode in group_barcodes:
                            group_cart_items.append(r_item)
                            
                    if not group_cart_items:
                        continue

                    # Check if total quantity of eligible items satisfies the minimum milestone
                    total_qty = sum(r_item['quantity'] for r_item in group_cart_items)
                    min_qty = min(t[0] for t in group_tiers)
                    if total_qty < min_qty:
                        continue
                        
                    # Expand items to get individual base prices
                    expanded_prices = []
                    for r_item in group_cart_items:
                        p = r_item['product']
                        qty = r_item['quantity']
                        for _ in range(qty):
                            expanded_prices.append(float(p.price))
                            
                    if not expanded_prices:
                        continue
                        
                    # Calculate optimal combo price
                    optimal_price = calculate_optimal_combo_price(expanded_prices, group_tiers)
                    
                    # Distribute the optimal price proportionally
                    regular_total = sum(expanded_prices)
                    discount_ratio = float(optimal_price) / regular_total if regular_total > 0 else 1.0
                    
                    allocated_subtotals = []
                    sum_allocated = 0
                    
                    for r_item in group_cart_items:
                        qty = r_item['quantity']
                        p = r_item['product']
                        item_regular_subtotal = float(p.price * qty)
                        item_allocated_subtotal = round(item_regular_subtotal * discount_ratio)
                        allocated_subtotals.append(item_allocated_subtotal)
                        sum_allocated += item_allocated_subtotal
                        
                    # Adjust rounding difference on the first item
                    diff = round(float(optimal_price)) - sum_allocated
                    if diff != 0 and len(allocated_subtotals) > 0:
                        allocated_subtotals[0] += diff
                        
                    # Save the results in resolved_items dict
                    for idx, r_item in enumerate(group_cart_items):
                        sub = allocated_subtotals[idx]
                        qty = r_item['quantity']
                        r_item['subtotal'] = Decimal(str(sub))
                        r_item['unit_price'] = int(round(float(sub / qty))) if qty > 0 else 0
                        r_item['combo_group'] = group
                        processed_items.add(r_item['product'].id)
                
                # Fetch all fallback combos in a single query to avoid N+1 queries
                combo_prices = ComboPrice.objects.filter(product_id__in=product_ids, branch=bill.branch).order_by('-quantity')
                combos_by_product = {}
                for cp in combo_prices:
                    combos_by_product.setdefault(cp.product_id, []).append(cp)

                # Fallback for remaining items
                for r_item in resolved_items:
                    p = r_item['product']
                    if p.id in processed_items:
                        continue
                        
                    qty = r_item['quantity']
                    combos = combos_by_product.get(p.id, [])
                    
                    achieved_combo = None
                    for combo in combos:
                        if qty >= combo.quantity:
                            achieved_combo = combo
                            break
                            
                    if achieved_combo:
                        unit_price = float(achieved_combo.price) / achieved_combo.quantity
                        combo_subtotal = qty * unit_price
                        regular_subtotal = qty * float(p.price)
                        subtotal = min(combo_subtotal, regular_subtotal)
                    else:
                        subtotal = qty * float(p.price)
                        
                    r_item['subtotal'] = Decimal(str(round(subtotal)))
                    r_item['unit_price'] = int(round(subtotal / qty)) if qty > 0 else 0

                # Phase 3: Create BillItems, log StockTransactions, and sum subtotals in bulk
                bill_items_to_create = []
                stock_transactions_to_create = []
                for r_item in resolved_items:
                    product = r_item['product']
                    quantity = r_item['quantity']
                    subtotal = r_item['subtotal']
                    effective_unit_price = r_item['unit_price']
                    
                    bill_items_to_create.append(BillItem(
                        bill=bill,
                        product=product,
                        quantity=quantity,
                        unit_price=effective_unit_price,
                        subtotal=subtotal,
                        combo_group=r_item.get('combo_group'),
                    ))
                    
                    stock_transactions_to_create.append(StockTransaction(
                        product=product,
                        branch=bill.branch,
                        transaction_type='OUT',
                        quantity=quantity,
                        reference=f"Bill {bill.invoice_number}",
                        user=request.user
                    ))
                    
                    subtotal_amount += subtotal
                
                if bill_items_to_create:
                    BillItem.objects.bulk_create(bill_items_to_create)
                if stock_transactions_to_create:
                    StockTransaction.objects.bulk_create(stock_transactions_to_create)
                
                # Compute total amount by rounding subtotal like the UI does
                subtotal_rounded = Decimal(subtotal_amount).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
                total_amount = int(subtotal_rounded)
                # Ensure non‑negative total
                if total_amount < 0:
                    total_amount = 0
                # Guard: if discounts have zeroed the total but there are priced items, fall back to the regular total
                if total_amount == 0 and regular_total_sum > 0:
                    total_amount = int(Decimal(regular_total_sum).quantize(Decimal('1'), rounding=ROUND_HALF_UP))

                # Validation for split payment – exact match after rounding
                if payment_method == 'split' and cash_amount + online_amount != total_amount:
                    raise ValueError(f"Split amounts (₹{cash_amount} + ₹{online_amount}) do not match total ₹{total_amount}")

                # Assign amounts based on payment method
                if payment_method == 'cash':
                    bill.cash_amount = total_amount
                    bill.online_amount = 0
                elif payment_method == 'online':
                    bill.online_amount = total_amount
                    bill.cash_amount = 0
                elif payment_method == 'split':
                    bill.cash_amount = cash_amount
                    bill.online_amount = online_amount
                
                # Persist total amount on the Bill
                bill.total_amount = total_amount
                bill.save()
                
            request.session['newly_created_bill_id'] = bill.id
            request.session.pop('exchange_customer', None)  # Clear exchange info after successful billing
            return JsonResponse({'success': True, 'bill_id': bill.id})
            
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=400)
            
    return JsonResponse({'error': 'Invalid request'}, status=405)


@login_required
@transaction.atomic
def update_customer_details(request, bill_id):
    if request.method == 'POST':
        bill = get_object_or_404(Bill, id=bill_id)
        if not request.user.is_superuser and bill.branch != request.user.active_branch:
            return JsonResponse({'error': 'Unauthorized'}, status=403)
            
        data = json.loads(request.body)
        bill.customer_name = data.get('customer_name', bill.customer_name)
        bill.customer_phone = data.get('customer_phone', bill.customer_phone)
        bill.save()
        return JsonResponse({'success': True})
    return JsonResponse({'error': 'Invalid request'}, status=405)

@login_required
def edit_bill_back(request, bill_id):
    bill = get_object_or_404(Bill, id=bill_id)
    
    # Permission check: strictly enforce Bill Edit Rights (built-in admins always allowed)
    can_edit = request.user.can_edit_bills

    # Check permissions (branch ownership & access)
    accessible_branches = request.user.get_accessible_branches()
    if not request.user.is_superuser and not request.user.is_owner() and bill.branch != request.user.active_branch:
        if bill.branch not in accessible_branches:
            return HttpResponse("Unauthorized to edit this bill.", status=403)

    # For users without Bill Edit Rights, only allow immediate edit of a bill they just created in POS today
    is_newly_created = request.user.can_access_pos and (request.session.get('newly_created_bill_id') == bill.id)

    if not can_edit:
        if not is_newly_created:
            return HttpResponse("You do not have permission to edit existing bills.", status=403)
        from django.utils import timezone
        if bill.created_at.date() != timezone.now().date():
            return HttpResponse("Editing is only allowed on the same day the bill was created.", status=403)

    # Auto-switch active branch for authorized users editing a bill belonging to another accessible branch
    if bill.branch and request.user.active_branch != bill.branch:
        if request.user.is_superuser or request.user.is_owner() or bill.branch in accessible_branches:
            request.user.active_branch = bill.branch
            request.user.save()
            
    bill_items = list(bill.items.select_related('product').all())
    product_ids = [item.product_id for item in bill_items]

    # Bulk fetch current stock registries for these items
    registries = ProductRegistry.objects.filter(product_id__in=product_ids, branch=bill.branch)
    stock_dict = {r.product_id: r.stock_quantity for r in registries}

    # Bulk fetch combo prices for these items
    combos_qs = ComboPrice.objects.filter(product_id__in=product_ids, branch=bill.branch).order_by('-quantity')
    combos_dict = {}
    for c in combos_qs:
        combos_dict.setdefault(c.product_id, []).append({'quantity': c.quantity, 'price': int(c.price)})

    items_data = []
    for item in bill_items:
        current_stock = stock_dict.get(item.product_id, 0)
        combos_list = combos_dict.get(item.product_id, [])

        items_data.append({
            'id': str(item.product.id),
            'name': item.product.name,
            'barcode': item.product.barcode,
            'price': int(item.product.price),
            'quantity': item.quantity,
            'stock': current_stock + item.quantity, # virtual stock including this bill's items
            'combos': combos_list,
        })
        
    # Store in session
    request.session['pos_edit_cart'] = {
        'editing_bill_id': bill.id,
        'invoice_number': bill.invoice_number or f"#{bill.id}",
        'items': items_data,
        'customer_name': bill.customer_name or '',
        'customer_phone': bill.customer_phone or '',
        'payment_method': bill.payment_method,
        'retail_price': 0,
        'cash_amount': int(bill.cash_amount),
        'online_amount': int(bill.online_amount),
    }
    
    return redirect('pos_index')

@login_required
def bill_detail(request, bill_id):
    """Show a web-based bill receipt with download & WhatsApp buttons."""
    # Ensure user can only see bills from their active branch
    bill = get_object_or_404(Bill, id=bill_id)
    if not request.user.is_superuser and bill.branch != request.user.active_branch:
        return HttpResponse("Unauthorized to view this bill.", status=403)
    items = bill.items.select_related('product').all()
    # Build WhatsApp message text
    import urllib.parse
    public_url = request.build_absolute_uri(f"/billing/share/{bill.share_id}/")
    wa_lines = [
        f"*Bill {bill.invoice_number or bill.id} - {bill.branch.name}*",
        f"View/Download Bill: {public_url}",
        "Follow us on Instagram: https://www.instagram.com/aaron_garments?igsh=YWpkdWE0emkyZjNv"
    ]
    wa_text = "\n".join(wa_lines)
    # Normalize phone number: strip non-digits and ensure it has a country code (default to '91' for India)
    def normalize_phone(phone: str) -> str:
        digits = ''.join(filter(str.isdigit, phone))
        # If the number is 10 digits, prepend '91' for India by default
        if len(digits) == 10:
            return f"91{digits}"
        return digits
    normalized_phone = normalize_phone(bill.customer_phone) if bill.customer_phone else ''
    encoded_text = urllib.parse.quote(wa_text)
    wa_link = f"https://wa.me/{normalized_phone}?text={encoded_text}" if normalized_phone else None
    
    # Check if this bill can be edited: allow admins, owners, or users with edit rights anytime,
    # or sales staff immediately after creating the bill in this session.
    from_pos = request.GET.get('from_pos') == 'true'
    newly_created_id = request.session.get('newly_created_bill_id')
    can_edit_rights = request.user.can_edit_bills
    allow_edit = can_edit_rights or (request.user.can_access_pos and newly_created_id == bill.id)
    
    # Build items list with barcode formatting for Code39 font
    items = list(items)
    for it in items:
        raw_bc = it.product.barcode or ''
        # Replace spaces with hyphens (safe delimiter) and wrap with asterisks as required by Code39
        safe_bc = raw_bc.replace(' ', '-')
        it.barcode_display = f"*{safe_bc}*"

    from .return_models import ReturnRequest
    returns = bill.return_requests.filter(status=ReturnRequest.Status.APPROVED).select_related('product', 'replacement_product')

    return render(request, 'billing/bill_detail.html', {
        'bill': bill,
        'items': items,
        'wa_link': wa_link,
        'public_url': public_url,
        'allow_edit': allow_edit,
        'first_time': request.session.get('newly_created_bill_id') == bill.id,
        'returns': returns,
        'from_pos': from_pos,
    })

def public_bill_detail(request, share_id):
    """Publicly accessible bill view for customers (no login required)."""
    bill = get_object_or_404(Bill, share_id=share_id)
    items = bill.items.select_related('product').all()
    # Prepare barcode for Code39: replace spaces with hyphens and wrap with asterisks
    items = list(items)
    for it in items:
        raw = it.product.barcode or ''
        safe = raw.replace(' ', '-')
        it.barcode_display = f"*{safe}*"
    # Build items list with barcode formatting for Code39 font
    items = list(items)
    for it in items:
        raw_bc = it.product.barcode or ''
        safe_bc = raw_bc.replace(' ', '-')
        it.barcode_display = f"*{safe_bc}*"

    from .return_models import ReturnRequest
    returns = bill.return_requests.filter(status=ReturnRequest.Status.APPROVED).select_related('product', 'replacement_product')

    return render(request, 'billing/public_bill_detail.html', {
        'bill': bill,
        'items': items,
        'returns': returns,
    })

@login_required
def staff_activity(request):
    request.session.pop('newly_created_bill_id', None)
    date_str = request.GET.get('date', timezone.now().date().isoformat())
    try:
        target_date = timezone.datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        target_date = timezone.now().date()
    
    # Filter bills for the logged-in staff at their active branch on the target date
    import datetime
    target_start = timezone.make_aware(datetime.datetime.combine(target_date, datetime.time.min))
    target_end = timezone.make_aware(datetime.datetime.combine(target_date, datetime.time.max))
    bills = Bill.objects.filter(
        staff=request.user,
        branch=request.user.active_branch,
        created_at__range=(target_start, target_end)
    ).order_by('-created_at').prefetch_related('items__product')
    
    # Aggregates
    stats = bills.aggregate(
        total_sales=Sum('total_amount'),
        transaction_count=Count('id')
    )
    
    # Items summary
    items_sold = BillItem.objects.filter(
        bill__in=bills
    ).values('product__name').annotate(total_qty=Sum('quantity')).order_by('-total_qty')

    context = {
        'bills': bills,
        'stats': stats,
        'items_sold': items_sold,
        'target_date': target_date.isoformat(),
        'today': timezone.now().date().isoformat(),
    }
    return render(request, 'billing/staff_activity.html', context)

@login_required
def owner_bill_list(request):
    """A comprehensive list of all bills for Owners and Managers."""
    request.session.pop('newly_created_bill_id', None)
    if not (request.user.is_owner() or request.user.is_manager()):
        return HttpResponse("Unauthorized", status=403)
    
    # Ensure active_branch is set only for branch-restricted managers (do not overwrite All Branches for owners/regional managers)
    can_view_all_branches = request.user.is_owner() or request.user.has_all_branches
    if not request.user.active_branch and not can_view_all_branches:
        accessible = request.user.get_accessible_branches()
        if accessible.exists():
            request.user.active_branch = accessible.first()
            request.user.save(update_fields=['active_branch'])
    # Restricted query for Managers (avoid redundant IN subquery for all-branch roles)
    if can_view_all_branches:
        bills = Bill.objects.all()
    else:
        accessible_branches = request.user.get_accessible_branches()
        bills = Bill.objects.filter(branch__in=accessible_branches)
    bills = bills.order_by('-created_at').select_related('branch', 'staff').prefetch_related('items__product', 'return_requests__product', 'return_requests__replacement_product')
    
    # Filter by active branch if manager
    if request.user.role in ['manager', 'assistant_manager']:
        # Default to active branch if no filter chosen, but the base query above already restricts to accessible branches
        pass
    
    # Filters from GET
    q = request.GET.get('q', '')
    branch_id = request.GET.get('branch')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')
    payment_method = request.GET.get('payment_method')
    
    # Handle search
    if q:
        # When a search query is present, ignore any date filters that may be submitted (e.g., default today values)
        start_date = None
        end_date = None
        from django.db.models import Q
        bills = bills.filter(
            Q(id__icontains=q) | 
            Q(invoice_number__icontains=q) | 
            Q(customer_name__icontains=q) | 
            Q(customer_phone__icontains=q)
        )
    
    # Handle branch restriction
    if can_view_all_branches:
        # Owners, Regional Managers, and all-branch roles: show All Branches unless a specific branch is explicitly chosen
        from core.models import Branch
        branches = Branch.objects.all()
        if branch_id and branch_id != 'None':
            if not branches.filter(id=branch_id).exists():
                branch_id = None
        else:
            branch_id = None
    else:
        branches = request.user.get_accessible_branches()
        # Ensure they can only filter branches they manage
        if 'branch' in request.GET:
            if branch_id and branch_id != 'None':
                if not branches.filter(id=branch_id).exists():
                    branch_id = str(request.user.active_branch.id) if request.user.active_branch else None
            else:
                # Explicitly selected "All Branches" (scoped to their accessible_branches)
                branch_id = None
        else:
            branch_id = str(request.user.active_branch.id) if request.user.active_branch else None

    if branch_id and branch_id != 'None':
        bills = bills.filter(branch_id=branch_id)
    import datetime
    from django.utils.dateparse import parse_date
    # Determine if default date range (today) should be applied.
    # The user requested that branch and payment filters should still default to showing today's bills,
    # unless a date range is explicitly selected, while a search query 'q' searches all-time.
    # Therefore, we default to today's date if 'q' is not set and no date filters are supplied.
    is_default_today = not q and (not start_date or start_date == 'None') and (not end_date or end_date == 'None')
    if is_default_today:
        today_iso = timezone.now().date().isoformat()
        start_date = today_iso
        end_date = today_iso
    # Parse start date (if provided)
    if start_date and start_date != 'None':
        parsed_start = parse_date(start_date)
        if parsed_start:
            start_datetime = timezone.make_aware(datetime.datetime.combine(parsed_start, datetime.time.min))
            bills = bills.filter(created_at__gte=start_datetime)
    # Parse end date (if provided)
    if end_date and end_date != 'None':
        parsed_end = parse_date(end_date)
        if parsed_end:
            end_datetime = timezone.make_aware(datetime.datetime.combine(parsed_end, datetime.time.max))
            bills = bills.filter(created_at__lte=end_datetime)
    # If default today was applied, clear the dates for the form UI so inputs appear clean/default
    if is_default_today:
        start_date = ''
        end_date = ''
    if payment_method and payment_method != 'None':
        bills = bills.filter(payment_method=payment_method)
        
    # Stats for the filtered selection
    from .return_models import ReturnRequest
    bill_aggs = bills.aggregate(
        total_bill=Sum('total_amount'),
        cash=Sum('cash_amount'),
        online=Sum('online_amount'),
        cnt=Count('id')
    )
    total_bill_amount = bill_aggs['total_bill'] or 0
    bill_cash = bill_aggs['cash'] or 0
    bill_online = bill_aggs['online'] or 0
    bill_count = bill_aggs['cnt'] or 0

    # Include extra payments collected from return/exchange transactions (skip query if 0 bills)
    if bill_count > 0:
        return_aggs = ReturnRequest.objects.filter(
            invoice__in=bills,
            status=ReturnRequest.Status.APPROVED
        ).aggregate(
            ret_cash=Sum('cash_amount'),
            ret_online=Sum('online_amount')
        )
        total_exchange_cash = return_aggs['ret_cash'] or 0
        total_exchange_online = return_aggs['ret_online'] or 0
    else:
        total_exchange_cash = 0
        total_exchange_online = 0
    total_exchange_collected = total_exchange_cash + total_exchange_online

    # Cash = bills cash + return exchange cash paid by customer
    total_cash = bill_cash + total_exchange_cash
    # Online = bills online + return exchange online paid by customer
    total_online = bill_online + total_exchange_online

    stats = {
        # Revenue = total billed + extra collected during exchanges
        'total_revenue': total_bill_amount + total_exchange_collected,
        'bill_count': bill_count,
        'total_cash': total_cash,
        'total_online': total_online,
    }
    
    from django.core.paginator import Paginator
    from decimal import Decimal
    paginator = Paginator(bills, 10)
    # Reuse already-computed bill_count to avoid a duplicate SELECT COUNT(*) query
    paginator.__dict__['count'] = bill_count
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Attach exchange extra collected & effective Net Paid from prefetched return_requests (0 extra SQL queries)
    page_bills = list(page_obj.object_list) if bill_count > 0 else []
    for b in page_bills:
        extra = sum(
            ((rr.cash_amount or Decimal('0')) + (rr.online_amount or Decimal('0'))
             for rr in b.return_requests.all()
             if rr.status == ReturnRequest.Status.APPROVED),
            Decimal('0')
        )
        b.exchange_extra = extra
        b.effective_net_paid = Decimal(str(b.total_amount)) + extra
    page_obj.object_list = page_bills

    # Evaluate branches once and share with base.html header selector (eliminates duplicate core_branch query)
    branches_list = list(branches)
    request.user._accessible_branches_list_cache = branches_list

    context = {
        'page_obj': page_obj,
        'stats': stats,
        'branches': branches_list,
        'selected_branch': branch_id or '',
        'start_date': start_date,
        'end_date': end_date,
        'selected_payment': payment_method,
        'query': q,
    }
    return render(request, 'billing/owner_bill_list.html', context)

@login_required
def export_sales_csv(request):
    # Only Owners and Managers can export
    if not (request.user.is_owner() or request.user.is_manager()):
        return HttpResponse("Unauthorized", status=403)
        
    accessible_branches = request.user.get_accessible_branches()
    can_view_all_branches = request.user.is_owner() or request.user.has_all_branches
    branch_id = request.GET.get('branch', '')
    
    target_branch = None
    if branch_id and branch_id != 'None':
        target_branch = accessible_branches.filter(id=branch_id).first()
    elif not can_view_all_branches and 'branch' not in request.GET and request.user.active_branch:
        target_branch = request.user.active_branch
    elif accessible_branches.count() == 1:
        target_branch = accessible_branches.first()

    import re
    now = timezone.now()
    timestamp = now.strftime('%Y-%m-%d_%H-%M-%p')
    if target_branch:
        safe_b_name = re.sub(r'[\s\W]+', '_', target_branch.name).strip('_')
        b_code = str(target_branch.code) if target_branch.code else ''
        b_code_str = f"_{b_code}" if b_code else ''
        filename = f"Sales_Report_{safe_b_name}{b_code_str}_{timestamp}.csv"
    else:
        filename = f"Sales_Report_All_Branches_{timestamp}.csv"
    
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    writer = csv.writer(response)
    writer.writerow(['Invoice Number', 'Branch Name', 'Branch Code', 'Staff', 'Customer', 'Phone', 'Original Total', 'Retail Price', 'Cash', 'Online', 'Payment Method', 'Purchased Items', 'Total Quantity', 'HSN Codes', 'Return Reason', 'Returned Items', 'Replacement Items', 'Exchange Pay Difference', 'Date & Time'])
    
    # Build base queryset with prefetched relations to avoid N+1 queries
    bills = Bill.objects.filter(branch__in=accessible_branches).order_by('-created_at').select_related('branch', 'staff').prefetch_related(
        'items__product',
        'return_requests__replacement_product',
        'return_requests__bill_item'
    )
    
    q = request.GET.get('q', '')
    start_date = request.GET.get('start_date', '')
    end_date = request.GET.get('end_date', '')
    payment_method = request.GET.get('payment_method', '')

    if q:
        from django.db.models import Q
        bills = bills.filter(
            Q(id__icontains=q) | 
            Q(invoice_number__icontains=q) | 
            Q(customer_name__icontains=q) | 
            Q(customer_phone__icontains=q)
        )
        
    if not can_view_all_branches:
        branches = accessible_branches
        if 'branch' in request.GET:
            if branch_id and branch_id != 'None':
                if not branches.filter(id=branch_id).exists():
                    branch_id = str(request.user.active_branch.id) if request.user.active_branch else None
            else:
                branch_id = None
        else:
            branch_id = str(request.user.active_branch.id) if request.user.active_branch else None
    else:
        if branch_id and branch_id != 'None':
            if not accessible_branches.filter(id=branch_id).exists():
                branch_id = None
        else:
            branch_id = None
            
    if branch_id and branch_id != 'None':
        bills = bills.filter(branch_id=branch_id)
        
    import datetime
    from django.utils.dateparse import parse_date
    
    # Default to today if no date range is provided
    if (not start_date or start_date == 'None') and (not end_date or end_date == 'None'):
        today = timezone.localtime(timezone.now()).date()
        parsed_start = today
        parsed_end = today
    else:
        parsed_start = parse_date(start_date) if (start_date and start_date != 'None') else None
        parsed_end = parse_date(end_date) if (end_date and end_date != 'None') else None

    if parsed_start:
        start_datetime = timezone.make_aware(datetime.datetime.combine(parsed_start, datetime.time.min))
        bills = bills.filter(created_at__gte=start_datetime)
    if parsed_end:
        end_datetime = timezone.make_aware(datetime.datetime.combine(parsed_end, datetime.time.max))
        bills = bills.filter(created_at__lte=end_datetime)
    if payment_method and payment_method != 'None':
        bills = bills.filter(payment_method=payment_method)
        
    from .return_models import ReturnRequest
    from core.models import ComboGroup
    
    # Cache all active combo groups for these branches in memory to avoid N+1 queries during is_combo_purchase checks
    active_combos_by_branch = {}
    combo_groups = ComboGroup.objects.filter(is_active=True, branches__in=accessible_branches).prefetch_related('products', 'tiers')
    for cg in combo_groups:
        for branch in cg.branches.all():
            active_combos_by_branch.setdefault(branch.id, []).append(cg)
            
    for bill in bills:
        purchased_items = ", ".join([f"{item.product.name} ({item.product.barcode}) [HSN: {item.product.size or '-'}] x{item.quantity}" for item in bill.items.all()])
        
        # Filter return requests in memory since they are prefetched
        returns_qs = [ret for ret in bill.return_requests.all() if ret.status == ReturnRequest.Status.APPROVED]
        reasons = []
        ret_items_list = []
        rep_items_list = []
        exchange_pay_diff = 0
        
        for ret in returns_qs:
            ret_items_list.append(f"{ret.product_name} ({ret.condition}) x{ret.quantity}")
            if ret.replacement_product:
                rep_items_list.append(f"{ret.replacement_product.name} x{ret.replacement_quantity}")
            
            # Show diff only for normal products, not combo products (calculate in-memory)
            is_combo = False
            if ret.bill_item:
                # Find matching combo group for this product at this branch in memory
                branch_combos = active_combos_by_branch.get(bill.branch_id, [])
                matching_combo = None
                for combo in branch_combos:
                    if any(p.barcode == ret.bill_item.product.barcode for p in combo.products.all()):
                        matching_combo = combo
                        break
                
                if matching_combo:
                    tiers = list(matching_combo.tiers.all())
                    if tiers:
                        min_combo_qty = min(t.quantity for t in tiers)
                        # Check total quantity of items in this bill belonging to this combo group
                        combo_barcodes = {p.barcode for p in matching_combo.products.all()}
                        total_group_qty = sum(item.quantity for item in bill.items.all() if item.product.barcode in combo_barcodes)
                        if total_group_qty >= min_combo_qty:
                            is_combo = True
            
            if not is_combo:
                exchange_pay_diff += ret.price_difference
            
            if ret.reason:
                reasons.append(ret.reason)
                
        returned_items = ", ".join(ret_items_list)
        replacement_items = ", ".join(rep_items_list)
        return_reason = ", ".join(set(reasons))
        
        writer.writerow([
            bill.invoice_number,
            bill.branch.name if bill.branch else 'N/A',
            bill.branch.code if bill.branch else 'N/A',
            bill.staff.username if bill.staff else 'N/A',
            bill.customer_name or 'Guest',
            bill.customer_phone or '',
            bill.total_amount,
            bill.retail_price,
            bill.cash_amount,
            bill.online_amount,
            bill.get_payment_method_display(),
            purchased_items,
            bill.total_quantity,
            bill.hsn_codes,
            return_reason,
            returned_items,
            replacement_items,
            f"{exchange_pay_diff:.2f}" if exchange_pay_diff else '0.00',
            timezone.localtime(bill.created_at).strftime('%Y-%m-%d %I:%M %p')
        ])
        
    return response

@login_required
def clear_exchange_session(request):
    """AJAX endpoint to clear the exchange_customer session state."""
    request.session.pop('exchange_customer', None)
    return JsonResponse({'success': True})

@login_required
def export_gst_mis_csv(request):
    # Only Owners and Managers can export
    if not (request.user.is_owner() or request.user.is_manager()):
        return HttpResponse("Unauthorized", status=403)
        
    accessible_branches = request.user.get_accessible_branches()
    can_view_all_branches = request.user.is_owner() or request.user.has_all_branches
    branch_id = request.GET.get('branch', '')
    
    target_branch = None
    if branch_id and branch_id != 'None':
        target_branch = accessible_branches.filter(id=branch_id).first()
    elif not can_view_all_branches and 'branch' not in request.GET and request.user.active_branch:
        target_branch = request.user.active_branch
    elif accessible_branches.count() == 1:
        target_branch = accessible_branches.first()

    import re
    now_str = timezone.now().strftime("%Y-%m-%d")
    if target_branch:
        safe_b_name = re.sub(r'[\s\W]+', '_', target_branch.name).strip('_')
        b_code = str(target_branch.code) if target_branch.code else ''
        b_code_str = f"_{b_code}" if b_code else ''
        filename = f"GST_MIS_{safe_b_name}{b_code_str}_{now_str}.csv"
    else:
        filename = f"GST_MIS_All_Branches_{now_str}.csv"
    
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    writer = csv.writer(response)
    writer.writerow(['Date', 'Invoice Number', 'Branch Name', 'Branch Code', 'Total Quantity', 'HSN Codes', 'Total Amount'])
    
    # Build base queryset
    bills = Bill.objects.filter(branch__in=accessible_branches).order_by('-created_at').select_related('branch', 'staff').prefetch_related('items__product')
    
    q = request.GET.get('q', '')
    start_date = request.GET.get('start_date', '')
    end_date = request.GET.get('end_date', '')
    payment_method = request.GET.get('payment_method', '')

    if q:
        from django.db.models import Q
        bills = bills.filter(
            Q(id__icontains=q) | 
            Q(invoice_number__icontains=q) | 
            Q(customer_name__icontains=q) | 
            Q(customer_phone__icontains=q)
        )
        
    if not can_view_all_branches:
        branches = accessible_branches
        if 'branch' in request.GET:
            if branch_id and branch_id != 'None':
                if not branches.filter(id=branch_id).exists():
                    branch_id = str(request.user.active_branch.id) if request.user.active_branch else None
            else:
                branch_id = None
        else:
            branch_id = str(request.user.active_branch.id) if request.user.active_branch else None
    else:
        if branch_id and branch_id != 'None':
            if not accessible_branches.filter(id=branch_id).exists():
                branch_id = None
        else:
            branch_id = None
            
    if branch_id and branch_id != 'None':
        bills = bills.filter(branch_id=branch_id)
        
    import datetime
    from django.utils.dateparse import parse_date
    
    # Default to today if no date range is provided
    if (not start_date or start_date == 'None') and (not end_date or end_date == 'None'):
        today = timezone.localtime(timezone.now()).date()
        parsed_start = today
        parsed_end = today
    else:
        parsed_start = parse_date(start_date) if (start_date and start_date != 'None') else None
        parsed_end = parse_date(end_date) if (end_date and end_date != 'None') else None

    if parsed_start:
        start_datetime = timezone.make_aware(datetime.datetime.combine(parsed_start, datetime.time.min))
        bills = bills.filter(created_at__gte=start_datetime)
    if parsed_end:
        end_datetime = timezone.make_aware(datetime.datetime.combine(parsed_end, datetime.time.max))
        bills = bills.filter(created_at__lte=end_datetime)
    if payment_method and payment_method != 'None':
        bills = bills.filter(payment_method=payment_method)
        
    for bill in bills:
        writer.writerow([
            bill.created_at.strftime('%Y-%m-%d'),
            bill.invoice_number,
            bill.branch.name if bill.branch else 'N/A',
            bill.branch.code if bill.branch else 'N/A',
            bill.total_quantity,
            bill.hsn_codes,
            bill.total_amount
        ])
        
    return response
