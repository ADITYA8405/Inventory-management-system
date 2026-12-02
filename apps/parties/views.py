"""
Supplier and customer screens.

Authorization uses Django model permissions (granted to the role groups in
apps/accounts/constants.py), as in the products module:

                  Supplier             Customer
    view_*   browse  Administrator     Administrator, Sales Employee
    add_*    create  Administrator     Administrator, Sales Employee
    change_* edit/deactivate, see inactive records   Administrator

Every view checks login first (anonymous -> login page), then the
permission (authenticated but not allowed -> 403). Records without
change_* permission are hidden when inactive (404 on detail).

The two kinds share the helpers and templates below; each URL still has its
own view function with an explicit permission check.
"""

from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import CustomerForm, SupplierForm
from .models import Customer, Supplier

PER_PAGE = 20


@dataclass(frozen=True)
class PartyKind:
    model: type
    form_class: type
    search_fields: tuple

    @property
    def name(self):
        return self.model._meta.model_name  # "supplier" / "customer"

    @property
    def verbose_name(self):
        return self.model._meta.verbose_name

    @property
    def verbose_name_plural(self):
        return self.model._meta.verbose_name_plural

    @property
    def has_contact_person(self):
        return "contact_person" in self.search_fields

    def perm(self, action):
        return f"parties.{action}_{self.name}"

    @property
    def urls(self):
        return {action: f"parties:{self.name}_{action}"
                for action in ("list", "detail", "create", "edit", "deactivate")}


SUPPLIER = PartyKind(Supplier, SupplierForm, ("name", "contact_person", "email", "phone"))
CUSTOMER = PartyKind(Customer, CustomerForm, ("name", "email", "phone"))


def _can_manage(user, kind):
    return user.has_perm(kind.perm("change"))


def _visible(user, kind):
    qs = kind.model.objects.all()
    if not _can_manage(user, kind):
        qs = qs.active()
    return qs


def _context(request, kind, **extra):
    return {"kind": kind, "can_manage": _can_manage(request.user, kind),
            "can_add": request.user.has_perm(kind.perm("add")), **extra}


def _list(request, kind):
    records = _visible(request.user, kind)
    can_manage = _can_manage(request.user, kind)

    query = request.GET.get("q", "").strip()
    if query:
        condition = Q()
        for field in kind.search_fields:
            condition |= Q(**{f"{field}__icontains": query})
        records = records.filter(condition)

    status = request.GET.get("status", "") if can_manage else ""
    if status == "active":
        records = records.filter(is_active=True)
    elif status == "inactive":
        records = records.filter(is_active=False)

    page = Paginator(records, PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "parties/party_list.html",
                  _context(request, kind, page=page, query=query, status=status))


def _detail(request, kind, pk):
    record = get_object_or_404(_visible(request.user, kind), pk=pk)
    return render(request, "parties/party_detail.html", _context(request, kind, record=record))


def _create(request, kind):
    form = kind.form_class(request.POST or None, include_status=_can_manage(request.user, kind))
    if request.method == "POST" and form.is_valid():
        record = form.save()
        messages.success(request, f"{kind.verbose_name.capitalize()} “{record}” created.")
        return redirect(kind.urls["detail"], pk=record.pk)
    return render(request, "parties/party_form.html", _context(request, kind, form=form))


def _edit(request, kind, pk):
    record = get_object_or_404(kind.model, pk=pk)
    form = kind.form_class(request.POST or None, instance=record)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{kind.verbose_name.capitalize()} “{record}” updated.")
        return redirect(kind.urls["detail"], pk=record.pk)
    return render(request, "parties/party_form.html",
                  _context(request, kind, form=form, record=record))


def _deactivate(request, kind, pk):
    record = get_object_or_404(kind.model, pk=pk)
    if record.is_active:
        record.is_active = False
        record.save(update_fields=["is_active", "updated_at"])
        messages.success(request, f"{kind.verbose_name.capitalize()} “{record}” deactivated.")
    return redirect(kind.urls["detail"], pk=record.pk)


# --- Suppliers (Administrator only) -------------------------------------------


@login_required
@permission_required("parties.view_supplier", raise_exception=True)
def supplier_list(request):
    return _list(request, SUPPLIER)


@login_required
@permission_required("parties.view_supplier", raise_exception=True)
def supplier_detail(request, pk):
    return _detail(request, SUPPLIER, pk)


@login_required
@permission_required("parties.add_supplier", raise_exception=True)
def supplier_create(request):
    return _create(request, SUPPLIER)


@login_required
@permission_required("parties.change_supplier", raise_exception=True)
def supplier_edit(request, pk):
    return _edit(request, SUPPLIER, pk)


@login_required
@permission_required("parties.change_supplier", raise_exception=True)
@require_POST
def supplier_deactivate(request, pk):
    return _deactivate(request, SUPPLIER, pk)


# --- Customers ----------------------------------------------------------------


@login_required
@permission_required("parties.view_customer", raise_exception=True)
def customer_list(request):
    return _list(request, CUSTOMER)


@login_required
@permission_required("parties.view_customer", raise_exception=True)
def customer_detail(request, pk):
    return _detail(request, CUSTOMER, pk)


@login_required
@permission_required("parties.add_customer", raise_exception=True)
def customer_create(request):
    return _create(request, CUSTOMER)


@login_required
@permission_required("parties.change_customer", raise_exception=True)
def customer_edit(request, pk):
    return _edit(request, CUSTOMER, pk)


@login_required
@permission_required("parties.change_customer", raise_exception=True)
@require_POST
def customer_deactivate(request, pk):
    return _deactivate(request, CUSTOMER, pk)
