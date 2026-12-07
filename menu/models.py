from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class Category(models.Model):
    name = models.CharField("Nama kategori", max_length=60, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Kategori"
        verbose_name_plural = "Kategori"

    def __str__(self):
        return self.name


class MenuItem(models.Model):
    category = models.ForeignKey(
        Category,
        verbose_name="Kategori",
        on_delete=models.PROTECT,  # kategori yang masih punya menu tidak bisa dihapus
        related_name="items",
    )
    name = models.CharField("Nama menu", max_length=100)
    description = models.TextField("Deskripsi", blank=True)
    price = models.PositiveIntegerField(
        "Harga (Rp)",
        validators=[MinValueValidator(1000, "Harga minimal Rp 1.000.")],
    )
    stock = models.PositiveIntegerField("Stok porsi", default=0)
    is_available = models.BooleanField("Dijual", default=True)
    image = models.ImageField("Foto", upload_to="menu/", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["category__name", "name"]
        verbose_name = "Menu"
        verbose_name_plural = "Menu"
        constraints = [
            models.UniqueConstraint(
                fields=["category", "name"],
                name="uniq_menu_name_per_category",
                violation_error_message="Menu dengan nama ini sudah ada di kategori tersebut.",
            )
        ]

    def __str__(self):
        return self.name

    @property
    def is_low_stock(self):
        return self.is_available and self.stock <= 5


class Order(models.Model):
    class Status(models.TextChoices):
        PAID = "paid", "Lunas"
        CANCELLED = "cancelled", "Dibatalkan"

    class Payment(models.TextChoices):
        CASH = "cash", "Tunai"
        QRIS = "qris", "QRIS"
        CARD = "card", "Kartu"

    class DiscountType(models.TextChoices):
        NONE = "", "Tidak ada"
        PERCENT = "percent", "Persen (%)"
        FIXED = "fixed", "Rupiah (Rp)"

    customer_name = models.CharField("Nama / nomor meja", max_length=80, blank=True)
    payment_method = models.CharField(
        "Pembayaran", max_length=10, choices=Payment.choices, default=Payment.CASH
    )
    # Rincian harga disimpan sebagai snapshot agar struk lama tidak berubah
    # ketika persentase service/pajak di pengaturan diubah.
    subtotal = models.PositiveIntegerField("Subtotal", default=0)
    discount_type = models.CharField(
        "Jenis diskon", max_length=10, choices=DiscountType.choices, blank=True, default=""
    )
    discount_value = models.PositiveIntegerField("Nilai diskon", default=0)
    discount_amount = models.PositiveIntegerField("Potongan", default=0)
    service_percent = models.PositiveIntegerField("Service (%)", default=0)
    service_amount = models.PositiveIntegerField("Service", default=0)
    tax_percent = models.PositiveIntegerField("Pajak (%)", default=0)
    tax_amount = models.PositiveIntegerField("Pajak", default=0)
    total = models.PositiveIntegerField(default=0)
    cash_received = models.PositiveIntegerField("Uang diterima", null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PAID)
    cashier = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Kasir",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="orders",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Pesanan"
        verbose_name_plural = "Pesanan"

    def __str__(self):
        return f"Pesanan {self.number}"

    @property
    def number(self):
        return f"#{self.pk:04d}"

    @staticmethod
    def _percent_of(amount, percent):
        """Persentase dengan pembulatan setengah ke atas, dalam rupiah bulat."""
        return (int(amount) * max(int(percent), 0) + 50) // 100

    @classmethod
    def price_order(
        cls,
        subtotal,
        discount_type="",
        discount_value=0,
        service_percent=0,
        tax_percent=0,
    ):
        """Hitung rincian harga pesanan.

        Urutan: diskon dulu, lalu service dari subtotal setelah diskon, lalu
        pajak dari (subtotal setelah diskon + service). Selalu dipanggil di
        server agar angka dari browser tidak bisa dipercaya.
        """
        subtotal = max(int(subtotal or 0), 0)
        discount_type = discount_type if discount_type in cls.DiscountType.values else ""
        discount_value = max(int(discount_value or 0), 0)
        service_percent = min(max(int(service_percent or 0), 0), 100)
        tax_percent = min(max(int(tax_percent or 0), 0), 100)

        if discount_type == cls.DiscountType.PERCENT:
            discount_value = min(discount_value, 100)
            discount_amount = cls._percent_of(subtotal, discount_value)
        elif discount_type == cls.DiscountType.FIXED:
            discount_amount = min(discount_value, subtotal)
        else:
            discount_amount = 0

        base = subtotal - discount_amount
        service_amount = cls._percent_of(base, service_percent)
        tax_amount = cls._percent_of(base + service_amount, tax_percent)

        return {
            "subtotal": subtotal,
            "discount_type": discount_type,
            "discount_value": discount_value,
            "discount_amount": discount_amount,
            "service_percent": service_percent,
            "service_amount": service_amount,
            "tax_percent": tax_percent,
            "tax_amount": tax_amount,
            "total": base + service_amount + tax_amount,
        }

    @property
    def change(self):
        """Kembalian untuk pembayaran tunai."""
        if self.cash_received is None:
            return None
        return self.cash_received - self.total


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    # SET_NULL: menu boleh dihapus tanpa merusak riwayat pesanan
    menu_item = models.ForeignKey(
        MenuItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="order_items"
    )
    # Salinan nama & harga saat transaksi, supaya riwayat tidak berubah jika menu diedit
    name = models.CharField(max_length=100)
    price = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField()

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.quantity}x {self.name}"

    @property
    def subtotal(self):
        return self.price * self.quantity
