# Kedai Senja — CRUD Menu Cafe (Django + SQLite)

Dasbor admin untuk mengelola menu dan kategori sebuah kedai kopi.

## Fitur
- **Dasbor**: omzet hari ini, pesanan, item terjual, tren 7/30 hari, metode pembayaran, menu terlaris, jam tersibuk, stok menipis, pesanan terbaru
- **Kasir**: pilih menu dengan satu ketukan, keranjang, diskon (persen/rupiah), service & pajak, pembayaran Tunai/QRIS/Kartu, hitung kembalian, stok berkurang otomatis
- **Pesanan**: riwayat per tanggal, ringkasan pendapatan harian, struk dengan rincian harga yang bisa dicetak, pembatalan (stok dikembalikan)
- **Laporan**: rekap rentang tanggal, per hari/menu/kategori/metode bayar, unduh CSV pesanan & item
- **Login**: semua halaman dasbor wajib masuk (`/masuk/`); keluar lewat tombol di header
- CRUD **Menu** (nama, kategori, harga, stok, deskripsi, foto) dan **Kategori**
- Pencarian, filter kategori/status, dan paginasi
- Switch **Dijual/Habis** via AJAX tanpa reload
- Dialog konfirmasi hapus, notifikasi toast, pratinjau foto & harga
- Kategori yang masih berisi menu dilindungi dari penghapusan (`PROTECT`)
- Responsif (tabel jadi kartu di HP) dan mendukung dark mode

## Menjalankan
```bash
python -m venv .venv
source .venv/bin/activate          
pip install -r requirements.txt

python manage.py makemigrations menu   
python manage.py migrate
python manage.py seed_menu        
python manage.py createsuperuser    
python manage.py runserver
```
Buka http://127.0.0.1:8000/

## Pajak & service
Persentase service dan pajak default **0%** (nonaktif). Aktifkan lewat environment variable:

```bash
CAFE_SERVICE_PERCENT=5 CAFE_TAX_PERCENT=11 python manage.py runserver
```

Urutan perhitungan: diskon → service dari subtotal setelah diskon → pajak dari (subtotal setelah diskon + service). Nilai persentase disimpan sebagai snapshot di setiap pesanan, jadi struk lama tidak berubah saat setting diubah.

## Struktur
```
config/            pengaturan proyek (settings, urls)
menu/models.py     Category, MenuItem, Order, OrderItem
menu/forms.py      validasi form (ukuran foto, nama unik per kategori)
menu/views.py      dasbor, kasir (PosView), pesanan, laporan + export CSV
menu/templates/    base, dasbor, laporan, daftar, form
menu/static/       css/style.css, js/app.js, js/pos.js, js/chart.umd.min.js
menu/tests.py      test harga, POS, dasbor, laporan, export
```

## Langkah lanjutan sebelum produksi
- Set `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`, `DJANGO_ALLOWED_HOSTS`.
- Sajikan `media/` lewat web server (Nginx) dan jalankan `collectstatic`.
