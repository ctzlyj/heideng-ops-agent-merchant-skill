"""Local comparison of merchant-supplied snapshots. No executable plan or platform access."""
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import re


_ALIASES = {
    "jdPrice": "price", "stockNum": "stock", "productStatus": "status",
    "productName": "title", "itemNum": "itemNo", "upcCode": "barcode",
    "transportId": "freightTemplateId", "wareLocation": "shipFrom",
}
_SKU_FIELDS = {"price", "stock", "skuStatus", "skuTitle", "spec", "barcode", "vendorSku"}
_TEXT = {"title", "skuTitle", "shortTitle", "itemNo", "vendorSku", "shipFrom",
         "afterService", "warranty", "saleUnit", "packingList"}
_FIELDS = _SKU_FIELDS | _TEXT | {"status", "freightTemplateId", "promiseId", "categoryId",
                                "purchaseLimit", "regionLimit", "attributes", "shipHours"}
_KEYS = {"productId", "skuId", "field", "before", "desired"}
_EXTRA = {"observed", "restored", "stage", "shopId", "venderId"}
_NEXT = {
    "unknown": "先按原单回查实际状态，禁止重发或盲目恢复。",
    "observed-mismatch": "实际回读与目标不符，核对原申请、当前状态及该规格归属。",
    "restore-mismatch": "恢复回读与原值不符，先核原单及同期其他变动，勿覆盖新值。",
    "restore-missing": "目标回读匹配，尚无恢复凭据。先核同一目标的当前状态与原恢复记录。",
    "restored-match": "提供的两次回读分别匹配目标和原值，保留原始凭据。",
    "unchanged": "目标等于原值，无差异。",
    "planned": "仅为原值与拟变更值的比较。执行前须另核店铺、现状、授权及恢复范围。",
}


def _require(ok, reason="请核实变更行字段类型及取值"):
    if not ok:
        raise ValueError(reason)


def _identifier(value):
    _require(type(value) in (int, str) and re.fullmatch(r"[0-9]{1,32}", str(value))
             and int(value) > 0, "须提供有效店铺、商家、商品及规格标识")
    return str(int(value))


def _ref(*parts):
    return sha256("|".join(parts).encode("ascii")).hexdigest()[:16]


def _text(value, limit=256):
    _require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
             and value.isprintable() and value[0] not in "=+-@" and "://" not in value,
             "须使用无首尾空格的非空业务文本，禁止公式与链接")
    return value


def _value(field, value):
    if field == "price":
        _require(type(value) in (str, int) and re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", str(value))
                 and Decimal(value) > 0, "价格须为正数元，最多两位小数")
        return Decimal(value)
    if field in ("stock", "purchaseLimit", "shipHours"):
        _require(type(value) is int and 0 <= value <= 10**12, "数量和小时数须为非负整数")
        return value
    if field in ("status", "skuStatus"):
        valid = range(100, 118) if field == "status" else (103, 104, 105)
        _require(type(value) is int and value in valid, "请区分商品和规格的读状态码，不能使用写入动作码")
        return value
    if field in ("freightTemplateId", "promiseId", "categoryId"):
        return _identifier(value)
    if field == "barcode":
        _require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}", value), "条码须使用数字文本")
        return value
    if field in _TEXT:
        return _text(value)
    if field in ("attributes", "spec"):
        _require(isinstance(value, dict) and 0 < len(value) <= 128, "属性或规格须为非空文本键值对象")
        return {_text(k, 60): _text(v) for k, v in value.items()}
    if field == "regionLimit":
        _require(isinstance(value, list), "限售地区须为不配送地区编号数组")
        ids = {_identifier(x) for x in value}
        _require(len(ids) == len(value), "地区编号重复")
        return ids
    raise ValueError("不识别的变更字段")


def _compare(row, field):
    stage = "restored" if "restored" in row else "observed" if "observed" in row else "preflight"
    _require(row.get("stage", stage) == stage, "指定阶段与回读字段不匹配")
    _require(stage != "restored" or row.get("observed") is not None,
             "恢复核对缺少变更后回读，请先查原单")
    before = _value(field, row["before"])
    target = _value(field, row["desired"])
    changed = before != target
    observed = None if row.get("observed") is None else _value(field, row["observed"]) == target
    restored = None if row.get("restored") is None else _value(field, row["restored"]) == before
    if any(k in row and row[k] is None for k in ("observed", "restored")):
        status = "unknown"
    elif restored is False:
        status = "restore-mismatch"
    elif observed is False:
        status = "observed-mismatch"
    elif not changed:
        status = "unchanged"
    elif stage == "preflight":
        status = "planned"
    elif restored is True:
        status = "restored-match"
    else:
        status = "restore-missing"
    return dict(stage=stage, changed=changed, status=status, observedMatches=observed,
                restoredMatches=restored, nextAction=_NEXT[status])


def run(req):
    """Compare fields locally. Never infer success from a missing value or issue a write."""
    _require(isinstance(req, dict) and set(req) == {"shopId", "venderId", "rows"},
             "需要同一店铺的商家编号、店铺编号和变更行")
    scope = {k: _identifier(req[k]) for k in ("shopId", "venderId")}
    rows = req["rows"]
    _require(isinstance(rows, list) and rows, "变更清单不能为空")
    items, seen, owners = [], set(), {}
    for i, row in enumerate(rows, 1):
        _require(isinstance(row, dict) and _KEYS <= set(row) <= _KEYS | _EXTRA,
                 f"第{i}行缺少目标或出现不支持的字段")
        _require(all(k not in row or _identifier(row[k]) == v for k, v in scope.items()),
                 f"第{i}行与选定店铺不一致")
        pid, sku = _identifier(row["productId"]), _identifier(row["skuId"])
        _require(owners.setdefault(sku, pid) == pid, f"第{i}行规格归属冲突")
        _require(isinstance(row["field"], str))
        field = _ALIASES.get(row["field"], row["field"])
        _require(field in _FIELDS, f"第{i}行变更字段不支持")
        per_sku = field in _SKU_FIELDS
        key = (pid, sku if per_sku else None, field)
        _require(key not in seen, f"第{i}行目标字段重复，请先确认原值")
        seen.add(key)
        try:
            comparison = _compare(row, field)
        except ValueError as exc:
            raise ValueError(f"第{i}行{exc}") from None
        product = _ref("product", scope["shopId"], scope["venderId"], pid)
        items.append(dict(row=i, productRef=product, skuRef=_ref(product, sku), field=field,
                          level="sku" if per_sku else "product", **comparison))
    counts = Counter(x["status"] for x in items)
    unknown = [x["row"] for x in items if x["status"] == "unknown"]
    checked = all(k in ("planned", "unchanged", "restored-match") for k in counts)
    changed = sum(x["changed"] for x in items)
    summary = dict(rows=len(items), changed=changed, planned=counts["planned"],
                   observedMatches=sum(x["changed"] and x["observedMatches"] is True for x in items),
                   restoredMatches=counts["restored-match"], unknown=len(unknown), counts=dict(counts),
                   byStage=dict(Counter(x["stage"] for x in items)),
                   allChangedRowsMatched=checked and changed > 0 and counts["restored-match"] == changed)
    return dict(status="checked" if checked else "partial", complete=checked,
                readOnly=True, writeAllowed=False, submitted=False, rollbackPerformed=False,
                basis="supplied-snapshots", platformVerified=False, recheckFirst=unknown,
                summary=summary, items=items)
