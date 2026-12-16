"""Bounded calculations over one merchant's supplied CNY figures. Never calls a service."""
from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Context, Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext
import hashlib
import json
import re
import unicodedata


def _fields(data, names):
    if type(data) is not dict or data.keys() != set(names.split()):
        raise ValueError("请按该工作表的字段清单补全单一范围的输入")


def _day(value):
    if type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("请核对统计日期")


def _scope(scope):
    _fields(scope, "shopId venderId period currency")
    for key in ("shopId", "venderId"):
        value = scope[key]
        if type(value) is not str or not re.fullmatch("[0-9]{1,32}", value) or not int(value):
            raise ValueError("请核对店铺与商家主体编号")
    period = scope["period"]
    if scope["currency"] != "CNY":
        raise ValueError("仅接受人民币元口径")
    if type(period) is not list or len(period) != 2 or _day(period[0]) > _day(period[1]):
        raise ValueError("请提供同一统计期间及正确的起止顺序")


def _flag(value):
    if type(value) is not bool:
        raise ValueError("请提供明确的布尔状态")
    return value


def _count(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 10**12:
        raise ValueError("请核对数量或时长的整数范围")
    return value


def _decimal(value, *, ratio=False):
    pattern = r"[0-9]{1,15}(?:\.[0-9]{1,8})?" if ratio else r"[0-9]{1,15}(?:\.[0-9]{1,2})?"
    if type(value) is not str or not re.fullmatch(pattern, value):
        raise ValueError("金额与比率请使用非负十进制文本并核对精度")
    return Decimal(value)


def _money(value):
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def _amounts(row, fields):
    return [_decimal(row[key]) for key in fields.split()]


def _identifier(value, allow_integer):
    if allow_integer and type(value) is int and 0 <= value < 10**32:
        return str(value)
    if type(value) is str and 0 < len(value) <= 128 and value.isprintable():
        cleaned = unicodedata.normalize("NFKC", value)
        if cleaned == cleaned.strip() and len(cleaned) <= 128:
            return cleaned
    raise ValueError("请核对明细编号及空白字符")


def _lines(data, name, keys, fields):
    _fields(data, name)
    rows = data[name]
    if type(rows) is not list or len(rows) > 5000 or (not rows and name == "lines"):
        raise ValueError("请核对明细行数与类型")
    seen = set()
    for row in rows:
        _fields(row, keys + " " + fields)
        key = tuple(_identifier(row[k], keys == "id") for k in keys.split())
        if key in seen:
            raise ValueError("发现重复明细，请先与原单核对")
        seen.add(key)
        yield key, row


def _pack(data):
    by_order = Counter()
    units = 0
    for (order, _), row in _lines(data, "lines", "order sku", "quantity"):
        by_order[order] += 1
        units += _count(row["quantity"], 1)
    return dict(orders=len(by_order), units=units, multiSkuOrders=sum(n > 1 for n in by_order.values()))


def _freight(data):
    totals = dict.fromkeys(("freight", "premium", "claim"), Decimal(0))
    for _, row in _lines(data, "shipments", "id", "freight premium claim"):
        for key in totals:
            totals[key] += _decimal(row[key])
    totals["net"] = totals["freight"] + totals["premium"] - totals["claim"]
    return {key: _money(v) for key, v in totals.items()}


def _refund(data):
    totals = dict.fromkeys(("paid", "pending", "denied"), Decimal(0))
    for _, row in _lines(data, "refunds", "id", "amount status"):
        state = row["status"]
        if type(state) is not str or state not in totals:
            raise ValueError("退款状态不明确")
        totals[state] += _decimal(row["amount"])
    return {key: _money(v) for key, v in totals.items()}


def _profit(data):
    fields = "sales refund cost ad commission shipping insurance compensation"
    _fields(data, fields)
    sales, *expenses = _amounts(data, fields)
    return {"net": _money(sales - sum(expenses))}


def _budget(data):
    fields = "dailyLimit spent reserved"
    _fields(data, fields)
    limit, used, reserved = _amounts(data, fields)
    balance = limit - used - reserved
    return dict(available=_money(max(Decimal(0), balance)), overage=_money(max(Decimal(0), -balance)))


def _bid(data):
    _fields(data, "clicks conversionRevenue targetRoi maxBid")
    clicks = _count(data["clicks"])
    sales, limit = _amounts(data, "conversionRevenue maxBid")
    target = _decimal(data["targetRoi"], ratio=True)
    if target <= 0:
        raise ValueError("投产目标必须大于零")
    if not clicks:
        return {"ceiling": None}
    ceiling = min(limit, sales / (clicks * target))
    return {"ceiling": format(ceiling.quantize(Decimal("0.01"), rounding=ROUND_DOWN), "f")}


def _adviser(data):
    _fields(data, "spend orders revenue clicks impressions")
    spend, sales = _amounts(data, "spend revenue")
    orders, clicks, impressions = (_count(data[k]) for k in ("orders", "clicks", "impressions"))
    if clicks > impressions:
        raise ValueError("点击量超过展现量，请核对统计口径")

    def ratio(n, d):
        return format(Decimal(n) / d, ".4f") if d else None

    return dict(roi=ratio(sales, spend), ctr=ratio(clicks, impressions),
                cpc=ratio(spend, clicks), cvr=ratio(orders, clicks))


def _plan(data):
    _fields(data, "start end asOf enabled")
    start, end, now = data["start"], data["end"], data["asOf"]
    if start == end or any(type(t) is not str or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t)
                           for t in (start, end, now)):
        raise ValueError("请核对排期时刻，起止时间不可相同")
    inside = start <= now < end if start < end else now >= start or now < end
    return dict(inWindow=inside, shouldRun=_flag(data["enabled"]) and inside)


def _marketing(data):
    _fields(data, "start end asOf threshold amount enrolled")
    start, end, now = (_day(data[k]) for k in ("start", "end", "asOf"))
    if start > end:
        raise ValueError("活动起止顺序错误")
    threshold, amount = _amounts(data, "threshold amount")
    active = start <= now <= end
    return dict(active=active, eligible=_flag(data["enrolled"]) and active and amount >= threshold)


def _discount(data):
    _fields(data, "price quantity rate threshold reduction coupon")
    price, threshold, reduction, coupon = _amounts(data, "price threshold reduction coupon")
    rate = _decimal(data["rate"], ratio=True)
    if rate > 1:
        raise ValueError("折扣系数不得超过一")
    discounted = price * _count(data["quantity"], 1) * rate
    applied = discounted >= threshold
    total = max(Decimal(0), discounted - (reduction if applied else 0) - coupon)
    return dict(total=_money(total), applied=applied)


def _parcel(data):
    _fields(data, "hoursSinceUpdate limitHours delivered")
    hours, limit = _count(data["hoursSinceUpdate"]), _count(data["limitHours"], 1)
    return {"overdue": not _flag(data["delivered"]) and hours >= limit}


def _stale(data):
    _fields(data, "daysListed windowDays units available alertAt")
    listed, units, available, limit = (_count(data[k]) for k in ("daysListed", "units", "available", "alertAt"))
    return dict(stale=listed >= _count(data["windowDays"], 1) and units == 0, low=available <= limit)


_KINDS = dict(pack=_pack, freight=_freight, refund=_refund, profit=_profit, budget=_budget,
              bid=_bid, adviser=_adviser, plan=_plan, marketing=_marketing, discount=_discount,
              parcel=_parcel, stale=_stale)


def worksheet(data):
    _fields(data, "kind inputs scope")
    kind, inputs, scope = data["kind"], data["inputs"], data["scope"]
    if type(kind) is not str or kind not in _KINDS:
        raise ValueError("未知的本地工作表类型")
    _scope(scope)
    with localcontext(Context(prec=56, rounding=ROUND_HALF_UP)):
        result = _KINDS[kind](inputs)
    if kind == "marketing" and not scope["period"][0] <= inputs["asOf"] <= scope["period"][1]:
        raise ValueError("判断日期须在声明的统计期间内")
    encoded = json.dumps(scope, sort_keys=True, separators=(",", ":")).encode("utf8")
    return dict(kind=kind, result=result, status="checked", source="local-input",
                period=scope["period"][:], currency="CNY", scopeSha256=hashlib.sha256(encoded).hexdigest(),
                identityChecked=False, readOnly=True, writeAllowed=False, platformWrites=0)
