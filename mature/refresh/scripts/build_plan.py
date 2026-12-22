"""Snapshot live apply bodies and build <RUN>/plan-batch.json.

usage: python build_plan.py <run_dir> [productId ...]
"""

import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import no_window  # noqa: F401  (hide jdo-cli console windows)
import _common as common
from refresh_runtime import refresh_selection, FileLock


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: build_plan.py <run_dir> [productId ...]")
    run = Path(argv[1]).resolve()
    job = common.load_job(run)
    if job.get("mainSelection"):
        with FileLock(run / ".state" / "main-selection.lock"):
            return refresh_selection.build_scoped(common, run, job, argv[2:])
    use_cache = "--cache" in argv
    args = [item for item in argv[2:] if item != "--cache"]
    pids = common.requested_pids(job, args)
    scopes = common.job_scopes(job)

    existing = common.load_json(run / "plan-batch.json")
    if existing and (common.load_json(run / "internal-generation.json") or
                     (run / ".state" / "paid-image-budget.json").exists()):
        original = {str(p["productId"]) for p in existing["products"]}
        if not {str(pid) for pid in pids}.issubset(original):
            raise SystemExit("该目录已有生图记录；新增商品请建立新的范围和报价")
        print("保留原计划、图片编号及已提交回执")
        return

    cli = common.connect(job)
    identity = common.verify_identity(cli, job, run)
    print("identity:", identity["venderId"], identity["shopName"], flush=True)

    snapshots = {}
    failed_reads = []
    workers = int(job.get("fetchConcurrency") or 6)

    if use_cache:
        for pid in pids:
            detail = common.load_json(run / "products" / str(pid) / "before-apply.json")
            if not detail:
                raise SystemExit("missing cached snapshot for %s" % pid)
            snapshots[pid] = detail
        print("reused cached snapshots:", len(snapshots), flush=True)

    def fetch(pid):
        detail = common.apply_detail(cli, pid)
        common.save_json(run / "products" / str(pid) / "before-apply.json", detail)
        return pid, detail

    if not use_cache:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(fetch, pid): pid for pid in pids}
            for index, future in enumerate(as_completed(futures), 1):
                req_pid = futures[future]
                try:
                    pid, detail = future.result()
                    snapshots[pid] = detail
                except Exception as exc:  # noqa: BLE001
                    failed_reads.append({
                        "productId": int(req_pid),
                        "stage": "apply_detail",
                        "status": "pending-recheck",
                        "errorType": type(exc).__name__,
                        "httpStatus": getattr(exc, "http_status", None),
                        "platformCodes": list(getattr(exc, "platform_codes", ()) or ()),
                        "safeToRetry": True,
                        "error": str(exc)[:300],
                    })
                if index % 25 == 0 or index == len(pids):
                    print("snapshots %d/%d (ok=%d pending=%d)" % (
                        index, len(pids), len(snapshots), len(failed_reads)), flush=True)

    if failed_reads:
        failed_reads.sort(key=lambda item: pids.index(item["productId"]) if item["productId"] in pids else 0)
        common.save_json(run / "plan-read-failures.json", {"failedReads": failed_reads})
        if not snapshots:
            summary = "; ".join(f"{item['productId']}: {item['error']}" for item in failed_reads[:5])
            raise SystemExit(f"所有商品编辑态读取均失败，已保留待回查记录（{len(failed_reads)} 项）：{summary}")

    succeeded_order = [pid for pid in pids if pid in snapshots]
    plan = common.build_plan(
        snapshots,
        None,
        int(job.get("maxPosition") or common.DEFAULT_MAX_POSITION),
        job.get("imageBase"),
        order=succeeded_order,
        scopes=scopes,
        detail_prompt_template=job.get("detailPromptTemplate"),
        detail_size=job.get("detailSize"),
        positions=job.get("mainPositions"),
    )
    if failed_reads:
        plan["partial"] = True
        plan["failedReads"] = failed_reads
    if plan.get("positionFilter") == [1] and "main" in scopes:
        refresh_selection.record_group_coverage(plan, {pid:common.main_groups(detail) for pid,detail in snapshots.items()},
                                                common.clean_url)
        refresh_selection.print_group_coverage(plan)
    # Record the authoritative list status so verify can prove it did not move.
    pending = {int(product["productId"]) for product in plan["products"]}
    page = 1
    while pending and page <= 20:
        response = cli.get(
            "jdo-product-status",
            "/rest/sp-product/v0/products",
            {"scopeSet": "productId,productStatus,productStatusNew", "page": page, "pageSize": 100,
             "sortBy": "created", "sortType": "desc"},
        )
        rows = response.get("data") or []
        for row in rows:
            pid = int(row["productId"])
            if pid in pending:
                pending.discard(pid)
                for product in plan["products"]:
                    if int(product["productId"]) == pid:
                        product["listStatus"] = refresh_selection.product_list_status(row)
        if not rows:
            break
        page += 1
    common.save_json(run / "plan-batch.json", plan)

    main_tasks = sum(1 for task in plan["tasks"].values() if task.get("scope") == "main")
    detail_tasks = sum(1 for task in plan["tasks"].values() if task.get("scope") == "detail")
    print("scope: %s" % "+".join(scopes))
    if plan.get("positionFilter"):
        print("main positions: %s" % plan["positionFilter"])
    print(
        "products: %d, main images: %d, detail images: %d, capped slots: %d"
        % (len(plan["products"]), main_tasks, detail_tasks, len(plan["capped"]))
    )
    for product in plan["products"]:
        print(
            "  %d groups=%d main=%d detail=%d rect=%d ggt=%d %s"
            % (
                product["productId"],
                product["groupCount"],
                product["uniqueImages"],
                len(product.get("detailImages") or []),
                product["rectImages"],
                product["ggtCount"],
                product["title"][:34],
            )
        )
    for product in plan["products"]:
        if product["rectImages"]:
            print("  RECT productId=%d images=%d (3:4 rectangles are out of scope)"
                  % (product["productId"], product["rectImages"]))
        if not product["title"]:
            print("  WARN empty title for", product["productId"])
    if failed_reads:
        print("pending-recheck reads: %d (partial plan saved; see plan-read-failures.json)" % len(failed_reads))
        for item in failed_reads:
            print("  PENDING productId=%d stage=%s error=%s" % (item["productId"], item["stage"], item["error"]))


if __name__ == "__main__":
    main(sys.argv)
