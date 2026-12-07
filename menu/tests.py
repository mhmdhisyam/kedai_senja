import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Category, MenuItem, Order, OrderItem


class OrderPricingTests(TestCase):
    def test_percent_discount_service_and_tax(self):
        pricing = Order.price_order(
            100_000,
            discount_type=Order.DiscountType.PERCENT,
            discount_value=10,
            service_percent=5,
            tax_percent=11,
        )
        self.assertEqual(pricing["discount_amount"], 10_000)
        self.assertEqual(pricing["service_amount"], 4_500)
        self.assertEqual(pricing["tax_amount"], 10_395)
        self.assertEqual(pricing["total"], 104_895)

    def test_fixed_discount_cannot_exceed_subtotal(self):
        pricing = Order.price_order(
            5_000,
            discount_type=Order.DiscountType.FIXED,
            discount_value=8_000,
        )
        self.assertEqual(pricing["discount_amount"], 5_000)
        self.assertEqual(pricing["total"], 0)

    def test_percent_is_capped_at_100(self):
        pricing = Order.price_order(
            20_000,
            discount_type=Order.DiscountType.PERCENT,
            discount_value=150,
        )
        self.assertEqual(pricing["discount_value"], 100)
        self.assertEqual(pricing["discount_amount"], 20_000)

    def test_unknown_discount_type_is_ignored(self):
        pricing = Order.price_order(10_000, discount_type="bogus", discount_value=5_000)
        self.assertEqual(pricing["discount_type"], "")
        self.assertEqual(pricing["discount_amount"], 0)
        self.assertEqual(pricing["total"], 10_000)


class PosViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("kasir", password="rahasia")
        self.category = Category.objects.create(name="Kopi")
        self.item = MenuItem.objects.create(
            category=self.category,
            name="Es Kopi Susu",
            price=25_000,
            stock=10,
        )
        self.client.force_login(self.user)
        self.url = reverse("menu:pos")

    def post(self, **overrides):
        payload = {
            "cart": json.dumps([{"id": self.item.pk, "qty": 2}]),
            "payment_method": Order.Payment.CASH,
            "cash_received": "50000",
        }
        payload.update(overrides)
        return self.client.post(self.url, payload)

    def test_order_uses_server_side_discount(self):
        self.post(discount_type=Order.DiscountType.PERCENT, discount_value="10")
        order = Order.objects.get()
        self.assertEqual(order.subtotal, 50_000)
        self.assertEqual(order.discount_amount, 5_000)
        self.assertEqual(order.total, 45_000)
        self.item.refresh_from_db()
        self.assertEqual(self.item.stock, 8)

    @override_settings(CAFE_SERVICE_PERCENT=5, CAFE_TAX_PERCENT=11)
    def test_service_and_tax_follow_settings(self):
        self.post(cash_received="70000")
        order = Order.objects.get()
        # subtotal 50.000 -> service 2.500 -> pajak 5.775 -> total 58.275
        self.assertEqual(order.service_amount, 2_500)
        self.assertEqual(order.tax_amount, 5_775)
        self.assertEqual(order.total, 58_275)

    def test_insufficient_cash_creates_no_order(self):
        response = self.post(cash_received="10000")
        self.assertRedirects(response, self.url)
        self.assertFalse(Order.objects.exists())
        self.item.refresh_from_db()
        self.assertEqual(self.item.stock, 10)

    def test_cannot_order_more_than_stock(self):
        self.client.post(
            self.url,
            {
                "cart": json.dumps([{"id": self.item.pk, "qty": 99}]),
                "payment_method": Order.Payment.CASH,
                "cash_received": "1000000",
            },
        )
        self.assertFalse(Order.objects.exists())
        self.item.refresh_from_db()
        self.assertEqual(self.item.stock, 10)


class DashboardViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="rahasia")
        self.client.force_login(self.user)
        self.category = Category.objects.create(name="Kopi")
        self.item = MenuItem.objects.create(
            category=self.category, name="Americano", price=20_000, stock=5
        )
        self.order = Order.objects.create(
            **Order.price_order(40_000),
            payment_method=Order.Payment.CASH,
            cashier=self.user,
        )
        OrderItem.objects.create(
            order=self.order,
            menu_item=self.item,
            name=self.item.name,
            price=self.item.price,
            quantity=2,
        )

    def test_dashboard_shows_today_revenue(self):
        response = self.client.get(reverse("menu:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["today"]["revenue"], 40_000)
        self.assertEqual(response.context["items_today"], 2)
        self.assertEqual(len(response.context["chart"]["labels"]), 7)

    def test_dashboard_accepts_30_days(self):
        response = self.client.get(reverse("menu:dashboard"), {"hari": "30"})
        self.assertEqual(response.context["days"], 30)
        self.assertEqual(len(response.context["chart"]["labels"]), 30)

    def test_dashboard_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("menu:dashboard"))
        self.assertEqual(response.status_code, 302)


class ReportExportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="rahasia")
        self.client.force_login(self.user)
        self.category = Category.objects.create(name="Kopi")
        self.item = MenuItem.objects.create(
            category=self.category, name="Latte", price=30_000, stock=10
        )
        self.order = Order.objects.create(
            **Order.price_order(
                60_000,
                discount_type=Order.DiscountType.FIXED,
                discount_value=5_000,
            ),
            customer_name="=1+2",
            payment_method=Order.Payment.QRIS,
            cashier=self.user,
        )
        OrderItem.objects.create(
            order=self.order,
            menu_item=self.item,
            name=self.item.name,
            price=self.item.price,
            quantity=2,
        )

    def test_report_page_totals(self):
        response = self.client.get(reverse("menu:report"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["totals"]["count"], 1)
        self.assertEqual(response.context["totals"]["revenue"], 55_000)
        self.assertEqual(response.context["totals"]["discount"], 5_000)
        self.assertEqual(response.context["items_qty"], 2)

    def test_export_orders_csv(self):
        response = self.client.get(reverse("menu:export_orders"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/csv"))
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        body = response.content.decode("utf-8-sig")
        self.assertIn("Subtotal", body)
        self.assertIn("#%04d" % self.order.pk, body)
        self.assertIn("'=1+2", body)  # sel berbahaya diamankan

    def test_export_items_csv(self):
        response = self.client.get(reverse("menu:export_items"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8-sig")
        self.assertIn("Latte", body)
        self.assertIn("60000", body)

    def test_export_respects_date_range(self):
        old = timezone.now() - timedelta(days=30)
        Order.objects.filter(pk=self.order.pk).update(created_at=old)
        response = self.client.get(reverse("menu:export_orders"))
        body = response.content.decode("utf-8-sig")
        self.assertNotIn("#%04d" % self.order.pk, body)
