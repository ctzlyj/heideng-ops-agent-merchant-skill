"""Bounded official POP catalog, diagnosis and application reads. No raw receipts in output."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import re
import unicodedata
from urllib.parse import urlsplit

from .pop_copy_pairing import sku_rows
from .safety import SafetyError
from .verification import business_payload, pagination_total


BASE = "/rest/sp-product/v0/"
STATUS = "jdo-product-status"
PRICE = "jdo-product-price"
FACTORS = frozenset("""
    imgMktAreaRatio hasNotMustAttr hasMainVideo isImgWhite hasShortTitle hasTransImg
    hasSellPointImg hasSceneImg hasElectronicManual sellPointNum hasLongImage
    squareMainImageQuality longMainImageQuality cateAuditQuality attrAuditQuality
""".split())


def _id(value):
    if type(value) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)) or int(value) >= 2**63:
        raise ValueError("需要有效的平台编号")
    return str(value)


def _ids(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 10:
        raise ValueError("请限定 1–10 个对象")
    ids = [_id(v) for v in values]
    if len(set(ids)) != len(ids):
        raise ValueError("清单含重复编号")
    return ids


def _hash(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(raw.encode("utf8")).hexdigest()[:16]


def _score(value, ceiling):
    if type(value) in (str, float, int) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?", str(value)):
        n = float(value)
        if math.isfinite(n) and 1 <= n <= ceiling:
            return int(n) if n.is_integer() else n
    return None


def _dict(x):
    return x if isinstance(x, dict) else {}


def _image_ref(value):
    """Match source paths, never pixel similarity. Do not fetch any URL."""
    if not isinstance(value, str) or not value.strip() or "\\" in value or re.search(r"[\x00-\x1f]", value):
        return None
    try:
        parsed = urlsplit(value.strip())
    except ValueError:
        return None
    if parsed.scheme and (parsed.scheme not in ("http", "https") or not parsed.netloc):
        return None
    host = (parsed.hostname or "").casefold()
    if parsed.netloc and (parsed.netloc.casefold() != host or not re.fullmatch(
            r"(?:[a-z0-9-]+\.)*(?:360buyimg|jdimg|jd)\.com", host)):
        return None
    path = parsed.path.lstrip("/")
    if not path or path.endswith("/") or {"", ".", ".."}.intersection(path.split("/")):
        return None
    # JD renditions use different CDN shards and size prefixes for the same jfs key.
    if "/jfs/" in path:
        path = "jfs/" + path.split("/jfs/", 1)[1]
    if path.startswith("jfs/"):
        return _hash(path)
    if not host and "/" not in path and "." not in path:
        return None
    return _hash([host, path])


def _payload(raw):
    try:
        return business_payload(raw), pagination_total(raw)
    except SafetyError:
        raise ValueError("接口响应无效") from None


class _Reads:
    def __init__(self, req, client):
        self.expected = {k: _id(req.get(k)) for k in ("shopId", "venderId")}
        self.client = client
        self.gaps = []
        self.count = 0

    def check(self, row):
        if not isinstance(row, dict) or any(k in row and str(row[k]) != v for k, v in self.expected.items()):
            raise ValueError("读取对象与预期店铺不符")
        return row

    def get(self, skill, route, **params):
        if self.count >= 40:
            raise ValueError("超过本次取数上限")
        self.count += 1
        raw = self.check(self.client.get(skill, BASE + route, params))
        if raw.get("success") is not True or raw.get("error") or raw.get("errorList"):
            raise ValueError("接口未返回成功回执")
        return raw

    def detail(self, skill, route, **params):
        obj, _ = _payload(self.get(skill, route, **params))
        return self.check(obj)

    def pages(self, label, route, key, *, skill=PRICE, sample=None, **params):
        rows, seen, total = [], set(), None
        size = sample or 100
        try:
            for page in range(1, 11):
                raw = self.get(skill, route, page=page, pageSize=size, **params)
                batch, count = _payload(raw)
                meta = _dict(raw.get("paginationData"))
                if "data" not in raw:
                    batch = None
                if count is None or (page > 1 and total != count) or str(meta.get("currentPage", page)) != str(page):
                    raise ValueError
                total = count
                if total == 0 and batch is None:
                    batch = []
                if not isinstance(batch, list) or len(batch) > size or len(rows) + len(batch) > count:
                    raise ValueError
                ids = {_id(self.check(row).get(key)) for row in batch}
                if len(ids) != len(batch) or ids & seen:
                    raise ValueError
                seen.update(ids)
                rows.extend(batch)
                if len(rows) == count:
                    if meta.get("hasNextPage") is True:
                        raise ValueError
                    return rows, total
                if len(batch) < size or meta.get("hasNextPage") is False:
                    raise ValueError
                if sample:
                    return rows, total
        except ValueError:
            pass
        self.gaps.append(label + ":pagination-or-read")
        return rows, total


def _active(reader, pid, label):
    rows, total = reader.pages(label, "skus", "skuId", skill=STATUS, productIdList=[pid],
                               skuStatusList=[103], scopeSet=["productId", "skuId", "status", "saleAttrs", "logo"])
    if any(str(x.get("productId")) != pid or str(x.get("skuStatus", x.get("status"))) != "103" for x in rows):
        reader.gaps.append(label + ":sku-scope")
        return [], total
    return rows, total


def _tokens(text):
    text = unicodedata.normalize("NFKC", text).upper()
    return {"color": set(re.findall("[红蓝黄绿白黑紫灰粉橙棕]色", text)),
            "size": set(re.findall(r"(?<![A-Z0-9])(?:X{0,4}[SL]|M)(?=码|$|[^A-Z0-9])", text))}


def _spec(row, title):
    attrs = row.get("saleAttributeDTOList") or row.get("saleAttrs") or []
    labels = []
    if isinstance(attrs, list):
        for a in attrs:
            a = _dict(a)
            val = a.get("attrbuteValueAlias") or a.get("attributeValueAlias") or a.get("attrValueAlias")
            labels.extend(v for v in (val if isinstance(val, list) else [val]) if isinstance(v, str) and v.strip())
    title_terms, terms = _tokens(title), _tokens(" ".join(labels))
    comparable = [k for k in terms if terms[k] and title_terms[k]]
    return {"sku": _hash(_id(row["skuId"])), "spec": _hash(attrs) if attrs else None,
            "skuImage": _image_ref(row.get("skuImage")),
            "compared": comparable, "conflicts": [k for k in comparable if terms[k].isdisjoint(title_terms[k])]}


def _groups(reader, data, label):
    groups = _dict(data.get("material")).get("mainImages")
    if not isinstance(groups, list) or not groups:
        reader.gaps.append(label + ":missing-main-images")
        return []
    result, seen = [], set()
    for g in groups:
        group, pics = _dict(g).get("uuid"), _dict(g).get("imageInfoList")
        if not group or str(group) in seen or not isinstance(pics, list) or not pics:
            reader.gaps.append(label + ":gallery")
            continue
        seen.add(str(group))
        slots = {str(_dict(x).get("orderSort")): _image_ref(_dict(x).get("imgUrl")) for x in pics}
        if set(slots) != {str(n + 1) for n in range(len(pics))} or not all(slots.values()):
            reader.gaps.append(label + ":slots")
            continue
        result.append({"group": _hash(str(group)), "slotCount": len(slots), "first": slots["1"]})
    return result


def _catalog(reader, pids, limit):
    available = None
    if not pids:
        batch, available = reader.pages("products", "products", "productId", skill=STATUS, sample=limit,
                                        scopeSet=["productId", "productStatus"], productStatusList=[103])
        pids = [str(r["productId"]) for r in batch if str(r.get("productStatus")) == "103"]
        if len(pids) != len(batch):
            reader.gaps.append("products:status")
    products, seen = [], set()
    titles, images = defaultdict(set), defaultdict(set)
    for j, pid in enumerate(pids, 1):
        label = f"P{j}"
        item = {"item": label, "product": _hash(pid)}
        products.append(item)
        title, detail_ids = "", None
        try:
            data = reader.detail(STATUS, "products/{productId}", productId=pid, scene="pop")
            info = reader.check(data.get("productInfo"))
            if _id(info.get("productId")) != pid:
                raise ValueError
            name = info.get("productName") or _dict(info.get("productTitle")).get("title")
            if isinstance(name, str) and name.strip():
                title = name.strip()
                item["title"] = _hash("".join(unicodedata.normalize("NFKC", title).casefold().split()))
                titles[item["title"]].add(label)
            else:
                reader.gaps.append(label + ":title")
            for key, field, part in (("category", "categoryDetail", "lastCategoryId"), ("brand", "brandInfo", "brandId")):
                value = _dict(info.get(field)).get(part)
                item[key] = _hash(str(value)) if value is not None else None
                if value is None:
                    reader.gaps.append(label + ":" + key)
            item["groups"] = _groups(reader, data, label)
            grouped = defaultdict(list)
            for group in item["groups"]:
                images[group["first"]].add(label)
                grouped[group["first"]].append(group["group"])
            item["uniqueFirstImages"] = len(grouped)
            item["sharedFirstGroups"] = [g for g in grouped.values() if len(g) > 1]
            if not isinstance(data.get("skuList"), list):
                raise ValueError
            for entry in data["skuList"]:
                reader.check(entry)
            detail_ids = set(sku_rows(data, pid))
            item["detailSkus"] = len(detail_ids)
        except ValueError:
            reader.gaps.append(label + ":detail")
        rows, total = _active(reader, pid, label)
        ids = {str(row["skuId"]) for row in rows}
        if seen & ids or (detail_ids is not None and not ids <= detail_ids):
            reader.gaps.append(label + ":sku-mismatch")
            rows = []
        seen.update(ids)
        item.update(activeTotal=total, active=[_spec(row, title) for row in rows])
        if any(not row["spec"] or not row["skuImage"] for row in item["active"]):
            reader.gaps.append(label + ":missing-spec-or-image")
    matches = [dict(first=first, products=sorted(group)) for first, group in images.items() if len(group) > 1]
    candidates = {tuple(sorted(group & listed)) for group in titles.values() for listed in images.values()
                  if len(group & listed) > 1}
    return {"products": products, "onSaleProductTotal": available, "crossProductFirstImages": matches,
            "listingCandidates": [list(group) for group in sorted(candidates)], "matchBasis": "source-reference",
            "sameTitle": [sorted(g) for g in titles.values() if len(g) > 1],
            "sameFirstImageRef": [sorted(g) for g in images.values() if len(g) > 1]}


def _health(reader, rows, label):
    results = []
    for row in rows:
        sid, pid = str(row["skuId"]), str(row.get("productId", ""))
        score = _score(row.get("healthScore"), 100)
        if (not re.fullmatch("[1-9][0-9]{0,18}", pid) or score is None or str(row.get("healthScoreId", sid)) != sid
                or (label == "health" and score == 100)):
            reader.gaps.append(label + ":invalid-score")
            continue
        results.append({"sku": _hash(sid), "product": _hash(pid), "score": score})
    results.sort(key=lambda v: v["score"])
    if results and (results[0]["score"] < 100 or label in FACTORS):
        entry = results[0]
        sid = next(str(r["skuId"]) for r in rows if _hash(str(r["skuId"])) == entry["sku"])
        try:
            detail = reader.detail(PRICE, "health-infos/{healthInfoId}", healthInfoId=sid)
            issues = detail.get("improvementList")
            if (str(detail.get("skuId")) != sid or str(detail.get("healthScoreId", sid)) != sid
                    or _hash(str(detail.get("productId"))) != entry["product"]
                    or _score(detail.get("healthScore"), 100) != entry["score"] or not isinstance(issues, list) or not issues):
                raise ValueError
            codes = [_dict(_dict(x).get("improvementDetail")).get("troubleCode") for x in issues]
            entry["factors"] = [v if isinstance(v, str) and v in FACTORS else "other" for v in codes]
            if label in FACTORS and label not in codes:
                reader.gaps.append(label + ":factor-unconfirmed")
        except ValueError:
            reader.gaps.append(label + ":health-detail")
    return results


def _quality(reader, pids, limit):
    out, parents = {}, {}
    if not pids:
        for name, path, key, skill in (("violations", "violating-products", "productId", "jdo-api-830"),
                                       ("penalties", "penalty-infos", "penaltyId", PRICE)):
            rows, total = reader.pages(name, path, key, sample=limit, skill=skill)
            out[name] = {"total": total, "sample": [_hash(str(x[key])) for x in rows]}
            if name == "penalties":
                known = ("类目错挂", "属性不一致", "违规蹭词", "重复铺货")
                out[name]["issues"] = [[k for k in known if k in str(x.get("illegalReason", ""))] for x in rows]
                if any(not x.get("illegalReason") for x in rows):
                    reader.gaps.append("penalties:reason-missing")
        for k in ("cateAuditQuality", "attrAuditQuality"):
            rows, total = reader.pages(k, "health-infos", "skuId", sample=limit, detectFactor=k)
            out[k] = {"total": total, "sample": _health(reader, rows, k)}
        rows, total = reader.pages("health", "health-infos", "skuId", sample=limit, scoreStart=1, scoreEnd=99)
        out["lowScore"] = {"total": total, "sample": _health(reader, rows, "health")}
        stars, total = reader.pages("stars", "price-stars", "skuId", sample=limit)
        targets = {str(x["skuId"]): _score(x.get("priceStar"), 5) for x in stars}
        parents = {str(x["skuId"]): str(x["spuId"]) for x in stars if x.get("spuId") is not None}
        out["ratedTotal"] = total
    else:
        targets = {}
        out["selected"] = []
        for j, pid in enumerate(pids, 1):
            label = f"P{j}"
            active, total = _active(reader, pid, label)
            selected = {str(r["skuId"]) for r in active}
            if selected & targets.keys():
                reader.gaps.append(label + ":duplicate-sku")
                continue
            parents.update(dict.fromkeys(selected, pid))
            rows, count = reader.pages(label, "health-infos", "skuId", productId=pid)
            matched = [r for r in rows if str(r.get("productId")) == pid and str(r["skuId"]) in selected]
            if len(matched) != len(selected) or any(str(r.get("productId")) != pid for r in rows):
                reader.gaps.append(label + ":health-scope")
            out["selected"].append({"product": _hash(pid), "activeTotal": total, "healthTotal": count,
                                    "health": _health(reader, matched, label)})
            targets.update(dict.fromkeys(sorted(selected)))
    expected = list(targets)
    out["stars"] = []
    for off in range(0, len(expected), 200):
        batch = expected[off:off+200]
        rows, _ = reader.pages("stars", "price-stars", "skuId", skuIdList=",".join(batch))
        observed = {str(r["skuId"]): _score(r.get("priceStar"), 5) for r in rows
                    if "spuId" not in r or str(r["skuId"]) not in parents
                    or str(r["spuId"]) == parents[str(r["skuId"])]}
        if set(observed) != set(batch):
            reader.gaps.append("stars:coverage")
        for sid in batch:
            value = observed.get(sid)
            if value is None or (not pids and value != targets[sid]):
                reader.gaps.append("stars:unknown-or-changed")
                value = None
            out["stars"].append({"sku": _hash(sid), "star": value})
    return out


def _applications(reader, aids, pids):
    if pids and len(aids) != len(pids):
        raise ValueError("商品与申请须按顺序一一对应")
    items = []
    for index, aid in enumerate(aids):
        item = {"application": _hash(aid), "matched": False}
        items.append(item)
        try:
            data = reader.detail("jdo-product-update", "product-apply/{applyId}", applyId=aid, scene="pop")
            info = reader.check(data.get("applyInfo"))
            pid = _id(reader.check(data.get("productInfo")).get("productId"))
            if _id(info.get("applyId")) != aid or (pids and pids[index] != pid):
                raise ValueError
            if not isinstance(data.get("skuList"), list):
                raise ValueError
            for row in data["skuList"]:
                reader.check(row)
            skus = sku_rows(data, pid)
            code = str(info.get("draftComputeStatus"))
            stage = {"1": "submitted", "2": "audit-passed", "3": "rejected"}.get(code, "unknown")
            item.update(matched=True, product=_hash(pid), skuCount=len(skus), stage=stage)
            if stage == "unknown":
                reader.gaps.append(f"A{index+1}:unknown-stage")
        except ValueError:
            reader.gaps.append(f"A{index+1}:application")
    return {"applications": items}


def run(action, req, client):
    """Use a pre-verified, profile-bound client. The caller owns the final shop recheck."""
    reader = _Reads(req, client)
    limit = req.get("limit", 2)
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("抽样数须为 1 至 10 的整数")
    pids = _ids(req["productIds"]) if "productIds" in req else []
    if action == "applications":
        result = _applications(reader, _ids(req.get("applyIds")), pids)
    elif action == "catalog":
        result = _catalog(reader, pids, limit)
    elif action == "quality":
        result = _quality(reader, pids, limit)
    else:
        raise ValueError("未知商品读取动作")
    empty = (action == "catalog" and not result["products"]) or (action == "quality" and
             not result["stars"] and not (result.get("lowScore") or {}).get("sample") and
             not any(_dict(result.get(k)).get("total") for k in
                     ("violations", "penalties", "cateAuditQuality", "attrAuditQuality")))
    status = "partial" if reader.gaps else "empty" if empty else "checked"
    return dict(result, status=status, gaps=list(dict.fromkeys(reader.gaps)),
                complete=status == "checked", observedAt=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                readOnly=True, writeAllowed=False, requests=reader.count)
