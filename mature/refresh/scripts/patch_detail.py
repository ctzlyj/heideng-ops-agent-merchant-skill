"""Rewrite detail-page images in place (gated write).

usage:
  python patch_detail.py <run_dir> [--write --confirm DETAIL_PATCH] [productId ...]

Without --write the script only builds and prints patch bodies (dry run).
A real write additionally requires job.json "detailWrite": true; the gate
exists because the detail-page PATCH path has not yet been live-piloted on a
shop, while the main-image PATCH path has three verified runs.
"""

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import no_window  # noqa: F401  (hide jdo-cli console windows)
import _common as common
import detail_patch_update as detail_patch

CONFIRM_WORD = "DETAIL_PATCH"
DEFAULT_DETAIL_IMAGE_BASE = "https://img10.360buyimg.com/imgzone/"
IMGZONE_BASE_RE = re.compile(r"^(?P<prefix>(?:https?:)?//[^/]+/imgzone/)jfs/", re.I)


def split_args(argv):
    write = "--write" in argv
    confirm = None
    rest = []
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--write":
            index += 1
            continue
        if item == "--confirm":
            confirm = argv[index + 1] if index + 1 < len(argv) else ""
            index += 2
            continue
        rest.append(item)
        index += 1
    return write, confirm, rest


def _detail_image_base(live=None):
    if isinstance(live, dict):
        for html in common.detail_htmls(live).values():
            for url in common.detail_src_urls(html):
                match = IMGZONE_BASE_RE.match(str(url or "").strip())
                if match:
                    prefix = match.group("prefix")
                    return ("https:" + prefix) if prefix.startswith("//") else prefix
    return DEFAULT_DETAIL_IMAGE_BASE


def _detail_absolute_url(img_url, image_base=None):
    raw = str(img_url or "").strip()
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("//"):
        return "https:" + raw
    base = (image_base or DEFAULT_DETAIL_IMAGE_BASE).rstrip("/") + "/"
    return base + common.clean_url(raw).lstrip("/")


def non_absolute_detail_srcs(detail, url_map=None):
    targets = {common.clean_url(v) for v in (url_map or {}).values()} if url_map is not None else None
    problems = []
    for field, html in common.detail_htmls(detail).items():
        if not html:
            continue
        bad = [
            index for index, url in enumerate(common.detail_src_urls(html))
            if (targets is None or common.clean_url(url) in targets)
            and not str(url or "").strip().startswith(("http://", "https://"))
        ]
        if bad:
            problems.append("%s has non-absolute img src at %s" % (field, bad[:5]))
    return problems


def detail_url_map(product, uploads, live=None, image_base=None):
    base = image_base or _detail_image_base(live)
    url_map, missing = {}, []
    for image in product.get("detailImages") or []:
        record = uploads.get(image["key"]) or {}
        if record.get("status") == "succeeded":
            url_map[common.clean_url(image["currentUrl"])] = _detail_absolute_url(record["imgUrl"], base)
        else:
            missing.append(image["key"])
    return url_map, missing


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: patch_detail.py <run_dir> [--write --confirm DETAIL_PATCH] [productId ...]")
    write, confirm, rest = split_args(argv[1:])
    run = Path(rest[0]).resolve()
    pids = rest[1:]
    job = common.load_job(run)
    if write:
        from refresh_runtime import publication
        publication.check_detail(run,job)
    plan = common.load_json(run / "plan-batch.json")
    uploads = common.load_json(run / "uploads.json") or {}
    if not plan:
        raise SystemExit("missing plan-batch.json; run build_plan.py first")
    if "detail" not in (plan.get("scopes") or []):
        raise SystemExit("plan has no detail scope; rebuild with --scope both")
    if write:
        if str(confirm or "") != CONFIRM_WORD:
            raise SystemExit("refusing to write: pass --confirm %s" % CONFIRM_WORD)
        if not job.get("detailWrite"):
            raise SystemExit("refusing to write: set detailWrite=true in job.json after a pilot")

    selected = [
        product
        for product in common.plan_products(plan, pids)
        if product.get("detailImages")
    ]
    if not selected:
        raise SystemExit("no detail images planned for the requested products")

    results_path = run / "detail-patch-results.json"
    results = common.load_json(results_path) or {}
    bodies = run / "patch-bodies"
    bodies.mkdir(exist_ok=True)
    cli = common.connect(job)
    common.verify_identity(cli, job, run)

    for product in selected:
        pid = int(product["productId"])
        url_map, missing = detail_url_map(product, uploads)
        if not url_map:
            results[str(pid)] = {"ok": False, "reason": "no uploaded detail images", "missingKeys": missing}
            common.save_json(results_path, results)
            print(pid, "skipped: no uploads", flush=True)
            continue
        live = common.apply_detail(cli, pid)
        url_map, missing = detail_url_map(product, uploads, live=live)
        body, summary = detail_patch.build_detail_patch_payload(live, url_map)
        body_path = bodies / ("patch_detail_%d.json" % pid)
        body_path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        print(pid, "planned images", len(url_map), "replaced per field",
              summary["replacedPerField"], "body", body_path.name, flush=True)
        if not write:
            results[str(pid)] = {
                "ok": False,
                "dryRun": True,
                "plannedImages": len(url_map),
                "missingKeys": missing,
                "body": body_path.name,
            }
            common.save_json(results_path, results)
            continue

        problems = None
        last_error = None
        for attempt in range(3):
            try:
                cli.run_jdo_large(
                    url="/rest/sp-product/v0/product-applies/{applyId}",
                    method="PATCH",
                    body_path=body_path,
                    params={"applyId": str(pid)},
                    skill_id="jdo-product-update",
                    yes=True,
                )
                time.sleep(8)
                after = common.apply_detail(cli, pid)
                problems = list(detail_patch.verify_detail_patch(live, after, url_map)) + non_absolute_detail_srcs(after, url_map)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                time.sleep(15 + attempt * 15)
        if problems is None:
            results[str(pid)] = {
                "ok": False,
                "error": str(last_error)[:300],
                "missingKeys": missing,
            }
        else:
            results[str(pid)] = {
                "ok": not problems,
                "problems": problems,
                "replaced": len(url_map),
                "missingKeys": missing,
                "replacedPerField": summary["replacedPerField"],
            }
        common.save_json(results_path, results)
        print(pid, "ok" if results[str(pid)]["ok"] else "FAILED",
              "; ".join(results[str(pid)].get("problems") or []), flush=True)

    common.save_json(results_path, results)
    if not write:
        print("dry run only: nothing written. Review patch-bodies/*.json, then rerun with --write --confirm %s"
              % CONFIRM_WORD, flush=True)
        return
    ok = sum(1 for product in selected if (results.get(str(product["productId"])) or {}).get("ok"))
    print("done: detail products ok=%d of %d" % (ok, len(selected)), flush=True)
    if ok < len(selected):
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv)
