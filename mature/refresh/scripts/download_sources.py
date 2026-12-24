"""Download every unique source image into <RUN>/sources.

usage: python download_sources.py <run_dir> [productId ...]

The plan already dedupes by URL, so each physical image is fetched once and
reused by every group. Two CDN hosts are tried per image because the store's
older jfs paths are not served by the img10/image prefix on all shops.
"""

import sys
import time
import hashlib
from io import BytesIO
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import no_window  # noqa: F401
import _common as common

DEFAULT_HOSTS = ["https://img10.360buyimg.com/imgzone/"]


def candidate_urls(item, job):
    from heideng_merchant.sample_comparison import original_image_url
    try:
        primary=original_image_url(item['absoluteUrl'])
    except ValueError:
        # Preserve an existing task's supplied media URL. Only JD JFS evidence can select another rendition.
        return [item['absoluteUrl']]
    asset='jfs/'+primary.split('/jfs/',1)[1]
    urls=[primary]
    for host in job.get("downloadHosts") or DEFAULT_HOSTS:
        urls.append(original_image_url(host.rstrip("/") + "/" + asset))
    seen, result = set(), []
    for url in urls:
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result


def source_path(item, sources):
    return sources / ((item.get("sourceKey") or common.image_key(item["currentUrl"])) + ".img")


def fetch(item, job):
    destination = source_path(item, job["sources"])
    if destination.exists() and destination.stat().st_size > 0:
        with Image.open(destination) as img:
            img.verify()
        evidence=common.load_json(destination.with_suffix('.source.json'),{})
        if evidence and (evidence.get('requestedUrl')!=item['currentUrl'] or
                         evidence.get('sha256')!=hashlib.sha256(destination.read_bytes()).hexdigest()):
            raise ValueError('原图与本任务的源文件记录不一致')
        return item["key"], "cached", destination.stat().st_size
    headers = {"Referer": "https://item.jd.com/", "User-Agent": "Mozilla/5.0 (Windows NT; Win64; x64)"}
    last_error = None
    for attempt in range(6):
        for url in candidate_urls(item, job["job"]):
            try:
                response = requests.get(url, timeout=60, headers=headers,allow_redirects=False)
                response.raise_for_status()
                if response.status_code!=200:raise ValueError('官方原图未返回可用文件')
                content=response.content
                with Image.open(BytesIO(content)) as img:
                    img.verify()
                with tempfile.NamedTemporaryFile(dir=destination.parent,delete=False) as out:
                    out.write(content)
                os.replace(out.name,destination)
                common.save_json(destination.with_suffix('.source.json'),{'requestedUrl':item['currentUrl'],'originalUrl':url,
                                 'sha256':hashlib.sha256(content).hexdigest(),'bytes':len(content)})
                return item["key"], "downloaded", len(content)
            except Exception as exc:  # noqa: BLE001 - try next host / retry
                last_error = exc
        time.sleep(min(2 ** attempt, 30))
    raise RuntimeError("%s: %s" % (item["key"], last_error))


def _sku_dimension_summary(detail):
    rows = []
    seen = set()
    for sku in (detail.get("skuList") or []):
        if not isinstance(sku, dict):
            continue
        sale_vals = []
        for attr in (sku.get("saleAttrs") or []):
            if isinstance(attr, dict):
                val = str(attr.get("attrValues") or attr.get("attrValue") or attr.get("value") or "").strip()
                if val:
                    sale_vals.append(val)
        dims = {}
        for field in ("length", "width", "height", "weight", "skuLength", "skuWidth", "skuHeight"):
            if sku.get(field) not in (None, "", 0, "0"):
                dims[field] = sku.get(field)
        name = str(sku.get("skuName") or sku.get("title") or "").strip()
        summary = {"skuId": sku.get("skuId"), "skuName": name, "saleAttrs": sale_vals, "dimensions": dims}
        sig = (name, tuple(sale_vals), tuple(sorted(dims.items())))
        if sig not in seen and (name or sale_vals or dims):
            seen.add(sig)
            rows.append(summary)
    return rows


def build_reference_context(run, plan, job_config):
    """Extract read-only sibling carousel URLs and SKU dimensions from local snapshots."""
    products_ctx = {}
    image_base = job_config.get("imageBase")
    for product in plan.get("products") or []:
        if not isinstance(product, dict) or product.get("productId") in (None, ""):
            continue
        pid = int(product["productId"])
        snapshot_path = run / "products" / str(pid) / "before-apply.json"
        detail = common.load_json(snapshot_path)
        if not isinstance(detail, dict) or not detail:
            continue
        target_urls = {
            common.clean_url(pos.get("url") or "")
            for pos in (product.get("positions") or [])
            if isinstance(pos, dict) and pos.get("url")
        }
        siblings = []
        seen_urls = set(target_urls)
        for group_id, urls in common.main_groups(detail).items():
            for pos_idx, raw_url in enumerate(urls, 1):
                cleaned = common.clean_url(raw_url)
                if not cleaned or cleaned in seen_urls:
                    continue
                seen_urls.add(cleaned)
                siblings.append({
                    "group": group_id,
                    "position": pos_idx,
                    "url": cleaned,
                    "absoluteUrl": common.absolute_url(cleaned, image_base),
                    "sourceKey": common.image_key(cleaned),
                })
        products_ctx[str(pid)] = {
            "productId": pid,
            "title": str(product.get("title") or (detail.get("productInfo") or {}).get("productName") or ""),
            "skuDimensions": _sku_dimension_summary(detail),
            "siblingCarouselUrls": siblings,
        }
    if not products_ctx:
        return None
    payload = {
        "schemaVersion": 1,
        "readOnly": True,
        "note": "只读造型参考候选池（不计入生成/上传计划，也不会自动全部传给生图接口）；宿主审图过滤促销字/尺码表/无关图后，在 host-prompts.json 的 referenceImages 或 host-references.json 中按图位自选需要附传的参考图。",
        "products": products_ctx,
    }
    common.save_json(run / "reference-context.json", payload)
    return payload


def fetch_reference_angles(run, context, job_config, max_per_product):
    if not context or max_per_product <= 0:
        return 0
    ref_dir = run / "sources" / "reference-angles"
    ref_dir.mkdir(parents=True, exist_ok=True)
    headers = {"Referer": "https://item.jd.com/", "User-Agent": "Mozilla/5.0 (Windows NT; Win64; x64)"}
    saved = 0
    for pid, info in (context.get("products") or {}).items():
        siblings = sorted(
            (info.get("siblingCarouselUrls") or []),
            key=lambda row: (int(row.get("position") or 99), str(row.get("url") or "")),
        )
        for item in siblings[:max_per_product]:
            dest = ref_dir / f"{pid}-pos{item['position']}-{item['sourceKey'][:8]}.img"
            meta_path = dest.with_suffix(".source.json")
            if dest.exists() and dest.stat().st_size > 0:
                try:
                    with Image.open(dest) as img:
                        img.verify()
                    raw = dest.read_bytes()
                    sha = hashlib.sha256(raw).hexdigest()
                    if not meta_path.exists():
                        common.save_json(meta_path, {
                            "productId": int(pid), "position": int(item["position"]),
                            "requestedUrl": item["url"], "originalUrl": item["absoluteUrl"],
                            "sha256": sha, "bytes": len(raw),
                        })
                    item["localFile"] = f"reference-angles/{dest.name}"
                    item["sha256"] = sha
                    saved += 1
                    continue
                except Exception:
                    dest.unlink(missing_ok=True)
            probe = {"currentUrl": item["url"], "absoluteUrl": item["absoluteUrl"]}
            for url in candidate_urls(probe, job_config):
                try:
                    response = requests.get(url, timeout=30, headers=headers, allow_redirects=False)
                    response.raise_for_status()
                    if response.status_code != 200:
                        continue
                    content = response.content
                    with Image.open(BytesIO(content)) as img:
                        img.verify()
                    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
                        out.write(content)
                    os.replace(out.name, dest)
                    sha = hashlib.sha256(content).hexdigest()
                    common.save_json(meta_path, {
                        "productId": int(pid), "position": int(item["position"]),
                        "requestedUrl": item["url"], "originalUrl": url,
                        "sha256": sha, "bytes": len(content),
                    })
                    item["localFile"] = f"reference-angles/{dest.name}"
                    item["sha256"] = sha
                    saved += 1
                    break
                except Exception:
                    continue
    common.save_json(run / "reference-context.json", context)
    return saved


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: download_sources.py <run_dir> [--reference-angles N] [productId ...]")
    run = Path(argv[1]).resolve()
    ref_angles = None
    product_args = []
    idx = 2
    while idx < len(argv):
        if argv[idx] == "--reference-angles":
            if idx + 1 >= len(argv):
                raise SystemExit("--reference-angles requires an integer 0-5")
            ref_angles = int(argv[idx + 1])
            if not 0 <= ref_angles <= 5:
                raise SystemExit("--reference-angles must be between 0 and 5")
            idx += 2
            continue
        product_args.append(argv[idx])
        idx += 1
    job_config = common.load_job(run)
    if ref_angles is None:
        ref_angles = int(job_config.get("referenceAngles") or 0)
        if not 0 <= ref_angles <= 5:
            raise SystemExit("job.json referenceAngles must be between 0 and 5")
    plan = common.load_json(run / "plan-batch.json")
    if not plan:
        raise SystemExit("missing plan-batch.json; run build_plan.py first")
    tasks = common.plan_tasks(plan, product_args)
    if not tasks:
        raise SystemExit("no planned images for the requested products")

    job = {
        "job": job_config,
        "sources": run / "sources",
    }
    job["sources"].mkdir(exist_ok=True)

    failures = []
    counters = {"downloaded": 0, "cached": 0}
    workers = int(job_config.get("downloadConcurrency") or 8)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch, item, job): item for item in tasks.values()}
        for index, future in enumerate(as_completed(futures), 1):
            item = futures[future]
            try:
                _, state, _ = future.result()
                counters[state] = counters.get(state, 0) + 1
            except Exception as exc:  # noqa: BLE001
                failures.append({"key": item["key"], "url": item["currentUrl"], "error": str(exc)[:200]})
            if index % 20 == 0:
                print("progress %d/%d" % (index, len(tasks)), flush=True)

    context = build_reference_context(run, plan, job_config)
    if ref_angles > 0 and context:
        angle_count = fetch_reference_angles(run, context, job_config, ref_angles)
        print("reference angles ready:", angle_count, flush=True)

    print("total:", len(tasks), "downloaded:", counters["downloaded"],
          "cached:", counters["cached"], "failures:", len(failures))
    if failures:
        common.save_json(run / "download-report.json", {"failures": failures})
        print("first failures:", [item["key"] for item in failures[:3]])
        raise SystemExit(1)
    print("all sources ready")


if __name__ == "__main__":
    main(sys.argv)
