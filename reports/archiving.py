"""آرشیو خودکار روزانه تراز دارایی (مورد کارفرما: «قبل از پایان روز تراز
بگیرد و آرشیو کند تا سابقه قبلی‌ها را داشته باشم»).

هیچ‌وقت برای «امروز» به‌طور خودکار آرشیو نمی‌سازیم — چون تا آخر روز ممکن است
سند جدید ثبت شود و تراز عوض شود. فقط روزهای *گذشته* (دیروز و قبل‌تر) آرشیو
می‌شوند، و این کار در ابتدای اجرای برنامه و باز کردن داشبورد انجام می‌شود تا
حتی اگر چند روز برنامه باز نشده باشد، سابقه آن روزها جبران (catch-up) شود.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Min

from ledger import balances
from ledger.models import Entry

from .models import NetWorthSnapshot

#: سقف تعداد روزی که یک‌بار جبران می‌شود، تا اگر برنامه خیلی وقت باز نشده
#: باشد، اولین اجرا کند نشود.
MAX_CATCHUP_DAYS = 400

#: حداکثر روزهایی که در *یک اجرا* آرشیو می‌شوند. این عدد عمداً کوچک است:
#: آرشیو در هر بار باز شدن داشبورد صدا زده می‌شود و نباید صفحه را چند دقیقه
#: متوقف کند. اگر برنامه مدتی باز نشده باشد، روزهای جاافتاده در اجراهای بعدی
#: (همان روز یا فردا) جبران می‌شوند.
MAX_DAYS_PER_RUN = 30


def _rate_history_map(currency_ids, *, up_to):
    """نرخ هر ارز برای هر روز، در یک پرس‌وجو (به‌جای یکی به ازای هر روز).

    خروجی: {id ارز: {تاریخ: نرخ}} — برای هر تاریخ، آخرین نرخ ثبت‌شده تا همان روز.
    بدون این، آرشیو ۳۰۰ روز یعنی ۳۰۰×تعداد-ارز پرس‌وجوی جداگانه، که داشبورد
    را آن‌قدر کند می‌کرد که مرورگر قطع می‌شد و آرشیو نیمه‌کاره می‌ماند.
    """
    from core.models import FxRate

    history = {cid: {} for cid in currency_ids}
    if not currency_ids:
        return history

    rows = (
        FxRate.objects.filter(currency_id__in=currency_ids, effective_at__date__lte=up_to)
        .order_by("currency_id", "effective_at", "id")
        .values_list("currency_id", "effective_at__date", "rate_to_base")
    )
    for currency_id, day, rate in rows:
        # چون سطرها به ترتیب زمانی آمده‌اند، آخرین مقدار روی هر تاریخ
        # خودبه‌خودِ آخرین نرخِ همان روز می‌ماند.
        history[currency_id][day] = rate
    return history


def _rate_at(currency_id, day, history):
    """آخرین نرخ یک ارز تا ``day``، با استفاده از تاریخچه از پیش بارگذاری‌شده."""
    rates_by_day = history.get(currency_id)
    if not rates_by_day:
        return None
    best_day, best_rate = None, None
    for rate_day, rate in rates_by_day.items():
        if rate_day <= day and (best_day is None or rate_day > best_day):
            best_day, best_rate = rate_day, rate
    return best_rate


def _serialize_rows(rows):
    serialized = []
    for row in rows:
        serialized.append({
            "currency_id": row["currency"].id,
            "currency_code": row["currency"].code,
            "currency_name": row["currency"].name,
            "house": str(row["house"]),
            "customer": str(row["customer"]),
            "net": str(row["net"]),
            "rate": str(row["rate"]) if row["rate"] is not None else None,
            "base_value": str(row["base_value"]) if row["base_value"] is not None else None,
        })
    return serialized


def create_snapshot_for(date, *, is_automatic=True, rate_history=None):
    """تراز دارایی تا پایان ``date`` را محاسبه و آرشیو می‌کند (idempotent).

    ``rate_history`` از پیش بارگذاری‌شده‌ی نرخ‌هاست (خروجی ``_rate_history_map``)
    تا وقتی چند روز پشت‌سرهم آرشیو می‌شوند، نرخ هر روز با یک پرس‌وجوی ثابت
    پیدا شود، نه یکی به ازای هر روز.
    """
    from core.rates import latest_rate_map

    if rate_history is None:
        rate_map = latest_rate_map(at=date)
    else:
        rate_map = {
            row["currency"].id: _rate_at(row["currency"].id, date, rate_history)
            or (Decimal("1") if row["currency"].is_base else None)
            for row in balances.net_worth_snapshot(as_of=date)["rows"]
        }

    snapshot = balances.net_worth_snapshot(as_of=date, rate_map=rate_map)
    obj, _created = NetWorthSnapshot.objects.update_or_create(
        date=date,
        defaults={
            "grand_total": snapshot["grand_total"],
            "rows": _serialize_rows(snapshot["rows"]),
            "is_automatic": is_automatic,
        },
    )
    return obj


def ensure_daily_snapshots(*, up_to=None, today=None):
    """روزهای گذشته‌ای که هنوز آرشیو ندارند را می‌سازد (تا دیروز، نه امروز).

    ``today`` برای تست قابل تزریق است؛ در حالت عادی از تاریخ واقعی سیستم
    استفاده می‌شود.

    برای جلوگیری از کند شدن داشبورد، در هر اجرا نهایتاً
    ``MAX_DAYS_PER_RUN`` روز آرشیو می‌شود — قدیمی‌ترین روزها اول. اگر برنامه
    مدت زیادی باز نشده بوده، بقیه روزها در اجراهای بعدی جبران می‌شوند.
    """
    from core.jalali import today_gregorian

    if today is None:
        today = today_gregorian()

    last_day = up_to or (today - timedelta(days=1))
    if last_day >= today:
        last_day = today - timedelta(days=1)

    last_snapshot = NetWorthSnapshot.objects.order_by("-date").first()
    if last_snapshot is not None:
        start_day = last_snapshot.date + timedelta(days=1)
    else:
        first_entry_date = Entry.objects.aggregate(d=Min("date"))["d"]
        if first_entry_date is None:
            return []
        start_day = first_entry_date

    if start_day > last_day:
        return []

    if (last_day - start_day).days + 1 > MAX_CATCHUP_DAYS:
        start_day = last_day - timedelta(days=MAX_CATCHUP_DAYS - 1)

    # سقف کار در این اجرا — قدیمی‌ترین روزها اول، تا سابقه به‌ترتیب پر شود.
    if (last_day - start_day).days + 1 > MAX_DAYS_PER_RUN:
        last_day = start_day + timedelta(days=MAX_DAYS_PER_RUN - 1)

    # همه نرخ‌های لازم را یک بار می‌خوانیم تا حلقه زیر سبک بماند.
    from core.models import Currency

    currency_ids = [
        c.id for c in Currency.objects.filter(is_active=True) if not c.is_base
    ]
    rate_history = _rate_history_map(currency_ids, up_to=last_day)

    created = []
    day = start_day
    while day <= last_day:
        created.append(
            create_snapshot_for(day, is_automatic=True, rate_history=rate_history)
        )
        day += timedelta(days=1)
    return created
