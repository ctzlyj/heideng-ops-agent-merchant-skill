"""JD SmartShop (智铺) POP homepage headless decoration workflow, gates, and HTML slice compositor.

Implements the 7-step public-network SmartShop POP decoration workflow validated across
4 cross-category live POP shops (HD-a21c380117a47773 & HD-e920adab0643b67f):
1. Dual-mode routing (benchmark-replica vs autonomous-design) & per-platform benchmark capture plan
   (mobile target ALWAYS captures benchmark real M-site via 2-step warm-up + dual scroll; PC-1920 only for independent PC).
2. Headless zero-focus (--headless=new, graceful CloseMainWindow 3s disk flush on foreground account switch)
   + sub-account noOperateAuth block + FuseDecoratePageService.indexPageData.hideTabPlatform auto-routing.
3. 100% on-sale & in-stock SKU gate + /imgzone/ watermark-free original asset conversion & endorsement lock
   (strictly forbids /n0/, /n1/.. watermarked thumbnails or pure text-to-image SKU fabrication).
4. Image channel priority (host-builtin reference edit <=6 concurrency ¥0 -> intranet zero-quote override ->
   LTS4AI RMB quote confirmation) + HTML 1125px/1920px compositor (height <=1850px, <1.9MB, exact aspect ratio)
   with DOM getBoundingClientRect pixel hotspots + mandatory pre-upload 4-check Visual QA gate.
5. Brand-new unpublished draft assembly with all 24 mobile & 1920px PC DOM pitfall protections + reload persistence check.
6. Official preview export (skipping leading virtual .png marketing placeholders) + JD App QR code + mandatory user confirmation gate.
7. Headless publish + brand-new shop 3-step 'sync to PC' unlock & 2nd-publish loop (or sync-OFF protection for independent PC shops)
   + anonymous headless buyer mobile M-site & PC live verification.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .safety import SafetyError, atomic_json, file_sha, is_linked, read_json, safe_join

MODES = ("benchmark-replica", "autonomous-design")
PLATFORMS = ("mobile", "pc-1920")
PC_CHOICES = ("mobile-sync", "dual-independent", "pc-1920-only")

MOBILE_SLICE_WIDTH = 1125
PC_SLICE_WIDTH = 1920
MAX_SLICE_HEIGHT = 1850
MAX_SLICE_BYTES = int(1.9 * 1024 * 1024)  # < 1.9 MiB hard ceiling (below 2 MiB gallery limit)
MAX_ASPECT_RATIO_DRIFT = 0.03
MAX_IMAGE_CONCURRENCY = 6
MAX_SMART_SHELF_TITLE_CHARS = 7
MAX_DRAFT_TITLE_CHARS = 20
MIN_HOTSPOT_DRAG_PX = 44
MULTI_COL_MIN_WIDTH_FOR_INSET_PX = 64
MULTI_COL_SAFE_INSET_PX = 8
PREVIEW_CONFIRM_WORD = "PREVIEW_CONFIRMED"

VISUAL_QA_CHECKS = (
    "noPlatformWatermark",
    "noProductDeformationOrGarbledText",
    "noContainerCrop",
    "noOrphanSingleCharLine",
)

WORKFLOW_STEPS = (
    {"step": 1, "id": "mode-and-benchmark-routing", "name": "双模式与按端对位标杆抓取"},
    {"step": 2, "id": "headless-auth-and-pc-permission", "name": "无头零抢占切号落盘与权限分流"},
    {"step": 3, "id": "onsale-sku-and-imgzone-assets", "name": "在售有货商品与无水印原图背书锁定"},
    {"step": 4, "id": "channel-html-slices-and-visual-qa", "name": "分级生图、HTML热区直出与逐张读图质检"},
    {"step": 5, "id": "safe-draft-24-dom-guards-and-reload", "name": "新建未发布草稿24项DOM防坑装填与重载核验"},
    {"step": 6, "id": "official-preview-and-user-gate", "name": "官方真机去虚拟头预览与扫码确认门禁"},
    {"step": 7, "id": "publish-pcsync-and-buyer-verify", "name": "无头发布、新店双发同步PC闭环与买家双端终验"},
)

PITFALL_REGISTRY = (
    {"id": 1, "area": "session", "name": "前台进程占用Profile锁", "guard": "graceful_flush_foreground_browser"},
    {"id": 2, "area": "session", "name": "强杀进程丢刚切主账号内存登录态", "guard": "CloseMainWindow+3s落盘禁taskkill/F"},
    {"id": 3, "area": "session", "name": "有头浏览器弹窗抢占桌面焦点", "guard": "headless=True + --headless=new"},
    {"id": 4, "area": "auth", "name": "子账号进智铺跳noOperateAuth无写权限", "guard": "evaluate_smartshop_access"},
    {"id": 5, "area": "benchmark", "name": "直访M站跳下载App引导页", "guard": "同iPhone上下文shop.m根路径带店号同源预热3秒再进/shop/home"},
    {"id": 6, "area": "benchmark", "name": "标杆PC/M不同步且仅滚window漏懒加载图", "guard": "装手机必抓M站+window与taro-scroll-view-core标签双层滚动+去avif"},
    {"id": 7, "area": "routing", "name": "独立PC权限分流判断", "guard": "XHR拦截FuseDecoratePageService.indexPageData解析data.data.hideTabPlatform"},
    {"id": 8, "area": "publish", "name": "纯新店同步至PC开关灰显锁死且单开不推PC/独立PC防反冲", "guard": "plan_pc_sync_publish_sequence + 二次确认弹窗点击"},
    {"id": 9, "area": "list", "name": "智铺列表页/jdm/smartshop/list异步骨架屏6秒假空表", "guard": "wait_smartshop_list_ready(.jd-switch/.ant-switch)"},
    {"id": 10, "area": "assets", "name": "n0/n1缩略图带半透明平台水印污染生图", "guard": "to_imgzone_watermark_free_url"},
    {"id": 11, "area": "assets", "name": "纯文生图丢失代言人/丝印或捏造无货商品", "guard": "filter_eligible_skus + lock_product_assets"},
    {"id": 12, "area": "channel", "name": "超6路生图并发503及内外网核价通道错配", "guard": "resolve_generation_channel(concurrency<=6)"},
    {"id": 13, "area": "slice", "name": "切片超1850高或超1.9MB被图库拒传或压缩发糊", "guard": "validate_slice_spec"},
    {"id": 14, "area": "qa", "name": "HTML容器比例不符object-fit裁掉底部副标题及单字孤行", "guard": "validate_slice_spec + require_visual_qa_passed"},
    {"id": 15, "area": "mobile-dom", "name": "纯新店首进全屏新手遮罩.J_editorGuideOverlay拦点击", "guard": "dismiss_new_shop_guide_overlay"},
    {"id": 16, "area": "mobile-dom", "name": "右侧楼层抽屉.J_layoutModule右移出视口伪可见", "guard": "left < innerWidth - 40 + .cd-icons-quiNav + dd[data-module-floorid]"},
    {"id": 17, "area": "mobile-dom", "name": "左侧2512px模块库掉出960视口及旧.J_moduleConfigContainer残留", "guard": ".J_dragItem[data-tpl-id]滚入120..820逆序拖拽 + :visible.last + .cd-btn-ok.J_btnOK单层保存"},
    {"id": 18, "area": "mobile-dom", "name": "图库误点旧图、重复传图叠双.J_imgWap及.J_modalOverlay淡出吞点击", "guard": "_deleteImg清空 + .J_openImgCenter/input.J_fileUpload/.J_sourceList li前缀匹配 + .cd-link-tool搜SKU勾选"},
    {"id": 19, "area": "mobile-dom", "name": "热区弹窗挂载延迟、0.3x画布<44px丢弃及多列窄距撞缩放手柄", "guard": "compute_safe_hotspot_drag_box(>=44px, >64px内缩8px) + J_openUrlCenter递增"},
    {"id": 20, "area": "mobile-dom", "name": "智能商品M站超8字截断、货架卡锁定块上方及预览顶部虚拟png占位", "guard": "标题<=7字+textarea.J_sku-textarea录入 + window._ModuleBarV2.state.floorDatas.floors校验 + preview/m子iframe去虚拟png"},
    {"id": 21, "area": "pc-dom", "name": "独立PC端1920编辑器居中模态配置面板差异", "guard": ".J_layoutModule dd i[data-type=set] -> .cd-module-form-wrap.show"},
    {"id": 22, "area": "pc-dom", "name": "PC店招/热区剩1张图禁删直传叠双图及1920x110超扁店招热区", "guard": "hover图片对input[type=file][data-action=_replaseImg]直接set_input_files + 店招切热区页签纵向拉满"},
    {"id": 23, "area": "pc-dom", "name": "PC导航拾色器.canvas-color-picker.popup用fill无效且遮挡保存", "guard": "HTMLInputElement原生value setter + input/change + 隐藏popup"},
    {"id": 24, "area": "pc-dom", "name": "PC全屏轮播默认非1920宽且留10px白缝", "guard": "轮播与导航marginBottom=0且宽设1920"},
)

_WATERMARKED_JD_PATH_RE = re.compile(r"/(?:n(?:0|[1-9]|1[0-2])|img|popWaterMark)/(?:s\d+x\d+_)?(?=jfs/)", re.I)
_JD_CDN_HOST_RE = re.compile(r"^(?:https?:)?//(img\d+\.360buyimg\.com)/", re.I)
_AVIF_SUFFIX_RE = re.compile(r"\.avif(?=$|[?#])", re.I)
_BANG_RESIZE_RE = re.compile(r"!(?:q\d+|cc_\d+x\d+|webp).*$", re.I)
_SHOP_ID_PATTERNS = (
    re.compile(r"[?&]shopId=(\d{4,20})\b", re.I),
    re.compile(r"mall\.jd\.com/index-(\d{4,20})\.html", re.I),
    re.compile(r"shop\.m\.jd\.com/\?[^#]*\bshopId=(\d{4,20})\b", re.I),
    re.compile(r"shop\.m\.jd\.com/shop/home/(\d{4,20})\b", re.I),
    re.compile(r'"shopId"\s*:\s*"?(\d{4,20})"?'),
    re.compile(r"shopId\s*[:=]\s*['\"]?(\d{4,20})['\"]?"),
)
_ITEM_URL_RE = re.compile(r"(?:item\.jd\.com|item\.m\.jd\.com/product)/(\d{5,20})\.html", re.I)


def canonical_digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Step 1: Dual-mode & per-platform benchmark routing (Pitfalls 5 & 6)
# ---------------------------------------------------------------------------
def strip_avif_url(url: str) -> str:
    """Strip .avif and CDN quality/crop suffixes to recover original raster asset URL."""
    text = str(url or "").strip()
    if not text:
        return ""
    if text.startswith("//"):
        text = "https:" + text
    text = _BANG_RESIZE_RE.sub("", text)
    text = _AVIF_SUFFIX_RE.sub("", text)
    return text


def extract_benchmark_shop_id(benchmark_input: str | int | None, html_text: str = "") -> dict[str, Any]:
    """Extract benchmark shopId from numeric ID, PC mall URL, M-site URL, or JD item URL + page HTML."""
    raw = str(benchmark_input or "").strip()
    if not raw:
        raise ValueError("缺少标杆店铺链接或店铺编号")
    if raw.isdecimal() and 4 <= len(raw) <= 20:
        return {"shopId": raw, "sourceKind": "shop-id", "skuId": None, "needsItemPageLookup": False}
    for pattern in _SHOP_ID_PATTERNS:
        match = pattern.search(raw)
        if match:
            kind = "msite-url" if "m.jd.com" in raw.lower() else "pc-shop-url"
            return {"shopId": match.group(1), "sourceKind": kind, "skuId": None, "needsItemPageLookup": False}
    item_match = _ITEM_URL_RE.search(raw)
    if item_match:
        sku_id = item_match.group(1)
        if html_text:
            for pattern in _SHOP_ID_PATTERNS:
                hm = pattern.search(html_text)
                if hm:
                    return {"shopId": hm.group(1), "sourceKind": "item-url-resolved", "skuId": sku_id, "needsItemPageLookup": False}
        return {
            "shopId": None,
            "sourceKind": "item-url",
            "skuId": sku_id,
            "itemUrl": f"https://item.m.jd.com/product/{sku_id}.html",
            "needsItemPageLookup": True,
        }
    if html_text:
        for pattern in _SHOP_ID_PATTERNS:
            hm = pattern.search(html_text)
            if hm:
                return {"shopId": hm.group(1), "sourceKind": "html-resolved", "skuId": None, "needsItemPageLookup": False}
    raise ValueError(f"无法从标杆输入识别京东店铺编号或商品链接：{raw[:120]}")


def plan_autonomous_floors(shop_name: str = "", category_hint: str = "", eligible_skus: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Plan a 6-7 floor conversion journey when no benchmark shop is supplied."""
    skus = list(eligible_skus or [])
    hero_skus = [str(s["skuId"]) for s in skus[:2]]
    top_grid = [str(s["skuId"]) for s in skus[:4]]
    matrix_grid = [str(s["skuId"]) for s in skus[2:8]] or top_grid
    all_ids = [str(s["skuId"]) for s in skus[:12]]
    return [
        {"floorId": "F01", "moduleType": "carousel", "role": "首焦主视觉轮播", "generation": "ai-reference-poster", "skuIds": hero_skus, "marginBottom": 0},
        {"floorId": "F02", "moduleType": "hotspot", "role": "品牌背书与核心权益四宫格", "generation": "html-compositor", "columns": 4, "skuIds": top_grid[:4], "marginBottom": 0},
        {"floorId": "F03", "moduleType": "hotspot", "role": "镇店爆款主推海报", "generation": "ai-reference-poster", "skuIds": hero_skus[:1], "marginBottom": 0},
        {"floorId": "F04", "moduleType": "hotspot", "role": "核心卖点双列主推卡", "generation": "html-compositor", "columns": 2, "skuIds": top_grid[:2], "marginBottom": 0},
        {"floorId": "F05", "moduleType": "hotspot", "role": "核心场景视觉横幅", "generation": "ai-reference-poster", "skuIds": hero_skus[-1:], "marginBottom": 0},
        {"floorId": "F06", "moduleType": "hotspot", "role": "在售爆品矩阵宫格", "generation": "html-compositor", "columns": 2, "skuIds": matrix_grid[:4], "marginBottom": 0},
        {"floorId": "F07", "moduleType": "smart-products", "role": "热销推荐动态货架", "title": "本店热销精选", "skuIds": all_ids, "pinBelowLastVisualFloor": True},
    ]


def resolve_benchmark_capture_plan(
    target_platform: str,
    benchmark_input: str | int | None = None,
    *,
    benchmark_html: str = "",
    shop_name: str = "",
    category_hint: str = "",
    eligible_skus: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Route benchmark capture strictly by target platform (Pitfalls 5 & 6).

    - Decorating target MOBILE: regardless of whether benchmark_input is a PC shop URL, M-site URL,
      or item URL, ALWAYS extract benchmark shopId and capture the real M-site via 2-step warm-up
      + window & .taro-scroll-view-core dual scrolling. NEVER apply a benchmark PC page to mobile!
    - Decorating independent 1920px PC: capture benchmark PC shop page.
    - No benchmark supplied: route to autonomous-design 6-8 floor structure.
    """
    if target_platform not in PLATFORMS:
        raise ValueError(f"不支持的装修目标端：{target_platform}（仅支持 {PLATFORMS}）")
    if benchmark_input is None or not str(benchmark_input).strip():
        floors = plan_autonomous_floors(shop_name=shop_name, category_hint=category_hint, eligible_skus=eligible_skus)
        return {
            "mode": "autonomous-design",
            "targetPlatform": target_platform,
            "benchmark": None,
            "plannedFloors": floors,
        }
    parsed = extract_benchmark_shop_id(benchmark_input, html_text=benchmark_html)
    shop_id = parsed.get("shopId")
    if target_platform == "mobile":
        return {
            "mode": "benchmark-replica",
            "targetPlatform": "mobile",
            "capturePlatform": "mobile-msite",
            "forbidPcTemplateForMobile": True,
            "benchmark": {
                **parsed,
                "warmupUrl": f"https://shop.m.jd.com/?shopId={shop_id}" if shop_id else None,
                "warmupWaitSeconds": 3.0,
                "targetUrl": f"https://shop.m.jd.com/shop/home?shopId={shop_id}" if shop_id else None,
                "deviceProfile": "iPhone 14 Pro",
                "dualScrollContainers": ["window", "taro-scroll-view-core"],
                "stripAvifSuffix": True,
            },
        }
    return {
        "mode": "benchmark-replica",
        "targetPlatform": "pc-1920",
        "capturePlatform": "pc-1920",
        "forbidPcTemplateForMobile": True,
        "benchmark": {
            **parsed,
            "targetUrl": f"https://mall.jd.com/index-{shop_id}.html" if shop_id else None,
            "viewport": {"width": 1920, "height": 1080},
            "stripAvifSuffix": True,
        },
    }


# ---------------------------------------------------------------------------
# Step 2: Headless zero-focus, CloseMainWindow 3s flush & permission routing
# ---------------------------------------------------------------------------
def headless_launch_options(platform_kind: str = "mobile", *, headless: bool = True) -> dict[str, Any]:
    """Enforce headless=True + --headless=new zero-focus policy (Pitfall 3 & HD-e920adab0643b67f)."""
    if headless is not True:
        raise SafetyError("decoration-requires-headless-zero-focus")
    viewport = {"width": 1920, "height": 1080} if platform_kind == "pc-1920" else {"width": 1440, "height": 960}
    return {
        "headless": True,
        "viewport": viewport,
        "accept_downloads": True,
        "args": [
            "--headless=new",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--window-position=-32000,-32000",
        ],
    }


def _norm_profile_path(path: str | Path) -> str:
    raw = str(path or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    try:
        return os.path.normcase(str(Path(raw).resolve()))
    except OSError:
        return os.path.normcase(raw)


def _extract_user_data_dir_arg(command_line: str) -> str | None:
    text = str(command_line or "")
    for pattern in (
        r'--user-data-dir=(?:"([^"]+)"|\'([^\']+)\'|([^\s]+))',
        r'--user-data-dir\s+(?:"([^"]+)"|\'([^\']+)\'|([^\s]+))',
    ):
        match = re.search(pattern, text, re.I)
        if match:
            return next((g for g in match.groups() if g), None)
    return None


def _default_list_browser_processes() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" "
        "| Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    raw = (proc.stdout or "").strip() if proc is not None else ""
    if getattr(proc, "returncode", 1) != 0 or not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if isinstance(parsed, dict):
        return [parsed]
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _default_graceful_close_pid(pid: int) -> bool:
    """Send WM_CLOSE to top-level windows owned by pid (CloseMainWindow). Never TerminateProcess."""
    if os.name != "nt":
        return False
    WM_CLOSE = 0x0010
    user32 = ctypes.windll.user32
    closed_any = False

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _enum_cb(hwnd, _lparam):
        nonlocal closed_any
        owner_pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if owner_pid.value == pid and user32.IsWindowVisible(hwnd):
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            closed_any = True
        return True

    user32.EnumWindows(_enum_cb, 0)
    return closed_any


def graceful_flush_foreground_browser(
    profile_dir: str | Path,
    *,
    wait_seconds: float = 3.0,
    process_lister=None,
    window_closer=None,
    sleeper=time.sleep,
) -> dict[str, Any]:
    """Gracefully close ONLY a foreground main browser bound to profile_dir and flush 3s (Pitfalls 1-2).

    Never calls taskkill /F or TerminateProcess, preserving in-memory session cookies after
    switching from a sub-account to a main account, and never touches unrelated browser windows.
    """
    target_norm = _norm_profile_path(profile_dir)
    if not target_norm:
        raise ValueError("profile_dir 不能为空")
    lister = process_lister or _default_list_browser_processes
    closer = window_closer or _default_graceful_close_pid
    matched_pids: list[int] = []
    closed_pids: list[int] = []
    for proc in lister():
        cmd = str(proc.get("CommandLine") or "")
        if not cmd or "--type=" in cmd.lower():
            continue  # Skip renderer/GPU child processes; only target main browser process
        arg_dir = _extract_user_data_dir_arg(cmd)
        if not arg_dir or _norm_profile_path(arg_dir) != target_norm:
            continue
        pid = int(proc["ProcessId"])
        matched_pids.append(pid)
        if closer(pid):
            closed_pids.append(pid)
    flushed = bool(closed_pids)
    if flushed and wait_seconds > 0:
        sleeper(wait_seconds)
    return {
        "profileDir": str(profile_dir),
        "matchedMainPids": matched_pids,
        "gracefullyClosedPids": closed_pids,
        "flushWaitSeconds": wait_seconds if flushed else 0.0,
        "forceKilled": False,
    }


_NO_DECORATION_AUTH_TEXT_RE = re.compile(
    r"暂不具备店铺装修权限|没有店铺装修权限|无店铺装修权限|暂无店铺装修权限|无权操作店铺装修",
)
_DRAFT_TITLE_FORBIDDEN_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9\-_]+")


def is_smartshop_login_url(url: str) -> bool:
    """Return True when SmartShop redirected to a JD login wall (expired web session)."""
    host = (urlsplit(str(url or "")).hostname or "").lower()
    if not host:
        return False
    return host in ("passport.jd.com", "passport.shop.jd.com") or host.startswith("plogin.")


def sanitize_draft_title(title: str | None, *, default: str = "黑灯智铺草稿", max_chars: int = MAX_DRAFT_TITLE_CHARS) -> str:
    """Strip symbols rejected by ShopProjectService.createProject (code=201) and cap to <= 20 chars."""
    raw = str(title or "").strip()
    cleaned = _DRAFT_TITLE_FORBIDDEN_RE.sub("", raw)
    if not cleaned:
        cleaned = _DRAFT_TITLE_FORBIDDEN_RE.sub("", default) or "黑灯智铺草稿"
    return cleaned[: max(1, int(max_chars))]


def evaluate_smartshop_access(
    current_url: str,
    index_page_data: dict[str, Any] | None = None,
    *,
    explicit_pc_choice: str | None = None,
    page_text: str = "",
) -> dict[str, Any]:
    """Check login expiry, sub-account noOperateAuth / editor permission block & hideTabPlatform PC routing."""
    url = str(current_url or "")
    if is_smartshop_login_url(url):
        return {
            "ok": False,
            "status": "blocked-login-expired",
            "error": "smartshop-login-expired-relogin-required",
            "nextAction": "当前店铺浏览器网页登录态已过期（已跳转京东登录页），请先完成本店京麦重新登录，再继续智铺装修。",
        }
    if "nooperateauth" in url.lower() or _NO_DECORATION_AUTH_TEXT_RE.search(str(page_text or "")):
        return {
            "ok": False,
            "status": "blocked-subaccount-no-operate-auth",
            "error": "subaccount-no-smartshop-permission",
            "nextAction": "当前账号为无智铺装修操作权限的子账号（跳转 noOperateAuth 或提示暂不具备店铺装修权限）。请切换店铺主账号登录（切号后将优雅落盘 3 秒再无头接续），或由主账号在京麦子账号权限管理中开通店铺装修权限。",
        }
    if explicit_pc_choice is not None and explicit_pc_choice not in PC_CHOICES:
        raise ValueError(f"无效的 PC 装修模式选择：{explicit_pc_choice}（可选 {PC_CHOICES}）")
    data = dict(index_page_data or {})
    if isinstance(data.get("indexPageData"), dict):
        data = data["indexPageData"]
    hide_tab_platform = data.get("hideTabPlatform")
    # Default True (no independent PC whitelist) unless explicitly False
    if hide_tab_platform is False:
        if explicit_pc_choice is None:
            return {
                "ok": True,
                "status": "needs-pc-mode-decision",
                "hideTabPlatform": False,
                "independentPcAllowed": True,
                "askUserForPcChoice": True,
                "route": "ask-mobile-sync-or-independent-pc-1920",
                "prompt": "检测到本店已开通独立 1920px PC 端装修权限（hideTabPlatform=false）：请问本次仅装修手机端并同步 PC，还是手机端与 1920px 独立 PC 端分别独立定制？",
            }
        return {
            "ok": True,
            "status": "ready",
            "hideTabPlatform": False,
            "independentPcAllowed": True,
            "askUserForPcChoice": False,
            "route": explicit_pc_choice,
        }
    return {
        "ok": True,
        "status": "ready",
        "hideTabPlatform": True,
        "independentPcAllowed": False,
        "askUserForPcChoice": False,
        "route": "mobile-sync",
    }


# ---------------------------------------------------------------------------
# Step 3: On-sale & in-stock SKU gate + /imgzone/ watermark-free asset lock
# ---------------------------------------------------------------------------
def is_watermarked_jd_thumb(url: str) -> bool:
    """Return True if URL uses JD's watermarked /n0/, /n1/..n12/ or /popWaterMark/ path (Pitfall 10)."""
    text = str(url or "").strip()
    return bool(_WATERMARKED_JD_PATH_RE.search(text))


def to_imgzone_watermark_free_url(url: str, default_host: str = "img10.360buyimg.com") -> str:
    """Convert any JD CDN image URL or jfs/... key into watermark-free https://<host>/imgzone/jfs/... (Pitfall 10)."""
    cleaned = strip_avif_url(url)
    if not cleaned:
        raise ValueError("商品图片地址为空")
    host_match = _JD_CDN_HOST_RE.match(cleaned)
    host = host_match.group(1) if host_match else default_host
    if "jfs/" in cleaned:
        jfs_part = cleaned[cleaned.index("jfs/") :]
        return f"https://{host}/imgzone/{jfs_part}"
    if is_watermarked_jd_thumb(cleaned):
        cleaned = _WATERMARKED_JD_PATH_RE.sub("/imgzone/", cleaned)
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    raise ValueError(f"无法将非京东 jfs 图片转换为无水印 imgzone 原图：{url}")


def _sku_is_on_sale(item: dict[str, Any]) -> bool:
    if item.get("onSale") is True:
        return True
    if item.get("onSale") is False:
        return False
    for key in ("productStatusNew", "productStatus", "status", "skuStatus"):
        val = item.get(key)
        if isinstance(val, dict):
            val = val.get("productStatusNew") if "productStatusNew" in val else val.get("productStatus")
        if str(val) in ("103", "1", "on_sale", "ON_SALE"):
            return True
        if val is not None and str(val) in ("104", "101", "102", "0", "2", "off_sale", "OFF_SALE"):
            return False
    return False


def _sku_stock(item: dict[str, Any]) -> int:
    for key in ("stockNum", "stock", "availableStock", "vendibleStock"):
        if key in item and item[key] is not None:
            try:
                return int(item[key])
            except (TypeError, ValueError):
                return 0
    return 0


def filter_eligible_skus(products: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep ONLY real, currently on-sale AND in-stock SKUs (Pitfall 11)."""
    eligible: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen_skus: set[str] = set()
    for raw in products or []:
        if not isinstance(raw, dict):
            rejected.append({"item": raw, "reason": "invalid-record"})
            continue
        sku_id = str(raw.get("skuId") or "").strip()
        if not sku_id.isdecimal():
            rejected.append({"skuId": sku_id or None, "reason": "missing-or-invalid-sku-id"})
            continue
        if sku_id in seen_skus:
            continue
        if not _sku_is_on_sale(raw):
            rejected.append({"skuId": sku_id, "reason": "not-on-sale"})
            continue
        stock = _sku_stock(raw)
        if stock <= 0:
            rejected.append({"skuId": sku_id, "reason": "out-of-stock", "stock": stock})
            continue
        imgs = raw.get("images") or ([raw["imageUrl"]] if raw.get("imageUrl") else []) or ([raw["imgUrl"]] if raw.get("imgUrl") else [])
        if not imgs:
            rejected.append({"skuId": sku_id, "reason": "missing-source-image"})
            continue
        imgzone_urls = [to_imgzone_watermark_free_url(u) for u in imgs]
        seen_skus.add(sku_id)
        endorsement = list(raw.get("endorsementAssets") or [])
        eligible.append({
            "skuId": sku_id,
            "spuId": str(raw.get("spuId") or raw.get("productId") or ""),
            "title": str(raw.get("title") or raw.get("skuName") or raw.get("productName") or "").strip(),
            "price": str(raw.get("price") or raw.get("jdPrice") or ""),
            "stock": stock,
            "onSale": True,
            "imgzoneUrls": imgzone_urls,
            "primaryImgzoneUrl": imgzone_urls[0],
            "mobileUrl": f"https://item.m.jd.com/product/{sku_id}.html",
            "pcUrl": f"https://item.jd.com/{sku_id}.html",
            "endorsementLock": {
                "requiresOriginalReference": True,
                "forbidTextOnlyFabrication": True,
                "assets": endorsement,
                "preserveSpokespersonAndSilkPrint": True,
            },
        })
    return eligible, rejected


def audit_reference_urls(urls: list[str]) -> list[str]:
    """Verify every reference image URL is watermark-free /imgzone/ (never /n0/, /n1/.., or .avif)."""
    checked: list[str] = []
    for url in urls or []:
        text = str(url or "").strip()
        if not text:
            raise SafetyError("empty-reference-image-url")
        if is_watermarked_jd_thumb(text):
            raise SafetyError(f"watermarked-thumbnail-forbidden: {text}")
        if _AVIF_SUFFIX_RE.search(text):
            raise SafetyError(f"avif-reference-url-must-be-stripped: {text}")
        checked.append(text)
    if not checked:
        raise SafetyError("on-sale-product-reference-image-required")
    return checked


# ---------------------------------------------------------------------------
# Step 4: Channel priority, HTML compositor + hotspots & Visual QA gate
# ---------------------------------------------------------------------------
def enforce_concurrency_cap(requested: int | None = None) -> int:
    value = MAX_IMAGE_CONCURRENCY if requested is None else int(requested)
    if value < 1:
        raise ValueError("生图并发数至少为 1")
    return min(value, MAX_IMAGE_CONCURRENCY)


def resolve_generation_channel(
    state: Path | None,
    *,
    host_has_reference_edit: bool = False,
    intranet_override: bool = False,
    concurrency: int = MAX_IMAGE_CONCURRENCY,
    designs: dict[str, dict[str, Any]] | None = None,
    run_dir: Path | None = None,
    shop: dict[str, Any] | None = None,
    fee_approval_file: Path | None = None,
) -> dict[str, Any]:
    """Select image generation channel with strict reference-image & <=6 concurrency guards (Pitfall 12).

    Priority:
    1. Host built-in reference-image generation (<=6 concurrency, Heideng side ¥0).
    2. Procurement intranet gateway override (suppresses external RMB quote dialog).
    3. Public merchant LTS4AI CreativeOrder RMB quote + fee approval gate.
    """
    capped = enforce_concurrency_cap(concurrency)
    for unit_id, spec in (designs or {}).items():
        if not isinstance(spec, dict):
            raise ValueError(f"无效的图位设计定义：{unit_id}")
        refs = spec.get("referenceImages") or spec.get("referenceUrls") or []
        if spec.get("requiresProductReference", True) and not refs:
            raise SafetyError(f"on-sale-product-reference-image-required:{unit_id}")
        for ref in refs:
            ref_str = str(ref)
            if ref_str.startswith(("http://", "https://", "//")) and is_watermarked_jd_thumb(ref_str):
                raise SafetyError(f"watermarked-thumbnail-forbidden:{unit_id}")

    env_intranet = os.environ.get("HEIDENG_DECORATION_CHANNEL", "").strip().lower() == "intranet"
    if host_has_reference_edit:
        return {
            "channel": "host-builtin",
            "fee": "free",
            "currency": "CNY",
            "estimatedAmountCny": "0",
            "suppressRmbQuoteDialog": True,
            "maxConcurrency": capped,
            "requiresOriginalReference": True,
        }
    if intranet_override or env_intranet:
        return {
            "channel": "intranet-gateway",
            "fee": "intranet-covered",
            "suppressRmbQuoteDialog": True,
            "maxConcurrency": capped,
            "requiresOriginalReference": True,
        }
    result: dict[str, Any] = {
        "channel": "lts4ai-quoted",
        "fee": "confirmation-required",
        "currency": "CNY",
        "suppressRmbQuoteDialog": False,
        "maxConcurrency": capped,
        "requiresOriginalReference": True,
    }
    if designs and run_dir is not None:
        from .creative_images import CreativeOrder

        quote_designs = {}
        for key, item in designs.items():
            src_sha = item.get("sourceSha256")
            if not src_sha:
                first_ref = (item.get("referenceImages") or [""])[0]
                ref_path = Path(str(first_ref))
                src_sha = file_sha(ref_path) if ref_path.is_file() else hashlib.sha256(str(first_ref).encode("utf-8")).hexdigest()
            quote_designs[key] = {
                "prompt": str(item.get("prompt") or f"智铺首页装修图位 {key}"),
                "sourceSha256": src_sha,
                "size": str(item.get("size") or "1024x1536"),
                "role": str(item.get("role") or "decoration"),
            }
        order = CreativeOrder(
            Path(run_dir),
            {"kind": "smartshop-decoration", "shop": dict(shop or {})},
            quote_designs,
            list(quote_designs.keys()),
            fee_approval_file,
        )
        result["quoteFile"] = str(Path(run_dir) / "image-quote.json")
        result["estimatedAmount"] = order.quote.get("estimatedAmount")
        result["maxAmount"] = order.quote.get("maxAmount")
        if fee_approval_file and Path(fee_approval_file).is_file():
            order.check()
            result["fee"] = "approved"
            result["selectedUnits"] = order.selected
    return result


def validate_slice_spec(
    platform_kind: str,
    width: int,
    height: int,
    byte_size: int,
    *,
    container_width: float | None = None,
    container_height: float | None = None,
    image_width: float | None = None,
    image_height: float | None = None,
) -> dict[str, Any]:
    """Enforce hard width/height/bytes limits and HTML container aspect-ratio parity (Pitfalls 13 & 14)."""
    if platform_kind not in PLATFORMS:
        raise ValueError(f"未知装修端类型：{platform_kind}")
    expected_w = MOBILE_SLICE_WIDTH if platform_kind == "mobile" else PC_SLICE_WIDTH
    problems: list[str] = []
    if int(width) != expected_w:
        problems.append(f"width-mismatch: expected {expected_w}px for {platform_kind}, got {width}px")
    if int(height) <= 0 or int(height) > MAX_SLICE_HEIGHT:
        problems.append(f"height-exceeded: got {height}px (must be 1..{MAX_SLICE_HEIGHT}px)")
    if int(byte_size) <= 0 or int(byte_size) >= MAX_SLICE_BYTES:
        problems.append(f"bytes-exceeded: got {byte_size}B (must be < {MAX_SLICE_BYTES}B / 1.9MiB)")
    if all(v and float(v) > 0 for v in (container_width, container_height, image_width, image_height)):
        c_ratio = float(container_width) / float(container_height)
        i_ratio = float(image_width) / float(image_height)
        rel_diff = abs(c_ratio - i_ratio) / i_ratio
        if rel_diff > MAX_ASPECT_RATIO_DRIFT:
            problems.append(
                f"container-aspect-ratio-mismatch: container={c_ratio:.4f} vs image={i_ratio:.4f} (diff={rel_diff:.3f} > {MAX_ASPECT_RATIO_DRIFT}; object-fit will clip text)"
            )
    if problems:
        raise ValueError("; ".join(problems))
    return {"ok": True, "platform": platform_kind, "width": int(width), "height": int(height), "byteSize": int(byte_size)}


def execute_approved_lts4ai_designs(
    state: Path | None,
    *,
    run_dir: Path,
    designs: dict[str, dict[str, Any]],
    shop: dict[str, Any] | None = None,
    fee_approval_file: Path | None = None,
    concurrency: int = MAX_IMAGE_CONCURRENCY,
) -> dict[str, Any]:
    """Execute fee-approved LTS4AI reference-image designs up to <=6 concurrency and persist receipts."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from .creative_images import CreativeOrder
    from .image_models import resolution_tier
    from . import lts4ai_client as client
    from . import merchant_key_store

    if not designs:
        raise ValueError("待生成的图位 designs 不能为空")
    if not fee_approval_file or not Path(fee_approval_file).is_file():
        raise SafetyError("fee-approval-required-before-execute")

    capped = enforce_concurrency_cap(concurrency)
    quote_designs: dict[str, dict[str, Any]] = {}
    for key, item in designs.items():
        if not isinstance(item, dict):
            raise ValueError(f"无效的图位设计定义：{key}")
        refs = item.get("referenceImages") or item.get("referenceUrls") or []
        if item.get("requiresProductReference", True) and not refs:
            raise SafetyError(f"on-sale-product-reference-image-required:{key}")
        for ref in refs:
            ref_str = str(ref)
            if ref_str.startswith(("http://", "https://", "//")) and is_watermarked_jd_thumb(ref_str):
                raise SafetyError(f"watermarked-thumbnail-forbidden:{key}")
        src_sha = item.get("sourceSha256")
        if not src_sha:
            first_ref = refs[0] if refs else ""
            ref_path = Path(str(first_ref))
            src_sha = file_sha(ref_path) if ref_path.is_file() else hashlib.sha256(str(first_ref).encode("utf-8")).hexdigest()
        quote_designs[key] = {
            "prompt": str(item.get("prompt") or f"智铺首页装修图位 {key}"),
            "sourceSha256": src_sha,
            "size": str(item.get("size") or "1024x1536"),
            "role": str(item.get("role") or "decoration"),
        }

    order = CreativeOrder(
        Path(run_dir),
        {"kind": "smartshop-decoration", "shop": dict(shop or {})},
        quote_designs,
        list(quote_designs.keys()),
        fee_approval_file,
    )
    order.check()
    selected = list(order.selected or [])
    if not selected:
        raise SafetyError("no-approved-units-to-execute")

    key_val = (merchant_key_store.read_key(state) if state else None) or os.environ.get("HEIDENG_MERCHANT_LTS4AI_API_KEY", "").strip()
    if not key_val:
        raise SafetyError("merchant-lts4ai-key-required-for-execute")

    model = str((order.scope or {}).get("model") or "gpt-image-2.6")
    out_dir = Path(run_dir) / "generated"
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = Path(run_dir) / "generated-assets.json"
    existing = read_json(ledger_path, {})
    outputs: dict[str, dict[str, Any]] = dict(existing.get("outputs") or {}) if isinstance(existing, dict) else {}

    def _run_one(unit_id: str) -> tuple[str, dict[str, Any]]:
        prev = outputs.get(unit_id)
        if isinstance(prev, dict) and prev.get("status") == "generated" and prev.get("path") and Path(prev["path"]).is_file():
            return unit_id, {**prev, "reused": True}
        item = designs[unit_id]
        size = str(((order.scope or {}).get("imageSizes") or {}).get(unit_id) or item.get("size") or "1024x1536")
        prompt = str(item.get("prompt") or f"智铺首页装修图位 {unit_id}").strip()
        local_refs = [Path(str(r)) for r in (item.get("referenceImages") or []) if Path(str(r)).is_file()]
        if item.get("requiresProductReference", True) and not local_refs:
            raise SafetyError(f"local-reference-image-required:{unit_id}")
        reservation = order.reserve(unit_id)
        api = client.SfImage2Client(
            api_key=key_val,
            base_url=client.DEFAULT_BASE_URL,
            model=model,
            retries=0,
            timeout=1800 if resolution_tier(size) == "4K" else 600,
        )
        try:
            if local_refs:
                validated_refs = client.validate_reference_images(local_refs)
                image = api.edit(prompt, validated_refs, size, out_dir, unit_id)
            else:
                image = api.generate(prompt, size, out_dir, unit_id)
            return unit_id, {
                "status": "generated",
                "path": str(image.path),
                "sha256": file_sha(Path(image.path)),
                "mimeType": image.mime_type,
                "bytes": image.size,
                "size": size,
                "model": model,
                "reservation": reservation,
            }
        except Exception as exc:
            return unit_id, {
                "status": "unknown",
                "error": str(exc)[:300],
                "retryAllowed": False,
                "reservation": reservation,
            }

    workers = min(capped, len(selected))
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_run_one, uid): uid for uid in selected}
        for fut in as_completed(futs):
            uid, rec = fut.result()
            outputs[uid] = rec

    all_ok = all(outputs.get(uid, {}).get("status") == "generated" for uid in selected)
    receipt = {
        "status": "completed" if all_ok else "partial-or-unknown",
        "model": model,
        "maxConcurrency": capped,
        "selectedUnits": selected,
        "outputs": outputs,
    }
    atomic_json(ledger_path, receipt)
    return receipt


def encode_slice_under_limit(image_bytes: bytes, output_path: Path, *, platform_kind: str = "mobile") -> dict[str, Any]:
    """Verify dimensions and encode real JPEG when suffix is .jpg/.jpeg or size exceeds 1.9 MiB (Pitfall 13)."""
    from PIL import Image

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = output_path.suffix.lower()
    want_jpeg = suffix in (".jpg", ".jpeg")
    with Image.open(io.BytesIO(image_bytes)) as img:
        actual_format = (img.format or "").upper()
        img.load()
        width, height = img.size
        expected_w = MOBILE_SLICE_WIDTH if platform_kind == "mobile" else PC_SLICE_WIDTH
        if width != expected_w or height > MAX_SLICE_HEIGHT:
            validate_slice_spec(platform_kind, width, height, max(1, len(image_bytes)))
        format_matches = (suffix == ".png" and actual_format == "PNG") or (want_jpeg and actual_format == "JPEG")
        if len(image_bytes) < MAX_SLICE_BYTES and format_matches:
            output_path.write_bytes(image_bytes)
            return validate_slice_spec(platform_kind, width, height, len(image_bytes)) | {
                "path": str(output_path),
                "sha256": hashlib.sha256(image_bytes).hexdigest(),
            }
        rgb = img.convert("RGB")
        for quality in (94, 90, 86, 82, 76, 70):
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            raw = buf.getvalue()
            if len(raw) < MAX_SLICE_BYTES:
                jpg_path = output_path if want_jpeg else output_path.with_suffix(".jpg")
                jpg_path.write_bytes(raw)
                if jpg_path != output_path:
                    try:
                        output_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                return validate_slice_spec(platform_kind, width, height, len(raw)) | {
                    "path": str(jpg_path),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "jpegQuality": quality,
                }
    raise ValueError("切片重编码后仍超过 1.9MiB 上限，请拆分楼层高度")


def build_hotspots_from_dom_rects(
    dom_rects: list[dict[str, Any]],
    *,
    slice_width: int,
    slice_height: int,
    platform_kind: str = "mobile",
) -> list[dict[str, Any]]:
    """Convert live DOM getBoundingClientRect() boxes into pixel & normalized SmartShop hotspots."""
    if slice_width <= 0 or slice_height <= 0:
        raise ValueError("切片宽高必须为正整数")
    hotspots: list[dict[str, Any]] = []
    for idx, item in enumerate(dom_rects or []):
        x = max(0.0, min(float(slice_width), float(item["x"])))
        y = max(0.0, min(float(slice_height), float(item["y"])))
        w = max(0.0, min(float(slice_width) - x, float(item["width"])))
        h = max(0.0, min(float(slice_height) - y, float(item["height"])))
        if w < 16 or h < 16:
            raise ValueError(f"DOM 热区 #{idx} 尺寸过小（{w}x{h}px）")
        sku_id = str(item.get("skuId") or "").strip()
        url = str(item.get("url") or "").strip()
        if not url and sku_id.isdecimal():
            url = f"https://item.m.jd.com/product/{sku_id}.html" if platform_kind == "mobile" else f"https://item.jd.com/{sku_id}.html"
        if not url:
            raise ValueError(f"DOM 热区 #{idx} 缺少绑定 SKU 或跳转链接")
        hotspots.append({
            "index": idx,
            "skuId": sku_id or None,
            "label": str(item.get("label") or f"hotspot-{idx + 1}"),
            "url": url,
            "pixelRect": {"x": round(x, 2), "y": round(y, 2), "width": round(w, 2), "height": round(h, 2)},
            "normalizedRect": {
                "x": round(x / slice_width, 6),
                "y": round(y / slice_height, 6),
                "width": round(w / slice_width, 6),
                "height": round(h / slice_height, 6),
            },
        })
    return hotspots


def record_visual_qa(
    run_dir: Path,
    slice_id: str,
    checks: dict[str, bool],
    *,
    slice_path: Path | None = None,
    inspector: str = "host-vision",
    notes: str = "",
) -> dict[str, Any]:
    """Record per-image Visual QA inspection result before SmartShop gallery upload (Pitfall 14)."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    missing = [name for name in VISUAL_QA_CHECKS if name not in (checks or {})]
    if missing:
        raise ValueError(f"Visual QA 缺少必检项：{missing}")
    normalized = {name: bool(checks[name]) for name in VISUAL_QA_CHECKS}
    failed = [name for name, ok in normalized.items() if not ok]
    sha = file_sha(slice_path) if slice_path and Path(slice_path).is_file() else None
    qa_path = run_dir / "visual-qa.json"
    ledger = read_json(qa_path, {"schemaVersion": 1, "slices": {}})
    entry = {
        "sliceId": slice_id,
        "passed": not failed,
        "failedChecks": failed,
        "checks": normalized,
        "sha256": sha,
        "inspector": inspector,
        "notes": str(notes or "")[:400],
        "checkedAt": int(time.time()),
    }
    ledger.setdefault("slices", {})[slice_id] = entry
    atomic_json(qa_path, ledger)
    return entry


def require_visual_qa_passed(run_dir: Path, slice_map: dict[str, Path] | list[str]) -> dict[str, Any]:
    """Hard gate: refuse gallery upload or draft assembly unless every slice passed Visual QA (Pitfall 14)."""
    run_dir = Path(run_dir)
    ledger = read_json(run_dir / "visual-qa.json", {})
    recorded = ledger.get("slices") if isinstance(ledger, dict) else None
    if not isinstance(recorded, dict) or not recorded:
        raise SafetyError("visual-qa-required-before-upload")
    items = slice_map.items() if isinstance(slice_map, dict) else [(sid, None) for sid in slice_map]
    unverified: list[str] = []
    for sid, path in items:
        rec = recorded.get(sid)
        if not isinstance(rec, dict) or rec.get("passed") is not True:
            unverified.append(f"{sid}:not-passed")
            continue
        if any(rec.get("checks", {}).get(k) is not True for k in VISUAL_QA_CHECKS):
            unverified.append(f"{sid}:incomplete-checks")
            continue
        if path is not None and Path(path).is_file():
            if rec.get("sha256") and rec["sha256"] != file_sha(path):
                unverified.append(f"{sid}:file-changed-after-qa")
    if unverified:
        raise SafetyError("visual-qa-failed-or-stale:" + ",".join(unverified))
    return {"ok": True, "verifiedSlices": len(list(items))}


# ---------------------------------------------------------------------------
# Step 5: Hotspot 0.3x drag geometry & smart shelf <=7-char title validation
# ---------------------------------------------------------------------------
def validate_smart_shelf_title(title: str) -> str:
    """Enforce <= 7 characters on SmartShop dynamic product shelf title (Pitfall 20: M-site cuts >8)."""
    cleaned = str(title or "").strip()
    if not cleaned:
        raise ValueError("智能商品货架标题不能为空")
    if len(cleaned) > MAX_SMART_SHELF_TITLE_CHARS:
        raise ValueError(
            f"智能商品货架标题“{cleaned}”长度为 {len(cleaned)} 字，超过移动端 {MAX_SMART_SHELF_TITLE_CHARS} 字上限（M站超8字会被硬截断）"
        )
    return cleaned


def compute_safe_hotspot_drag_box(
    pixel_rect: dict[str, float],
    *,
    source_width: float,
    source_height: float,
    canvas_width: float,
    canvas_height: float,
    min_drag_px: float = MIN_HOTSPOT_DRAG_PX,
    multi_col_inset_px: float = MULTI_COL_SAFE_INSET_PX,
    ultra_flat_banner: bool = False,
) -> dict[str, float]:
    """Compute safe screen-space drag box inside SmartShop's ~0.3x J_hotContainer (Pitfalls 19 & 22).

    - Enforces >= 44px screen drag width & height so SmartShop never discards narrow hotspots (<32px).
    - Insets multi-column cards whose screen width > 64px inward by 8px on left/right so drag start
      never collides with an adjacent hotspot's 8-10px outer resize handles (e.g. 4-col 18px gap -> 5.4px at 0.3x).
    - Stretches ultra-flat PC shop-sign banners (e.g. 1920x110) vertically across available canvas height.
    """
    if source_width <= 0 or source_height <= 0 or canvas_width <= 0 or canvas_height <= 0:
        raise ValueError("热区画布或原图尺寸无效")
    sx = canvas_width / source_width
    sy = canvas_height / source_height
    x = float(pixel_rect["x"]) * sx
    y = float(pixel_rect["y"]) * sy
    w = float(pixel_rect["width"]) * sx
    h = float(pixel_rect["height"]) * sy

    if ultra_flat_banner:
        y = 1.0
        h = max(min(canvas_height - 2.0, min_drag_px), canvas_height - 2.0)

    if w > MULTI_COL_MIN_WIDTH_FOR_INSET_PX:
        inset = min(multi_col_inset_px, max(0.0, (w - min_drag_px) / 2.0))
        x += inset
        w -= 2.0 * inset

    eff_min_w = min(min_drag_px, canvas_width - 2.0)
    eff_min_h = min(min_drag_px, canvas_height - 2.0)
    if w < eff_min_w:
        center_x = x + w / 2.0
        w = eff_min_w
        x = center_x - w / 2.0
    if h < eff_min_h:
        center_y = y + h / 2.0
        h = eff_min_h
        y = center_y - h / 2.0

    x = max(1.0, min(canvas_width - w - 1.0, x))
    y = max(1.0, min(canvas_height - h - 1.0, y))
    return {
        "startX": round(x, 2),
        "startY": round(y, 2),
        "endX": round(x + w, 2),
        "endY": round(y + h, 2),
        "width": round(w, 2),
        "height": round(h, 2),
        "scaleX": round(sx, 4),
        "scaleY": round(sy, 4),
    }


def is_virtual_preview_placeholder_url(url: str) -> bool:
    """Identify leading virtual .png subsidy/marketing placeholders in official preview (Pitfall 20)."""
    cleaned = str(url or "").strip().split("?", 1)[0].split("#", 1)[0].lower()
    if not cleaned:
        return True
    if cleaned.endswith((".jpg", ".jpeg", ".webp", ".avif")):
        return False
    return cleaned.endswith(".png")


# ---------------------------------------------------------------------------
# Step 6 & 7: Preview confirmation gate & new-shop 3-step PC sync state machine
# ---------------------------------------------------------------------------
def create_preview_gate(
    run_dir: Path,
    *,
    shop: dict[str, Any],
    platform_kind: str,
    draft_page_id: str,
    draft_title: str,
    preview_screenshots: list[str],
    qr_code_path: str,
    unpublished_list_screenshot: str,
    editor_url: str = "",
    skipped_virtual_png_count: int = 0,
    reloaded_floors: list[str] | None = None,
) -> dict[str, Any]:
    """Create mandatory human confirmation gate after reload-verified draft & official preview export."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    if not draft_page_id or not preview_screenshots or not qr_code_path:
        raise ValueError("预览门禁需要未发布草稿编号、真实楼层预览图和京东 App 扫码预览二维码")
    payload_for_token = {
        "shop": shop,
        "platform": platform_kind,
        "draftPageId": str(draft_page_id),
        "draftTitle": str(draft_title),
        "editorUrl": str(editor_url or ""),
        "previewScreenshots": list(preview_screenshots),
        "qrCodePath": str(qr_code_path),
        "reloadedFloors": list(reloaded_floors or []),
    }
    token = canonical_digest(payload_for_token)[:24]
    gate = {
        "schemaVersion": 1,
        "status": "awaiting-user-confirmation",
        "publishAllowed": False,
        "previewToken": token,
        "skippedVirtualPngPlaceholders": int(skipped_virtual_png_count),
        "unpublishedListScreenshot": str(unpublished_list_screenshot),
        **payload_for_token,
        "createdAt": int(time.time()),
        "nextAction": f"请向商家展示官方真机预览截图与京东 App 扫码二维码；商家明确确认后调用 publish --confirm {PREVIEW_CONFIRM_WORD} --preview-token {token} --source-ref \"<商家确认原话>\"",
    }
    atomic_json(run_dir / "preview-gate.json", gate)
    return gate


def verify_publish_authorization(
    run_dir: Path,
    *,
    confirm_word: str,
    preview_token: str,
    source_ref: str,
) -> dict[str, Any]:
    """Refuse live homepage publish unless preview gate exists and merchant explicitly confirmed."""
    gate = read_json(Path(run_dir) / "preview-gate.json")
    if not isinstance(gate, dict) or not gate.get("previewToken"):
        raise SafetyError("preview-gate-missing-before-publish")
    if confirm_word != PREVIEW_CONFIRM_WORD:
        raise SafetyError("publish-confirmation-word-required")
    if str(preview_token or "").strip() != gate["previewToken"]:
        raise SafetyError("preview-token-mismatch")
    if len(str(source_ref or "").strip()) < 2:
        raise SafetyError("merchant-preview-confirmation-quote-required")
    return gate


def plan_pc_sync_publish_sequence(
    *,
    platform_kind: str = "mobile",
    has_independent_pc_page: bool = False,
    sync_switch_initially_disabled: bool = False,
    want_sync_to_pc: bool = True,
) -> dict[str, Any]:
    """Plan exact publish & 'sync to PC' switch sequence (Pitfall 8).

    - Independent PC page exists on shop: force sync switch OFF so mobile publish NEVER overwrites 1920px PC!
    - Brand-new shop (sync switch disabled/greyed out before first publish) wanting PC sync:
      3-step loop: 1st publish unlocks switch -> enable sync switch on list page -> re-enter editor & 2nd publish!
    - Normal mobile + sync PC: ensure sync switch ON -> publish.
    """
    if platform_kind == "pc-1920":
        return {
            "mode": "independent-pc-1920-publish",
            "publishCount": 1,
            "steps": ["publish_pc_1920_editor"],
            "expectedSyncSwitch": None,
        }
    if has_independent_pc_page or not want_sync_to_pc:
        return {
            "mode": "keep-sync-off-protect-independent-pc",
            "publishCount": 1,
            "steps": [
                "ensure_sync_to_pc_switch_off_if_unlocked",
                "publish_mobile_editor_once",
                "verify_list_sync_to_pc_switch_off",
            ],
            "expectedSyncSwitch": False,
        }
    if sync_switch_initially_disabled:
        return {
            "mode": "new-shop-unlock-and-republish",
            "publishCount": 2,
            "steps": [
                "publish_mobile_first_to_unlock_sync_switch",
                "wait_list_table_and_enable_sync_to_pc_switch",
                "reenter_mobile_editor_and_publish_second_time_to_push_pc",
            ],
            "expectedSyncSwitch": True,
        }
    return {
        "mode": "sync-enabled-single-publish",
        "publishCount": 1,
        "steps": [
            "ensure_sync_to_pc_switch_on",
            "publish_mobile_editor_once",
        ],
        "expectedSyncSwitch": True,
    }


# ---------------------------------------------------------------------------
# CLI registration & command handlers
# ---------------------------------------------------------------------------
def register(sub) -> None:
    p = sub.add_parser("decoration", help="京东智铺 POP 店铺首页无头装修 7 步标准工作流与 24 项防坑门禁", allow_abbrev=False)
    ds = p.add_subparsers(dest="decoration_action", required=True)

    ds.add_parser("pitfalls", help="输出内置固化的全部 7 步标准流程与 24 项智铺 DOM 防坑规范清单")

    plan = ds.add_parser("plan", help="步骤1-3：冻结装修模式、按端对位标杆计划、PC权限分流、在售有货SKU与imgzone无水印原图")
    plan.add_argument("--run-dir", type=Path, required=True)
    plan.add_argument("--input", type=Path, required=True, help="UTF-8 JSON：店铺身份、可选标杆链接、平台数据与候选商品列表")

    probe = ds.add_parser("probe", help="步骤1-2：优雅落盘转无头探测智铺操作权限、hideTabPlatform 并按端抓取标杆结构")
    probe.add_argument("--run-dir", type=Path, required=True)
    probe.add_argument("--profile-dir", type=Path, help="已核验本店独立 Chrome 用户数据目录（无头复用）")
    probe.add_argument("--benchmark", help="可选标杆店链接、商品链接或店铺 ID")
    probe.add_argument("--target-platform", choices=PLATFORMS, default="mobile")
    probe.add_argument("--pc-choice", choices=PC_CHOICES)

    assets = ds.add_parser("prepare-assets", help="步骤4：分级生图通道路由（宿主内置<=6并发优先/LTS4AI核价/内网兼容）与HTML切片热区合成")
    assets.add_argument("--run-dir", type=Path, required=True)
    assets.add_argument("--input", type=Path, required=True, help="UTF-8 JSON：通道参数、生图图位或待渲染 HTML 宫格切片清单")
    assets.add_argument("--fee-approval-file", type=Path)
    assets.add_argument("--execute", action="store_true", help="在费用批准有效时按并发上限(<=6)直接调用包内 LTS4AI 客户端生成参考底图并落盘回执")

    qa = ds.add_parser("visual-qa", help="步骤4门禁：登记或校验上传前逐张读图 Visual QA（水印/变形/容器裁字/单字孤行）")
    qa.add_argument("--run-dir", type=Path, required=True)
    qa.add_argument("--input", type=Path, help="UTF-8 JSON：逐张切片的四项读图质检结论；省略时校验全量是否已通过")

    draft = ds.add_parser("build-draft", help="步骤5-6：校验Visual QA通过后新建未发布草稿无头装填、reload核验并导出官方真机预览与二维码")
    draft.add_argument("--run-dir", type=Path, required=True)
    draft.add_argument("--profile-dir", type=Path, required=True)
    draft.add_argument("--spec", type=Path, required=True, help="UTF-8 JSON：楼层装填清单、切片路径、像素热区与智能商品配置")

    pub = ds.add_parser("publish", help="步骤7：校验商家预览确认门禁后无头发布、执行新店双发同步PC闭环并匿名截图买家双端")
    pub.add_argument("--run-dir", type=Path, required=True)
    pub.add_argument("--profile-dir", type=Path, required=True)
    pub.add_argument("--confirm", required=True)
    pub.add_argument("--preview-token", required=True)
    pub.add_argument("--source-ref", required=True, help="商家明确同意发布的确认原话")
    pub.add_argument("--has-independent-pc", action="store_true")
    pub.add_argument("--no-sync-pc", action="store_true")

    st = ds.add_parser("status", help="查看当前智铺装修任务目录的阶段进度与门禁回执")
    st.add_argument("--run-dir", type=Path, required=True)


def _validate_run_dir(path: Path) -> Path:
    resolved = Path(path).absolute()
    if any(is_linked(p) for p in (resolved, *resolved.parents)):
        raise SafetyError("linked-decoration-run-dir")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved.resolve()


def handle(args, state: Path | None = None) -> int:
    action = args.decoration_action
    if action == "pitfalls":
        print(json.dumps({"steps": WORKFLOW_STEPS, "pitfalls": PITFALL_REGISTRY, "count": len(PITFALL_REGISTRY)}, ensure_ascii=False))
        return 0

    run_dir = _validate_run_dir(args.run_dir)
    if action == "status":
        summary = {
            "runDir": str(run_dir),
            "hasPlan": (run_dir / "decoration-plan.json").is_file(),
            "hasProbe": (run_dir / "probe-receipt.json").is_file(),
            "hasSlices": (run_dir / "slices-manifest.json").is_file(),
            "visualQa": read_json(run_dir / "visual-qa.json"),
            "previewGate": read_json(run_dir / "preview-gate.json"),
            "publishReceipt": read_json(run_dir / "publish-receipt.json"),
        }
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    if action == "plan":
        payload = read_json(args.input)
        if not isinstance(payload, dict):
            raise SafetyError("invalid-decoration-plan-input")
        shop = payload.get("shop") or {}
        target_platform = payload.get("targetPlatform") or "mobile"
        access = evaluate_smartshop_access(
            payload.get("currentUrl") or "",
            payload.get("indexPageData"),
            explicit_pc_choice=payload.get("pcChoice"),
        )
        eligible, rejected = filter_eligible_skus(payload.get("products") or [])
        if payload.get("products") and not eligible:
            raise SafetyError("no-eligible-onsale-instock-skus")
        capture_plan = resolve_benchmark_capture_plan(
            target_platform,
            payload.get("benchmark"),
            benchmark_html=str(payload.get("benchmarkHtml") or ""),
            shop_name=str(shop.get("shopName") or ""),
            category_hint=str(payload.get("categoryHint") or ""),
            eligible_skus=eligible,
        )
        plan_doc = {
            "schemaVersion": 1,
            "shop": shop,
            "access": access,
            "capturePlan": capture_plan,
            "eligibleSkuCount": len(eligible),
            "rejectedSkuCount": len(rejected),
            "eligibleSkus": eligible,
            "rejectedSkus": rejected,
            "headlessPolicy": headless_launch_options(target_platform, headless=True),
        }
        atomic_json(run_dir / "decoration-plan.json", plan_doc)
        print(json.dumps(plan_doc, ensure_ascii=False))
        return 0 if access.get("ok") else 2

    if action == "probe":
        from .decoration_dom import run_headless_probe

        receipt = run_headless_probe(
            run_dir=run_dir,
            profile_dir=args.profile_dir,
            benchmark=args.benchmark,
            target_platform=args.target_platform,
            pc_choice=args.pc_choice,
        )
        atomic_json(run_dir / "probe-receipt.json", receipt)
        print(json.dumps(receipt, ensure_ascii=False))
        return 0 if receipt.get("ok", True) else 2

    if action == "prepare-assets":
        payload = read_json(args.input)
        if not isinstance(payload, dict):
            raise SafetyError("invalid-decoration-assets-input")
        channel_info = resolve_generation_channel(
            state,
            host_has_reference_edit=bool(payload.get("hostHasReferenceEdit")),
            intranet_override=bool(payload.get("intranetOverride")),
            concurrency=int(payload.get("concurrency") or MAX_IMAGE_CONCURRENCY),
            designs=payload.get("designs"),
            run_dir=run_dir,
            shop=payload.get("shop"),
            fee_approval_file=args.fee_approval_file,
        )
        execution_receipt: dict[str, Any] | None = None
        if getattr(args, "execute", False):
            if channel_info.get("channel") != "lts4ai-quoted":
                raise SafetyError(f"execute-only-for-lts4ai-channel:{channel_info.get('channel')}")
            execution_receipt = execute_approved_lts4ai_designs(
                state,
                run_dir=run_dir,
                designs=payload.get("designs") or {},
                shop=payload.get("shop"),
                fee_approval_file=args.fee_approval_file,
                concurrency=int(payload.get("concurrency") or MAX_IMAGE_CONCURRENCY),
            )
        rendered_slices: list[dict[str, Any]] = []
        html_slices = payload.get("htmlSlices") or []
        if html_slices:
            from .decoration_dom import render_html_slices_headless

            rendered_slices = render_html_slices_headless(run_dir, html_slices)
        out: dict[str, Any] = {"channel": channel_info, "renderedSlices": rendered_slices}
        if execution_receipt is not None:
            out["execution"] = execution_receipt
        atomic_json(run_dir / "slices-manifest.json", out)
        print(json.dumps(out, ensure_ascii=False))
        return 0 if (execution_receipt is None or execution_receipt.get("status") == "completed") else 2

    if action == "visual-qa":
        if args.input:
            payload = read_json(args.input)
            entries = (payload.get("slices") if isinstance(payload, dict) else None) or []
            results = []
            for item in entries:
                spath = safe_join(run_dir, item["file"]) if item.get("file") and not Path(item["file"]).is_absolute() else (Path(item["file"]) if item.get("file") else None)
                results.append(
                    record_visual_qa(
                        run_dir,
                        str(item["sliceId"]),
                        item["checks"],
                        slice_path=spath,
                        inspector=str(item.get("inspector") or "host-vision"),
                        notes=str(item.get("notes") or ""),
                    )
                )
            ok = all(r["passed"] for r in results)
            print(json.dumps({"ok": ok, "recorded": len(results), "results": results}, ensure_ascii=False))
            return 0 if ok else 2
        manifest = read_json(run_dir / "slices-manifest.json", {})
        ids = {s["sliceId"]: Path(s["path"]) for s in (manifest.get("renderedSlices") or []) if "sliceId" in s and "path" in s}
        res = require_visual_qa_passed(run_dir, ids or list((read_json(run_dir / "visual-qa.json", {}).get("slices") or {}).keys()))
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if action == "build-draft":
        spec = read_json(args.spec)
        if not isinstance(spec, dict):
            raise SafetyError("invalid-draft-spec")
        slice_files = {str(s["sliceId"]): Path(s["path"]) for s in (spec.get("slices") or [])}
        if not slice_files:
            raise SafetyError("draft-spec-requires-slices")
        require_visual_qa_passed(run_dir, slice_files)
        for floor in spec.get("floors") or []:
            if floor.get("moduleType") == "smart-products":
                validate_smart_shelf_title(floor.get("title") or "")
        from .decoration_dom import build_unpublished_draft_headless

        gate = build_unpublished_draft_headless(run_dir=run_dir, profile_dir=args.profile_dir, spec=spec)
        print(json.dumps(gate, ensure_ascii=False))
        return 0

    if action == "publish":
        gate = verify_publish_authorization(
            run_dir,
            confirm_word=args.confirm,
            preview_token=args.preview_token,
            source_ref=args.source_ref,
        )
        from .decoration_dom import publish_and_verify_dual_end_headless

        receipt = publish_and_verify_dual_end_headless(
            run_dir=run_dir,
            profile_dir=args.profile_dir,
            gate=gate,
            has_independent_pc_page=bool(args.has_independent_pc),
            want_sync_to_pc=not bool(args.no_sync_pc),
            source_ref=args.source_ref,
        )
        atomic_json(run_dir / "publish-receipt.json", receipt)
        print(json.dumps(receipt, ensure_ascii=False))
        return 0

    raise SafetyError(f"unknown-decoration-action:{action}")
