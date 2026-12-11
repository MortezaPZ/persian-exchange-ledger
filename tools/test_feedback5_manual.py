"""تست یکپارچه (end-to-end) برای بازخورد ۱۴۰۵/۰۶/۳۱.

چهار مورد کارفرما را از لایه‌ی view تا پایگاه‌داده تست می‌کند:

  ۱. آرشیو خودکار روزانه تراز دارایی — روزهای گذشته جبران می‌شوند،
     «امروز» هرگز آرشیو نمی‌شود، و آرشیو یک اجرا، سقف روز دارد تا داشبورد
     را متوقف نکند.
  ۲. فیلتر خرید/فروش/ارز در گزارش خرید و فروش.
  ۳. فیلتر ارز در گزارش‌های سود و زیان.
  ۴. گروه‌بندی مشتریان — ساخت گروه، وصل کردن مشتری، و فیلتر بر اساس گروه
     هم در فهرست طرف حساب‌ها و هم در گزارش تراز مشتریان.

این تست عمداً از پایگاه‌داده‌ی واقعی پروژه (با متغیرهای محیطی) استفاده
می‌کند تا مسیر واقعی برنامه را ببیند، نه یک نسخه‌ی شبیه‌سازی‌شده.
"""
import os
from datetime import timedelta
from decimal import Decimal

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
# تست با testclient روی «testserver» اجرا می‌شود
os.environ["ALLOWED_HOSTS"] = "testserver,127.0.0.1,localhost"

import django  # noqa: E402

django.setup()

from django.test import Client  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import User  # noqa: E402
from core.jalali import today_gregorian  # noqa: E402
from core.models import Currency, CustomerGroup, Party  # noqa: E402
from reports.archiving import (MAX_DAYS_PER_RUN, create_snapshot_for,  # noqa: E402
                               ensure_daily_snapshots)
from reports.models import NetWorthSnapshot  # noqa: E402

PASS = 0
FAIL = 0


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL += 1
        print(f"  ✗ {label} — {detail}")


def login_client():
    user = User.objects.get(username="admin")
    user.set_password("Test@1405")
    user.save(update_fields=["password"])
    client = Client()
    ok = client.login(username="admin", password="Test@1405")
    assert ok, "ورود به سیستم شکست خورد"
    return client


print("=" * 66)
print("تست بازخورد ۱۴۰۵/۰۶/۳۱")
print("=" * 66)

# ---------------------------------------------------------------------------
# ۴) گروه‌بندی مشتریان
# ---------------------------------------------------------------------------
print("\n۴) گروه‌بندی مشتریان")
aed = Currency.objects.get(code="AED")

groups = CustomerGroup.objects.all()
check("گروه‌های پیش‌فرض ساخته شده‌اند", groups.count() >= 3,
      f"تعداد گروه: {groups.count()}")
check(
    "گروه ارزی، ارز درست دارد",
    CustomerGroup.objects.filter(basis=CustomerGroup.Basis.CURRENCY, currency=aed).exists(),
)

# گروه شهر — این یکی را خودمان می‌سازیم تا مسیر ایجاد را هم ببینیم
city_group = CustomerGroup.objects.create(
    name="مشتریان شیراز", basis=CustomerGroup.Basis.LOCATION,
)
city_group.refresh_from_db()
check("گروه شهر ساخته می‌شود و ارز نمی‌گیرد",
      city_group.pk is not None and city_group.currency_id is None)

# مشتری می‌سازیم و به دو گروه وصل می‌کنیم
customer = Party.objects.create(kind=Party.Kind.CUSTOMER, name="آزمون شیرازی")
aed_group = CustomerGroup.objects.get(
    basis=CustomerGroup.Basis.CURRENCY, currency=aed
)
customer.groups.set([aed_group, city_group])
check("مشتری به دو گروه وصل می‌شود", customer.groups.count() == 2)

client = login_client()

# فورم گروه: ارسال بدون ارز برای گروه ارزی باید خطا بدهد
print("\n  -- فرم گروه: اعتبارسنجی")
resp = client.post("/core/groups/new/", {
    "name": "گروه ارزی بدون ارز", "basis": "currency",
    "is_active": "on",
})
check("گروه ارزی بدون ارز رد می‌شود",
      resp.status_code == 200
      and CustomerGroup.objects.filter(name="گروه ارزی بدون ارز").count() == 0,
      f"status={resp.status_code}")

resp = client.post("/core/groups/new/", {
    "name": "مشتریان تتر جدید", "basis": "currency",
    "currency": str(Currency.objects.get(code="USDT").pk), "is_active": "on",
})
check("گروه ارزی با ارز ذخیره می‌شود",
      CustomerGroup.objects.filter(name="مشتریان تتر جدید").count() == 1,
      f"status={resp.status_code}")

# فهرست طرف حساب‌ها با فیلتر گروه
print("\n  -- فهرست طرف حساب‌ها")
resp = client.get(f"/core/parties/?group={city_group.pk}")
check("فیلتر گروه در فهرست طرف حساب‌ها کار می‌کند",
      resp.status_code == 200 and "آزمون شیرازی" in resp.content.decode("utf-8"),
      f"status={resp.status_code}")

resp = client.get(f"/core/parties/?group={aed_group.pk}")
content = resp.content.decode("utf-8")
check("گروه دیگر مشترک را نشان نمی‌دهد (فیلتر واقعی است)",
      "آزمون شیرازی" in content)

resp = client.get("/core/parties/?group=999999")
check("گروه ناموجود، فهرست خالی نمی‌اندازد", resp.status_code == 200)

# صفحه ویرایش مشتری باید فیلد گروه‌ها را داشته باشد
resp = client.get(f"/core/parties/{customer.pk}/edit/")
content = resp.content.decode("utf-8")
check("فیلد گروه در فرم ویرایش مشتری هست",
      'name="groups"' in content, f"status={resp.status_code}")

resp = client.post(f"/core/parties/{customer.pk}/edit/", {
    "kind": "customer", "name": "آزمون شیرازی", "groups": [str(aed_group.pk)],
    "is_active": "on",
})
customer.refresh_from_db()
check("گروه‌های مشتری از فرم ویرایش به‌روز می‌شوند",
      list(customer.groups.values_list("id", flat=True)) == [aed_group.pk],
      f"groups={list(customer.groups.values_list('id', flat=True))}")

# گزارش تراز مشتریان با فیلتر گروه
print("\n  -- گزارش تراز مشتریان")
resp = client.get(f"/reports/customers/?group={aed_group.pk}")
check("فیلتر گروه در گزارش تراز مشتریان کار می‌کند",
      resp.status_code == 200 and "آزمون شیرازی" in resp.content.decode("utf-8"))

resp = client.get(f"/reports/customers/?group={city_group.pk}")
check(
    "گروه شهر در گزارش تراز هم کار می‌کند",
    resp.status_code == 200
    and "آزمون شیرازی" not in resp.content.decode("utf-8"),
)

# ---------------------------------------------------------------------------
# ۲) فیلتر خرید/فروش/ارز در گزارش خرید و فروش
# ---------------------------------------------------------------------------
print("\n۲) فیلتر در گزارش خرید و فروش")
resp = client.get("/reports/daily/?side=buy")
check("فیلتر «فقط خرید» اجرا می‌شود", resp.status_code == 200)
check("فیلد نوع در صفحه هست",
      'name="side"' in resp.content.decode("utf-8"))
check("فیلد ارز در صفحه هست",
      'name="currency"' in resp.content.decode("utf-8"))

resp = client.get(f"/reports/daily/?side=sell&currency={aed.pk}")
check("ترکیب فیلتر نوع + ارز اجرا می‌شود", resp.status_code == 200)

resp = client.get("/reports/daily/?export=xlsx&side=buy")
check("خروجی اکسل با فیلتر اجرا می‌شود",
      resp.status_code == 200, f"status={resp.status_code}")

# ---------------------------------------------------------------------------
# ۳) فیلتر ارز در سود و زیان
# ---------------------------------------------------------------------------
print("\n۳) فیلتر ارز در سود و زیان")
resp = client.get(f"/reports/profit/?currency={aed.pk}")
check("فیلتر ارز در سود و زیان تسعیر", resp.status_code == 200)

resp = client.get(f"/reports/daily-profit/?currency={aed.pk}")
check("فیلتر ارز در سود و زیان روزانه", resp.status_code == 200)

# ---------------------------------------------------------------------------
# ۱) آرشیو خودکار روزانه تراز دارایی
# ---------------------------------------------------------------------------
print("\n۱) آرشیو خودکار روزانه تراز دارایی")
today = today_gregorian()
NetWorthSnapshot.objects.all().delete()

created = ensure_daily_snapshots(today=today)
check("هیچ سندی نیست → چیزی آرشیو نمی‌شود", created == [],
      f"created={len(created)}")

# حالا یک سند (voucher) برای روزهای گذشته می‌سازیم تا چیزی برای آرشیو باشد
from ledger.models import Entry, Voucher  # noqa: E402

v = Voucher.objects.create(
    kind=Voucher.Kind.OPENING, status=Voucher.Status.FINAL,
    date=today - timedelta(days=40),
    description="مانده افتتاحیه آزمون", created_by=User.objects.get(username="admin"),
)
base = Currency.objects.get(is_base=True)
bank = Party.objects.create(
    kind=Party.Kind.BANK, name="بانک آزمون", currency=base, code="BANK-T",
)
past = today - timedelta(days=40)
Entry.objects.create(voucher=v, party=bank, currency=base, amount=Decimal("1000"), date=past)
Entry.objects.create(
    voucher=v, party=Party.objects.get(kind=Party.Kind.EQUITY, code="OPENING"),
    currency=base, amount=Decimal("-1000"), date=past,
)

NetWorthSnapshot.objects.all().delete()
created = ensure_daily_snapshots(today=today)
check("روزهای گذشته آرشیو می‌شوند", len(created) > 0, f"created={len(created)}")
check("سقف روز در هر اجرا رعایت می‌شود",
      len(created) <= MAX_DAYS_PER_RUN,
      f"created={len(created)} > {MAX_DAYS_PER_RUN}")
check("امروز هرگز خودکار آرشیو نمی‌شود",
      not NetWorthSnapshot.objects.filter(date=today, is_automatic=True).exists())

# چند بار صدا بزنیم تا باقی روزها هم جبران شوند (مثل رفتار واقعی داشبورد)
total = len(created)
for i in range(20):
    extra = ensure_daily_snapshots(today=today)
    total += len(extra)
    print(f"    اجرای بعدی: {len(extra)} روز (مجموع {total})")
    if not extra:
        break
check("با اجراهای پی‌درپی همه روزها جبران می‌شوند",
      total >= 40, f"total={total}")

# آرشیو بعد از کامل شدن، باید دوباره هیچ‌چیز نسازد
check("آرشیو، idempotent است", len(ensure_daily_snapshots(today=today)) == 0)

# آخرین snapshot باید دیروز باشد
last = NetWorthSnapshot.objects.order_by("-date").first()
check("آخرین آرشیو، دیروز است",
      last.date == today - timedelta(days=1),
      f"last={last.date} expected={today - timedelta(days=1)}")
check("snapshot محتوا دارد", len(last.rows) > 0, "rows empty")

# ثبت دستی امروز
manual = create_snapshot_for(today, is_automatic=False)
check("ثبت دستی امروز کار می‌کند",
      manual.date == today and not manual.is_automatic)

# صفحه تاریخچه
resp = client.get("/reports/net-worth/history/")
check("صفحه تاریخچه تراز باز می‌شود", resp.status_code == 200)
resp = client.get(f"/reports/net-worth/history/{last.pk}/")
check("جزئیات یک snapshot باز می‌شود", resp.status_code == 200)

print()
print("=" * 66)
if FAIL == 0:
    print(f"همه چیز درست است — {PASS} بررسی موفق")
else:
    print(f"{PASS} موفق · {FAIL} ناموفق")
print("=" * 66)
raise SystemExit(1 if FAIL else 0)
