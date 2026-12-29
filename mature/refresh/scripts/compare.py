"""Build per-product before/after comparison sheets plus one overview image.

usage: python compare.py <run_dir> [productId ...]

Each comparison keeps the full image (no crop) with the original on the left
and the regenerated image on the right, one row per main-image slot.
"""

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import no_window  # noqa: F401
import _common as common
from heideng_merchant.safety import file_sha

FONT = "C:/Windows/Fonts/msyh.ttc"
ROW_LABEL_H = 42
GAP = 14
MARGIN = 18
TITLE_H = 58
THUMB = 260
DETAIL_W = 620


def fonts():
    for font in (FONT, "/System/Library/Fonts/PingFang.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "DejaVuSans.ttf"):
        try:
            return tuple(ImageFont.truetype(font, size) for size in (26, 20, 18))
        except OSError:
            continue
    return (ImageFont.load_default(),) * 3


def slot_label(group_id, position):
    if group_id == "0000000000":
        return "公共组 位%s%s" % (position, "（全组共用）" if position != 1 else "")
    return "颜色组%s 位%s" % (group_id[-5:], position)


RESAMPLE = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)

PREUPLOAD_QA_CHECKS = [
    {
        "id": "subject_scale_vs_original",
        "title": "商品主体占比核验",
        "check": "左原图与右新图等比对照，确认商品主体宽/高视觉占比与原图相当或更大，排查去旧人物或描述过多背景导致机位拉远、主体缩水。",
    },
    {
        "id": "original_assets_inventory",
        "title": "原图既有资产防误删盘点",
        "check": "对照原图逐项盘点赠品角标/实物、核心卖点条与品牌标识；尊重商家风格偏好，但未经商家明确确认不得擅自删除原图既有资产。",
    },
    {
        "id": "person_gender_and_compliance",
        "title": "含人物款性别、体态与合规核验",
        "check": "含人物款单独放大复核人物性别、体态、穿搭风格与合规尺度，排查直接参考含旧人物原图导致的性别/体态惯性残留。",
    },
    {
        "id": "shape_and_text_fidelity",
        "title": "商品结构与文字保真核验",
        "check": "核对商品外形比例、配件数量、颜色材质与画面全部文字，无结构变形、多件缺件或伪造错字。",
    },
]


def fit_pair_for_display(before_image, after_image):
    """Align before/after display copies to a shared display height without altering originals."""
    orig_before = before_image.size
    orig_after = after_image.size
    if orig_before == orig_after:
        return before_image, after_image, orig_before, orig_after
    bh, ah = orig_before[1], orig_after[1]
    if min(bh, ah) >= 800:
        target_h = min(bh, ah, 1024)
    else:
        target_h = min(max(bh, ah), 1024)

    def scale_to_height(image):
        if image.height == target_h:
            return image
        new_w = max(1, round(image.width * target_h / image.height))
        return image.resize((new_w, target_h), RESAMPLE)

    return scale_to_height(before_image), scale_to_height(after_image), orig_before, orig_after


def detail_row(label, before_path, after_path):
    with Image.open(before_path) as before_img:
        before_image = before_img.convert("RGB")
    with Image.open(after_path) as after_img:
        after_image = after_img.convert("RGB")
    orig_before, orig_after = before_image.size, after_image.size
    for image in (before_image, after_image):
        if image.width > DETAIL_W:
            image.thumbnail((DETAIL_W, DETAIL_W * 4))
    if before_image.width != after_image.width and min(before_image.width, after_image.width) > 0:
        target_w = min(before_image.width, after_image.width)
        before_image = before_image.resize(
            (target_w, max(1, round(before_image.height * target_w / before_image.width))), RESAMPLE
        ) if before_image.width != target_w else before_image
        after_image = after_image.resize(
            (target_w, max(1, round(after_image.height * target_w / after_image.width))), RESAMPLE
        ) if after_image.width != target_w else after_image
    dim_note = f"（原 {orig_before[0]}×{orig_before[1]} → 新 {orig_after[0]}×{orig_after[1]}）"
    return label + " " + dim_note, before_image, after_image, orig_before, orig_after


def _slot_stage(after_path, key, pid, verification, uploads):
    check = verification.get(str(pid)) or {}
    receipt = uploads.get(key) or {}
    stage = "本地样张"
    if receipt.get("status") == "succeeded" and receipt.get("sha256") == file_sha(after_path):
        stage = "有上传回执"
        proof = (check.get("verifiedAssets") or {}).get(key) or {}
        if (check.get("ok") and proof.get("sha256") == receipt["sha256"]
                and proof.get("imgUrl") == common.clean_url(receipt["imgUrl"])):
            stage = "编辑详情已核对"
    return stage


def build_detail_compare(run, product, comparisons, font, font_note, *, verification=None, uploads=None, return_slots=False):
    pid = int(product["productId"])
    title = str(product.get("title") or "")
    rows = []
    slot_meta = []
    verification = verification or {}
    uploads = uploads or {}
    for index, image in enumerate(product.get("detailImages") or [], 1):
        before_path = run / "sources" / ((image.get("sourceKey") or common.image_key(image["currentUrl"])) + ".img")
        after_path = run / "generated" / (image["key"] + ".png")
        if not before_path.exists() or not after_path.exists():
            continue
        label, before_disp, after_disp, orig_before, orig_after = detail_row("详情页 %d" % index, before_path, after_path)
        rows.append((label, before_disp, after_disp))
        slot_meta.append({
            "productId": pid,
            "title": title,
            "key": image["key"],
            "group": "detail",
            "slotType": "detail",
            "position": index,
            "stage": _slot_stage(after_path, image["key"], pid, verification, uploads),
            "beforeSize": [orig_before[0], orig_before[1]],
            "afterSize": [orig_after[0], orig_after[1]],
        })
    if not rows:
        return (None, []) if return_slots else None
    row_height = max(max(before.height, after.height) for _, before, after in rows)
    cell_width = max(max(before.width, after.width) for _, before, after in rows)
    canvas_w = MARGIN * 2 + cell_width * 2 + GAP
    canvas_h = TITLE_H + len(rows) * (ROW_LABEL_H + row_height + GAP) + MARGIN
    canvas = Image.new("RGB", (canvas_w, canvas_h), "white")
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (MARGIN, 14),
        "%d %s（详情页换新 左前右后）" % (pid, title[:34]),
        fill="black",
        font=font,
    )
    y = TITLE_H
    for label, before_image, after_image in rows:
        draw.text((MARGIN, y + 8), label, fill="#333333", font=font_note)
        y += ROW_LABEL_H
        canvas.paste(before_image, (MARGIN, y))
        canvas.paste(after_image, (MARGIN + cell_width + GAP, y))
        draw.rectangle(
            [MARGIN, y, MARGIN + before_image.width - 1, y + before_image.height - 1],
            outline="#bbbbbb",
        )
        draw.rectangle(
            [MARGIN + cell_width + GAP, y,
             MARGIN + cell_width + GAP + after_image.width - 1, y + after_image.height - 1],
            outline="#e0533d",
        )
        draw.text((MARGIN + 6, y + 6), "前", fill="#333333", font=font_note)
        draw.text((MARGIN + cell_width + GAP + 6, y + 6), "后", fill="#e0533d", font=font_note)
        y += row_height + GAP
    out = comparisons / ("%d-detail-compare.png" % pid)
    canvas.save(out, "PNG")
    print("built", out, canvas.size, flush=True)
    for item in slot_meta:
        item["compareSheet"] = str(out)
    return (out, slot_meta) if return_slots else out


def validate_plan_product(product):
    missing = []
    if not isinstance(product, dict):
        return ["product(object)"]
    if product.get("productId") in (None, ""):
        missing.append("productId")
    positions = product.get("positions")
    if not isinstance(positions, list):
        missing.append("positions(list)")
    else:
        for idx, position in enumerate(positions, 1):
            if not isinstance(position, dict):
                missing.append(f"positions[{idx}](object)")
                continue
            if not position.get("key"):
                missing.append(f"positions[{idx}].key")
            if not position.get("sourceKey") and not position.get("url"):
                missing.append(f"positions[{idx}].sourceKey|url")
    return missing


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("product_ids", nargs="*")
    parser.add_argument("--sample", type=int, help="抽取不同商品，每件展示一个已就绪的主图对照")
    parser.add_argument("--qa-checklist", action="store_true", help="输出上传前通用质检清单 comparisons/preupload-qa.json")
    args = parser.parse_intermixed_args(argv[1:])
    if args.sample is not None and not 1 <= args.sample <= 60:
        parser.error("--sample 需要 1–60 个商品")
    run = args.run_dir.resolve()
    job = common.load_job(run)
    plan = common.load_json(run / "plan-batch.json")
    if not plan:
        raise SystemExit("missing plan-batch.json; run build_plan.py first")
    identity = common.load_json(run / "identity.json") or {
        "shopName": job["shopName"],
        "venderId": job["venderId"],
    }
    sources = run / "sources"
    generated = run / "generated"
    comparisons = run / "comparisons"
    comparisons.mkdir(exist_ok=True)
    font, font_note, font_small = fonts()
    verification = common.load_json(run / "final-verification.json") or {}
    uploads = common.load_json(run / "uploads.json") or {}

    overview_rows = []
    compared_products = set()
    qa_slots = []
    built_sheets = []
    overview_files = []
    for product in common.plan_products(plan, args.product_ids):
        if args.sample and len(overview_rows) >= args.sample:
            break
        missing_fields = validate_plan_product(product)
        if missing_fields:
            pid_label = product.get("productId", "unknown") if isinstance(product, dict) else "unknown"
            raise SystemExit(
                f"plan-batch.json 商品 {pid_label} 缺少必需字段：{', '.join(missing_fields)}"
            )
        pid = int(product["productId"])
        title = str(product.get("title") or "")
        rows = []
        for position in product["positions"]:
            key = position["key"]
            source_key = position.get("sourceKey") or common.image_key(position["url"])
            before_path = sources / (source_key + ".img")
            after_path = generated / (key + ".png")
            if not before_path.exists() or not after_path.exists():
                continue
            stage = _slot_stage(after_path, key, pid, verification, uploads)
            with Image.open(before_path) as before_img:
                before_image = before_img.convert("RGB")
            with Image.open(after_path) as after_img:
                after_image = after_img.convert("RGB")
            before_disp, after_disp, orig_before, orig_after = fit_pair_for_display(before_image, after_image)
            group = str(position.get("group") or "default")
            slot_pos = position.get("position") if position.get("position") is not None else "pos1"
            size_note = f"（原 {orig_before[0]}×{orig_before[1]} → 新 {orig_after[0]}×{orig_after[1]}）"
            rows.append(
                (
                    slot_label(group, slot_pos) + " · " + stage + " " + size_note,
                    before_disp,
                    after_disp,
                )
            )
            qa_slots.append(
                {
                    "productId": pid,
                    "title": title,
                    "key": key,
                    "group": group,
                    "position": slot_pos,
                    "stage": stage,
                    "beforeSize": [orig_before[0], orig_before[1]],
                    "afterSize": [orig_after[0], orig_after[1]],
                    "compareSheet": None if args.sample else str(comparisons / ("%d-compare.png" % pid)),
                }
            )
            if args.sample:
                break
        if product.get("detailImages") and not args.sample:
            detail_sheet, detail_slots = build_detail_compare(
                run, product, comparisons, font, font_note,
                verification=verification, uploads=uploads, return_slots=True,
            )
            if detail_sheet is not None:
                built_sheets.append(str(detail_sheet))
                qa_slots.extend(detail_slots)
                compared_products.add(pid)
        if not rows:
            if not product.get("detailImages"):
                print("skip", pid, "no local before/after pair", flush=True)
            continue
        compared_products.add(pid)

        row_height = max(max(before.height, after.height) for _, before, after in rows)
        cell_width = max(max(before.width, after.width) for _, before, after in rows)
        canvas_w = MARGIN * 2 + cell_width * 2 + GAP
        canvas_h = TITLE_H + len(rows) * (ROW_LABEL_H + row_height + GAP) + MARGIN
        canvas = Image.new("RGB", (canvas_w, canvas_h), "white")
        draw = ImageDraw.Draw(canvas)
        draw.text(
            (MARGIN, 14),
            "%d %s（主图换新 左前右后）" % (pid, title[:36]),
            fill="black",
            font=font,
        )
        y = TITLE_H
        for label, before_image, after_image in rows:
            draw.text((MARGIN, y + 8), label, fill="#333333", font=font_note)
            y += ROW_LABEL_H
            canvas.paste(before_image, (MARGIN, y))
            canvas.paste(after_image, (MARGIN + before_image.width + GAP, y))
            draw.rectangle(
                [MARGIN, y, MARGIN + before_image.width - 1, y + before_image.height - 1],
                outline="#bbbbbb",
                width=1,
            )
            draw.rectangle(
                [
                    MARGIN + before_image.width + GAP,
                    y,
                    MARGIN + before_image.width + GAP + after_image.width - 1,
                    y + after_image.height - 1,
                ],
                outline="#e0533d",
                width=1,
            )
            draw.text((MARGIN + 6, y + 6), "前", fill="#333333", font=font_note)
            draw.text(
                (MARGIN + before_image.width + GAP + 6, y + 6), "后", fill="#e0533d", font=font_note
            )
            y += row_height + GAP
        if not args.sample:
            out = comparisons / ("%d-compare.png" % pid)
            canvas.save(out, "PNG")
            built_sheets.append(str(out))
            print("built", out, canvas.size, flush=True)

        thumbs = []
        for _, before_image, after_image in rows[:3]:
            before_thumb = before_image.copy()
            before_thumb.thumbnail((THUMB, THUMB))
            after_thumb = after_image.copy()
            after_thumb.thumbnail((THUMB, THUMB))
            thumbs.append((before_thumb, after_thumb))
        overview_rows.append((pid, title, thumbs, rows[0][0]))

    def save_overview_sheet(chunk, out_path, title_suffix=""):
        label_w = 430
        row_h = (
            max(
                max(before.height, after.height)
                for _, _, thumbs, _ in chunk
                for before, after in thumbs
            )
            + 8
        )
        row_h = max(row_h, 60)
        pair_w = THUMB * 2 + 6
        canvas_w = MARGIN * 2 + label_w + max(len(row[2]) for row in chunk) * pair_w
        canvas_h = 46 + len(chunk) * row_h
        canvas = Image.new("RGB", (canvas_w, canvas_h), "white")
        draw = ImageDraw.Draw(canvas)
        draw.text(
            (MARGIN, 10),
            "%s %d 条商品主图对照%s（左原图 右本地成图；买家端未核验）"
            % (identity["shopName"], len(chunk), title_suffix),
            fill="black",
            font=font,
        )
        y = 46
        for pid, title, thumbs, first_slot in chunk:
            draw.text(
                (MARGIN, y + 6), "%d %s" % (pid, title[:22]), fill="#333333", font=font_small
            )
            if args.sample:
                draw.text((MARGIN, y + 30), first_slot, fill="#333333", font=font_small)
            x = MARGIN + label_w
            for before, after in thumbs:
                canvas.paste(before, (x, y))
                draw.rectangle([x, y, x + before.width - 1, y + before.height - 1], outline="#bbbbbb")
                canvas.paste(after, (x + before.width + 6, y))
                draw.rectangle(
                    [
                        x + before.width + 6,
                        y,
                        x + before.width + 6 + after.width - 1,
                        y + after.height - 1,
                    ],
                    outline="#e0533d",
                )
                x += pair_w
            y += row_h
            draw.line([(MARGIN, y), (canvas_w - MARGIN, y)], fill="#dddddd")
        canvas.save(out_path, "PNG")
        print("overview saved:", out_path, canvas.size)

    if (args.sample and overview_rows) or 1 < len(overview_rows) <= 60:
        out = run / (f"sample-{args.sample}-products.png" if args.sample else "all-links-overview.png")
        save_overview_sheet(overview_rows, out)
        overview_files.append(str(out))
    elif len(overview_rows) > 60:
        page_size = 30
        total_pages = (len(overview_rows) + page_size - 1) // page_size
        for page_idx in range(total_pages):
            chunk = overview_rows[page_idx * page_size:(page_idx + 1) * page_size]
            out = run / f"all-links-overview-p{page_idx + 1}.png"
            save_overview_sheet(chunk, out, title_suffix=f" 第{page_idx + 1}/{total_pages}页")
            overview_files.append(str(out))

    if args.qa_checklist:
        qa_path = comparisons / "preupload-qa.json"
        qa_payload = {
            "schemaVersion": 1,
            "shopName": identity["shopName"],
            "comparedProducts": len(compared_products),
            "comparedSlots": len(qa_slots),
            "comparisonSheets": built_sheets,
            "overviewFiles": overview_files,
            "checks": PREUPLOAD_QA_CHECKS,
            "slots": qa_slots,
        }
        common.save_json(qa_path, qa_payload)
        print("qa checklist saved:", qa_path, "products=%d slots=%d" % (len(compared_products), len(qa_slots)), flush=True)


if __name__ == "__main__":
    main(sys.argv)
