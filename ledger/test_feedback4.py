"""آزمون‌های بازخورد دور چهارم کارفرما (۱۴۰۵/۰۶/۰۵):

  ۱. آرشیو خودکار روزانه تراز دارایی
  ۲. فیلتر خرید/فروش/ارز در گزارش خرید و فروش روزانه
  ۳. فیلتر ارز در گزارش سود و زیان
  ۴. تبدیل مستقیم ارز به ارز با دو طرف حساب متفاوت
  ۵. میانگین قیمت تمام‌شده خرید و فروش
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum

from core.models import Party

from . import balances, services
from .models import Deal, Entry, Voucher
from .tests import LedgerTestBase


class CurrencyExchangeTests(LedgerTestBase):
    """«یه مشتری درهم تحویل میده، طرف دیگه تتر برام می‌فرسته.»"""

    def setUp(self):
        self.party_a = Party.objects.create(kind=Party.Kind.CUSTOMER, name="مشتری الف")
        self.party_b = Party.objects.create(kind=Party.Kind.CUSTOMER, name="مشتری ب")

    def test_two_different_parties_settle_correctly(self):
        """مشتری الف درهم بستانکار می‌شود، تتر مشتری ب وارد صندوق ما می‌شود."""
        services.post_currency_exchange(
            date=self.today,
            in_currency=self.usd, in_amount=Decimal("500"), in_party=self.party_b,
            out_currency=self.aed, out_amount=Decimal("1000"), out_party=self.party_a,
            created_by=self.user,
        )
        a_balance = balances.party_balances_map(self.party_a)
        b_balance = balances.party_balances_map(self.party_b)
        # الف بستانکار ۱۰۰۰ درهم (ما بدهکاریم)
        self.assertEqual(a_balance[self.aed.id], Decimal("-1000"))
        # ب بدهکار ۵۰۰ تتر (چیزی که تحویل داده، از او طلب نداریم؛ او طلبکار نیست چون داده)
        self.assertEqual(b_balance[self.usd.id], Decimal("500"))

    def test_voucher_is_balanced_and_kind_recorded(self):
        voucher = services.post_currency_exchange(
            date=self.today,
            in_currency=self.usd, in_amount=Decimal("500"), in_party=self.party_b,
            out_currency=self.aed, out_amount=Decimal("1000"), out_party=self.party_a,
            created_by=self.user,
        )
        self.assertEqual(voucher.kind, Voucher.Kind.EXCHANGE)
        total_by_currency = voucher.entries.values("currency").annotate(t=Sum("amount"))
        for row in total_by_currency:
            self.assertEqual(row["t"], Decimal("0"))

    def test_same_currency_rejected(self):
        with self.assertRaises(services.LedgerError):
            services.post_currency_exchange(
                date=self.today,
                in_currency=self.usd, in_amount=Decimal("500"), in_party=self.party_b,
                out_currency=self.usd, out_amount=Decimal("500"), out_party=self.party_a,
                created_by=self.user,
            )

    def test_zero_amount_rejected(self):
        with self.assertRaises(services.LedgerError):
            services.post_currency_exchange(
                date=self.today,
                in_currency=self.usd, in_amount=Decimal("0"), in_party=self.party_b,
                out_currency=self.aed, out_amount=Decimal("1000"), out_party=self.party_a,
                created_by=self.user,
            )

    def test_delivery_into_house_account(self):
        """طرف دریافت می‌تواند مستقیم صندوق خودمان باشد، نه فقط طرف حساب."""
        usdt_box = Party.objects.create(
            kind=Party.Kind.CASHBOX, name="صندوق تتر", currency=self.usd, code="BOX-USD",
        )
        before = balances.party_balances_map(usdt_box).get(self.usd.id, Decimal("0"))
        services.post_currency_exchange(
            date=self.today,
            in_currency=self.usd, in_amount=Decimal("500"), in_party=self.party_b,
            in_account=usdt_box,
            out_currency=self.aed, out_amount=Decimal("1000"), out_party=self.party_a,
            created_by=self.user,
        )
        after = balances.party_balances_map(usdt_box).get(self.usd.id, Decimal("0"))
        self.assertEqual(after - before, Decimal("500"))
        # چون تتر مستقیم به صندوق رفت، دیگر طلبی از مشتری ب نیست
        b_balance = balances.party_balances_map(self.party_b)
        self.assertNotIn(self.usd.id, b_balance)

    def test_void_reverses_exactly_and_books_stay_balanced(self):
        voucher = services.post_currency_exchange(
            date=self.today,
            in_currency=self.usd, in_amount=Decimal("500"), in_party=self.party_b,
            out_currency=self.aed, out_amount=Decimal("1000"), out_party=self.party_a,
            created_by=self.user,
        )
        services.void_voucher(voucher=voucher, reason="آزمون", created_by=self.user)
        self.assertEqual(balances.party_balances_map(self.party_a), {})
        self.assertEqual(balances.party_balances_map(self.party_b), {})
        for row in balances.currency_totals():
            self.assertEqual(row["total"], Decimal("0"))

    def test_page_reachable(self):
        self.client.force_login(self.user)
        response = self.client.get("/currency-exchange/new/")
        self.assertEqual(response.status_code, 200)

    def test_page_submits_successfully(self):
        self.client.force_login(self.user)
        response = self.client.post("/currency-exchange/new/", {
            "date": self.today.strftime("%Y-%m-%d"),
            "in_currency": self.usd.pk, "in_amount": "500", "in_party": self.party_b.pk,
            "out_currency": self.aed.pk, "out_amount": "1000", "out_party": self.party_a.pk,
            "description": "",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Voucher.objects.filter(kind=Voucher.Kind.EXCHANGE).count(), 1)


class AverageTradePriceTests(LedgerTestBase):
    """«میانگین خرید و فروش هر ارزی رو محاسبه کنه.»"""

    def test_weighted_average_buy_and_sell(self):
        services.post_deal(
            side=Deal.Side.BUY, date=self.today, counterparty=self.customer,
            currency=self.usd, quantity=Decimal("100"), unit_price=Decimal("1800000"),
            created_by=self.user,
        )
        services.post_deal(
            side=Deal.Side.BUY, date=self.today, counterparty=self.customer,
            currency=self.usd, quantity=Decimal("200"), unit_price=Decimal("1900000"),
            created_by=self.user,
        )
        services.post_deal(
            side=Deal.Side.SELL, date=self.today, counterparty=self.customer,
            currency=self.usd, quantity=Decimal("50"), unit_price=Decimal("2000000"),
            created_by=self.user,
        )
        rows = balances.average_trade_prices(date_to=self.today)
        usd_row = next(r for r in rows if r["currency"].id == self.usd.id)
        # میانگین خرید = (100*1800000 + 200*1900000) / 300
        expected_buy_avg = (Decimal("180000000") + Decimal("380000000")) / Decimal("300")
        self.assertEqual(usd_row["buy"]["avg"], expected_buy_avg)
        self.assertEqual(usd_row["buy"]["qty"], Decimal("300"))
        self.assertEqual(usd_row["sell"]["avg"], Decimal("2000000"))
        self.assertEqual(usd_row["sell"]["qty"], Decimal("50"))

    def test_date_to_excludes_later_deals(self):
        services.post_deal(
            side=Deal.Side.BUY, date=self.today, counterparty=self.customer,
            currency=self.usd, quantity=Decimal("100"), unit_price=Decimal("1800000"),
            created_by=self.user,
        )
        yesterday = self.today - timedelta(days=1)
        rows = balances.average_trade_prices(date_to=yesterday)
        self.assertFalse(any(r["currency"].id == self.usd.id and r["buy"] for r in rows))

    def test_no_deals_returns_empty_list(self):
        rows = balances.average_trade_prices(date_to=self.today)
        self.assertEqual(rows, [])


class DailyReportFilterTests(LedgerTestBase):
    """«فیلتر خرید، فروش، نوع ارز به گزارش خرید و فروش اضافه شود.»"""

    def setUp(self):
        services.post_deal(
            side=Deal.Side.BUY, date=self.today, counterparty=self.customer,
            currency=self.usd, quantity=Decimal("100"), unit_price=Decimal("1800000"),
            created_by=self.user,
        )
        services.post_deal(
            side=Deal.Side.SELL, date=self.today, counterparty=self.customer,
            currency=self.aed, quantity=Decimal("100"), unit_price=Decimal("500000"),
            created_by=self.user,
        )
        self.client.force_login(self.user)

    def test_filter_by_side_buy_only(self):
        response = self.client.get("/reports/daily/?side=buy")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["side"], "buy")

    def test_filter_by_currency(self):
        response = self.client.get(f"/reports/daily/?currency={self.aed.pk}")
        self.assertEqual(response.status_code, 200)

    def test_no_filter_shows_all(self):
        response = self.client.get("/reports/daily/")
        self.assertEqual(response.status_code, 200)


class ProfitReportFilterTests(LedgerTestBase):
    """«در قسمت سود و زیان هم فیلتر نوع ارز باشه.»"""

    def setUp(self):
        services.post_deal(
            side=Deal.Side.BUY, date=self.today, counterparty=self.customer,
            currency=self.usd, quantity=Decimal("100"), unit_price=Decimal("1800000"),
            created_by=self.user,
        )
        services.post_deal(
            side=Deal.Side.SELL, date=self.today, counterparty=self.customer,
            currency=self.usd, quantity=Decimal("50"), unit_price=Decimal("1900000"),
            created_by=self.user,
        )
        self.client.force_login(self.user)

    def test_daily_profit_filter_by_currency(self):
        response = self.client.get(f"/reports/daily-profit/?currency={self.usd.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("دلار", response.content.decode())

    def test_profit_filter_by_currency(self):
        response = self.client.get(f"/reports/profit/?currency={self.usd.pk}")
        self.assertEqual(response.status_code, 200)

    def test_unfiltered_still_works(self):
        self.assertEqual(self.client.get("/reports/daily-profit/").status_code, 200)
        self.assertEqual(self.client.get("/reports/profit/").status_code, 200)


class NetWorthArchivingTests(LedgerTestBase):
    """«قبل پایان روز تراز بگیرد و آرشیو کند.»"""

    def test_never_archives_today_automatically(self):
        from reports.archiving import ensure_daily_snapshots
        from reports.models import NetWorthSnapshot

        services.post_cash_movement(
            kind=Voucher.Kind.RECEIVE, date=self.today, party=self.customer,
            account=self.bank, currency=self.rial, amount=Decimal("1000000"),
            created_by=self.user,
        )
        ensure_daily_snapshots(today=self.today)
        self.assertFalse(NetWorthSnapshot.objects.filter(date=self.today).exists())

    def test_catches_up_missing_past_days(self):
        from reports.archiving import ensure_daily_snapshots
        from reports.models import NetWorthSnapshot

        past = self.today - timedelta(days=2)
        services.post_cash_movement(
            kind=Voucher.Kind.RECEIVE, date=past, party=self.customer,
            account=self.bank, currency=self.rial, amount=Decimal("1000000"),
            created_by=self.user,
        )
        created = ensure_daily_snapshots(today=self.today)
        self.assertEqual(len(created), 2)  # past و past+1
        self.assertTrue(NetWorthSnapshot.objects.filter(date=past).exists())
        self.assertTrue(
            NetWorthSnapshot.objects.filter(date=self.today - timedelta(days=1)).exists()
        )

    def test_is_idempotent(self):
        from reports.archiving import ensure_daily_snapshots
        from reports.models import NetWorthSnapshot

        services.post_cash_movement(
            kind=Voucher.Kind.RECEIVE, date=self.today - timedelta(days=1), party=self.customer,
            account=self.bank, currency=self.rial, amount=Decimal("1000000"),
            created_by=self.user,
        )
        ensure_daily_snapshots(today=self.today)
        count_after_first = NetWorthSnapshot.objects.count()
        ensure_daily_snapshots(today=self.today)
        self.assertEqual(NetWorthSnapshot.objects.count(), count_after_first)

    def test_snapshot_reflects_balance_as_of_that_day(self):
        from reports.archiving import create_snapshot_for

        past = self.today - timedelta(days=1)
        services.post_cash_movement(
            kind=Voucher.Kind.RECEIVE, date=past, party=self.customer,
            account=self.bank, currency=self.rial, amount=Decimal("1000000"),
            created_by=self.user,
        )
        # سندی برای امروز که نباید در آرشیو دیروز دیده شود
        services.post_cash_movement(
            kind=Voucher.Kind.RECEIVE, date=self.today, party=self.customer,
            account=self.bank, currency=self.rial, amount=Decimal("5000000"),
            created_by=self.user,
        )
        snapshot = create_snapshot_for(past, is_automatic=True)
        self.assertEqual(snapshot.grand_total, Decimal("0"))  # بانک+مشتری خنثی می‌شوند

    def test_manual_archive_endpoint(self):
        from reports.models import NetWorthSnapshot

        self.client.force_login(self.user)
        response = self.client.post("/reports/net-worth/archive-now/")
        self.assertEqual(response.status_code, 302)
        snap = NetWorthSnapshot.objects.get(date=self.today)
        self.assertFalse(snap.is_automatic)

    def test_history_page_reachable(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/reports/net-worth/history/").status_code, 200)

    def test_snapshot_detail_page_reachable(self):
        from reports.archiving import create_snapshot_for

        snap = create_snapshot_for(self.today, is_automatic=False)
        self.client.force_login(self.user)
        response = self.client.get(f"/reports/net-worth/history/{snap.pk}/")
        self.assertEqual(response.status_code, 200)

    def test_employee_without_trial_permission_is_blocked_from_history(self):
        from accounts.models import Permission, Role, User
        from accounts.permissions import DEFAULT_ROLES

        spec = DEFAULT_ROLES["employee"]
        role = Role.objects.create(code="employee2", title=spec["title"])
        role.permissions.set(Permission.objects.filter(code__in=spec["permissions"]))
        employee = User.objects.create_user(username="clerk4", password="Test-1234!", role=role)
        self.client.force_login(employee)
        self.assertEqual(self.client.get("/reports/net-worth/history/").status_code, 403)
