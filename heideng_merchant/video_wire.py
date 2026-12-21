"""Video wire format and whole-file checks adapted from LTS4AI integration cf480884."""
import hashlib, json, os, re, sys, tempfile, urllib.request
from pathlib import Path
from . import media_assets as lts4ai_assets
from .media_catalog import ORIGIN, NoRedirect, money, fmt


ROOT = "/v1/videos"
TASK_ID = re.compile(r"vid_[0-9a-f]{32}")
ORDER = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
MAX_VIDEO = 144 * 1024 * 1024


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError("视频 JSON 含重复字段")
        obj[k] = v
    return obj


def _payload(args, origin=None, key=None, *, prepared=None):
    obj = prepared if prepared is not None else json.loads(Path(args.payload).read_text(encoding="utf-8-sig"),object_pairs_hook=_unique)
    if not isinstance(obj, dict) or obj.get("model", args.model) != args.model:
        raise ValueError("请检查 JSON 对象和完整模型 ID")
    obj["model"] = args.model
    if args.model in ("minimax-h3-15s", "minimax-h3-30s") and not ({"seconds", "duration"} & obj.keys()):
        obj["seconds"] = 15 if args.model.endswith("-15s") else 30
    if origin is not None:lts4ai_assets.attach(obj, lts4ai_assets.local_files(args), origin, key)
    content = obj.get("content", [])
    if not isinstance(content, list) or ("content" in obj and not content):
        raise ValueError("content 应为非空数组")
    if not all(isinstance(item, dict) for item in content):
        raise ValueError("content 中的每一项须为对象")
    texts = [item.get("text") for item in content if item.get("type") == "text"]
    if "prompt" in obj:
        texts.append(obj["prompt"])
    optional = args.model in ("kling-4.5-480p", "kling-4.5-1080p") and any(
        k in obj for k in ("first_frame_image", "input_reference", "image"))
    if not texts and optional:
        texts.append("")
    if len(texts) != 1 or not isinstance(texts[0], str) or (not texts[0].strip() and not optional):
        raise ValueError("仅提供一个提示词，使用 prompt 或 content 中的 text")
    first = sum(k in obj for k in ("input_reference", "first_frame_image", "image"))
    last = int("last_frame_image" in obj)
    refs = int("reference_image" in obj)
    for item in content:
        if item.get("role") == "first_frame":
            first += 1
        elif item.get("role") == "last_frame":
            last += 1
        elif item.get("type") != "text":
            refs += 1
    if first > 1 or last > first or (first and refs) or ("reference_image" in obj and refs > 1):
        raise ValueError("请检查首尾帧数量，首尾帧与普通参考素材不可混用")
    for a, b in (("seconds", "duration"), ("ratio", "aspect_ratio")):
        if a in obj and b in obj:
            raise ValueError(f"{a} 和 {b} 不能同时传入")
    _materials(obj)
    body = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(body) > 256 * 1024:
        raise ValueError("视频请求体超过 256 KiB")
    return body


def _request(origin, key, path, body=None, order=None):
    if origin != ORIGIN:raise ValueError("仅限正式服务")
    headers = {"Authorization": "Bearer " + key, "User-Agent": "LTS4AI-video-client/1.0"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if order is not None:
        headers["Idempotency-Key"] = order
    req = urllib.request.Request(origin + path, data=body, headers=headers)
    return urllib.request.build_opener(NoRedirect()).open(req, timeout=180 if path.endswith("/content") else 30)


def _json(response):
    raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError("视频接口响应过大")
    from decimal import Decimal
    data = json.loads(raw, object_pairs_hook=_unique, parse_float=Decimal)
    if not isinstance(data, dict):
        raise ValueError("视频接口响应格式异常")
    return data


def _materials(obj):
    links = []
    for field, role in (("first_frame_image", "first_frame"), ("input_reference", "first_frame"),
                        ("image", "first_frame"), ("last_frame_image", "last_frame"),
                        ("reference_image", "reference_image")):
        if field in obj:
            links.append((role, obj[field]))
    for item in obj.get("content", []):
        if item.get("type") == "text":
            continue
        field = item.get("type")
        if field not in ("image_url", "video_url", "audio_url") or not isinstance(item.get(field), dict):
            raise ValueError("素材数据不完整，未提交")
        links.append((item.get("role"), item[field].get("url")))
    counts = {"images": 0, "videos": 0, "audios": 0, "first_frame": 0, "last_frame": 0}
    for role, url in links:
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("请用 --image 等附件参数传本地文件，助手会处理临时上传。未提交。")
        if role in ("first_frame", "last_frame"):
            counts[role] += 1
            counts["images"] += 1
        elif role in ("reference_image", "reference_video", "reference_audio"):
            counts[role[10:] + "s"] += 1
        else:
            raise ValueError("请核对参考素材角色，未提交")
    return counts


def cny(data):
    if data.get('currency')!='CNY' or 'amount_cny' not in data:
        raise ValueError('没有明确的人民币金额，停止提交')
    return dict(currency='CNY',amount_cny=fmt(money(data['amount_cny'])))


def _task(data, expected_id=None, model=None):
    tid = data.get("id", data.get("task_id"))
    if (not isinstance(tid, str) or not TASK_ID.fullmatch(tid)
            or data.get("task_id", tid) != tid or (expected_id and tid != expected_id)
            or (model and data.get("model") != model)):
        raise ValueError("任务编号或模型不匹配，请核对原单")
    if data.get("status") not in ("queued", "in_progress", "completed", "failed"):
        raise ValueError("任务状态不明确，请继续核对原单")
    if data.get("billing_status") not in ("held", "charged", "released"):
        raise ValueError("结算状态不明确，请继续核对原单")
    job = {"id": tid, "status": data["status"], "billing_status": data["billing_status"],
           **cny(data)}
    if isinstance(data.get("model"), str) and re.fullmatch(r"[\w.-]{1,96}", data["model"]):
        job["model"] = data["model"]
    if job["status"] == "in_progress" and job["billing_status"] == "charged":
        job["retrieving"] = True
    if data.get("message") == "结果核对中，请勿重新生成":
        job["reconciling"] = True
    if type(data.get("progress")) is int and 0 <= data["progress"] <= 100:
        job["progress"] = data["progress"]
    return job


def _new_file(path):
    if path and (not path.parent.is_dir() or os.path.lexists(path)):
        raise ValueError("请使用已有目录下的新文件名，避免覆盖回执或成片")


def _complete_mp4(path, total):
    # A chunked transfer can end without a Content-Length. Verify outer box boundaries.
    with path.open("rb") as f:
        kinds = set()
        while f.tell() < total:
            start = f.tell()
            header = f.read(8)
            if len(header) != 8 or (not start and header[4:] != b"ftyp"):
                return False
            size = int.from_bytes(header[:4], "big")
            if size == 1:
                extended = f.read(8)
                if len(extended) != 8:
                    return False
                size = int.from_bytes(extended, "big")
            elif size == 0:
                size = total - start
            if size < f.tell() - start or start + size > total:
                return False
            if header[4:] in (b"moov", b"mdat") and size > f.tell() - start:
                kinds.add(header[4:])
            f.seek(start + size)
        return kinds == {b"moov", b"mdat"}


def save_mp4(response, output):
    """只保存完整 MP4。保留原始字节，独占发布，失败时清理临时文件。"""
    _new_file(output)
    if (response.status != 200 or response.headers.get_content_type() != "video/mp4"
            or response.headers.get("Content-Range") is not None):
        raise ValueError("未返回完整 MP4，请稍后下载原任务")
    sizes = response.headers.get_all("Content-Length", [])
    if sizes and (len(sizes) != 1 or not re.fullmatch(r"[0-9]{1,10}", sizes[0])
                  or not 512 < int(sizes[0]) <= MAX_VIDEO):
        raise ValueError("视频长度无效")
    total = 0
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        tmp = Path(folder) / "content.part"
        with tmp.open("xb") as f:
            while chunk := response.read(256 * 1024):
                total += len(chunk)
                if total > MAX_VIDEO:
                    raise ValueError("文件过大")
                digest.update(chunk)
                f.write(chunk)
        if total <= 512 or (sizes and total != int(sizes[0])):
            raise ValueError("文件不完整，请重新下载原任务")
        if not _complete_mp4(tmp, total):
            raise ValueError("MP4 结构异常，请重新下载原任务")
        # Same filesystem, no replacement even if another writer won the race.
        os.link(tmp, output)
    return {"bytes": total, "sha256": digest.hexdigest()}
