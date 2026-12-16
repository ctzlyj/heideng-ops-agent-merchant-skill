"""Write only allowlisted, checked, de-identified rows to fresh local batch directories."""
from collections import Counter
import csv
from datetime import date, datetime
from hashlib import sha256
import io
import os
from pathlib import Path
import re
import uuid

from .safety import safe_join
from .shop_reports import STATES


def _check(ok):
    if not ok:
        raise ValueError("缺少已核实的完整导出数据")


def _ref(value):
    _check(isinstance(value, str) and re.fullmatch("[0-9a-f]{16}", value))
    return "h-" + value  # Preserve leading zeroes and avoid spreadsheet exponent notation.


def _int(value):
    _check(type(value) is int and value >= 0)
    return str(value)


def _flag(value):
    _check(type(value) is bool)
    return "是" if value else "否"


def _catalog(result, shop):
    _check(result.get("status") == "checked" and result.get("complete") is True and not result.get("gaps"))
    timestamp = datetime.fromisoformat(result["observedAt"])
    _check(timestamp.tzinfo is not None)
    products, skus, groups = [], [], []
    seen, sku_refs = set(), set()
    for item in result["products"]:
        product = _ref(item["product"])
        _check(product not in seen and item["groups"] and len(item["active"]) == item["activeTotal"])
        seen.add(product)
        base = [shop, timestamp.isoformat(), product]
        products.append(base + [_ref(item[k]) for k in ("title", "brand", "category")] +
                        [_int(item["detailSkus"]), _int(item["activeTotal"]), _int(len(item["groups"]))])
        for sku in item["active"]:
            key = _ref(sku["sku"])
            _check(key not in sku_refs)
            sku_refs.add(key)
            skus.append(base + [key, "103", _ref(sku["spec"]), _ref(sku["skuImage"])])
        group_refs = set()
        for g in item["groups"]:
            key = _ref(g["group"])
            _check(key not in group_refs and _int(g["slotCount"]) != "0")
            group_refs.add(key)
            groups.append(base + [key, _int(g["slotCount"]), _ref(g["first"])])
    _check(products)
    header = ["店铺指纹", "读取时点", "商品指纹"]
    return [
        ("products.csv", header + ["标题指纹", "品牌指纹", "类目指纹", "详情规格数", "在架规格数", "主图组数"], products),
        ("skus.csv", header + ["规格指纹", "在架状态", "属性指纹", "规格图指纹"], skus),
        ("galleries.csv", header + ["图组指纹", "图位数", "首图引用指纹"], groups),
    ]


def _daily(action, result, shop):
    _check(shop == _ref(result["scopeFingerprint"]))
    day = date.fromisoformat(result["date"])
    start = (day - date(1970, 1, 1)).days * 86400000 - 8 * 3600000
    _check(result["window"] == {"startTime": start, "endTime": start+86399999})
    header = ["店铺指纹", "北京时间自然日"]
    base = [shop, day.isoformat()]
    tables = []
    order = result.get("orders") or {}
    if order.get("complete") is True:
        rows, seen, statuses = [], set(), Counter()
        active_units = 0
        for rec in order["records"]:
            key, status = _ref(rec["orderRef"]), rec["status"]
            _check(status in STATES and key not in seen)
            statuses[status] += 1
            seen.add(key)
            cancelled = status == "TRADE_CANCELED"
            if not cancelled:
                _check(rec["hasPaid"] and rec["hasFreight"])
                active_units += rec["units"]
            counts = [("" if cancelled and rec[k] is None else _int(rec[k])) for k in ("lines", "units")]
            flags = [_flag(rec[k]) for k in ("hasPaid", "hasFreight", "hasWaybill")]
            rows.append(base + [key, status] + counts + flags)
        _check(rows and len(rows) == order["total"] and active_units == order["units"]
               and dict(statuses) == order["states"])
        tables.append(("orders.csv", header + ["订单指纹", "状态", "商品行数", "件数", "实付有值", "运费有值", "运单有值"], rows))
    service = result.get("service") or {}
    if action == "daily" and service.get("complete") is True:
        _check(service["consultCount"] == service["replyCount"] + service["unReplyCount"])
        values = [_int(service[k]) for k in ("accounts", "withConsult", "consultCount", "replyCount", "unReplyCount")]
        tables.append(("service.csv", header + ["账号数", "有咨询账号数", "咨询量", "已回复", "未回复"], [base + values]))
    _check(tables)
    return tables


def export(state, action, result):
    """Return a receipt after exclusive creation and exact row-by-row readback."""
    _check(action in ("catalog", "orders", "daily") and isinstance(result, dict))
    _check(result.get("identityChecked") is True and result.get("readOnly") is True
           and result.get("writeAllowed") is False)
    try:
        shop = _ref(result["shop"])
        tables = _catalog(result, shop) if action == "catalog" else _daily(action, result, shop)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        raise ValueError("导出前请核对店铺身份、数据范围及完整性") from None
    batch = uuid.uuid4().hex
    root = Path(state)
    directory = "desk-exports/" + batch
    safe_join(root, "desk-exports").mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_join(root, directory).mkdir(mode=0o700, exist_ok=False)
    files = []
    for name, head, rows in tables:
        path = directory + "/" + name
        with safe_join(root, path).open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(head)
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        raw = safe_join(root, path).read_bytes()
        checked = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        _check(raw.startswith(b"\xef\xbb\xbf") and next(checked, None) == head)
        _check(all(next(checked, None) == row for row in rows) and next(checked, None) is None)
        files.append({"name": name, "rows": len(rows), "sha256": sha256(raw).hexdigest()})
    return {"batch": batch, "files": files}
