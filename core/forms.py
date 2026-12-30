from django import forms
from django.forms import inlineformset_factory
from .models import Branch, Product, ComboPrice


class BranchForm(forms.ModelForm):
    class Meta:
        model = Branch
        fields = ['name', 'location', 'contact_number', 'invoice_prefix']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control rounded-pill'}),
            'location': forms.TextInput(attrs={'class': 'form-control rounded-pill'}),
            'contact_number': forms.TextInput(attrs={'class': 'form-control rounded-pill', 'placeholder': 'Contact Number (10 digits)', 'maxlength': '10', 'minlength': '10', 'pattern': '[0-9]{10}', 'inputmode': 'numeric', 'oninput': "this.value=this.value.replace(/[^0-9]/g,'')"}),
            'invoice_prefix': forms.TextInput(attrs={'class': 'form-control rounded-pill'}),
        }

    def clean_name(self):
        name = self.cleaned_data.get('name')
        if name:
            qs = Branch.objects.filter(name__iexact=name)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("A branch with this name already exists.")
        return name

    def clean_contact_number(self):
        contact = self.cleaned_data.get('contact_number')
        if contact:
            contact = contact.strip()
            if not contact.isdigit() or len(contact) != 10:
                raise forms.ValidationError("Contact number must be exactly 10 digits (numbers only, no special characters or letters).")
        return contact

    def clean_invoice_prefix(self):
        prefix = self.cleaned_data.get('invoice_prefix')
        if prefix:
            qs = Branch.objects.filter(invoice_prefix__iexact=prefix)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("A branch with this invoice prefix already exists.")
        return prefix

# Existing ProductForm (preserve previous definition). If the file already exists, this will overwrite; ensure to keep original content.

class ProductForm(forms.ModelForm):
    initial_branch = forms.ModelChoiceField(
        queryset=Branch.objects.all().order_by('code', 'id'),
        required=False,
        empty_label=None,
        label="Branch Location",
        widget=forms.Select(attrs={
            'autocomplete': 'off',
            'placeholder': 'Select a branch',
            'data-placeholder': 'Select a branch',
        })
    )
    initial_stock = forms.IntegerField(
        required=False,
        initial=0,
        min_value=0,
        max_value=2147483647,
        label="Initial Stock Quantity",
        widget=forms.NumberInput(attrs={'class': 'form-control rounded-pill', 'min': '0'})
    )
    low_stock_threshold = forms.IntegerField(
        required=False,
        initial=10,
        min_value=0,
        max_value=2147483647,
        label="Low Stock Alert Level",
        widget=forms.NumberInput(attrs={'class': 'form-control rounded-pill', 'min': '0'})
    )
    class Meta:
        model = Product
        fields = ['name', 'barcode', 'price', 'size']
        labels = {
            'size': 'HSN',
        }
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control rounded-pill', 'required': 'required', 'placeholder': 'Enter product name'}),
            'barcode': forms.TextInput(attrs={'class': 'form-control rounded-pill'}),
            'price': forms.NumberInput(attrs={'class': 'form-control rounded-pill', 'step': '1'}),
            'size': forms.TextInput(attrs={'class': 'form-control rounded-pill', 'placeholder': 'HSN Code'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Product name is strictly mandatory
        self.fields['name'].required = True
        self.fields['name'].error_messages['required'] = "Product name is required."
        # Ensure branch dropdown shows the branch name
        self.fields['initial_branch'].label_from_instance = lambda obj: obj.name

    def clean_name(self):
        name = (self.cleaned_data.get('name') or '').strip()
        if not name:
            raise forms.ValidationError("Product name is required and cannot be blank.")
        return name

    def clean_barcode(self):
        barcode = self.cleaned_data.get('barcode')
        if barcode:
            barcode = ' '.join(str(barcode).split())
            if not barcode:
                raise forms.ValidationError("Barcode cannot be empty.")
            qs = Product.objects.filter(barcode__iexact=barcode)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                existing = qs.first()
                raise forms.ValidationError(
                    f"A product with barcode '{barcode}' already exists ('{existing.name}'). Barcode must be unique."
                )
            return barcode
        raise forms.ValidationError("Barcode is required.")

    def clean(self):
        cleaned_data = super().clean()
        return cleaned_data

    def clean_price(self):
        price = self.cleaned_data.get('price')
        if price is not None:
            if price < 0:
                raise forms.ValidationError("Price cannot be negative.")
            # Convert to integer value (remove decimals)
            return int(price)
        return price

# Inline ComboPrice form and formset
class ComboPriceForm(forms.ModelForm):
    class Meta:
        model = ComboPrice
        fields = ['quantity', 'price']
        widgets = {
            'quantity': forms.NumberInput(attrs={'class': 'form-control rounded-pill', 'min': '1'}),
            'price': forms.NumberInput(attrs={'class': 'form-control rounded-pill', 'step': '1', 'min': '0'}),
        }

    def clean_quantity(self):
        qty = self.cleaned_data.get('quantity')
        if qty is not None and qty < 1:
            raise forms.ValidationError("Quantity must be at least 1.")
        return qty

    def clean_price(self):
        price = self.cleaned_data.get('price')
        if price is not None and price < 0:
            raise forms.ValidationError("Price cannot be negative.")
        return price

from django.forms import BaseInlineFormSet

class BaseComboPriceFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        for form in self.forms:
            if form.errors:
                return

        quantities = []
        for form in self.forms:
            if self.can_delete and self._should_delete_form(form):
                continue
            qty = form.cleaned_data.get('quantity')
            if qty in quantities:
                raise forms.ValidationError(f"Duplicate combo quantity: {qty}. Each milestone quantity must be unique.")
            if qty:
                quantities.append(qty)

ComboPriceFormSet = inlineformset_factory(
    Product,
    ComboPrice,
    form=ComboPriceForm,
    formset=BaseComboPriceFormSet,
    fields=['quantity', 'price'],
    extra=0,
    can_delete=True,
)



