"""Read-only host entry. Business rules live in the shared POP components."""
import csv
import json
from pathlib import Path

from .mature_runtime import source_path
from .safety import SafetyError, require_local
from .state import FileLock


SHEETS = ("products", "allocation", "erp-sheet")
ACTIONS = ("listing-check", "profit", "replenish", "reviews", "erp", *SHEETS)


def register(sub):
    command = sub.add_parser("ops", help="单店只读预检、备货、经营分析与对表", allow_abbrev=False)
    command.add_argument("action", choices=ACTIONS)
    command.add_argument("--input", type=Path, required=True)
    command.add_argument("--shop-id")
    command.add_argument("--vender-id")
    command.add_argument("--stock", type=Path, help="分仓库存快照")
    command.add_argument("--pack", type=int, help="每包件数，不传则保留原缺口")
    command.add_argument("--commerce", type=Path, help="复核同一商品两期报表的本期广告花费")
    command.add_argument("--encoding", choices=("utf-8-sig", "gb18030"), default="utf-8-sig")


def _text(path, encoding="utf-8-sig"):
    require_local(path, parents=True)
    if not path.is_file():
        raise ValueError("缺少本地输入文件")
    return path.read_text(encoding=encoding)


def _unique(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError("JSON 存在重复字段")
    return obj


def _reject(_):
    raise ValueError("JSON 含非有限数值")


def _load(path):
    data = json.loads(_text(path), object_pairs_hook=_unique, parse_constant=_reject)
    if not isinstance(data, dict):
        raise ValueError("需要单个输入对象")
    return data


def _check_spend(data, path):
    from .commerce_evidence import compare_evidence
    from decimal import Decimal
    from mature.diagnosis.scripts.pop_operations import check_money_basis
    report = _load(path)
    compared = compare_evidence(report, data["shopId"], data["venderId"], data["spuId"])
    check_money_basis(report)
    for row in report["rows"]:
        if row["period"] == "current" and row["domain"] == "ads":
            check_money_basis(row)
            check_money_basis(row["metrics"])
    ads = compared["observations"].get("ads", {}).get("current", {})
    value = ads.get("spend")
    if compared["periods"]["current"] != data["period"] or value is None:
        raise ValueError("请核对本期广告花费、来源及期间")
    if "adPeriod" in data and data["adPeriod"] != data["period"]:
        raise ValueError("原始广告与成交统计期间冲突")
    if "adSpend" in data and Decimal(str(data["adSpend"])) != Decimal(str(value)):
        raise ValueError("手工广告费与已有报表冲突")
    data["adSpend"] = str(value)
    data["adPeriod"] = compared["periods"]["current"]
    return compared["gaps"]


def evaluate(args):
    if (args.stock is not None or args.pack is not None) and args.action != "replenish":
        raise ValueError("库存与整包参数仅供分仓建议使用")
    if args.commerce is not None and args.action != "profit":
        raise ValueError("两期报表仅用于估算时的花费核对")
    if args.action == "listing-check":
        source_path("listing")
        from mature.listing.scripts.batch_listing_check import check_batch
    else:
        source_path("diagnosis")
        from mature.diagnosis.scripts import pop_operations as ops

    if args.action in SHEETS:
        if args.shop_id is not None or args.vender_id is not None:
            raise ValueError("表格须单独核对，禁止仅凭名称归入店铺")
        reader = {"products": ops.supplement, "allocation": ops.allocate, "erp-sheet": ops.erp_sheet}
        return reader[args.action](_text(args.input, args.encoding))

    data = _load(args.input)
    if not args.shop_id or not args.vender_id or (data.get("shopId"), data.get("venderId")) != (
            args.shop_id, args.vender_id):
        raise ValueError("输入与选定店铺或商家主体不符")
    if args.action == "listing-check":
        return check_batch(data)
    if args.action == "replenish":
        if args.stock is None:
            raise ValueError("请取得同一商品、同一时点的完整分仓库存快照")
        return ops.replenish(data, _load(args.stock), 1 if args.pack is None else args.pack)
    if args.action == "profit" and args.commerce is not None:
        gaps = _check_spend(data, args.commerce)
        return dict(ops.profit(data), evidenceGaps=gaps, spendSource="compare-evidence")
    if args.action == "profit":
        return dict(ops.profit(data), spendSource="provided-unverified")
    return {"erp": ops.erp, "reviews": ops.reviews}[args.action](data)


def handle(args, state):
    from decimal import InvalidOperation
    try:
        with FileLock(state / "install.lock", shared=True):
            result = evaluate(args)
    except (OSError, UnicodeError, json.JSONDecodeError, csv.Error, TypeError, KeyError, RecursionError,
            InvalidOperation, OverflowError) as exc:
        raise SafetyError("输入文件、字段类型或数值格式有误，请核对原件") from exc
    except ValueError as exc:
        raise SafetyError(str(exc)) from None
    result.update(readOnly=True, writeAllowed=False)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    if result.get("status") == "blocked":
        return 2
    return 1 if result.get("status") in ("review", "needs-shop-binding", "needs-sku-and-unit") else 0
