from django.contrib import messages
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.views.decorators.cache import never_cache
from django.http import JsonResponse
from .forms import ReturnCreateForm
from .models import Bill, BillItem
from core.models import ProductRegistry, StockTransaction, StockAdjustment

def _get_bill_items_data(bill, max_items=None):
    from .return_models import ReturnRequest
    from django.db.models import Sum, Q
    from core.models import ComboGroup, ComboPrice, ProductRegistry, Product

    bill_items = []
    too_many_items = False
    
    items_qs = bill.items.select_related("product", "combo_group").all()
    all_bill_items = list(items_qs)
    items_list = all_bill_items
    
    if max_items and len(items_list) > max_items:
        too_many_items = True
        items_list = items_list[:max_items]

    if not items_list:
        return [], False

    item_ids = [item.id for item in items_list]
    all_product_ids = [item.product_id for item in all_bill_items]
    all_barcodes = [item.product.barcode for item in all_bill_items if item.product.barcode]

    approved_returns = ReturnRequest.objects.filter(
        bill_item_id__in=item_ids,
        status=ReturnRequest.Status.APPROVED
    ).values('bill_item').annotate(total=Sum('quantity'))
    returned_qty_map = {r['bill_item']: r['total'] for r in approved_returns}

    # Include both saved combo_groups on BillItems and active ComboGroups at this branch matching by ID or barcode
    saved_cg_ids = {item.combo_group_id for item in all_bill_items if item.combo_group_id}
    cg_filter = Q(branches=bill.branch, is_active=True) & (
        Q(products__id__in=all_product_ids) | Q(products__barcode__in=all_barcodes)
    )
    if saved_cg_ids:
        cg_filter = cg_filter | Q(id__in=saved_cg_ids)

    combo_groups = list(
        ComboGroup.objects.filter(cg_filter).prefetch_related('products', 'tiers').distinct()
    )

    combo_map_by_id = {}
    combo_map_by_barcode = {}
    combo_product_ids = set(all_product_ids)
    combo_barcodes_all = set(all_barcodes)
    for cg in combo_groups:
        for p in cg.products.all():
            combo_product_ids.add(p.id)
            if p.barcode:
                combo_barcodes_all.add(p.barcode)
            if p.id not in combo_map_by_id:
                combo_map_by_id[p.id] = cg
            if p.barcode and p.barcode not in combo_map_by_barcode:
                combo_map_by_barcode[p.barcode] = cg

    # Map branch registries by barcode so we use the bill branch's stock & Product ID
    registries = ProductRegistry.objects.filter(
        Q(product_id__in=combo_product_ids) | Q(product__barcode__in=combo_barcodes_all),
        branch=bill.branch
    ).select_related('product')

    barcode_registry_map = {}
    prod_id_stock_map = {}
    for reg in registries:
        prod_id_stock_map[reg.product_id] = reg.stock_quantity
        if reg.product.barcode:
            barcode_registry_map[reg.product.barcode] = reg

    # Compute per-ComboGroup billed totals & discount ratios on this bill
    combo_total_qty = {}
    combo_billed_subtotals = {}
    combo_regular_totals = {}
    billed_unit_price_by_id = {}
    billed_unit_price_by_barcode = {}

    for b_item in all_bill_items:
        billed_unit_price_by_id[b_item.product_id] = int(b_item.unit_price)
        if b_item.product.barcode:
            billed_unit_price_by_barcode[b_item.product.barcode] = int(b_item.unit_price)

        cg = b_item.combo_group or combo_map_by_id.get(b_item.product_id) or combo_map_by_barcode.get(b_item.product.barcode)
        if cg:
            combo_total_qty[cg.id] = combo_total_qty.get(cg.id, 0) + b_item.quantity
            combo_billed_subtotals[cg.id] = combo_billed_subtotals.get(cg.id, 0.0) + float(b_item.subtotal)
            combo_regular_totals[cg.id] = combo_regular_totals.get(cg.id, 0.0) + (float(b_item.product.price) * b_item.quantity)

    # Pre-fetch single-product ComboPrice fallbacks for items on this bill
    single_combo_map = {}
    for cp in ComboPrice.objects.filter(
        Q(branch=bill.branch) | Q(branch__isnull=True),
        product_id__in=all_product_ids
    ).order_by('quantity'):
        single_combo_map.setdefault(cp.product_id, []).append(cp)

    for item in items_list:
        returned_qty = returned_qty_map.get(item.id, 0)
        remaining_qty = max(0, item.quantity - returned_qty)
        
        cg = item.combo_group or combo_map_by_id.get(item.product_id) or combo_map_by_barcode.get(item.product.barcode)
        is_combo = False
        combo_name = ""
        combo_eligible_product_ids = []
        combo_eligible_barcodes = []
        combo_tiers = []
        combo_eligible_products = []
        
        if cg:
            tiers_list = list(cg.tiers.all())
            min_combo_qty = min([t.quantity for t in tiers_list]) if tiers_list else 1
            if item.combo_group_id == cg.id or combo_total_qty.get(cg.id, 0) >= min_combo_qty:
                is_combo = True
                combo_name = cg.name
                reg_total = combo_regular_totals.get(cg.id, 0.0)
                billed_total = combo_billed_subtotals.get(cg.id, 0.0)
                combo_ratio = min(1.0, billed_total / reg_total) if reg_total > 0 else 1.0
                combo_tiers = [f"{t.quantity} items → ₹{t.price:.0f}" for t in tiers_list]

                seen_barcodes = set()
                eligible_ids_set = set()
                eligible_barcodes_set = set()
                for p in cg.products.all():
                    eligible_ids_set.add(p.id)
                    if p.barcode:
                        eligible_barcodes_set.add(p.barcode)

                    # Deduplicate by barcode so branch-specific product copy is shown once with exact branch stock
                    dedup_key = p.barcode or f"id:{p.id}"
                    if dedup_key in seen_barcodes:
                        continue
                    seen_barcodes.add(dedup_key)

                    branch_reg = barcode_registry_map.get(p.barcode) if p.barcode else None
                    display_prod = branch_reg.product if branch_reg else p
                    eligible_ids_set.add(display_prod.id)
                    stock = branch_reg.stock_quantity if branch_reg else prod_id_stock_map.get(p.id, 0)

                    # Use the bill's combo unit price for billed products, or proportional combo rate for sibling products
                    if display_prod.id in billed_unit_price_by_id:
                        combo_unit_price = billed_unit_price_by_id[display_prod.id]
                    elif display_prod.barcode and display_prod.barcode in billed_unit_price_by_barcode:
                        combo_unit_price = billed_unit_price_by_barcode[display_prod.barcode]
                    else:
                        combo_unit_price = int(round(float(display_prod.price) * combo_ratio))

                    combo_eligible_products.append({
                        "id": display_prod.id,
                        "name": display_prod.name,
                        "barcode": display_prod.barcode,
                        "price": combo_unit_price,
                        "mrp": int(display_prod.price),
                        "stock": stock
                    })

                combo_eligible_product_ids = list(eligible_ids_set)
                combo_eligible_barcodes = list(eligible_barcodes_set)

        # Fallback: Single-Product ComboPrice purchase (e.g., Buy 2 pcs of same item at combo rate)
        if not is_combo:
            single_tiers = single_combo_map.get(item.product_id, [])
            achieved_single = any(item.quantity >= cp.quantity for cp in single_tiers)
            if achieved_single or (int(item.unit_price) < int(item.product.price) and item.is_combo_purchase):
                is_combo = True
                combo_name = f"{item.product.name} Combo"
                combo_eligible_product_ids = [item.product.id]
                combo_eligible_barcodes = [item.product.barcode] if item.product.barcode else []
                combo_tiers = [f"{cp.quantity} pcs → ₹{cp.price:.0f}" for cp in single_tiers]
                branch_reg = barcode_registry_map.get(item.product.barcode) if item.product.barcode else None
                stock = branch_reg.stock_quantity if branch_reg else prod_id_stock_map.get(item.product.id, 0)
                combo_eligible_products = [{
                    "id": item.product.id,
                    "name": item.product.name,
                    "barcode": item.product.barcode,
                    "price": int(item.unit_price),
                    "mrp": int(item.product.price),
                    "stock": stock
                }]
        
        bill_items.append({
            "id": item.id,
            "product_id": item.product.id,
            "product_name": item.product.name,
            "product_barcode": item.product.barcode,
            "quantity": item.quantity,
            "returned_quantity": returned_qty,
            "remaining_quantity": remaining_qty,
            "unit_price": int(item.unit_price),
            "mrp": int(item.product.price),
            "is_combo": is_combo,
            "combo_name": combo_name,
            "combo_eligible_product_ids": combo_eligible_product_ids,
            "combo_eligible_barcodes": combo_eligible_barcodes,
            "combo_tiers": combo_tiers,
            "combo_eligible_products": combo_eligible_products,
        })
        
    return bill_items, too_many_items


def _get_branch_products_data(branch_id, limit=500):
    if not branch_id:
        return []
    registries = ProductRegistry.objects.filter(
        branch_id=branch_id
    ).select_related('product')[:limit]
    
    products = []
    for reg in registries:
        p = reg.product
        products.append({
            "id": p.id,
            "name": p.name,
            "barcode": p.barcode or "",
            "price": int(p.price),
            "stock": reg.stock_quantity
        })
    return products


@login_required
@never_cache
def return_create_view(request):
    """Handle product return creation.
    GET: display form with optional pre‑filled invoice ID and bill items.
    POST: validate form, process returns, and redirect on success.
    """
    from .return_models import ReturnRequest
    from django.db.models import Sum

    bill = None

    # ---------- POST handling ----------
    return_confirmed = False
    redirect_url = ""
    success_message = ""
    if request.method == "POST":
        form = ReturnCreateForm(request.POST, user=request.user)
        if form.is_valid():
            returns = form.save(request.user)
            return_confirmed = True
            success_message = f"Processed {len(returns)} returned item(s) successfully."
            redirect_url_name = "staff_activity" if request.user.role == 'sales_staff' else "owner_bill_list"
            from django.urls import reverse
            redirect_url = reverse(redirect_url_name)
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        # ---------- GET handling ----------
        initial = {}
        invoice_id = request.GET.get("invoice_id")
        if invoice_id:
            try:
                invoice_id_str = str(invoice_id).strip()
                bill = Bill.objects.filter(invoice_number__iexact=invoice_id_str).first()
                if not bill and invoice_id_str.isdigit():
                    bill = Bill.objects.get(id=int(invoice_id_str))
                if bill and not request.user.is_superuser and bill.branch != request.user.active_branch:
                    bill = None
                if bill:
                    initial["invoice_id"] = bill.invoice_number or str(bill.id)
                else:
                    initial["invoice_id"] = invoice_id
            except Bill.DoesNotExist:
                initial["invoice_id"] = invoice_id
        form = ReturnCreateForm(initial=initial, user=request.user)

    # ---------- Prepare bill items JSON for the template ----------
    import json
    bill_items_json = "[]"
    invoice_id = request.GET.get("invoice_id") or request.POST.get("invoice_id")
    if invoice_id:
        try:
            invoice_id_str = str(invoice_id).strip()
            bill = Bill.objects.filter(invoice_number__iexact=invoice_id_str).first()
            if not bill and invoice_id_str.isdigit():
                bill = Bill.objects.get(id=int(invoice_id_str))
            
            if bill and not request.user.is_superuser and bill.branch != request.user.active_branch:
                bill = None
            
            if bill:
                bill_items, too_many_items = _get_bill_items_data(bill, max_items=200)
                bill_items_json = json.dumps(bill_items)
                request.session['too_many_items'] = too_many_items
            else:
                bill_items_json = "[]"
        except (Bill.DoesNotExist, ValueError):
            pass

    target_branch_id = ""
    if bill:
        target_branch_id = bill.branch.id
    elif request.user.is_authenticated and request.user.active_branch:
        target_branch_id = request.user.active_branch.id

    branch_products = _get_branch_products_data(target_branch_id)
    all_products_json = json.dumps(branch_products)

    selected_bill_item = form.data.get("bill_item") if form.is_bound else ""
    selected_quantity = form.data.get("quantity") if form.is_bound else 1
    selected_condition = form.data.get("condition") if form.is_bound else "GOOD"
    selected_action_type = form.data.get("action_type") if form.is_bound else "EXCH_SAME"

    return render(request, "billing/return_form.html", {
        "form": form,
        "bill_items_json": bill_items_json,
        "all_products_json": all_products_json,
        "target_branch_id": target_branch_id,
        "selected_bill_item": selected_bill_item,
        "selected_quantity": selected_quantity,
        "selected_condition": selected_condition,
        "selected_action_type": selected_action_type,
        "return_confirmed": return_confirmed,
        "redirect_url": redirect_url,
        "success_message": success_message,
    })


@login_required
@never_cache
def get_bill_items_api(request):
    """AJAX endpoint: returns bill items for a given invoice ID including return history details."""
    from .return_models import ReturnRequest
    from django.db.models import Sum

    invoice_id = request.GET.get("invoice_id")
    if not invoice_id:
        return JsonResponse({"items": []})
    try:
        invoice_id_str = str(invoice_id).strip()
        bill = Bill.objects.filter(invoice_number__iexact=invoice_id_str).first()
        if not bill and invoice_id_str.isdigit():
            bill = Bill.objects.get(id=int(invoice_id_str))
    except (Bill.DoesNotExist, ValueError):
        return JsonResponse({"items": [], "error": "Bill not found"})

    if not bill:
        return JsonResponse({"items": [], "error": "Bill not found"})

    if not request.user.is_superuser and bill.branch != request.user.active_branch:
        return JsonResponse({"items": [], "error": "This invoice does not belong to your active branch."})

    items, _ = _get_bill_items_data(bill)
    branch_products = _get_branch_products_data(bill.branch.id if bill else None)

    return JsonResponse({
        "items": items,
        "products": branch_products,
        "branch_id": bill.branch.id if bill else ""
    })


@login_required
@never_cache
def get_replacement_product_api(request):
    """AJAX endpoint: returns product details by barcode and branch ID for exchange replacement lookup."""
    from core.models import Branch, ProductRegistry
    barcode = request.GET.get('barcode', '').strip()
    branch_id = request.GET.get('branch_id', '')

    if not barcode:
        return JsonResponse({'error': 'No barcode provided'}, status=400)
    if not branch_id:
        return JsonResponse({'error': 'No branch ID provided'}, status=400)

    try:
        branch = Branch.objects.get(id=int(branch_id))
        if not request.user.is_superuser and not request.user.get_accessible_branches().filter(id=branch.id).exists():
            return JsonResponse({'error': 'Permission denied'}, status=403)

        registry = ProductRegistry.objects.select_related('product').get(
            product__barcode=barcode,
            branch=branch
        )
        return JsonResponse({
            'id': registry.product.id,
            'name': registry.product.name,
            'barcode': registry.product.barcode,
            'price': float(registry.product.price),
            'stock': registry.stock_quantity
        })
    except (Branch.DoesNotExist, ValueError):
        return JsonResponse({'error': 'Branch not found'}, status=404)
    except ProductRegistry.DoesNotExist:
        return JsonResponse({'error': 'Product not found at this branch'}, status=404)


def _process_stock(ret, user):
    """Process stock changes based on return condition and action type.

    GOOD condition  → Add back to stock (IN transaction)
    DAMAGED condition → Record damage adjustment (Op/In/Out/Cl)
    """
    product = ret.product
    branch = ret.active_branch
    qty = ret.quantity

    if not product or not branch:
        return

    registry, _ = ProductRegistry.objects.get_or_create(
        product=product,
        branch=branch,
        defaults={"stock_quantity": 0},
    )

    if ret.condition == "GOOD":
        if ret.action_type in ("EXCHANGE", "EXCH_SAME"):
            # Net‑neutral exchange: no stock change
            pass
        else:
            # Treat as refund / other GOOD actions
            registry.stock_quantity += qty
            registry.save()
            StockTransaction.objects.create(
                product=product,
                branch=branch,
                transaction_type="IN",
                quantity=qty,
                reference=f"Return #{ret.pk} ({ret.get_action_type_display()})",
                user=user,
            )
    elif ret.condition == "DAMAGED":
        # Record a damage adjustment
        from django.db.models import Sum, Q
        txns = StockTransaction.objects.filter(product=product, branch=branch)
        stock_in = txns.filter(transaction_type="IN").aggregate(t=Sum("quantity"))["t"] or 0
        stock_out = txns.filter(transaction_type="OUT").aggregate(t=Sum("quantity"))["t"] or 0
        opening = registry.stock_quantity - stock_in + stock_out
        correction = -qty
        closing = registry.stock_quantity + correction
        StockAdjustment.objects.create(
            product=product,
            branch=branch,
            opening_balance=opening,
            closing_balance=closing,
            adjustment_quantity=correction,
            reference=f"Return #{ret.pk} damaged",
            user=user,
        )
