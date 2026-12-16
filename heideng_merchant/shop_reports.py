"""Read-only POP reports. The caller binds and verifies the profile before and after reading."""
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from .desk_client import shop_key


CST = timezone(timedelta(hours=8))
STATES = {"NOT_PAY", "WAIT_STOCK_OUT", "WAIT_SELLER_DELIVERY", "WAIT_GOODS_RECEIVE_CONFIRM",
          "FINISHED", "TRADE_CANCELED", "LOCKED", "PAUSE"}


def _require(ok, reason="回执字段无效或缺失"):
    if not ok:
        raise ValueError(reason)


def _integer(value):
    _require(type(value) in (int, str) and re.fullmatch(r"[0-9]{1,24}", str(value)))
    return int(value)


def _id(value):
    _require(0 < _integer(value) < 2**63 and not str(value).startswith("0"), "缺少有效编号")
    return str(value)


def _digest(*parts):
    return sha256("|".join(parts).encode()).hexdigest()[:16]


def _number(value):
    if type(value) in (str, int, float, Decimal) and re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,8})?", str(value)):
        return Decimal(str(value))
    return None


def _amount(value):
    number = _number(value)
    return number if number is not None and number == number.quantize(Decimal("0.01")) else None


def _money(value):
    return format(value, ".2f") if value is not None else None


def _rows(client, req, skill, path, parameters, paged=False):
    total = None
    for page in range(1, 201):
        args = dict(parameters, page=page, pageSize=50) if paged else parameters
        try:
            body = client.get(skill, path, args)
        except (ValueError, OSError):
            raise ValueError("官方查询失败，核对当前店铺权限及接口响应") from None
        _require(isinstance(body, dict) and body.get("success") is True and not body.get("errorList")
                 and not body.get("error") and body.get("ok") is not False, "官方未返回成功回执")
        rows = body.get("data", [])
        _require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows))
        for item in [body, *rows]:
            for key in ("shopId", "venderId", "shopName"):
                if key in item and key in req:
                    _require(str(item[key]) == str(req[key]), "回执与选定店铺不一致")
        meta = body.get("paginationData")
        last = True
        if paged or meta is not None:
            _require(isinstance(meta, dict), "缺少分页依据")
            count = _integer(meta.get("totalItems"))
            size = 50 if paged else len(rows) or 1
            pages = (count + size - 1) // size
            _require(total is None or count == total, "分页总数发生变化")
            total = count
            last = page >= pages
            _require(_integer(meta.get("currentPage", page)) == page
                     and (not count or not paged or _integer(meta.get("pageSize", size)) == size)
                     and (not count or _integer(meta.get("totalPages", pages)) == pages)
                     and meta.get("hasNextPage", not last) is (not last)
                     and len(rows) == min(size, count - (page-1)*size)
                     and (paged or last), "分页数量或页码不符")
        yield from rows
        if last:
            return
    raise ValueError("超过单日报表页数上限，未汇总不完整结果")


def _orders(client, req, window, scope):
    args = dict(window, orderStatus="ALL", sortBy="createdTime", sortOrder="ASC",
                scopeSet=["orderId", "venderId", "createdTime", "orderStatus",
                          "paymentInfo", "skuItemInfoList", "transportInfo"])
    seen, bills, by_sku, states = set(), set(), {}, Counter()
    records = []
    paid, freight = Decimal(0), Decimal(0)
    missing_pay = missing_freight = missing_bill = mixed = units = tracked = 0
    previous = window["startTime"]
    for row in _rows(client, req, "jdo-order-manage", "/rest/sp-order/v0/orders", args, True):
        oid = _id(row.get("orderId"))
        _require(oid not in seen and _id(row.get("venderId")) == str(req["venderId"]), "订单重复或商家不符")
        seen.add(oid)
        created = _integer(row.get("createdTime"))
        _require(previous <= created <= window["endTime"], "下单时间或分页顺序不符")
        previous = created
        status = row.get("orderStatus")
        _require(isinstance(status, str) and status in STATES, "未知订单状态")
        states[status] += 1
        payment, transport = row.get("paymentInfo") or {}, row.get("transportInfo") or {}
        _require(isinstance(payment, dict) and isinstance(transport, dict))
        cash, fee = _amount(payment.get("actualPayAmount")), _amount(payment.get("freightFee"))
        code = transport.get("waybillCode")
        has_bill = type(code) in (str, int) and str(code).strip() not in ("", "0", "--")
        lines = row.get("skuItemInfoList")
        record = dict(orderRef=_digest(scope, "order", oid), status=status, hasPaid=cash is not None,
                      hasFreight=fee is not None, hasWaybill=has_bill, lines=None, units=None)
        records.append(record)
        if status == "TRADE_CANCELED":
            # Cancelled lines are optional and never contribute to active sales totals.
            if isinstance(lines, list) and lines and all(
                    isinstance(line, dict) and all(str(line.get(k, req[k])) == str(req[k])
                                                   for k in ("shopId", "venderId"))
                    and re.fullmatch(r"[1-9][0-9]{0,23}", str(line.get("num"))) for line in lines):
                record.update(lines=len(lines), units=sum(int(line["num"]) for line in lines))
            continue
        missing_pay += cash is None
        missing_freight += fee is None
        paid += cash or 0
        freight += fee or 0
        if has_bill:
            bills.add(str(code).strip())
            tracked += 1
        elif status in ("WAIT_GOODS_RECEIVE_CONFIRM", "FINISHED"):
            missing_bill += 1
        _require(isinstance(lines, list) and lines, "非取消订单缺少商品行")
        record.update(lines=len(lines), units=0)
        keys = set()
        for line in lines:
            _require(isinstance(line, dict) and all(str(line.get(k, req[k])) == str(req[k])
                                                   for k in ("shopId", "venderId")), "订单商品行归属不符")
            key = _digest(scope, "sku", _id(line.get("skuId")))
            _require(key not in keys, "同单重复规格，需核实拆行")
            keys.add(key)
            count = _integer(line.get("num"))
            _require(count > 0, "成交件数无效")
            units += count
            record["units"] += count
            entry = by_sku.setdefault(key, dict(skuFingerprint=key, units=0, orders=0, actualPayAmount=Decimal(0)))
            entry["units"] += count
            entry["orders"] += 1
            if len(lines) > 1 or cash is None:
                entry["actualPayAmount"] = None
            elif entry["actualPayAmount"] is not None:
                entry["actualPayAmount"] += cash
        mixed += len(keys) > 1
    for entry in by_sku.values():
        entry["actualPayAmount"] = _money(entry["actualPayAmount"])
    gaps = [text for n, text in ((missing_pay, "非取消订单实付不全"), (missing_freight, "运费字段不全"),
                                (missing_bill, "部分已发货订单无运单"), (mixed, "多规格订单未分摊实付")) if n]
    return dict(total=len(seen), active=len(seen)-states["TRADE_CANCELED"], cancelled=states["TRADE_CANCELED"],
                finished=states["FINISHED"], states=dict(states), units=units, records=records, skuSummary=list(by_sku.values()),
                actualPayAmount=None if missing_pay or not seen else _money(paid),
                freightFee=None if missing_freight or not seen else _money(freight), currency="CNY",
                ordersWithWaybill=tracked, waybillCount=len(bills), mixedOrders=mixed,
                missingPay=missing_pay, missingFreight=missing_freight), gaps, not seen


def _service(client, req, window, scope):
    shop = req.get("shopName")
    _require(isinstance(shop, str) and shop.strip(), "缺少已核实的客服店铺名称")
    skill = "jdo-support-data"
    base = "/rest/sp-support/v0/dongdong-waiter"
    active, names = [], set()
    for row in _rows(client, req, skill, base+"s", {}, True):
        name = row.get("waiter")
        _require(isinstance(name, str) and name.strip() and name not in names, "客服账号重复或缺失")
        names.add(name)
        enabled = _integer(row.get("yn"))
        _require(enabled in (0, 1), "客服授权状态无效")
        if enabled:
            _require(row.get("shopName") == shop, "客服店铺名称未核实")
            active.append(name)
    consult = answered = pending = with_consult = 0
    hours = Decimal(0)
    waits = []
    # The same 14-person roster failed as a single request but returned two exact sets of seven.
    for offset in range(0, len(active), 7):
        expected = active[offset:offset+7]
        remaining = set(expected)
        args = dict(window, waiterList=expected)
        for row in _rows(client, req, skill, base+"-performance", args):
            person = row.get("waiter")
            _require(isinstance(person, str) and person in remaining, "绩效账号重复或超出范围")
            remaining.remove(person)
            n, r, u = (_integer(row.get(k)) for k in ("consultCount", "replyCount", "unReplyCount"))
            _require(r+u == n, "咨询量与已答、待答之和不一致")
            online = _number(row.get("onlineTotalTime"))
            _require(online is not None, "在线时长无效")
            hours += online
            consult += n
            answered += r
            pending += u
            if n:
                with_consult += 1
                wait = _number(row.get("avgWaitTime"))
                if wait is not None:
                    waits.append(wait)
        _require(not remaining, "客服绩效缺行")
    gaps = [] if len(waits) == with_consult else ["部分有咨询的账号缺少平均响应时长"]
    return dict(accounts=len(active), withConsult=with_consult, consultCount=consult, replyCount=answered,
                unReplyCount=pending, onlineAccountHours=str(hours) if active else None,
                responseRate=format(Decimal(answered)/consult, ".4f") if consult else None,
                timedAccounts=len(waits), maxAccountAverageWaitSeconds=str(max(waits)) if waits else None), gaps, not active


def _stock(client, req, window, scope):
    ids = req["skuIds"]
    seen, skus, records = set(), set(), []
    gaps = set()
    for offset in range(0, len(ids), 20):
        group = ids[offset:offset+20]
        for row in _rows(client, req, "jdo-product-status", "/rest/sp-product/v0/sku-stocks",
                         dict(skuIdList=group, venderScene=1)):
            sku = _id(row.get("skuId"))
            _require(sku in group, "库存包含范围外规格")
            warehouse = _integer(row.get("warehouseId"))
            _require(row.get("storeId") in (None, "", 0, "0") and type(row.get("storeId")) is not bool,
                     "库存含门店维度，不能当作分仓")
            _require((sku, warehouse) not in seen, "库存重复仓行")
            seen.add((sku, warehouse))
            skus.add(sku)
            n = row.get("stockNum")
            _require(type(n) in (int, str) and re.fullmatch(r"-?[0-9]{1,18}", str(n)))
            if not warehouse:
                gaps.add("仓号为零，不能确认独立分仓")
            if int(n) < 0:
                gaps.add("出现负现存量，需核对库存口径")
            records.append(dict(skuFingerprint=_digest(scope, "sku", sku),
                                warehouseFingerprint=_digest(scope, "warehouse", str(warehouse)) if warehouse else None,
                                stockNum=int(n)))
    if len(skus) != len(ids):
        gaps.add("库存快照缺少请求的规格")
    return dict(requestedSkus=len(ids), returnedSkus=len(skus), warehouseComplete=not gaps,
                locations=records, basis="stockNum"), sorted(gaps), not records


def run(action, req, client):
    """Build a China-local report for one verified profile, without returning raw records."""
    readers = {"orders": _orders, "service": _service, "stock": _stock}
    _require(isinstance(req, dict) and action in (*readers, "daily"), "未指定有效的报表类型")
    scope = shop_key({key: _id(req.get(key)) for key in ("shopId", "venderId")})
    now = datetime.now(CST)
    day = req.get("date", now.date().isoformat() if action == "stock" else None)
    try:
        when = date.fromisoformat(day)
    except (ValueError, TypeError):
        raise ValueError("请指定北京时间自然日 YYYY-MM-DD") from None
    _require(when.isoformat() == day and date(1970, 1, 1) <= when <= now.date(), "报表日期无效或晚于今天")
    if action == "stock":
        _require(when == now.date(), "库存只能读取当前快照")
        ids = req.get("skuIds")
        _require(isinstance(ids, list) and ids, "请提供规格编号数组")
        ids = [_id(x) for x in ids]
        _require(len(ids) == len(set(ids)), "规格编号重复")
        req = dict(req, skuIds=ids)
    if action in ("daily", "orders"):
        _require((now.date()-when).days < 30, "仅查询最近 30 个自然日的订单")
    start = (when - date(1970, 1, 1)).days * 86400000 - 8 * 3600000
    window = dict(startTime=start, endTime=min(start+86399999, int(now.timestamp()*1000)))
    result = dict(date=day, scopeFingerprint=scope, readOnly=True, writeAllowed=False,
                  observedAt=now.isoformat(timespec="seconds"), gaps=[])
    if action != "stock":
        result["window"] = window
    kinds = ("orders", "service") if action == "daily" else (action,)
    empties = 0
    intraday = when == now.date() and action != "stock"
    for k in kinds:
        try:
            section, gaps, empty = readers[k](client, req, window, scope)
        except ValueError as exc:
            result["gaps"].append(f"{k}：{exc}")
            continue
        if empty:
            gaps.append("未返回匹配记录")
            empties += 1
        section["complete"] = not gaps and not intraday
        result[k] = section
        result["gaps"].extend(f"{k}：{gap}" for gap in gaps)
    if intraday:
        result["gaps"].append("今日未结束，只能核对截至读取时点的数据")
    result["complete"] = not result["gaps"]
    result["status"] = "empty" if empties == len(kinds) else ("checked" if result["complete"] else "partial")
    return result


def rollup(stores, steps):
    """Combine only the verified subsets for the same day. Never count a daily section twice."""
    sections = {kind: [] for kind in ("orders", "service") if kind in steps or "daily" in steps}
    if not sections:
        return {}
    identities, dates, windows = set(), set(), set()
    for store in stores:
        if store.get("identityChecked") is not True:
            continue
        key, results = store.get("shop"), store.get("results", {})
        _require(key and key not in identities, "店铺编号重复或缺失")
        identities.add(key)
        for kind, rows in sections.items():
            report = results.get(kind) if kind in steps else None
            if not report and "daily" in steps:
                report = results.get("daily")
            if not report or kind not in report:
                continue
            _require(report.get("scopeFingerprint") == key, "报表店铺不一致")
            dates.add(report["date"])
            window = report["window"]
            windows.add((window["startTime"], window["endTime"]))
            rows.append(report[kind])
    _require(len(dates) <= 1, "多店汇总日期不一致")
    if len(windows) > 1:
        return dict(complete=False, requestedStores=len(stores), gaps=["各店读取截止时间不同，保留分店结果"])
    result = dict(date=next(iter(dates), None), requestedStores=len(stores), verifiedStores=len(identities),
                  complete=bool(stores))
    for kind, rows in sections.items():
        stats = dict(knownStores=len(rows), unknownStores=len(stores)-len(rows))
        if kind == "orders":
            for field in ("total", "cancelled", "active", "finished", "units", "waybillCount"):
                stats[field] = sum(row[field] for row in rows) if rows else None
            stats["emptyStores"] = sum(row["total"] == 0 for row in rows)
            for field, denominator in (("actualPayAmount", "paidStores"), ("freightFee", "freightStores")):
                amounts = [Decimal(row[field] or "0") for row in rows if row[field] is not None or not row["total"]]
                stats[denominator] = len(amounts)
                stats[field] = _money(sum(amounts)) if amounts else None
            stats["currency"] = "CNY"
        else:
            active = [row for row in rows if row["accounts"]]
            stats.update(knownStores=len(active), unknownStores=len(stores)-len(active))
            for field in ("accounts", "consultCount", "replyCount", "unReplyCount"):
                stats[field] = sum(row[field] for row in active) if active else None
            stats["responseRate"] = (format(Decimal(stats["replyCount"])/stats["consultCount"], ".4f")
                                     if stats["consultCount"] else None)
        stats["completeStores"] = sum(row["complete"] for row in rows)
        result[kind] = stats
        result["complete"] &= stats["completeStores"] == len(stores)
    return result
