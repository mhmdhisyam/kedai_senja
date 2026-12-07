import csv
import json
from datetime import date, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.db import transaction
from django.db.models import (
    Avg,
    Count,
    ExpressionWrapper,
    F,
    IntegerField,
    ProtectedError,
    Q,
    Sum,
)
from django.db.models.functions import ExtractHour, TruncDate
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
)

from .forms import CategoryForm, MenuItemForm
from .models import Category, MenuItem, Order, OrderItem


# ============================ MENU ==========================================
class MenuListView(LoginRequiredMixin, ListView):
    model = MenuItem
    template_name = "menu/menu_list.html"
    context_object_name = "items"
    paginate_by = 8

    def get_queryset(self):
        qs = MenuItem.objects.select_related("category")
        q = self.request.GET.get("q", "").strip()
        category = self.request.GET.get("category", "")
        status = self.request.GET.get("status", "")

        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(description__icontains=q))
        if category.isdigit():
            qs = qs.filter(category_id=category)
        if status == "available":
            qs = qs.filter(is_available=True)
        elif status == "unavailable":
            qs = qs.filter(is_available=False)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        agg = MenuItem.objects.aggregate(
            total=Count("id"),
            available=Count("id", filter=Q(is_available=True)),
            avg_price=Avg("price"),
        )
        ctx["stats"] = {
            "total": agg["total"],
            "available": agg["available"],
            "unavailable": agg["total"] - agg["available"],
            "avg_price": round(agg["avg_price"] or 0),
        }
        ctx["categories"] = Category.objects.all()

        params = self.request.GET.copy()
        params.pop("page", None)
        ctx["query_string"] = params.urlencode()
        ctx["is_filtered"] = any(self.request.GET.get(k) for k in ("q", "category", "status"))
        ctx["f"] = {
            "q": self.request.GET.get("q", ""),
            "category": self.request.GET.get("category", ""),
            "status": self.request.GET.get("status", ""),
        }
        return ctx


class MenuCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = MenuItem
    form_class = MenuItemForm
    template_name = "menu/menu_form.html"
    success_url = reverse_lazy("menu:menu_list")
    success_message = "Menu “%(name)s” ditambahkan."


class MenuUpdateView(LoginRequiredMixin, SuccessMessageMixin, UpdateView):
    model = MenuItem
    form_class = MenuItemForm
    template_name = "menu/menu_form.html"
    success_url = reverse_lazy("menu:menu_list")
    success_message = "Perubahan menu “%(name)s” disimpan."


class MenuDeleteView(LoginRequiredMixin, DeleteView):
    model = MenuItem
    success_url = reverse_lazy("menu:menu_list")
    http_method_names = ["post"]  # konfirmasi lewat dialog di frontend

    def form_valid(self, form):
        name = self.object.name
        if self.object.image:
            self.object.image.delete(save=False)  # bersihkan file foto
        response = super().form_valid(form)
        messages.success(self.request, f"Menu “{name}” dihapus.")
        return response


@require_POST
def toggle_availability(request, pk):
    """Ubah status dijual/habis lewat AJAX tanpa reload halaman."""
    if not request.user.is_authenticated:
        # AJAX: balas 401 (bukan redirect HTML) agar frontend bisa menampilkan pesan yang jelas
        return JsonResponse({"detail": "Sesi berakhir. Silakan masuk lagi."}, status=401)
    item = get_object_or_404(MenuItem, pk=pk)
    item.is_available = not item.is_available
    item.save(update_fields=["is_available", "updated_at"])

    available = MenuItem.objects.filter(is_available=True).count()
    total = MenuItem.objects.count()
    return JsonResponse(
        {
            "is_available": item.is_available,
            "name": item.name,
            "available_count": available,
            "unavailable_count": total - available,
        }
    )


# ============================ KATEGORI ======================================
class CategoryListView(LoginRequiredMixin, ListView):
    model = Category
    template_name = "menu/category_list.html"
    context_object_name = "categories"

    def get_queryset(self):
        return Category.objects.annotate(item_count=Count("items"))


class CategoryCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = Category
    form_class = CategoryForm
    template_name = "menu/category_form.html"
    success_url = reverse_lazy("menu:category_list")
    success_message = "Kategori “%(name)s” ditambahkan."


class CategoryUpdateView(LoginRequiredMixin, SuccessMessageMixin, UpdateView):
    model = Category
    form_class = CategoryForm
    template_name = "menu/category_form.html"
    success_url = reverse_lazy("menu:category_list")
    success_message = "Kategori “%(name)s” diperbarui."


class CategoryDeleteView(LoginRequiredMixin, DeleteView):
    model = Category
    success_url = reverse_lazy("menu:category_list")
    http_method_names = ["post"]

    def form_valid(self, form):
        name = self.object.name
        try:
            response = super().form_valid(form)
        except ProtectedError:
            messages.error(
                self.request,
                f"Kategori “{name}” masih punya menu. Pindahkan atau hapus menunya dulu.",
            )
            return redirect("menu:category_list")
        messages.success(self.request, f"Kategori “{name}” dihapus.")
        return response


# ============================ KASIR & PESANAN ===============================
class OrderError(Exception):
    """Pesanan tidak bisa disimpan; pesan ditampilkan apa adanya ke kasir."""


class PosView(LoginRequiredMixin, View):
    template_name = "menu/pos.html"

    def get(self, request):
        items = MenuItem.objects.filter(is_available=True, stock__gt=0).select_related("category")
        categories = Category.objects.filter(
            items__is_available=True, items__stock__gt=0
        ).distinct()
        return render(
            request,
            self.template_name,
            {
                "items": items,
                "categories": categories,
                "payments": Order.Payment.choices,
                "discount_types": Order.DiscountType.choices,
                "service_percent": settings.CAFE_SERVICE_PERCENT,
                "tax_percent": settings.CAFE_TAX_PERCENT,
            },
        )

    def post(self, request):
        # 1) Baca keranjang dari frontend: [{"id": 1, "qty": 2}, ...]
        try:
            lines = {}
            for row in json.loads(request.POST.get("cart", "[]")):
                pk, qty = int(row["id"]), int(row["qty"])
                if qty < 1:
                    raise ValueError
                lines[pk] = lines.get(pk, 0) + qty
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            messages.error(request, "Keranjang tidak valid. Muat ulang halaman lalu coba lagi.")
            return redirect("menu:pos")

        if not lines:
            messages.error(request, "Pilih minimal satu menu sebelum membayar.")
            return redirect("menu:pos")

        customer = request.POST.get("customer_name", "").strip()[:80]
        payment = request.POST.get("payment_method")
        if payment not in Order.Payment.values:
            payment = Order.Payment.CASH
        cash_raw = request.POST.get("cash_received", "").strip()
        cash = int(cash_raw) if cash_raw.isdigit() else None

        discount_type = request.POST.get("discount_type", "")
        if discount_type not in Order.DiscountType.values:
            discount_type = ""
        discount_raw = request.POST.get("discount_value", "").strip()
        discount_value = int(discount_raw) if discount_raw.isdigit() else 0

        # 2) Harga & stok SELALU dihitung ulang di server (jangan percaya angka dari browser)
        try:
            with transaction.atomic():
                menu = {m.pk: m for m in MenuItem.objects.select_for_update().filter(pk__in=lines)}
                subtotal = 0
                for pk, qty in lines.items():
                    m = menu.get(pk)
                    if m is None:
                        raise OrderError("Ada menu yang sudah dihapus. Muat ulang halaman kasir.")
                    if not m.is_available:
                        raise OrderError(f"{m.name} sedang tidak dijual.")
                    if qty > m.stock:
                        raise OrderError(f"Stok {m.name} tinggal {m.stock}.")
                    subtotal += m.price * qty

                pricing = Order.price_order(
                    subtotal,
                    discount_type=discount_type,
                    discount_value=discount_value,
                    service_percent=settings.CAFE_SERVICE_PERCENT,
                    tax_percent=settings.CAFE_TAX_PERCENT,
                )

                if payment == Order.Payment.CASH and cash is not None and cash < pricing["total"]:
                    raise OrderError("Uang yang diterima kurang dari total pesanan.")

                order = Order.objects.create(
                    customer_name=customer,
                    payment_method=payment,
                    cash_received=cash if payment == Order.Payment.CASH else None,
                    cashier=request.user,
                    **pricing,
                )
                OrderItem.objects.bulk_create(
                    [
                        OrderItem(
                            order=order,
                            menu_item=menu[pk],
                            name=menu[pk].name,
                            price=menu[pk].price,
                            quantity=qty,
                        )
                        for pk, qty in lines.items()
                    ]
                )
                for pk, qty in lines.items():
                    MenuItem.objects.filter(pk=pk).update(stock=F("stock") - qty)
        except OrderError as exc:
            messages.error(request, str(exc))
            return redirect("menu:pos")

        messages.success(request, f"Pesanan {order.number} tersimpan.")
        return redirect(f"{reverse('menu:order_detail', args=[order.pk])}?baru=1")


class OrderListView(LoginRequiredMixin, ListView):
    model = Order
    template_name = "menu/order_list.html"
    context_object_name = "orders"
    paginate_by = 10

    def get_day(self):
        try:
            return date.fromisoformat(self.request.GET.get("tanggal", ""))
        except ValueError:
            return timezone.localdate()

    def get_queryset(self):
        return (
            Order.objects.filter(created_at__date=self.get_day())
            .select_related("cashier")
            .annotate(qty=Sum("items__quantity"))
            .order_by("-created_at")  # Meta.ordering diabaikan Django pada query beragregat
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        day = self.get_day()
        agg = Order.objects.filter(
            created_at__date=day, status=Order.Status.PAID
        ).aggregate(count=Count("id"), revenue=Sum("total"))
        ctx["day"] = day
        ctx["is_today"] = day == timezone.localdate()
        ctx["stats"] = {"count": agg["count"], "revenue": agg["revenue"] or 0}
        ctx["query_string"] = f"tanggal={day.isoformat()}"
        return ctx


class OrderDetailView(LoginRequiredMixin, DetailView):
    model = Order
    template_name = "menu/order_detail.html"
    context_object_name = "order"

    def get_queryset(self):
        return Order.objects.select_related("cashier").prefetch_related("items")


class OrderCancelView(LoginRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update(), pk=pk)
            if order.status != Order.Status.PAID:
                messages.info(request, f"Pesanan {order.number} sudah dibatalkan sebelumnya.")
            else:
                # Kembalikan stok setiap item yang menunya masih ada
                for item in order.items.all():
                    if item.menu_item_id:
                        MenuItem.objects.filter(pk=item.menu_item_id).update(
                            stock=F("stock") + item.quantity
                        )
                order.status = Order.Status.CANCELLED
                order.save(update_fields=["status"])
                messages.success(request, f"Pesanan {order.number} dibatalkan. Stok dikembalikan.")
        return redirect("menu:order_detail", pk=pk)


# ============================ DASBOR ========================================
def _safe_days(raw):
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return 7
    return days if days in (7, 30) else 7


class DashboardView(LoginRequiredMixin, TemplateView):
    template_name = "menu/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        days = _safe_days(self.request.GET.get("hari"))
        today = timezone.localdate()
        start = today - timedelta(days=days - 1)
        paid = Order.objects.filter(status=Order.Status.PAID)

        def summary(day):
            agg = paid.filter(created_at__date=day).aggregate(
                count=Count("id"), revenue=Sum("total")
            )
            return {"count": agg["count"] or 0, "revenue": agg["revenue"] or 0}

        today_stats = summary(today)
        yesterday_stats = summary(today - timedelta(days=1))
        items_today = (
            OrderItem.objects.filter(
                order__status=Order.Status.PAID, order__created_at__date=today
            ).aggregate(qty=Sum("quantity"))["qty"]
            or 0
        )
        if yesterday_stats["revenue"]:
            delta = round(
                (today_stats["revenue"] - yesterday_stats["revenue"])
                * 100
                / yesterday_stats["revenue"]
            )
        else:
            delta = None
        avg_today = (
            today_stats["revenue"] // today_stats["count"] if today_stats["count"] else 0
        )

        ctx.update(
            {
                "days": days,
                "today": today_stats,
                "items_today": items_today,
                "avg_today": avg_today,
                "delta": delta,
            }
        )

        # Deret harian untuk grafik tren
        rows = (
            paid.filter(created_at__date__range=(start, today))
            .annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(revenue=Sum("total"), count=Count("id"))
            .order_by("day")
        )
        by_day = {row["day"]: row for row in rows}
        labels, revenue_series, count_series = [], [], []
        for i in range(days):
            day = start + timedelta(days=i)
            row = by_day.get(day, {})
            labels.append(day.strftime("%d/%m"))
            revenue_series.append(row.get("revenue") or 0)
            count_series.append(row.get("count") or 0)

        payment_labels = dict(Order.Payment.choices)
        payments = [
            {
                "label": payment_labels.get(row["payment_method"], row["payment_method"]),
                "count": row["count"],
                "revenue": row["revenue"] or 0,
            }
            for row in paid.filter(created_at__date__range=(start, today))
            .values("payment_method")
            .annotate(count=Count("id"), revenue=Sum("total"))
            .order_by("-revenue")
        ]

        hours = [
            {"hour": row["hour"], "count": row["count"]}
            for row in paid.filter(created_at__date__range=(start, today))
            .annotate(
                hour=ExtractHour("created_at", tzinfo=timezone.get_current_timezone())
            )
            .values("hour")
            .annotate(count=Count("id"))
            .order_by("hour")
        ]

        top_items = (
            OrderItem.objects.filter(
                order__status=Order.Status.PAID,
                order__created_at__date__range=(start, today),
            )
            .values("name")
            .annotate(
                qty=Sum("quantity"),
                revenue=Sum(
                    ExpressionWrapper(
                        F("price") * F("quantity"), output_field=IntegerField()
                    )
                ),
            )
            .order_by("-qty")[:5]
        )

        low_stock = (
            MenuItem.objects.filter(is_available=True, stock__lte=5)
            .select_related("category")
            .order_by("stock", "name")[:5]
        )

        ctx.update(
            {
                "start": start,
                "range_label": f"{start:%d/%m/%Y} – {today:%d/%m/%Y}",
                "chart": {
                    "labels": labels,
                    "revenue": revenue_series,
                    "count": count_series,
                    "payment_labels": [p["label"] for p in payments],
                    "payment_values": [p["revenue"] for p in payments],
                },
                "payments": payments,
                "hours": hours,
                "top_items": top_items,
                "low_stock": low_stock,
                "recent_orders": paid.select_related("cashier").order_by("-created_at")[:5],
            }
        )
        return ctx


# ============================ LAPORAN & EXPORT ==============================
def _parse_range(request):
    default_end = timezone.localdate()
    default_start = default_end - timedelta(days=6)
    try:
        start = date.fromisoformat(request.GET.get("dari", ""))
    except ValueError:
        start = default_start
    try:
        end = date.fromisoformat(request.GET.get("sampai", ""))
    except ValueError:
        end = default_end
    if start > end:
        start, end = end, start
    return start, end


class ReportView(LoginRequiredMixin, TemplateView):
    template_name = "menu/report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        start, end = _parse_range(self.request)
        paid = Order.objects.filter(
            status=Order.Status.PAID, created_at__date__range=(start, end)
        )
        totals = {
            key: (value or 0)
            for key, value in paid.aggregate(
                count=Count("id"),
                subtotal=Sum("subtotal"),
                discount=Sum("discount_amount"),
                service=Sum("service_amount"),
                tax=Sum("tax_amount"),
                revenue=Sum("total"),
            ).items()
        }
        items_qty = (
            OrderItem.objects.filter(order__in=paid).aggregate(qty=Sum("quantity"))["qty"]
            or 0
        )

        daily = (
            paid.annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(count=Count("id"), revenue=Sum("total"))
            .order_by("-day")
        )

        item_revenue = ExpressionWrapper(
            F("price") * F("quantity"), output_field=IntegerField()
        )
        by_menu = (
            OrderItem.objects.filter(order__in=paid)
            .values("name")
            .annotate(qty=Sum("quantity"), revenue=Sum(item_revenue))
            .order_by("-revenue")
        )
        by_category = (
            OrderItem.objects.filter(order__in=paid)
            .values("menu_item__category__name")
            .annotate(qty=Sum("quantity"), revenue=Sum(item_revenue))
            .order_by("-revenue")
        )

        payment_labels = dict(Order.Payment.choices)
        by_payment = list(
            paid.values("payment_method")
            .annotate(count=Count("id"), revenue=Sum("total"))
            .order_by("-revenue")
        )
        for row in by_payment:
            row["label"] = payment_labels.get(row["payment_method"], row["payment_method"])

        ctx.update(
            {
                "start": start,
                "end": end,
                "totals": totals,
                "items_qty": items_qty,
                "daily": daily,
                "by_menu": by_menu,
                "by_category": by_category,
                "by_payment": by_payment,
                "range_query": f"dari={start.isoformat()}&sampai={end.isoformat()}",
            }
        )
        return ctx


def _csv_response(filename):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response.write("\ufeff")  # BOM agar Excel membaca UTF-8 dengan benar
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _csv_safe(value):
    """Cegah CSV injection pada sel yang diawali karakter formula."""
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        text = "'" + text
    return text


def _write_csv_row(writer, values):
    writer.writerow([_csv_safe(v) for v in values])


@login_required
def export_orders_csv(request):
    start, end = _parse_range(request)
    orders = (
        Order.objects.filter(
            status=Order.Status.PAID, created_at__date__range=(start, end)
        )
        .select_related("cashier")
        .order_by("created_at")
    )
    response = _csv_response(f"pesanan-{start.isoformat()}-{end.isoformat()}.csv")
    writer = csv.writer(response)
    _write_csv_row(
        writer,
        [
            "No",
            "Waktu",
            "Pelanggan",
            "Pembayaran",
            "Subtotal",
            "Diskon",
            "Service",
            "Pajak",
            "Total",
            "Kasir",
            "Status",
        ],
    )
    for order in orders:
        _write_csv_row(
            writer,
            [
                order.number,
                timezone.localtime(order.created_at).strftime("%Y-%m-%d %H:%M"),
                order.customer_name or "-",
                order.get_payment_method_display(),
                order.subtotal,
                order.discount_amount,
                order.service_amount,
                order.tax_amount,
                order.total,
                order.cashier.get_username() if order.cashier else "-",
                order.get_status_display(),
            ],
        )
    return response


@login_required
def export_items_csv(request):
    start, end = _parse_range(request)
    items = (
        OrderItem.objects.filter(
            order__status=Order.Status.PAID,
            order__created_at__date__range=(start, end),
        )
        .select_related("order")
        .order_by("order__created_at", "id")
    )
    response = _csv_response(f"item-pesanan-{start.isoformat()}-{end.isoformat()}.csv")
    writer = csv.writer(response)
    _write_csv_row(writer, ["No", "Waktu", "Menu", "Jumlah", "Harga", "Subtotal"])
    for item in items:
        _write_csv_row(
            writer,
            [
                item.order.number,
                timezone.localtime(item.order.created_at).strftime("%Y-%m-%d %H:%M"),
                item.name,
                item.quantity,
                item.price,
                item.subtotal,
            ],
        )
    return response
