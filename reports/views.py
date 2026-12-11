import logging
from copy import copy
from decimal import Decimal

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMessage
from django.db.models import Count, Q, Sum
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts import services as audit
from accounts.decorators import require_perm
from accounts.models import AuditLog
from accounts.permissions import Perm
from core.jalali import month_start_gregorian, parse_jalali, today_gregorian
from core.models import Currency, CustomerGroup, Party
from core.money import base_unit_label, to_display
from core.rates import latest_rate_map
from ledger import balances
from ledger.models import Deal, InventoryPosition, Voucher

from .exporters import fmt_date, fmt_number, to_pdf, to_xlsx

ZERO = Decimal("0")


def currency_label(currency):
    """نام ارز برای نمایش در گزارش.

    برای ارز پایه، برچسب واحد نمایش برگردانده می‌شود (تومان)، نه نام خود ارز
    (ریال) — چون مبالغ ستون کناری هم به همان واحد نمایش داده می‌شوند.
    """
    return base_unit_label() if currency.is_base else currency.name


def _range_from_request(request, default_from=None, default_to=None):
    """بازه تاریخ را از پارامترهای آدرس می‌خواند (شمسی)."""
    def get(name, default):
        raw = (request.GET.get(name) or "").strip()
        if not raw:
            return default
        try:
            return parse_jalali(raw)
        except ValueError:
            messages.warning(request, f"تاریخ «{raw}» نامعتبر است و نادیده گرفته شد.")
            return default

    date_from = get("from", default_from if default_from is not None else month_start_gregorian())
    date_to = get("to", default_to if default_to is not None else today_gregorian())
    return date_from, date_to


def _range_label(date_from, date_to):
    return f"از {fmt_date(date_from)} تا {fmt_date(date_to)}"


# --------------------------------------------------------------------------
# گزارش خرید و فروش روزانه
# --------------------------------------------------------------------------
def _daily_data(date_from, date_to, *, side=None, currency=None):
    deals = (
        Deal.objects.filter(date__gte=date_from, date__lte=date_to)
        .exclude(voucher__status=Voucher.Status.DRAFT)
        .select_related("currency", "counterparty", "voucher")
        .order_by("date", "id")
    )
    if side:
        deals = deals.filter(side=side)
    if currency:
        deals = deals.filter(currency=currency)

    grouped = deals.values("date", "currency_id", "side").annotate(
        quantity=Sum("quantity"), total=Sum("total_base"), count=Count("id"),
    ).order_by("date", "currency__sort_order", "side")
    grouped_rows = list(grouped)
    currencies = Currency.objects.in_bulk({row["currency_id"] for row in grouped_rows})
    summary = [
        {**row, "currency": currencies[row["currency_id"]]}
        for row in grouped_rows
    ]
    for row in summary:
        row["avg_price"] = (row["total"] / row["quantity"]) if row["quantity"] else ZERO

    totals_row = deals.aggregate(
        buy=Sum("total_base", filter=Q(side=Deal.Side.BUY)),
        sell=Sum("total_base", filter=Q(side=Deal.Side.SELL)),
        count=Count("id"),
    )
    totals = {key: totals_row[key] or ZERO for key in ("buy", "sell")}
    totals["count"] = totals_row["count"]
    return deals, summary, totals


def _side_and_currency_from_request(request):
    side = request.GET.get("side") or ""
    if side not in {Deal.Side.BUY, Deal.Side.SELL}:
        side = ""
    currency_id = request.GET.get("currency") or ""
    currency = Currency.objects.filter(pk=currency_id).first() if currency_id else None
    return side, currency


@require_perm(Perm.REPORT_DAILY)
def daily(request):
    date_from, date_to = _range_from_request(request)
    side, currency = _side_and_currency_from_request(request)
    deals, summary, totals = _daily_data(date_from, date_to, side=side or None, currency=currency)
    avg_prices = balances.average_trade_prices(date_to=date_to)

    if request.GET.get("export") in {"xlsx", "pdf"}:
        headers = ["تاریخ", "ارز", "نوع", "تعداد", f"مبلغ کل ({base_unit_label()})",
                   "میانگین نرخ", "تعداد معامله"]
        rows = [
            [fmt_date(r["date"]), r["currency"].name,
             "خرید" if r["side"] == Deal.Side.BUY else "فروش",
             fmt_number(r["quantity"], r["currency"].decimal_places),
             fmt_number(to_display(r["total"])),
             fmt_number(to_display(r["avg_price"])),
             fmt_number(r["count"])]
            for r in summary
        ]
        audit.log(AuditLog.Action.EXPORT, summary=f"خروجی گزارش خرید و فروش روزانه ({_range_label(date_from, date_to)})")
        title = "گزارش خرید و فروش روزانه"
        if request.GET.get("export") == "xlsx":
            return to_xlsx(title, headers, rows, subtitle=_range_label(date_from, date_to),
                           filename="daily-trades")
        return to_pdf(title, headers, rows, subtitle=_range_label(date_from, date_to),
                      filename="daily-trades")

    return render(request, "reports/daily.html", {
        "summary": summary, "deals": deals[:200], "totals": totals,
        "avg_prices": avg_prices,
        "date_from": request.GET.get("from", fmt_date(date_from)),
        "date_to": request.GET.get("to", fmt_date(date_to)),
        "range_label": _range_label(date_from, date_to),
        "side": side, "selected_currency": currency,
        "currencies": Currency.objects.filter(is_active=True).order_by("sort_order", "code"),
    })


# --------------------------------------------------------------------------
# گزارش سود و زیان روزانه خرید و فروش
# --------------------------------------------------------------------------
def _daily_profit_data(date_from, date_to, *, currency=None):
    """سود و زیان هر روز از معاملات خرید و فروش.

    سود فقط در لحظه فروش «تحقق» پیدا می‌کند: تفاوت نرخ فروش با میانگین بهای
    خریدهای انجام‌شده تا آن لحظه. خرید به‌خودی‌خود سود یا زیان ندارد، فقط
    میانگین بها را جابه‌جا می‌کند — به همین دلیل ستون سود روبه‌روی روزهایی که
    فقط خرید داشته‌اید صفر است.

    اگر currency داده شود، فقط همان ارز حساب می‌شود — تا سود دلار از سود
    درهم یا تتر جدا دیده شود.
    """
    deals = (
        Deal.objects.filter(date__gte=date_from, date__lte=date_to)
        .exclude(voucher__status=Voucher.Status.DRAFT)
        .select_related("currency")
        .order_by("date")
    )
    if currency:
        deals = deals.filter(currency=currency)

    per_day = {}
    grouped = deals.values("date", "side").annotate(
        total=Sum("total_base"), count=Count("id"), profit=Sum("realized_pnl"),
    ).order_by("date", "side")
    for item in grouped:
        bucket = per_day.setdefault(item["date"], {
            "date": item["date"],
            "buy_total": ZERO, "buy_count": 0,
            "sell_total": ZERO, "sell_count": 0,
            "profit": ZERO,
        })
        if item["side"] == Deal.Side.BUY:
            bucket["buy_total"] = item["total"] or ZERO
            bucket["buy_count"] = item["count"]
        else:
            bucket["sell_total"] = item["total"] or ZERO
            bucket["sell_count"] = item["count"]
            bucket["profit"] = item["profit"] or ZERO

    rows = list(per_day.values())

    running = ZERO
    for row in rows:
        running += row["profit"]
        row["running_profit"] = running
        # درصد سود نسبت به گردش فروش همان روز
        row["margin"] = (
            (row["profit"] / row["sell_total"] * 100) if row["sell_total"] else None
        )

    totals = {
        "buy": sum((r["buy_total"] for r in rows), ZERO),
        "sell": sum((r["sell_total"] for r in rows), ZERO),
        "profit": sum((r["profit"] for r in rows), ZERO),
        "days": len(rows),
        "profit_days": sum(1 for r in rows if r["profit"] > 0),
        "loss_days": sum(1 for r in rows if r["profit"] < 0),
    }
    totals["margin"] = (
        (totals["profit"] / totals["sell"] * 100) if totals["sell"] else None
    )
    return rows, totals


@require_perm(Perm.REPORT_PROFIT)
def daily_profit(request):
    date_from, date_to = _range_from_request(request)
    currency_id = request.GET.get("currency") or ""
    currency = Currency.objects.filter(pk=currency_id).first() if currency_id else None
    rows, totals = _daily_profit_data(date_from, date_to, currency=currency)
    unit = base_unit_label()

    if request.GET.get("export") in {"xlsx", "pdf"}:
        headers = ["تاریخ", f"خرید ({unit})", "تعداد خرید", f"فروش ({unit})",
                   "تعداد فروش", f"سود/زیان روز ({unit})", "درصد سود",
                   f"سود تجمعی ({unit})"]
        data = [
            [fmt_date(r["date"]),
             fmt_number(to_display(r["buy_total"])), fmt_number(r["buy_count"]),
             fmt_number(to_display(r["sell_total"])), fmt_number(r["sell_count"]),
             fmt_number(to_display(r["profit"])),
             (fmt_number(r["margin"], 2) + "٪") if r["margin"] is not None else "—",
             fmt_number(to_display(r["running_profit"]))]
            for r in rows
        ]
        audit.log(AuditLog.Action.EXPORT,
                  summary=f"خروجی گزارش سود و زیان روزانه ({_range_label(date_from, date_to)})")
        title = "گزارش سود و زیان روزانه خرید و فروش"
        if request.GET.get("export") == "xlsx":
            return to_xlsx(title, headers, data, subtitle=_range_label(date_from, date_to),
                           filename="daily-profit")
        return to_pdf(title, headers, data, subtitle=_range_label(date_from, date_to),
                      filename="daily-profit")

    return render(request, "reports/daily_profit.html", {
        "rows": rows, "totals": totals,
        "date_from": request.GET.get("from", fmt_date(date_from)),
        "date_to": request.GET.get("to", fmt_date(date_to)),
        "range_label": _range_label(date_from, date_to),
        "selected_currency": currency,
        "currencies": Currency.objects.filter(is_active=True, is_base=False).order_by(
            "sort_order", "code"
        ),
    })


# --------------------------------------------------------------------------
# گزارش سود و زیان تسعیر
# --------------------------------------------------------------------------
def _profit_data(date_from, date_to, *, currency=None):
    """سود تحقق‌یافته (از معاملات) و سود تسعیر (از موجودی باقی‌مانده).

    اگر currency داده شود، فقط همان ارز نشان داده می‌شود — تا سود دلار از
    سود درهم یا تتر جدا دیده شود.
    """
    deals = (
        Deal.objects.filter(date__gte=date_from, date__lte=date_to,
                            side=Deal.Side.SELL)
        .exclude(voucher__status=Voucher.Status.DRAFT)
        .select_related("currency")
    )
    if currency:
        deals = deals.filter(currency=currency)

    realized = {}
    for row in deals.values("currency").annotate(
        pnl=Sum("realized_pnl"), qty=Sum("quantity"),
        turnover=Sum("total_base"), count=Count("id")
    ):
        realized[row["currency"]] = row

    rate_map = latest_rate_map()
    positions = InventoryPosition.objects.select_related("currency").exclude(quantity=0)
    if currency:
        positions = positions.filter(currency=currency)

    rows = []
    currencies = {c.id: c for c in Currency.objects.all()}

    covered = set(realized) | {p.currency_id for p in positions}
    for currency_id in covered:
        currency = currencies.get(currency_id)
        if currency is None:
            continue
        stat = realized.get(currency_id, {})
        position = next((p for p in positions if p.currency_id == currency_id), None)

        current_rate = rate_map.get(currency_id)
        unrealized = None
        if position is not None and current_rate is not None:
            unrealized = (current_rate - position.avg_unit_cost) * position.quantity

        rows.append({
            "currency": currency,
            "sold_qty": stat.get("qty") or ZERO,
            "turnover": stat.get("turnover") or ZERO,
            "deal_count": stat.get("count") or 0,
            "realized": stat.get("pnl") or ZERO,
            "position_qty": position.quantity if position else ZERO,
            "avg_cost": position.avg_unit_cost if position else ZERO,
            "current_rate": current_rate,
            "unrealized": unrealized,
        })

    rows.sort(key=lambda r: r["currency"].sort_order)
    totals = {
        "realized": sum((r["realized"] for r in rows), ZERO),
        "unrealized": sum((r["unrealized"] for r in rows if r["unrealized"] is not None), ZERO),
    }
    totals["net"] = totals["realized"] + totals["unrealized"]
    missing = [r["currency"] for r in rows if r["position_qty"] != ZERO and r["current_rate"] is None]
    return rows, totals, missing


@require_perm(Perm.REPORT_PROFIT)
def profit(request):
    date_from, date_to = _range_from_request(request)
    currency_id = request.GET.get("currency") or ""
    currency = Currency.objects.filter(pk=currency_id).first() if currency_id else None
    rows, totals, missing = _profit_data(date_from, date_to, currency=currency)
    unit = base_unit_label()

    if request.GET.get("export") in {"xlsx", "pdf"}:
        headers = ["ارز", "مقدار فروش", f"گردش فروش ({unit})", "تعداد معامله",
                   f"سود تحقق‌یافته ({unit})", "موجودی فعلی", "میانگین بهای تمام‌شده",
                   "نرخ امروز", f"سود/زیان تسعیر ({unit})"]
        data = [
            [r["currency"].name,
             fmt_number(r["sold_qty"], r["currency"].decimal_places),
             fmt_number(to_display(r["turnover"])),
             fmt_number(r["deal_count"]),
             fmt_number(to_display(r["realized"])),
             fmt_number(r["position_qty"], r["currency"].decimal_places),
             fmt_number(to_display(r["avg_cost"])),
             fmt_number(to_display(r["current_rate"])) if r["current_rate"] else "—",
             fmt_number(to_display(r["unrealized"])) if r["unrealized"] is not None else "—"]
            for r in rows
        ]
        audit.log(AuditLog.Action.EXPORT, summary=f"خروجی گزارش سود و زیان تسعیر ({_range_label(date_from, date_to)})")
        title = "گزارش سود و زیان تسعیر"
        if request.GET.get("export") == "xlsx":
            return to_xlsx(title, headers, data, subtitle=_range_label(date_from, date_to),
                           filename="profit-loss")
        return to_pdf(title, headers, data, subtitle=_range_label(date_from, date_to),
                      filename="profit-loss")

    return render(request, "reports/profit.html", {
        "rows": rows, "totals": totals, "missing": missing,
        "date_from": request.GET.get("from", fmt_date(date_from)),
        "date_to": request.GET.get("to", fmt_date(date_to)),
        "range_label": _range_label(date_from, date_to),
        "selected_currency": currency,
        "currencies": Currency.objects.filter(is_active=True, is_base=False).order_by(
            "sort_order", "code"
        ),
    })


# --------------------------------------------------------------------------
# تراز کل
# --------------------------------------------------------------------------
@require_perm(Perm.REPORT_TRIAL)
def trial(request):
    date_from, date_to = _range_from_request(request)
    rows = balances.debit_credit_totals(date_from=date_from, date_to=date_to)
    health = balances.currency_totals()

    if request.GET.get("export") in {"xlsx", "pdf"}:
        headers = ["ارز", "جمع بدهکار", "جمع بستانکار", "اختلاف"]
        data = [
            [currency_label(r["currency"]),
             fmt_number(to_display(r["debit"]) if r["currency"].is_base else r["debit"],
                        0 if r["currency"].is_base else r["currency"].decimal_places),
             fmt_number(to_display(r["credit"]) if r["currency"].is_base else r["credit"],
                        0 if r["currency"].is_base else r["currency"].decimal_places),
             fmt_number(r["diff"], 2)]
            for r in rows
        ]
        audit.log(AuditLog.Action.EXPORT, summary="خروجی گزارش تراز کل")
        title = "گزارش تراز کل"
        if request.GET.get("export") == "xlsx":
            return to_xlsx(title, headers, data, subtitle=_range_label(date_from, date_to),
                           filename="trial-balance")
        return to_pdf(title, headers, data, subtitle=_range_label(date_from, date_to),
                      filename="trial-balance", landscape_mode=False)

    return render(request, "reports/trial.html", {
        "rows": rows, "health": [h for h in health if h["total"] != ZERO],
        "date_from": request.GET.get("from", fmt_date(date_from)),
        "date_to": request.GET.get("to", fmt_date(date_to)),
        "range_label": _range_label(date_from, date_to),
    })


# --------------------------------------------------------------------------
# وضعیت بانک‌ها و صندوق‌ها
# --------------------------------------------------------------------------
@require_perm(Perm.REPORT_TRIAL)
def banks(request):
    rows = balances.house_accounts_summary()

    if request.GET.get("export") in {"xlsx", "pdf"}:
        headers = ["حساب", "نوع", "ارز", "مانده"]
        data = [
            [r["party"].name, r["party"].kind_label, currency_label(r["currency"]),
             fmt_number(to_display(r["amount"]) if r["currency"].is_base else r["amount"],
                        0 if r["currency"].is_base else r["currency"].decimal_places)]
            for r in rows
        ]
        audit.log(AuditLog.Action.EXPORT, summary="خروجی گزارش وضعیت بانک‌ها")
        title = "وضعیت بانک‌ها، صندوق‌ها و موقعیت ارزی"
        if request.GET.get("export") == "xlsx":
            return to_xlsx(title, headers, data, filename="bank-status")
        return to_pdf(title, headers, data, filename="bank-status", landscape_mode=False)

    return render(request, "reports/banks.html", {"rows": rows})


# --------------------------------------------------------------------------
# تراز مشتریان
# --------------------------------------------------------------------------
@require_perm(Perm.REPORT_STATEMENT)
def customers(request):
    only_nonzero = request.GET.get("all") != "1"
    search = (request.GET.get("q") or "").strip()
    group_id = request.GET.get("group") or ""
    group = CustomerGroup.objects.filter(pk=group_id).first() if group_id else None
    rows = balances.customers_overview(
        search=search, only_nonzero=only_nonzero, group=group,
    )
    grand_total = sum((r["total_base"] for r in rows), ZERO)

    if request.GET.get("export") in {"xlsx", "pdf"}:
        currencies = list(Currency.objects.filter(is_active=True).order_by("sort_order", "code"))
        headers = ["مشتری"] + [currency_label(c) for c in currencies] + [f"ارزش کل ({base_unit_label()})"]
        data = []
        for row in rows:
            by_currency = {cell["currency"].id: cell["amount"] for cell in row["cells"]}
            line = [row["party"].name]
            for currency in currencies:
                amount = by_currency.get(currency.id)
                if amount is None:
                    line.append("—")
                else:
                    line.append(fmt_number(
                        to_display(amount) if currency.is_base else amount,
                        0 if currency.is_base else currency.decimal_places,
                    ))
            line.append(fmt_number(to_display(row["total_base"])))
            data.append(line)
        audit.log(AuditLog.Action.EXPORT, summary="خروجی گزارش تراز مشتریان")
        title = "تراز کل مشتریان"
        if request.GET.get("export") == "xlsx":
            return to_xlsx(title, headers, data, filename="customer-balances")
        return to_pdf(title, headers, data, filename="customer-balances")

    return render(request, "reports/customers.html", {
        "rows": rows, "grand_total": grand_total,
        "only_nonzero": only_nonzero, "q": search,
        "selected_group": group,
        "groups": CustomerGroup.objects.filter(is_active=True).order_by("basis", "name"),
    })


# --------------------------------------------------------------------------
# خروجی صورتحساب یک مشتری
# --------------------------------------------------------------------------
def _statement_rows(request, party):
    def get(name):
        raw = (request.GET.get(name) or "").strip()
        if not raw:
            return None
        try:
            return parse_jalali(raw)
        except ValueError:
            return None

    date_from, date_to = get("from"), get("to")
    currency_id = request.GET.get("currency")
    currency = Currency.objects.filter(pk=currency_id).first() if currency_id else None

    data = balances.account_statement(
        party, currency=currency, date_from=date_from, date_to=date_to,
        newest_first=True,
    )

    headers = ["تاریخ", "شماره سند", "ارز", "بدهکار", "بستانکار", "مانده", "شرح"]
    rows = []
    for row in data["rows"]:
        entry = row["entry"]
        places = 0 if entry.currency.is_base else entry.currency.decimal_places
        convert = to_display if entry.currency.is_base else (lambda v: v)
        rows.append([
            fmt_date(entry.date),
            fmt_number(entry.voucher.number),
            currency_label(entry.currency),
            fmt_number(convert(entry.debit), places) if entry.amount > 0 else "—",
            fmt_number(convert(entry.credit), places) if entry.amount < 0 else "—",
            fmt_number(convert(row["running"]), places),
            entry.voucher.description or "",
        ])

    label_parts = []
    if date_from:
        label_parts.append(f"از {fmt_date(date_from)}")
    if date_to:
        label_parts.append(f"تا {fmt_date(date_to)}")
    subtitle = f"{party.name} — " + (" ".join(label_parts) if label_parts else "کل دوره")
    return headers, rows, subtitle


# --------------------------------------------------------------------------
# تراز دارایی (خالص ارزش صرافی)
# --------------------------------------------------------------------------
@require_perm(Perm.REPORT_TRIAL)
def net_worth(request):
    snapshot = balances.net_worth_snapshot()

    if request.GET.get("export") in {"xlsx", "pdf"}:
        headers = ["ارز", "نقدی (بانک/صندوق)", "خالص طلب از مشتریان", "جمع",
                   "نرخ روز", f"ارزش به {base_unit_label()}"]
        rows = [
            [r["currency"].name,
             fmt_number(to_display(r["house"]) if r["currency"].is_base else r["house"],
                        0 if r["currency"].is_base else r["currency"].decimal_places),
             fmt_number(to_display(r["customer"]) if r["currency"].is_base else r["customer"],
                        0 if r["currency"].is_base else r["currency"].decimal_places),
             fmt_number(to_display(r["net"]) if r["currency"].is_base else r["net"],
                        0 if r["currency"].is_base else r["currency"].decimal_places),
             fmt_number(to_display(r["rate"])) if r["rate"] else "—",
             fmt_number(to_display(r["base_value"])) if r["base_value"] is not None else "—"]
            for r in snapshot["rows"]
        ]
        audit.log(AuditLog.Action.EXPORT, summary="خروجی گزارش تراز دارایی")
        title = "گزارش تراز دارایی"
        if request.GET.get("export") == "xlsx":
            return to_xlsx(title, headers, rows, filename="net-worth")
        return to_pdf(title, headers, rows, filename="net-worth")

    return render(request, "reports/net_worth.html", {"snapshot": snapshot})


@require_perm(Perm.REPORT_TRIAL)
def net_worth_archive_now(request):
    """ثبت دستی تراز «امروز» — برای کارفرمایی که می‌خواهد قبل از پایان کار
    روز، همان لحظه یک نسخه آرشیو بگیرد، بدون صبر کردن تا آرشیو خودکار فردا."""
    if request.method == "POST":
        from .archiving import create_snapshot_for

        today = today_gregorian()
        create_snapshot_for(today, is_automatic=False)
        audit.log(AuditLog.Action.EXPORT, summary="ثبت دستی تراز دارایی امروز")
        messages.success(request, "تراز امروز آرشیو شد.")
    return redirect("reports:net_worth_history")


@require_perm(Perm.REPORT_TRIAL)
def net_worth_history(request):
    from .models import NetWorthSnapshot

    snapshots = NetWorthSnapshot.objects.order_by("-date")[:400]
    return render(request, "reports/net_worth_history.html", {"snapshots": snapshots})


@require_perm(Perm.REPORT_TRIAL)
def net_worth_snapshot_detail(request, pk):
    from .models import NetWorthSnapshot

    snapshot = get_object_or_404(NetWorthSnapshot, pk=pk)
    currencies_by_id = {c.id: c for c in Currency.objects.all()}
    rows = []
    for row in snapshot.rows:
        currency = currencies_by_id.get(row["currency_id"])
        if currency is None:
            continue
        rows.append({
            "currency": currency,
            "house": Decimal(row["house"]),
            "customer": Decimal(row["customer"]),
            "net": Decimal(row["net"]),
            "rate": Decimal(row["rate"]) if row["rate"] is not None else None,
            "base_value": Decimal(row["base_value"]) if row["base_value"] is not None else None,
        })
    return render(request, "reports/net_worth_snapshot_detail.html", {
        "snapshot": snapshot, "rows": rows,
    })


@require_perm(Perm.REPORT_STATEMENT)
def statement_export(request, pk):
    party = get_object_or_404(Party, pk=pk)
    headers, rows, subtitle = _statement_rows(request, party)
    audit.log(AuditLog.Action.EXPORT, summary=f"خروجی اکسل صورتحساب {party.name}",
              model_name="Party", object_id=party.pk)
    return to_xlsx(f"صورتحساب {party.name}", headers, rows, subtitle=subtitle,
                   column_widths=[12, 10, 10, 16, 16, 18, 46],
                   filename=f"statement-{party.pk}")


@require_perm(Perm.REPORT_STATEMENT)
def statement_pdf(request, pk):
    party = get_object_or_404(Party, pk=pk)
    headers, rows, subtitle = _statement_rows(request, party)
    audit.log(AuditLog.Action.EXPORT, summary=f"خروجی PDF صورتحساب {party.name}",
              model_name="Party", object_id=party.pk)
    return to_pdf(f"صورتحساب {party.name}", headers, rows, subtitle=subtitle,
                  filename=f"statement-{party.pk}")


class ReportEmailForm(forms.Form):
    REPORTS = [
        ("daily", "خرید و فروش روزانه"),
        ("daily_profit", "سود و زیان روزانه"),
        ("profit", "سود و زیان تسعیر"),
        ("trial", "تراز کل"),
        ("banks", "وضعیت بانک‌ها"),
        ("customers", "تراز مشتریان"),
        ("net_worth", "تراز دارایی"),
        ("statement", "صورتحساب مشتری"),
        ("voucher", "سند"),
    ]

    recipient = forms.EmailField(max_length=254)
    report = forms.ChoiceField(choices=REPORTS)
    object_id = forms.IntegerField(required=False, min_value=1)
    filters = forms.CharField(required=False, max_length=4096, widget=forms.HiddenInput)
    next_url = forms.CharField(required=False, max_length=2048, widget=forms.HiddenInput)


@login_required
@require_POST
def send_report_email(request):
    form = ReportEmailForm(request.POST)
    raw_next = request.POST.get("next_url", "")
    next_url = raw_next if url_has_allowed_host_and_scheme(
        raw_next, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ) else reverse("ledger:dashboard")
    if not form.is_valid():
        messages.error(request, "آدرس ایمیل یا مشخصات گزارش معتبر نیست.")
        return redirect(next_url)
    if not settings.EMAIL_HOST:
        messages.error(request, "برای ارسال ایمیل، تنظیمات SMTP را در فایل .env پوشه داده برنامه وارد کنید.")
        return redirect(next_url)

    data = form.cleaned_data
    report_key = data["report"]
    object_id = data["object_id"]
    allowed_filters = {
        "daily": {"from", "to", "side", "currency"},
        "daily_profit": {"from", "to", "currency"},
        "profit": {"from", "to", "currency"},
        "trial": {"from", "to"},
        "customers": {"q", "group", "all"},
        "statement": {"from", "to", "currency"},
    }.get(report_key, set())
    query = QueryDict("", mutable=True)
    raw_filters = QueryDict(data["filters"])
    for key, values in raw_filters.lists():
        if key in allowed_filters:
            for value in values:
                query.appendlist(key, value)
    query["export"] = "pdf"

    report_views = {
        "daily": (daily, "reports:daily", "گزارش خرید و فروش روزانه"),
        "daily_profit": (daily_profit, "reports:daily_profit", "گزارش سود و زیان روزانه"),
        "profit": (profit, "reports:profit", "گزارش سود و زیان تسعیر"),
        "trial": (trial, "reports:trial", "گزارش تراز کل"),
        "banks": (banks, "reports:banks", "وضعیت بانک‌ها"),
        "customers": (customers, "reports:customers", "تراز مشتریان"),
        "net_worth": (net_worth, "reports:net_worth", "تراز دارایی"),
    }
    try:
        pdf_request = copy(request)
        pdf_request.GET = query
        pdf_request.META = request.META.copy()

        def use_path(path):
            pdf_request.path = path
            pdf_request.path_info = path
            pdf_request.META["PATH_INFO"] = path
            pdf_request.META["QUERY_STRING"] = query.urlencode()

        if report_key in report_views:
            view, route_name, title = report_views[report_key]
            use_path(reverse(route_name))
            response = view(pdf_request)
            filename = f"{report_key}.pdf"
        elif report_key == "statement" and object_id:
            use_path(reverse("reports:statement_pdf", kwargs={"pk": object_id}))
            response = statement_pdf(pdf_request, object_id)
            title = f"صورتحساب مشتری {object_id}"
            filename = f"statement-{object_id}.pdf"
        elif report_key == "voucher" and object_id:
            from ledger.views import voucher_pdf

            use_path(reverse("ledger:voucher_pdf", kwargs={"pk": object_id}))
            response = voucher_pdf(pdf_request, object_id)
            title = f"سند شماره {object_id}"
            filename = f"voucher-{object_id}.pdf"
        else:
            messages.error(request, "این گزارش برای ارسال پیدا نشد.")
            return redirect(next_url)

        if response.status_code != 200 or response.get("Content-Type") != "application/pdf":
            messages.error(request, "تهیه PDF گزارش ممکن نشد یا دسترسی شما کافی نیست.")
            return redirect(next_url)

        email = EmailMessage(
            subject=f"{title} — سامانه حسابداری صرافی",
            body="فایل PDF گزارش در پیوست این ایمیل قرار دارد.",
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[data["recipient"]],
        )
        email.attach(filename, response.content, "application/pdf")
        if email.send(fail_silently=False) != 1:
            raise RuntimeError("ایمیل به سرور ارسال نشد")
    except PermissionDenied:
        messages.error(request, "برای ارسال این گزارش دسترسی ندارید.")
        return redirect(next_url)
    except Exception:
        logging.getLogger("sarrafi.email").exception("ارسال PDF گزارش ناموفق بود")
        messages.error(request, "ارسال ایمیل ناموفق بود؛ تنظیمات SMTP و اتصال شبکه را بررسی کنید.")
        return redirect(next_url)

    messages.success(request, f"فایل PDF گزارش به {data['recipient']} ارسال شد.")
    return redirect(next_url)
