"""Merchant-local content checks. Nothing here can send, publish or file an appeal."""
from __future__ import annotations

import ast
from collections import Counter
import hashlib
import re
import unicodedata

from .mature_runtime import source_path
from .safety import redact


def _ref(scope, kind, identifier):
    key = "\0".join((scope["shopId"], scope["venderId"], kind, identifier))
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def _text(value, limit=160):
    if (not isinstance(value, str) or not value or value.strip() != value
            or not value.isprintable() or len(value) > limit):
        raise ValueError("请使用长度合适、无控制字符的非空商品文本")
    check = unicodedata.normalize("NFKC", value)
    if (redact(check) != check or check[0] in "=+-@" or
            re.search(r"(?i)://|www\.|@|token|password|api[_-]?key|cookie|secret|bearer|"
                      r"buyer|consignee|contact|address|phone|email|credential|authorization|"
                      r"电话|地址|收货人|密码|微信|邮箱|姓名|联系人|(?:\d[ -]*){11}", check)):
        raise ValueError("请移除商品资料中的敏感信息、链接或公式")
    return value


def _spec(values):
    if not isinstance(values, dict) or len(values) > 24 or set(values) & {"品名", "stock", "price", "title"}:
        raise ValueError("规格需要键值对象")
    return {_text(k, 20): _text(v, 60) for k, v in values.items()}


def _products(req, ops):
    products = {}
    for i, row in enumerate(ops.rows(req), 1):
        key = ops.identifier(row, "skuId")
        if key in products:
            raise ValueError("规格编号重复，须核实原表后再处理")
        if "itemNo" in row:
            ops.label(row, "itemNo")
        stock = ops.count(row["stock"]) if row.get("stock") is not None else None
        raw = row.get("price")
        price = str(raw) if raw is not None and ops.number(raw) > 0 else None
        products[key] = dict(row=i, skuRef=_ref(req, "sku", key), spec=_spec(row.get("spec", {})),
                             title=_text(row.get("title")), stock=stock, price=price)
    return products


def _terms():
    # Load only the verified constant. The full material tool imports optional image/network runtimes.
    path, _ = source_path("materials")
    for node in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and
                t.id == "BANNED_SELLING_POINT_TERMS" for t in node.targets):
            terms = ast.literal_eval(node.value)
            if isinstance(terms, set) and terms and all(isinstance(v, str) and v for v in terms):
                return terms
    raise ValueError("当前素材包没有可核对的卖点禁用词表")


def _hits(terms, texts):
    result = set()
    for text in texts:
        compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
        folding = re.sub("折叠|弯折|折弯", "", compact)
        result.update(t for t in terms if t in (folding if t == "折" else compact))
    return sorted(result)


def _conflicts(title, spec):
    title = unicodedata.normalize("NFKC", title).upper()
    colors = set(re.findall(r"([蓝红白绿黑黄紫粉橙棕灰])色", title))
    sizes = set(re.findall(r"(?<![A-Z0-9])((?:X{0,4}[SL]|M|[0-9]{1,3}))\s*码", title))
    color = spec.get("颜色", "").removesuffix("色")
    size = spec.get("尺码", "").upper().removesuffix("码")
    bad = []
    if colors and color in set("蓝红白绿黑黄紫粉橙棕灰") and color not in colors:
        bad.append("颜色")
    if sizes and size and size not in sizes:
        bad.append("尺码")
    return bad


def _rule(req, products):
    rule = {"order": ["颜色", "品名", "尺码"], "min": 16, "max": 30, "separator": " "}
    supplied = req.get("rule", {})
    if not isinstance(supplied, dict) or set(supplied) - set(rule):
        raise ValueError("标题规则字段无效")
    rule.update(supplied)
    fields = {"品名", "颜色", "尺码"}
    for entry in products.values():
        fields.update(entry["spec"])
    order = rule["order"]
    if (not isinstance(order, list) or not all(isinstance(x, str) and x in fields for x in order)
            or "品名" not in order or len(set(order)) != len(order) or len(order) > 25
            or rule["separator"] not in (" ", "", "·", "，", "-")
            or any(type(rule[k]) is not int for k in ("min", "max"))
            or not 16 <= rule["min"] <= rule["max"] <= 30):
        raise ValueError("请核对标题字段顺序、分隔符及 16–30 的加权长度")
    return rule


def _copy(req, products):
    rule = _rule(req, products)
    terms = _terms()
    items = []
    for row, product in zip(req["rows"], products.values()):
        title, spec = product["title"], product["spec"]
        candidate = _text(row.get("candidateTitle", title))
        points = row.get("sellingPoints", [])
        if not isinstance(points, list) or len(points) > 12:
            raise ValueError("卖点须提供词组列表")
        fields = dict(spec)
        for name, suffix in (("颜色", "色"), ("尺码", "码")):
            if name in fields and not fields[name].endswith(suffix):
                fields[name] += suffix
        fields["品名"] = title
        order = rule["order"]
        short = rule["separator"].join(fields[k] for k in order if k in fields and
                                        (k == "品名" or fields[k] not in title))
        long = " ".join([title] + [fields[k] for k in spec if fields[k] not in title])
        han = ("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH")
        length = sum(2 if unicodedata.name(c, "").startswith(han) else 1 for c in short)
        hits = _hits(terms, [title, candidate, short, long] + [_text(v, 60) for v in points])
        conflicts = list(dict.fromkeys(_conflicts(title, spec) + _conflicts(candidate, spec)))
        issues = []
        if hits:
            issues.append("核对禁用词")
        if conflicts:
            issues.append("标题与规格冲突")
        if not rule["min"] <= length <= rule["max"]:
            issues.append("短标题长度")
        if not spec:
            issues.append("缺少规格")
        if row.get("applyId") or row.get("history") == "application" or row.get("writeStatus") not in (None, "none"):
            issues.append("回查原申请")
        if "price" in row and not product["price"]:
            issues.append("核对价格")
        if len(long) > 160:
            issues.append("长标题长度")
        highlights = [title] + [fields[k] for k in spec]
        items.append(dict(row=product["row"], skuRef=product["skuRef"], terms=hits,
                          conflicts=conflicts, issues=issues, weightedLength=length,
                          shortTitle=None if issues else short,
                          longTitle=None if any(x != "短标题长度" for x in issues) else long,
                          skuHighlights=[] if hits or conflicts else highlights,
                          sellingPointCandidates=[] if hits or conflicts else
                          [t for t in dict.fromkeys(title.split()) if 2 <= len(t) <= 8
                           and not any(v in t for v in spec.values()) and t not in ("合成样品", "合成示例")],
                          nextAction=("仅回查原申请，禁止重提" if "回查原申请" in issues else
                                      "先核原资料并修正文案" if issues else "逐款复核事实及共用卖点，不自动发布")))
    same = Counter(unicodedata.normalize("NFKC", v["shortTitle"]).casefold() for v in items if v["shortTitle"])
    for v in items:
        if v["shortTitle"] and same[unicodedata.normalize("NFKC", v["shortTitle"]).casefold()] > 1:
            v["issues"].append("短标题重复")
            v["nextAction"] = "核对不同规格的区别后再拟短标题"
            v["shortTitle"] = None
    return dict(items=items, rule=rule, inspected=len(items), platformChecked=False,
                blockedTermCount=sum(bool(v["terms"]) for v in items),
                conflictCount=sum(bool(v["conflicts"]) for v in items),
                needsReview=sum(bool(v["issues"]) for v in items))


def _qa(req, products):
    recommended = []
    for source, p in zip(req["rows"], products.values()):
        if (p["stock"] and p["price"] and p["spec"] and source.get("writeStatus") == "none"
                and source.get("history") in ("clear", "existing") and not source.get("applyId")
                and not (source.get("history") == "clear" and source.get("productId"))
                and source.get("enabled", True) is True and not _conflicts(p["title"], p["spec"])):
            recommended.append(p["row"])
    eligible = set(recommended)
    queries = req.get("queries")
    if queries is None:
        queries = [{"skuId": key} for key in products]
    elif not isinstance(queries, list) or not queries or len(queries) > 100:
        raise ValueError("请提供有效的本地查询列表")
    answers = []
    for q in queries:
        if not isinstance(q, dict) or set(q) - {"skuId", "itemNo", "spec", "field"}:
            raise ValueError("只按 SKU、货号和规格查本表")
        target = _text(q["skuId"], 32) if "skuId" in q else None
        item = _text(q["itemNo"], 64) if "itemNo" in q else None
        spec = _spec(q.get("spec", {}))
        field = _text(q.get("field", "stock"), 20)
        if not (target or item or spec):
            raise ValueError("请指定 SKU、货号或非空规格条件")
        if target:
            pool = [products[target]] if target in products else []
        else:
            pool = products.values()
        matches = [p for p in pool if (not item or req["rows"][p["row"]-1].get("itemNo") == item)
                   and all(p["spec"].get(k) == v for k, v in spec.items())]
        value = None
        status = "not-found" if not matches else "ambiguous"
        if len(matches) == 1:
            p = matches[0]
            value = p.get(field) if field in ("stock", "price", "title") else p["spec"].get(field)
            status = "known" if value is not None else "unknown"
        answers.append(dict(field=field, status=status, rows=[p["row"] for p in matches], value=value,
                            recommendedRows=[p["row"] for p in matches if p["row"] in eligible]))
    return dict(answers=answers, recommendedRows=recommended, inspected=len(products),
                basis="仅按输入快照筛选，实时库存、在架状态及买家可售性须另核",
                needsReview=sum(v["status"] != "known" for v in answers))


def _desk(req, ops):
    queue = ops.reviews(req)
    lines = {v["reviewId"]: i for i, v in enumerate(req["rows"], 1)}
    tasks = []
    for item in queue["items"]:
        key = item["reviewId"]
        draft = None
        if item["replyAction"] == "draft-only":
            draft = ("谢谢您的反馈。方便说明具体遇到的问题吗？我们会核实后给出处理建议。"
                     if item["rating"] != "好评" else "感谢您的反馈。如有新的使用问题，欢迎说明情况，我们会协助核实。")
        tasks.append(dict(row=lines[key], taskRef=_ref(req, "review", key),
                          skuRef=_ref(req, "sku", item["skuId"]), rating=item["rating"],
                          flags=item["flags"], appealAction=item["appealAction"],
                          replyAction=item["replyAction"], replyDraft=draft))
    return dict(items=tasks, inspected=queue["inspected"], appealAllowed=False,
                counts=dict(Counter(row["rating"] for row in req["rows"])),
                draftCount=sum(bool(t["replyDraft"]) for t in tasks),
                trackedAppeals=sum(t["appealAction"] == "track-original" for t in tasks))


def run(action, req, client=None):
    """Only process the supplied one-shop data, never access the caller's client."""
    if action not in ("copy-check", "catalog-qa", "review-desk"):
        raise ValueError("仅支持文案、商品问答和评价待办")
    source_path("diagnosis")
    from mature.diagnosis.scripts import pop_operations as ops
    scope = ops.scope(req)
    if not isinstance(req.get("rows"), list) or not 1 <= len(req["rows"]) <= 5000:
        raise ValueError("需要 1–5000 行单店资料")
    if action == "review-desk":
        result = _desk(req, ops)
    else:
        products = _products(req, ops)
        result = _copy(req, products) if action == "copy-check" else _qa(req, products)
    return dict(result, status="review" if result.get("needsReview") else "ok",
                action=action, shopRef=_ref(scope, "scope", "shop"), readOnly=True,
                writeAllowed=False, sent=False, platformWrites=0)
