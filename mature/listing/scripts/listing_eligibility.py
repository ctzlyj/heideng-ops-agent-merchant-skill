"""Read the current POP shop's publishing categories and brand choices. No platform writes."""
import json
import time
import unicodedata


SKILL = "jdo-product-publish"
CATEGORIES = "/rest/sp-seller/v0/vender-categories"
BRANDS = "/rest/sp-seller/v0/vender-brands"
SCHEMAS = "/rest/sp-product/v0/product-schemas"
PAGE_SIZE = 20


class EvidenceError(ValueError):
    def __init__(self, message, *, status="lookup-unverified", codes=()):
        super().__init__(message)
        self.status = status
        self.codes = [str(code) for code in codes or () if str(code).isascii() and str(code).isdigit()]


def _number(value, *, zero=False):
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdigit():
        raise EvidenceError("官方编号、层级或记录数缺少有效数值。")
    number = int(value)
    if number < (0 if zero else 1):
        raise EvidenceError("官方编号、层级或记录数无效。")
    return number


def _name(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split()) if isinstance(value, str) else ""


class _Reads:
    def __init__(self, get, max_reads=256, seconds=90):
        self.get = get
        self.counts = {}
        self.max_reads = max_reads
        self.deadline = time.monotonic() + seconds
        self.stage = None
        self.exact = {}
        self.batch_cache = None

    def read(self, path, params, operation):
        self.stage = operation
        if self.batch_cache is None:
            return self._fetch(path, params, operation)
        key = (path, json.dumps(params, sort_keys=True))
        if key not in self.batch_cache:
            try:
                self.batch_cache[key] = self._fetch(path, params, operation)
            except EvidenceError as exc:
                self.batch_cache[key] = exc
        value = self.batch_cache[key]
        if isinstance(value, EvidenceError):
            raise EvidenceError(str(value), codes=value.codes)
        return value

    def _fetch(self, path, params, operation):
        if sum(self.counts.values()) >= self.max_reads or time.monotonic() >= self.deadline:
            raise EvidenceError("本次只读查询预算已用完。可沿原商品按已知类目编号或品牌名缩小范围继续查。")
        self.counts[operation] = self.counts.get(operation, 0) + 1
        try:
            reply = self.get(SKILL, path, params)
        except (OSError, RuntimeError, ValueError) as exc:
            raise EvidenceError("京麦只读调用未取得可核验回执。", codes=getattr(exc, "platform_codes", ())) from exc
        if not isinstance(reply, dict) or reply.get("success") is not True or reply.get("errorList") or reply.get("ok") is False:
            errors = reply.get("errorList") if isinstance(reply, dict) else None
            codes = [r.get("code", r.get("errorCode")) for r in errors if isinstance(r, dict)] if isinstance(errors, list) else []
            raise EvidenceError("京麦未返回成功的业务回执。", codes=codes)
        return reply


def _rows(reply):
    rows = reply.get("data")
    meta = reply.get("paginationData")
    # The production brand directory omits data only for a proved empty page.
    if ("data" not in reply and reply.get("success") is True and isinstance(meta,dict)
            and str(meta.get("totalItems")) == "0" and str(meta.get("totalPages")) == "0"
            and str(meta.get("currentPage")) == "1"):
        rows = []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise EvidenceError("京麦列表回执的结构不完整。")
    if reply.get("partial") or reply.get("truncated"):
        raise EvidenceError("京麦明确标记此次查询未完整返回。")
    return rows


def _tree_rows(reads, category_id, scene):
    operation = {1:"categoryChecks", 2:"categoryChildren", 3:"categories"}[scene]
    ids = category_id if isinstance(category_id, list) else [category_id]
    reply = reads.read(CATEGORIES, {"sceneType":scene, "categoryIdList":ids}, operation)
    rows = reply.get("data")
    if not isinstance(rows, list):
        raise EvidenceError("经营类目树尚未取全。")
    meta = reply.get("paginationData")
    if meta is not None and (not isinstance(meta, dict) or
            _number(meta.get("totalItems"), zero=True) != len(rows)):
        raise EvidenceError("经营类目树尚未取全。")
    for part in (reply, meta or {}):
        if (any(part.get(k) for k in ("partial","truncated","hasMore","hasNext","hasNextPage"))
                or part.get("complete", True) is not True
                or any(_number(part[k]) != 1 for k in ("pageNum","currentPage","page") if k in part)
                or ("totalPages" in part and _number(part["totalPages"], zero=True) > 1)
                or ("totalItems" in part and _number(part["totalItems"], zero=True) != len(rows))):
            raise EvidenceError("经营类目树尚未取全。")
    return rows


def _category_nodes(rows):
    index = {}
    stack = [(row, None, False) for row in reversed(rows)]
    while stack:
        row, parent, nested = stack.pop()
        if not isinstance(row, dict):
            raise EvidenceError("经营类目行未提供节点资料。")
        cid = _number(row.get("categoryId"))
        if (cid in index or not _name(row.get("categoryName")) or type(row.get("leafFlag")) is not bool or
                row["leafFlag"] and type(row.get("selectableFlag")) is not bool):
            raise EvidenceError("经营类目行缺少明确的名称、末级或可选标志，或编号重复。")
        item = {"categoryId":cid, "categoryName":row["categoryName"], "categoryLevel":_number(row.get("categoryLevel")),
                "leafFlag":row["leafFlag"], "selectableFlag":row.get("selectableFlag") is True}
        if row.get("parentCategoryId") is not None:
            item["parentCategoryId"] = _number(row["parentCategoryId"], zero=True)
        # The native subtree can use 0 for an omitted parent below level two.
        # Only an explicit nesting edge with consecutive levels can restore it.
        if parent and nested and not item.get("parentCategoryId"):
            item["parentCategoryId"] = parent["categoryId"]
        if parent and (item.get("parentCategoryId") != parent["categoryId"] or
                       item["categoryLevel"] != parent["categoryLevel"] + 1):
            raise EvidenceError("下级类目与返回的父级关系不符。")
        if "children" in row and "subCategories" in row and row["subCategories"] is not None and row["children"] != row["subCategories"]:
            raise EvidenceError("同一类目的两份子节点记录不一致。")
        if "children" in row or row.get("subCategories") is not None:
            children = row.get("children", row.get("subCategories"))
            if not isinstance(children, list) or item["leafFlag"] and children:
                raise EvidenceError("类目树的子节点格式不完整。")
            stack.extend((child, item, "children" not in row) for child in reversed(children))
        index[cid] = item
    for item in index.values():
        parent = index.get(item.get("parentCategoryId"))
        if parent and (parent["leafFlag"] or parent["categoryLevel"] + 1 != item["categoryLevel"]):
            raise EvidenceError("类目树中已有的父级与子级矛盾。")
    return index


def _category_rows(reads, category_id=0):
    return _category_nodes(_tree_rows(reads, category_id, 3))


def _tree(reads, wanted_id):
    if wanted_id is not None:
        reads.stage = "categoryChecks"
        if wanted_id not in reads.exact:
            index = _category_nodes(_tree_rows(reads, wanted_id, 1))
        else:
            index = reads.exact[wanted_id]
            if isinstance(index, EvidenceError):
                raise EvidenceError(str(index), codes=index.codes)
        if wanted_id not in index:
            raise EvidenceError("按实际类目编号核验未返回该节点，不能认定未授权。")
        return index
    index = _category_rows(reads)
    expanded = set()
    while True:
        if wanted_id in index and index[wanted_id]["leafFlag"]:
            return index
        parents = {node.get("parentCategoryId") for node in index.values()}
        pending = [cid for cid, node in index.items() if not node["leafFlag"] and cid not in parents and cid not in expanded]
        if not pending:
            return index
        for cid in pending:
            rows = _tree_rows(reads, cid, 2)
            if rows and not isinstance(rows[0], dict):
                # Some host contracts only return child IDs for scene 2.
                if any(isinstance(r, dict) for r in rows):
                    raise EvidenceError("下级类目混合了编号和不完整记录。")
                children = {}
                for value in rows:
                    child = _number(value)
                    if child == cid or child in children:
                        raise EvidenceError("下级类目存在重复或循环。")
                    record = _category_rows(reads, child).get(child)
                    if not record:
                        raise EvidenceError("返回了下级编号，但未能核实该节点。")
                    children[child] = record
            else:
                children = _category_nodes(rows)
            for child, node in children.items():
                parent = node.get("parentCategoryId")
                if parent != cid and parent not in children:
                    raise EvidenceError("返回的下级类目不属于本次查询的父级。")
                if node["categoryLevel"] != (children.get(parent) or index[parent])["categoryLevel"] + 1:
                    raise EvidenceError("返回的类目层级不连贯。")
                if child in index and index[child] != node:
                    raise EvidenceError("同一类目在查找过程中发生变化。")
                index[child] = node
            expanded.add(cid)


def _with_path(node, index):
    path = [node]
    current = node
    while current["categoryLevel"] > 1:
        parent = index.get(current.get("parentCategoryId"))
        if not parent or parent["categoryLevel"] + 1 != current["categoryLevel"]:
            break
        path.append(parent)
        current = parent
    return {**node, "path":[{"categoryId":r["categoryId"], "categoryName":r["categoryName"]} for r in reversed(path)],
            "pathComplete":current["categoryLevel"] == 1}


def _select_category(index, terms, category_id):
    if category_id is not None and category_id in index:
        node = index[category_id]
        if node["leafFlag"] and not node["selectableFlag"]:
            return {"status":"category-not-selectable", "selected":None, "complete":True,
                    "authorizedLeafCount":0, "candidateCount":0, "candidates":[], "moreCandidates":False}
        if not node["leafFlag"]:
            return {"status":"category-not-leaf", "selected":None, "complete":False,
                    "authorizedLeafCount":0, "candidateCount":0, "candidates":[], "moreCandidates":False}
    leaves = [_with_path(r,index) for r in index.values() if r["leafFlag"] and r["selectableFlag"]]
    keywords = {_name(term) for term in terms if _name(term)}
    selected = None
    if category_id is not None:
        candidates = [r for r in leaves if category_id in {node["categoryId"] for node in r["path"]}]
        if len(candidates) == 1 and candidates[0]["categoryId"] == category_id:
            selected = candidates[0]
    else:
        candidates = [r for r in leaves if not keywords or
                      any(k in _name(node["categoryName"]) for node in r["path"] for k in keywords)]
        if len(candidates) == 1 and _name(candidates[0]["categoryName"]) in keywords:
            selected = candidates[0]
    status = "authorized-leaf" if selected else "category-candidates" if candidates else "no-matching-authorized-leaf"
    return {"status":status, "selected":selected, "authorizedLeafCount":len(leaves), "complete":True,
            "candidateCount":len(candidates), "candidates":candidates[:20], "moreCandidates":len(candidates) > 20}


def _children(reads, parent, terms):
    """Expand this branch only; never silently choose the first leaf or a fuzzy hit."""
    cid = parent["categoryId"]
    rows = _tree_rows(reads, cid, 2)
    if rows and all(not isinstance(row, dict) for row in rows):
        ids = [_number(item) for item in rows]
        if len(ids) != len(set(ids)) or len(ids) > PAGE_SIZE:
            raise EvidenceError("子类目编号重复或需要分批核对。")
        rows = _tree_rows(reads, ids, 1)
        if set(_category_nodes(rows)) != set(ids):
            raise EvidenceError("子类目编号核对不完整。")
    branch = _category_nodes(rows)
    if cid in branch:
        if any(branch[cid].get(k) != parent.get(k) for k in ("categoryName","categoryLevel","leafFlag")):
            raise EvidenceError("两次回读的父类目不一致。")
    branch[cid] = parent
    candidates = []
    for node in branch.values():
        if node["categoryId"] == cid:
            continue
        cursor = node
        while cursor["categoryId"] != cid:
            owner = branch.get(cursor.get("parentCategoryId"))
            if not owner or owner["leafFlag"] or owner["categoryLevel"]+1 != cursor["categoryLevel"]:
                raise EvidenceError("子类目与当前父级不符。")
            cursor = owner
        if node["leafFlag"] and node["selectableFlag"]:
            candidates.append(_with_path(node, branch))
    wanted = {_name(term) for term in terms}
    matches = []
    for item in candidates:
        label = _name(item["categoryName"])
        if wanted.intersection({label, *(part.strip() for part in label.split("/") if len(part.strip())>=2)}):
            matches.append(item)
    # A nested branch that was not expanded may hide a second match.
    parents = {n.get("parentCategoryId") for n in branch.values()}
    complete = bool(candidates) and all(n["leafFlag"] or n["categoryId"] in parents for n in branch.values())
    selected = matches[0] if len(matches)==1 and complete and len(wanted)==1 else None
    return branch, {"status":"authorized-leaf" if selected else "category-candidates",
        "selected":selected,"complete":complete,"sourceParentId":cid,
        "authorizedLeafCount":len(candidates),"candidateCount":len(candidates),
        "candidates":candidates[:20],"moreCandidates":len(candidates)>20}


def _third(reads, index, leaf):
    node = leaf
    while node["categoryLevel"] > 3:
        parent = _number(node.get("parentCategoryId"))
        if node["categoryLevel"] == 4 and parent not in index:
            # A root response can consist solely of leaves. The direct parent of a fourth-level leaf is level 3.
            return parent
        ancestor = index.get(parent)
        if not ancestor:
            ancestor = _tree(reads, parent).get(parent)
        if not ancestor or ancestor["categoryLevel"] != node["categoryLevel"] - 1:
            raise EvidenceError("缺少可核验的父级关系，尚未定位查品牌所需的三级类目。")
        node = ancestor
    if node["categoryLevel"] != 3:
        raise EvidenceError("当前类目无法提供查品牌所需的三级类目。")
    return node["categoryId"]


def _brand_rows(reads, third, query_type, name=None, wanted_id=None, *, probe_only=False, filter_by_name=True):
    public_fields = ("brandName", "brandZhName", "brandEnName", "authStatus")
    items, by_id = [], {}
    total = pages = None
    prefix = 0
    seen_rows = 0
    page = 1
    while page <= 1000:
        params = {"categoryId":third, "queryType":query_type, "page":page, "pageSize":PAGE_SIZE}
        if name and filter_by_name:
            params["brandName"] = name[:10]
        operation = "authorizedBrandPages" if query_type == 1 else "selectableBrandPages"
        reply = reads.read(BRANDS, params, operation)
        rows = _rows(reply)
        meta = reply.get("paginationData")
        # Some POP catalogues prepend a single synthetic no-brand choice.
        # It is not a page item; never make this exception in the authorization list.
        extra = (isinstance(meta,dict) and page == 1 and query_type == 2 and
                 str(meta.get("pageSize")) == str(PAGE_SIZE) and len(rows) == PAGE_SIZE+1 and
                 str(rows[0].get("brandId")) == "-1" and _name(rows[0].get("brandName")) == "无品牌")
        if not isinstance(meta, dict) or len(rows) > PAGE_SIZE + int(extra):
            raise EvidenceError("品牌列表缺少分页证据。")
        current = _number(meta.get("totalItems"), zero=True)
        if ((total is not None and current != total) or
                any(_number(meta[k]) != page for k in ("page", "currentPage", "pageNum") if k in meta)):
            raise EvidenceError("品牌分页的总数或页码发生变化。")
        total = current
        for part in (meta, reply):
            if (part.get("partial") or part.get("truncated") or part.get("complete", True) is not True
                    or any(_number(part[k]) != page for k in ("page", "currentPage", "pageNum") if k in part)
                    or "totalItems" in part and _number(part["totalItems"],zero=True) != total):
                raise EvidenceError("品牌分页不完整或分页信息冲突。")
            if "totalPages" in part:
                count = _number(part["totalPages"],zero=True)
                if pages is not None and pages != count:
                    raise EvidenceError("品牌分页的总页数发生变化。")
                pages = count
        page_ids = set()
        for row in rows:
            bid = -1 if str(row.get("brandId")) == "-1" else _number(row.get("brandId"))
            if any(k in row and row[k] is not None and not isinstance(row[k], str)
                   for k in ("brandName","brandZhName","brandEnName")):
                raise EvidenceError("品牌名称的回执格式不完整。")
            if name and not _names(row):
                raise EvidenceError("品牌行缺少可核验的名称。")
            if bid in page_ids or (query_type == 1 and "authStatus" in row and str(row["authStatus"]) != "2"):
                raise EvidenceError("品牌分页出现重复编号或授权状态冲突。")
            page_ids.add(bid)
            record = {"brandId":bid, **{k:row[k] for k in public_fields if k in row}}
            if bid in by_id:
                existing = by_id[bid]
                same_identity = (
                    query_type == 2
                    and _names(existing) == _names(record)
                    and str(existing.get("authStatus") or "") == str(record.get("authStatus") or "")
                )
                if not same_identity:
                    raise EvidenceError("品牌分页出现重复编号或授权状态冲突。")
            else:
                by_id[bid] = record
                items.append(record)
            seen_rows += 1
        if extra:
            prefix = 1
        observed = seen_rows - prefix
        if (observed > total or pages is not None and (page > max(1,pages) or (not pages and total)
                or (page < pages) != (observed < total))
                or any(part[key] is not (observed < total) for part in (reply, meta)
                                    for key in ("hasMore", "hasNext", "hasNextPage") if key in part)):
            raise EvidenceError("品牌回执行数与官方总数不符。")
        if observed == total or (probe_only and rows) or wanted_id is not None and wanted_id in by_id:
            return items
        if not rows:
            raise EvidenceError("品牌分页提前结束。")
        page += 1
    raise EvidenceError("品牌分页本次未读完，可用真实品牌名缩小范围后继续核对。")


def _names(brand):
    return {_name(brand[k]) for k in ("brandName", "brandZhName", "brandEnName") if _name(brand.get(k))}


def _match_brand(items, name, bid):
    if bid is not None:
        return [r for r in items if r["brandId"] == bid and (not name or _name(name) in _names(r))]
    return [r for r in items if _name(name) in _names(r)]


def _sale_fields(nodes):
    for node in nodes:
        if not isinstance(node,dict):
            raise EvidenceError("模板组件结构无效。")
        if str(node.get("componentCode","")).startswith("sale-prop-"):
            yield node
        children=node.get("childrenComponents") or []
        if not isinstance(children,list):
            raise EvidenceError("模板子组件结构无效。")
        yield from _sale_fields(children)


def sale_mode(schema):
    fields=list(_sale_fields(schema.get("componentList", [])))
    flags=[str((v.get("extra") or {}).get("isStructure")).lower() for v in fields]
    if any(x in ("true","1") for x in flags):
        return "structured"
    if flags and all(x in ("false","0") for x in flags):
        return "non-structured"
    return "unknown"


def _brandless(reads, cid, third):
    reply = reads.read(SCHEMAS, {"lastCategoryId":cid, "scene":"pop"}, "categoryTemplate")
    data = reply.get("data")
    if not isinstance(data,list) or len(data) != 1:
        raise EvidenceError("未取得当前末级类目的唯一商品模板。")
    try:
        schema = json.loads(data[0]) if isinstance(data[0],str) else data[0]
    except ValueError as exc:
        raise EvidenceError("商品模板无法解析。") from exc
    if (reply.get("partial") or reply.get("truncated") or reply.get("complete",True) is not True
            or not isinstance(schema,dict) or str(schema.get("lastCategoryId",cid))!=str(cid)):
        raise EvidenceError("模板与末级类目不一致。")
    allowed = brandless_option(schema)
    fields = [v for v in schema["componentList"] if isinstance(v,dict) and v.get("componentCode")=="WareBrand"]
    mode = sale_mode(schema)
    result = {"saleAttributes":mode, "needsSaleTemplate":True if mode=="structured" else
              False if mode=="non-structured" else None, "thirdCategoryId":third,
              "templateOption":allowed, "authorized":None, "selectable":None}
    if not allowed and len(fields)==1 and not fields[0].get("optionsValueList") and fields[0].get("inputType")=="number":
        # A choice in the directory is evidence for a draft, never permission to submit.
        for kind, label in ((1,"authorized"),(2,"selectable")):
            try:
                rows = _brand_rows(reads,third,kind,wanted_id=-1,probe_only=True)
                match = any(r["brandId"]==-1 and "无品牌" in _names(r) for r in rows)
                result[label] = match if match or not rows else None
                if kind==1 and match:
                    allowed=True
                    break
            except EvidenceError as exc:
                result[label+"Gap"]=str(exc)
                break
    result.update(status="brandless-option-verified" if allowed else "brandless-option-unverified",
                  selected={"brandId":-1,"brandName":"无品牌"} if allowed else None)
    return result


def brandless_option(schema):
    if not isinstance(schema, dict) or not isinstance(schema.get("componentList"), list):
        raise EvidenceError("缺少商品模板组件。")
    fields = [r for r in schema["componentList"] if isinstance(r,dict) and r.get("componentCode") == "WareBrand"]
    options = fields[0].get("optionsValueList") if len(fields) == 1 else None
    if not isinstance(options,list):
        return False
    sentinel=[r for r in options if isinstance(r,dict) and str(r.get("value")) == "-1"]
    return len(sentinel)==1 and _name(sentinel[0].get("label"))=="无品牌"


def _brand(reads, third, name, bid):
    choices = _brand_rows(reads, third, 1, name, bid)
    matches = _match_brand(choices, name, bid)
    status = "authorized-brand" if len(matches) == 1 else "brand-candidates"
    if not matches and bid is not None and name and not any(r["brandId"] == bid for r in choices):
        unfiltered = _brand_rows(reads, third, 1, name, bid, filter_by_name=False)
        matches = _match_brand(unfiltered, name, bid)
        if matches:
            status = "authorized-brand" if len(matches) == 1 else "brand-candidates"
            choices = unfiltered
        elif any(r["brandId"] == bid for r in unfiltered):
            choices = unfiltered
    if not matches and bid is not None and any(r["brandId"] == bid for r in choices):
        matches = [r for r in choices if r["brandId"] == bid]
    if not matches:
        choices = _brand_rows(reads, third, 2, name, bid)
        matches = _match_brand(choices, name, bid)
        if len(matches) == 1:
            status = "brand-authorization-required"
        elif not matches:
            # Fuzzy suggestions and a brand ID/name conflict call for identification, not a new application.
            matches = [r for r in choices if bid is not None and r["brandId"] == bid or
                       name and any(_name(name) in n for n in _names(r))]
            status = "brand-candidates" if matches else "brand-not-found-in-shop-scope"
    return {"status":status, "thirdCategoryId":third, "selected":matches[0] if len(matches) == 1 and
            status in ("authorized-brand","brand-authorization-required") else None,
            "candidateCount":len(matches), "candidates":matches[:20], "moreCandidates":len(matches) > 20}


def _handoff(status, shop, scope, application_id):
    routes = {
        "category-not-leaf":("select-category","当前编号不是末级，请用商品事实核准实际末级类目。"),
        "category-not-selectable":("category-scope-check","本店该末级当前不可选，请先查具体原因，不直接认定缺授权。"),
        "category-unverified":("lookup-retry","核对原店铺和官方查询回执，仅在范围可核实时判断经营资格。"),
        "category-candidates":("select-category","按商品用途、材质、规格或来源链接核实候选末级，再用其编号继续。"),
        "no-matching-authorized-leaf":("category-access" if scope["categoryId"] else "category-scope-check",
            "核对商品对应的真实末级类目；确实尚未开通时，在本店京麦工作台查看增加经营类目的办理入口和类目准入要求。"),
        "brand-authorization-required":("brand-authorization","按真实品牌和目标类目，在本店京麦工作台查看添加经营品牌或补充授权的办理入口。"),
        "brand-not-found-in-shop-scope":("brand-directory-check","在京麦品牌管理核对平台品牌库。库中已有品牌时申请本店经营授权；平台确认尚未收录时，再办理新增品牌并核验本店授权。"),
        "brand-candidates":("select-brand","结合商品包装或品牌权利材料核实候选品牌编号，然后沿原商品继续。"),
        "brandless-option-unverified":("verify-brand","核实商品真实品牌及本店当前类目模板的无品牌选项，缺证时保留本地草稿。"),
        "brand-unverified":("lookup-retry","补齐当前目标类目的父级或品牌分页回执，继续核对原店原品牌。"),
    }
    if status not in routes and not application_id:
        return None
    kind, action = routes.get(status, ("existing-application","经营资格已重新查询，原申请状态请按原单号核实。"))
    materials = []
    if kind in ("category-access", "category-scope-check", "brand-authorization", "brand-directory-check"):
        materials = (["按目标类目表单核对店铺主体、行业许可及商品资质要求。"] if kind.startswith("category")
                     else ["按品牌表单核对商标权属证明、授权链、有效期和获准经营范围。"])
    return {"kind":kind, "nextAction":action, "materialsToCheck":materials, "shop":shop, "recheck":scope,
            "applicationId":application_id, "applicationStatus":"not-checked" if application_id else "not-submitted",
            "continuation":"可先整理商品事实、图片和本地资料。商家决定申请后按当前表单和已有授权办理；有原单号时先查原单，审核后再核原店资格。"}


def evaluate(get, shop, *, terms=(), category_id=None, brand_name=None, brand_id=None, application_id=None,
             max_reads=256, time_budget_seconds=90, _reads=None):
    """Evaluate a verified shop; a positive result covers category/brand only, never publication approval."""
    started = time.monotonic()
    reads = _reads or _Reads(get, max_reads, time_budget_seconds)
    before = reads.counts.copy()
    terms = list(dict.fromkeys(str(t).strip() for t in terms if str(t).strip()))
    cid = _number(category_id) if category_id is not None else None
    bid = -1 if str(brand_id) == "-1" else _number(brand_id) if brand_id is not None else None
    name = brand_name.strip() if isinstance(brand_name,str) else None
    scope = {"terms":terms, "categoryId":cid, "brandId":bid, "brandName":name}
    identity = {k:shop[k] for k in ("profile","venderId","shopId","shopName") if k in shop}
    brand = {"status":"not-requested" if not name and bid is None else "waiting-for-category", "selected":None}
    try:
        index = _tree(reads, cid)
        category = _select_category(index, terms, cid)
        if terms and category["status"] == "category-not-leaf":
            index, category = _children(reads,index[cid],terms)
    except EvidenceError as exc:
        category = {"status":"category-unverified", "selected":None, "complete":False, "stage":reads.stage,
                    "reason":str(exc), "platformCodes":exc.codes}
    leaf = category["selected"]
    status = category["status"]
    if leaf and (name or bid is not None):
        try:
            if bid == -1 or _name(name) == "无品牌":
                if bid not in (None,-1) or (name and _name(name)!="无品牌"):
                    raise EvidenceError("品牌名称与编号有冲突，请核对本店实际品牌。")
                brand = _brandless(reads, leaf["categoryId"], _third(reads,index,leaf))
            else:
                third = _third(reads, index, leaf)
                brand = _brand(reads, third, name, bid)
        except EvidenceError as exc:
            brand = {"status":"brand-unverified", "selected":None,"stage":reads.stage,"reason":str(exc),"platformCodes":exc.codes}
        status = "category-brand-verified" if brand["status"] in ("authorized-brand","brandless-option-verified") else brand["status"]
    recheck = {**scope, "categoryId":leaf["categoryId"] if leaf else cid, "brandId":(brand.get("selected") or {}).get("brandId",bid)}
    handoff = _handoff(status,identity,recheck,application_id)
    if handoff and status=="brandless-option-unverified" and brand.get("selectable") is True:
        handoff["nextAction"]="品牌目录可选无品牌，当前末级模板未明确放行。可准备草稿，请在本店发品表单核实无品牌选项，不直接提交。"
    return {"status":status,"shop":identity,"scope":scope,"category":category,"brand":brand,
            "handoff":handoff,
            "lookupRequests":{k:v-before.get(k,0) for k,v in reads.counts.items() if v>before.get(k,0)},
            "elapsedMs":round((time.monotonic()-started)*1000), "platformWrites":0}


def evaluate_batch(get, shop, payload, *, max_reads=256, time_budget_seconds=90):
    """One verified shop and one read budget. Never reuse evidence across invocations."""
    ids = ("shopId", "venderId")
    if (not isinstance(payload, dict) or any(_number(payload.get(k)) != _number(shop.get(k)) for k in ids)
            or not isinstance(payload.get("rows"), list) or not payload["rows"]):
        raise ValueError("批量核验须有与实店相符的店铺、商家编号及非空 rows。")
    requests = []
    for row in payload["rows"]:
        if (not isinstance(row,dict) or set(row)-{"categoryId","brandId","brandName","applicationId","terms",*ids}
                or any(k in row and _number(row[k]) != _number(shop[k]) for k in ids)):
            raise ValueError("批量核验行含未知字段或其他店铺。")
        cid = _number(row.get("categoryId"))
        bid = row.get("brandId")
        if bid is not None and str(bid) != "-1":
            _number(bid)
        if any(k in row and not _name(row[k]) for k in ("brandName","applicationId")):
            raise ValueError("品牌名称与原申请编号须为非空文本。")
        terms=row.get("terms",[])
        if not isinstance(terms,list) or any(not isinstance(t,str) or not _name(t) for t in terms):
            raise ValueError("类目关键词必须为非空文字列表。")
        requests.append(dict(category_id=cid, terms=terms, brand_id=bid, brand_name=row.get("brandName"),
                             application_id=row.get("applicationId")))
    reads = _Reads(get, max_reads, time_budget_seconds)
    reads.batch_cache = {}
    unique = list(dict.fromkeys(r["category_id"] for r in requests))
    for start in range(0, len(unique), PAGE_SIZE):
        chunk = unique[start:start+PAGE_SIZE]
        try:
            index = _category_nodes(_tree_rows(reads, chunk, 1))
        except EvidenceError as exc:
            index = exc
        for cid in chunk:
            reads.exact[cid] = index
    results = [evaluate(get, shop, _reads=reads, **request) for request in requests]
    complete = all(r["status"] in ("category-brand-verified", "authorized-leaf") for r in results)
    return {"status":"batch-checked" if complete else "batch-needs-evidence", "results":results,
            "uniqueCategories":len(unique),"lookupRequests":reads.counts,"platformWrites":0}


def authorized_reference(get, shop, *, category_id=None, terms=(), brand_category_id=None,
                         max_reads=256, time_budget_seconds=90):
    """Read the verified leaf and its entire active brand list for a native listing reference."""
    reads = _Reads(get, max_reads, time_budget_seconds)
    cid = _number(category_id) if category_id is not None else None
    index = _tree(reads,cid)
    found = _select_category(index, terms, cid)
    if terms and found["status"] == "category-not-leaf":
        index, found = _children(reads,index[cid],terms)
    leaf = found["selected"]
    if not leaf:
        raise EvidenceError("未能唯一确定本店可选末级类目；请先核对候选或办理经营资格。", status=found["status"])
    third = _third(reads, index, leaf)
    if brand_category_id is not None and _number(brand_category_id) != third:
        raise EvidenceError("指定的品牌查询类目与实际三级类目不符。")
    return {"category":leaf, "thirdCategoryId":third, "brands":_brand_rows(reads, third, 1)}
