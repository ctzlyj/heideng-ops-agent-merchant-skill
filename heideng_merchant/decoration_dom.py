"""Headless Playwright DOM driver for JD SmartShop (智铺) POP mobile & 1920px independent PC editors.

Calibrated line-by-line against 4 live POP shops (HD-a21c380117a47773, HD-e920adab0643b67f, HD-36527ac818e47939):
1. List route & XHR interception: https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home (or platform=pc),
   page.on("response") listener capturing FuseDecoratePageService.indexPageData -> data.data.hideTabPlatform,
   and .jd-switch / .ant-switch sync toggle detection with confirmation modal handling.
2. Same-origin M-site 2-step warm-up: https://shop.m.jd.com/?shopId=<id> (3s) -> https://shop.m.jd.com/shop/home?shopId=<id>,
   dual-scrolling window + WebComponent tag <taro-scroll-view-core> (no leading dot) and stripping .avif.
3. Floor drawer & per-floor save: open drawer via .cd-icons-quiNav, floor items .J_layoutModule dd[data-module-floorid]
   with i[data-type="set"|"remove"], hide bottom margin via label containing '隐藏', per-floor save via
   .cd-btn-ok.J_btnOK (no global save button), and persistence readback via window._ModuleBarV2.state.floorDatas.floors.
4. Drag templates & gallery modal: left .J_dragItem[data-tpl-id] (hotspot=349378, carousel=392367, smart-products=349500),
   open gallery via .J_openImgCenter (carousel add frame via .J_addImgBtn), upload via input.J_fileUpload,
   match .J_modalOverlay:visible .J_sourceList li by filename prefix, confirm via .J_btnOK.
5. Link tool & smart-product SKU entry: .cd-link-tool switch to '商品详情' tab -> input.J_searchInput SKU search ->
   check input.cd-simulink-radio -> confirm; smart-products select '手动录入商品' -> .J_edit-item -> 'SKU录入' ->
   fill textarea.J_sku-textarea -> submit -> .J_my-confirm-ok -> floor .cd-btn-ok.J_btnOK.
6. Independent 1920px PC editor: open via .J_layoutModule dd i[data-type="set"] -> centered modal
   .cd-module-form-wrap.show / .J_modalOverlay.show; shop-sign switches to '热区' tab first; when 1 image remains,
   hover image and call set_input_files directly on .J_imgHandle input[type="file"][data-action="_replaseImg"].
7. Official preview & 3-click publish: scroll inside child iframe[src*="preview/m"] to first non-.png real floor;
   publish via '发布店铺' -> '立即发布' -> modal .J_btnOK confirm (and auto-confirm modal on list sync-switch toggle).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .decoration import (
    MOBILE_SLICE_WIDTH,
    PC_SLICE_WIDTH,
    build_hotspots_from_dom_rects,
    compute_safe_hotspot_drag_box,
    create_preview_gate,
    encode_slice_under_limit,
    evaluate_smartshop_access,
    extract_benchmark_shop_id,
    graceful_flush_foreground_browser,
    headless_launch_options,
    is_smartshop_login_url,
    is_virtual_preview_placeholder_url,
    plan_pc_sync_publish_sequence,
    resolve_benchmark_capture_plan,
    sanitize_draft_title,
    strip_avif_url,
    validate_slice_spec,
    validate_smart_shelf_title,
)
from .existing_shop_browser import dedicated_directory
from .host_connection_controller import prepare_isolated_browser_home
from .mature_runtime import browser_profile_channel
from .safety import SafetyError

SMARTSHOP_LIST_URL = "https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home"
SMARTSHOP_PC_LIST_URL = "https://shop.jd.com/jdm/smartshop/list?platform=pc&tab=home"

MODULE_TPL_IDS = {
    "hotspot": "349378",
    "carousel": "392367",
    "smart-products": "349500",
}

IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)
_SKU_FROM_URL_RE = re.compile(r"/(\d{5,20})\.html", re.I)


def smartshop_list_url(platform_kind: str = "mobile") -> str:
    return SMARTSHOP_PC_LIST_URL if platform_kind == "pc-1920" else SMARTSHOP_LIST_URL


def parse_index_page_xhr_payload(payload: Any) -> dict[str, Any]:
    """Extract {hideTabPlatform: bool} from FuseDecoratePageService.indexPageData XHR JSON (Calibration 1)."""
    if not isinstance(payload, dict):
        return {}
    candidates = [
        ((payload.get("data") or {}).get("data") if isinstance(payload.get("data"), dict) else None),
        payload.get("data"),
        payload.get("indexPageData"),
        payload,
    ]
    for node in candidates:
        if isinstance(node, dict) and "hideTabPlatform" in node:
            return {"hideTabPlatform": bool(node["hideTabPlatform"])}
    return {}


def attach_index_page_data_listener(page, sink: dict[str, Any] | None = None) -> dict[str, Any]:
    """Attach page.on('response') XHR Queue for FuseDecoratePageService.indexPageData (Calibration 1).

    In playwright.sync_api, response.json() must be drained on the main fiber rather than inside
    the greenlet event callback; we queue matching Response objects in O(1) and drain them in
    drain_index_page_data_responses() / wait_smartshop_list_ready().
    """
    captured = sink if sink is not None else {}
    pending: list[Any] = []

    def _on_response(response) -> None:
        try:
            url = str(response.url or "").lower()
            post = ""
            try:
                post = str(response.request.post_data or "").lower()
            except Exception:
                post = ""
            hay = url + " " + post
            if "indexpagedata" in hay or "fusedecoratepageservice" in hay:
                pending.append(response)
        except Exception:
            pass

    def _drain() -> dict[str, Any]:
        while pending:
            resp = pending.pop(0)
            try:
                parsed = parse_index_page_xhr_payload(resp.json())
                if parsed:
                    captured.update(parsed)
            except Exception:
                pass
        return captured

    page.on("response", _on_response)
    setattr(page, "_heideng_drain_index_page_data", _drain)
    return captured


def drain_index_page_data(page, sink: dict[str, Any] | None = None) -> dict[str, Any]:
    drain_fn = getattr(page, "_heideng_drain_index_page_data", None)
    if callable(drain_fn):
        res = drain_fn()
        if sink is not None and res is not sink:
            sink.update(res)
        return res
    return sink if sink is not None else {}


class SmartShopHeadlessSession:
    """Context manager for zero-focus --headless=new persistent shop browser (Pitfalls 1-3)."""

    def __init__(self, profile_dir: str | Path, *, platform_kind: str = "mobile", flush_wait_seconds: float = 3.0):
        self.directory = dedicated_directory(str(profile_dir))
        self.platform_kind = platform_kind
        self.flush_wait_seconds = flush_wait_seconds
        self.flush_receipt: dict[str, Any] = {}
        self.index_page_data: dict[str, Any] = {}
        self._pw = None
        self.context = None
        self.page = None

    def __enter__(self) -> "SmartShopHeadlessSession":
        from playwright.sync_api import sync_playwright

        self.flush_receipt = graceful_flush_foreground_browser(self.directory, wait_seconds=self.flush_wait_seconds)
        prepare_isolated_browser_home()
        opts = headless_launch_options(self.platform_kind, headless=True)
        channel = browser_profile_channel(self.directory)
        self._pw = sync_playwright().start()
        try:
            launch_kw: dict[str, Any] = {
                "headless": True,
                "viewport": opts["viewport"],
                "accept_downloads": opts["accept_downloads"],
                "chromium_sandbox": True,
                "timeout": 30000,
                "args": opts["args"],
            }
            if channel:
                launch_kw["channel"] = channel
            self.context = self._pw.chromium.launch_persistent_context(str(self.directory), **launch_kw)
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            self.page.set_default_timeout(20000)
            attach_index_page_data_listener(self.page, self.index_page_data)
            return self
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        try:
            if self.context is not None:
                self.context.close()
        except Exception:
            pass
        finally:
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
            self._pw = self.context = self.page = None

    def __exit__(self, *exc_info) -> None:
        self.close()


def _launch_anonymous_headless_browser(playwright, platform_kind: str = "mobile"):
    """Launch anonymous --headless=new Chromium with system Chrome/Edge channel fallback."""
    opts = headless_launch_options(platform_kind, headless=True)
    last_exc: Exception | None = None
    for channel in ("chrome", "msedge", None):
        kw: dict[str, Any] = {"headless": True, "args": opts["args"]}
        if channel:
            kw["channel"] = channel
        try:
            return playwright.chromium.launch(**kw)
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    raise SafetyError("headless-browser-launch-failed")


# ---------------------------------------------------------------------------
# Pitfalls 4, 7, 9 & Calibration 1: Auth check, XHR indexPageData & .jd-switch
# ---------------------------------------------------------------------------
def _page_body_text_snippet(page) -> str:
    try:
        return str(page.evaluate("() => ((document.body && document.body.innerText) || '').slice(0, 1200)") or "")
    except Exception:
        return ""


def assert_smartshop_logged_in(page) -> None:
    """Fail fast when SmartShop redirected to a JD login wall instead of timing out."""
    if is_smartshop_login_url(getattr(page, "url", "")):
        raise SafetyError("smartshop-login-expired-relogin-required")


def probe_editor_write_permission(page) -> dict[str, Any]:
    """Check login wall, URL (noOperateAuth), and visible editor permission-denied banners."""
    return evaluate_smartshop_access(page.url, page_text=_page_body_text_snippet(page))


def assert_not_subaccount_blocked(page) -> None:
    assert_smartshop_logged_in(page)
    access = probe_editor_write_permission(page)
    if not access["ok"]:
        raise SafetyError(access.get("error") or access["nextAction"])


_TRANSIENT_NAV_EVAL_MARKERS = (
    "execution context was destroyed",
    "cannot find context",
    "frame was detached",
    "most likely because of a navigation",
    "navigating",
)


def _pump_wait(page, ms: int) -> None:
    """Pump Playwright event loop when available so navigation/XHR callbacks fire during waits."""
    pump = getattr(page, "wait_for_timeout", None)
    if callable(pump):
        try:
            pump(ms)
            return
        except Exception:
            pass
    time.sleep(max(0.0, ms / 1000.0))


def wait_smartshop_list_ready(
    page,
    *,
    captured_index_data: dict[str, Any] | None = None,
    timeout_ms: int = 25000,
    index_data_grace_ms: int = 2000,
) -> dict[str, Any]:
    """Wait until /jdm/smartshop/list micro-frontend mounts real new-page button or rows+switches, ignoring outer Jingmai shell nav."""
    assert_not_subaccount_blocked(page)
    deadline = time.monotonic() + timeout_ms / 1000.0
    state: dict[str, Any] = {}
    while time.monotonic() < deadline:
        assert_not_subaccount_blocked(page)
        drain_index_page_data(page, captured_index_data)
        try:
            state = page.evaluate(
                """() => {
                    const skeletonVisible = Array.from(document.querySelectorAll(
                        '.ant-skeleton, .jd-skeleton, .loading-mask, .ant-spin-spinning, .jd-spin-spinning'
                    )).some(el => {
                        const r = el.getBoundingClientRect();
                        return r.width > 8 && r.height > 8 && getComputedStyle(el).display !== 'none';
                    });
                    const rows = document.querySelectorAll('table tbody tr, .jd-table tbody tr, .decorate-list-item, .page-list-item').length;
                    const newPageButtons = Array.from(document.querySelectorAll('button, a')).filter(el => {
                        const t = (el.textContent || '').trim();
                        const r = el.getBoundingClientRect();
                        return /新建页面|创建页面|新建首页|新建草稿/.test(t) && r.width > 0 && r.height > 0;
                    }).length;
                    const switches = document.querySelectorAll('.jd-switch, .ant-switch, [role="switch"], input[type="checkbox"]').length;
                    const svc = window.FuseDecoratePageService || window.__INITIAL_STATE__ || {};
                    const idx = svc.indexPageData || window.indexPageData || {};
                    const fallbackIdx = (typeof idx === 'object' && idx && 'hideTabPlatform' in idx)
                        ? {hideTabPlatform: Boolean(idx.hideTabPlatform)}
                        : {};
                    return {
                        ready: !skeletonVisible && (newPageButtons > 0 || (rows > 0 && switches > 0)),
                        skeletonVisible,
                        rows,
                        buttons: newPageButtons,
                        newPageButtons,
                        switches,
                        indexPageData: fallbackIdx,
                    };
                }"""
            )
        except Exception as exc:
            assert_not_subaccount_blocked(page)
            msg = str(exc).lower()
            if any(marker in msg for marker in _TRANSIENT_NAV_EVAL_MARKERS):
                _pump_wait(page, 350)
                continue
            raise
        if captured_index_data and "hideTabPlatform" in captured_index_data:
            state["indexPageData"] = {"hideTabPlatform": bool(captured_index_data["hideTabPlatform"])}
        if state.get("ready"):
            if captured_index_data is not None and "hideTabPlatform" not in state.get("indexPageData", {}):
                grace_end = min(deadline, time.monotonic() + max(0.0, index_data_grace_ms / 1000.0))
                while time.monotonic() < grace_end:
                    drain_index_page_data(page, captured_index_data)
                    if "hideTabPlatform" in captured_index_data:
                        state["indexPageData"] = {"hideTabPlatform": bool(captured_index_data["hideTabPlatform"])}
                        break
                    _pump_wait(page, 200)
            return state
        _pump_wait(page, 350)
    raise SafetyError("smartshop-list-skeleton-timeout")


# ---------------------------------------------------------------------------
# Pitfalls 5 & 6 + Calibration 2: Same-origin shop.m warm-up & taro-scroll-view-core tag
# ---------------------------------------------------------------------------
def capture_benchmark_msite(playwright, shop_id: str, output_dir: Path, *, warmup_seconds: float = 3.0) -> dict[str, Any]:
    """Capture real mobile M-site via same-origin shop.m warm-up + <taro-scroll-view-core> dual scroll (Calibration 2)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    browser = _launch_anonymous_headless_browser(playwright, "mobile")
    try:
        context = browser.new_context(
            user_agent=IPHONE_UA,
            viewport={"width": 390, "height": 844},
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
        )
        page = context.new_page()
        warmup_url = f"https://shop.m.jd.com/?shopId={shop_id}"
        target_url = f"https://shop.m.jd.com/shop/home?shopId={shop_id}"
        page.goto(warmup_url, wait_until="domcontentloaded", timeout=25000)
        if warmup_seconds > 0:
            time.sleep(warmup_seconds)
        page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
        if "download" in page.url.lower() and "app" in page.url.lower():
            raise SafetyError("benchmark-msite-redirected-to-app-download")

        for _ in range(10):
            page.evaluate(
                """() => {
                    window.scrollBy(0, 680);
                    document.querySelectorAll('taro-scroll-view-core, .taro-scroll-view-core, [class*="scroll-view"]').forEach(el => {
                        if (el.scrollHeight > el.clientHeight) {
                            el.scrollTop += 680;
                            el.dispatchEvent(new Event('scroll', {bubbles: true}));
                        }
                    });
                }"""
            )
            time.sleep(0.45)

        raw_imgs = page.evaluate(
            """() => Array.from(document.querySelectorAll('img')).map(img => ({
                src: img.currentSrc || img.src || img.getAttribute('data-src') || '',
                width: Math.round(img.getBoundingClientRect().width),
                height: Math.round(img.getBoundingClientRect().height),
                top: Math.round(img.getBoundingClientRect().top + window.scrollY),
            })).filter(x => x.src && x.width >= 60 && x.height >= 40)"""
        )
        cleaned_floors = []
        seen = set()
        for item in raw_imgs:
            clean = strip_avif_url(item["src"])
            if clean and clean not in seen:
                seen.add(clean)
                cleaned_floors.append({**item, "cleanUrl": clean})
        shot = output_dir / f"benchmark-msite-{shop_id}.png"
        page.screenshot(path=str(shot), full_page=True)
        body_snippet = _page_body_text_snippet(page) if not cleaned_floors else ""
        is_queue_page = (
            not cleaned_floors
            and bool(re.search(r"排队|人太多|稍后再试|访问人数过多|安全验证|验证码|请验证", body_snippet))
        )
        return {
            "ok": not is_queue_page,
            "status": "blocked-queue-page" if is_queue_page else "captured",
            "capturePlatform": "mobile-msite",
            "shopId": str(shop_id),
            "warmupUrl": warmup_url,
            "finalUrl": page.url,
            "floorImageCount": len(cleaned_floors),
            "floors": cleaned_floors,
            "screenshot": str(shot),
        }
    finally:
        browser.close()


def capture_benchmark_pc(
    playwright,
    shop_id: str,
    output_dir: Path,
    *,
    timeout_ms: int = 45000,
    retries: int = 2,
) -> dict[str, Any]:
    """Capture 1920px PC benchmark shop ONLY when decorating target independent 1920px PC."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    browser = _launch_anonymous_headless_browser(playwright, "pc-1920")
    try:
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = context.new_page()
        target_url = f"https://mall.jd.com/index-{shop_id}.html"
        last_exc: Exception | None = None
        for attempt in range(max(1, int(retries))):
            try:
                page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < max(1, int(retries)):
                    time.sleep(1.5)
        if last_exc is not None:
            raise last_exc
        for _ in range(8):
            page.evaluate("() => window.scrollBy(0, 850)")
            time.sleep(0.4)
        raw_imgs = page.evaluate(
            """() => Array.from(document.querySelectorAll('img')).map(img => ({
                src: img.currentSrc || img.src || '',
                width: Math.round(img.getBoundingClientRect().width),
                height: Math.round(img.getBoundingClientRect().height),
            })).filter(x => x.src && x.width >= 180 && x.height >= 60)"""
        )
        floors = [{**x, "cleanUrl": strip_avif_url(x["src"])} for x in raw_imgs]
        shot = output_dir / f"benchmark-pc1920-{shop_id}.png"
        page.screenshot(path=str(shot), full_page=True)
        return {"capturePlatform": "pc-1920", "shopId": str(shop_id), "floorImageCount": len(floors), "floors": floors, "screenshot": str(shot)}
    finally:
        browser.close()


# ---------------------------------------------------------------------------
# Step 4: Headless HTML multi-card compositor + getBoundingClientRect hotspots
# ---------------------------------------------------------------------------
def render_html_slices_headless(run_dir: Path, html_slices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Render HTML multi-card slices at 1125px/1920px and extract pixel hotspots via getBoundingClientRect."""
    from playwright.sync_api import sync_playwright

    out_dir = Path(run_dir) / "slices"
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    with sync_playwright() as pw:
        browser = _launch_anonymous_headless_browser(pw, "pc-1920")
        try:
            for spec in html_slices:
                slice_id = str(spec["sliceId"])
                platform_kind = str(spec.get("platform") or "mobile")
                width = MOBILE_SLICE_WIDTH if platform_kind == "mobile" else PC_SLICE_WIDTH
                height_hint = int(spec.get("height") or 900)
                context = browser.new_context(viewport={"width": width, "height": max(height_hint, 900)}, device_scale_factor=1)
                page = context.new_page()
                if spec.get("htmlFile"):
                    html_text = (Path(run_dir) / spec["htmlFile"] if not Path(spec["htmlFile"]).is_absolute() else Path(spec["htmlFile"])).read_text(encoding="utf-8")
                else:
                    html_text = str(spec["html"])
                page.set_content(html_text, wait_until="load")
                measured = page.evaluate(
                    """() => {
                        const root = document.querySelector('[data-slice-root]') || document.body;
                        const rr = root.getBoundingClientRect();
                        const aspectMismatches = [];
                        root.querySelectorAll('img[data-check-ratio], .ratio-box img').forEach((img, idx) => {
                            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                                const box = (img.parentElement || img).getBoundingClientRect();
                                if (box.width > 0 && box.height > 0) {
                                    const cr = box.width / box.height;
                                    const ir = img.naturalWidth / img.naturalHeight;
                                    if (Math.abs(cr - ir) / ir > 0.03) {
                                        aspectMismatches.push({index: idx, containerRatio: cr, imageRatio: ir});
                                    }
                                }
                            }
                        });
                        const cards = Array.from(root.querySelectorAll('[data-hotspot], [data-sku]')).map(el => {
                            const r = el.getBoundingClientRect();
                            return {
                                skuId: el.getAttribute('data-sku') || '',
                                url: el.getAttribute('data-url') || '',
                                label: el.getAttribute('data-label') || (el.textContent || '').trim().slice(0, 24),
                                x: r.left - rr.left,
                                y: r.top - rr.top,
                                width: r.width,
                                height: r.height,
                            };
                        });
                        return {width: Math.round(rr.width), height: Math.round(rr.height), cards, aspectMismatches};
                    }"""
                )
                if measured.get("aspectMismatches"):
                    bad = measured["aspectMismatches"][0]
                    validate_slice_spec(
                        platform_kind,
                        width,
                        max(1, int(measured["height"])),
                        1024,
                        container_width=bad["containerRatio"],
                        container_height=1.0,
                        image_width=bad["imageRatio"],
                        image_height=1.0,
                    )
                root_loc = page.locator("[data-slice-root]").first if page.locator("[data-slice-root]").count() else page.locator("body")
                png_bytes = root_loc.screenshot(type="png")
                target_file = out_dir / f"{slice_id}.png"
                saved = encode_slice_under_limit(png_bytes, target_file, platform_kind=platform_kind)
                hotspots = build_hotspots_from_dom_rects(
                    measured["cards"],
                    slice_width=saved["width"],
                    slice_height=saved["height"],
                    platform_kind=platform_kind,
                )
                results.append({
                    "sliceId": slice_id,
                    **saved,
                    "hotspots": hotspots,
                })
                context.close()
        finally:
            browser.close()
    return results


# ---------------------------------------------------------------------------
# Pitfalls 15-20 + Calibrations 3, 4, 5: Mobile SmartShop DOM protections
# ---------------------------------------------------------------------------
def dismiss_new_shop_guide_overlay(page) -> int:
    """Click skip & remove full-screen .J_editorGuideOverlay blocking clicks on new shops (Pitfall 15)."""
    return int(
        page.evaluate(
            """() => {
                let removed = 0;
                document.querySelectorAll('.J_editorGuideOverlay, [class*="editorGuideOverlay"]').forEach(overlay => {
                    const skip = overlay.querySelector('.skip, .close, [class*="skip"], [class*="close"], button');
                    if (skip) { try { skip.click(); } catch (_) {} }
                    overlay.remove();
                    removed += 1;
                });
                return removed;
            }"""
        )
    )


def is_floor_drawer_open(page) -> bool:
    """Detect .J_layoutModule open state by real viewport rect.left < innerWidth - 40 (Pitfall 16)."""
    return bool(
        page.evaluate(
            """() => {
                const drawer = document.querySelector('.J_layoutModule');
                if (!drawer) return false;
                const rect = drawer.getBoundingClientRect();
                return rect.width > 20 && rect.left < (window.innerWidth - 40);
            }"""
        )
    )


def ensure_floor_drawer_open(page) -> bool:
    """Dismiss guide overlay and open .J_layoutModule via .cd-icons-quiNav JS click (Calibration 3)."""
    dismiss_new_shop_guide_overlay(page)
    if is_floor_drawer_open(page):
        return True
    page.evaluate(
        """() => {
            const btn = document.querySelector(
                '.cd-icons-quiNav, .J_openLayoutModule, [data-action="layoutModule"], .editor-right-bar .set'
            );
            if (btn) btn.click();
        }"""
    )
    time.sleep(0.35)
    return is_floor_drawer_open(page)


def click_drawer_floor_action(page, floor_selector_or_id: str, action: str = "set") -> bool:
    """Click i[data-type='set'|'remove'] inside .J_layoutModule dd[data-module-floorid] (Calibration 3)."""
    if action not in ("set", "remove"):
        raise ValueError(f"不支持的楼层抽屉动作：{action}")
    ensure_floor_drawer_open(page)
    return bool(
        page.evaluate(
            """({key, act}) => {
                const rows = Array.from(document.querySelectorAll('.J_layoutModule dd[data-module-floorid]'));
                const hit = rows.find(dd =>
                    dd.getAttribute('data-module-floorid') === key || (dd.textContent || '').trim().includes(key)
                );
                if (!hit) return false;
                const icon = hit.querySelector(`i[data-type="${act}"]`);
                if (!icon) return false;
                icon.click();
                return true;
            }""",
            {"key": str(floor_selector_or_id), "act": action},
        )
    )


def read_module_bar_floors(page) -> list[str]:
    """Read floor list from window._ModuleBarV2.state.floorDatas.floors with dd[data-module-floorid] fallback (Calibration 3)."""
    return list(
        page.evaluate(
            """() => {
                const bar = window._ModuleBarV2;
                const stateFloors = bar && bar.state && bar.state.floorDatas && bar.state.floorDatas.floors;
                if (Array.isArray(stateFloors) && stateFloors.length > 0) {
                    return stateFloors.map(f => String(f.moduleName || f.name || f.title || f.floorId || f.tplId || '').trim()).filter(Boolean);
                }
                return Array.from(document.querySelectorAll(
                    '.J_layoutModule dd[data-module-floorid], [data-module-instanceid]'
                )).map(el => (
                    (el.textContent || '').trim() || el.getAttribute('data-module-floorid') || el.getAttribute('data-module-instanceid') || ''
                )).filter(Boolean);
            }"""
        )
    )


def scroll_left_module_into_viewport(page, module_key: str) -> dict[str, float]:
    """Scroll left 2512px library so .J_dragItem[data-tpl-id] enters [120, 820] viewport (Pitfall 17 & Calibration 4)."""
    dismiss_new_shop_guide_overlay(page)
    tpl_id = MODULE_TPL_IDS.get(module_key) or (module_key if str(module_key).isdecimal() else "")
    box = page.evaluate(
        """({tplId, label}) => {
            let target = tplId ? document.querySelector(`.J_dragItem[data-tpl-id="${tplId}"]`) : null;
            if (!target) {
                const items = Array.from(document.querySelectorAll(
                    '.J_dragItem, .J_moduleList li, .module-list-item, [draggable="true"], .left-module-item'
                ));
                target = items.find(el => (el.textContent || '').trim().includes(label));
            }
            if (!target) return null;
            let parent = target.parentElement;
            while (parent && parent !== document.body) {
                const style = getComputedStyle(parent);
                if ((style.overflowY === 'auto' || style.overflowY === 'scroll') && parent.scrollHeight > parent.clientHeight) {
                    const pr = parent.getBoundingClientRect();
                    const tr = target.getBoundingClientRect();
                    if (tr.top < 120 || tr.top > 820) {
                        parent.scrollTop += (tr.top - Math.max(200, pr.top + 160));
                    }
                    break;
                }
                parent = parent.parentElement;
            }
            const r = target.getBoundingClientRect();
            if (r.top < 120 || r.top > 820) {
                target.scrollIntoView({block: 'center'});
            }
            const finalRect = target.getBoundingClientRect();
            return {x: finalRect.left + finalRect.width / 2, y: finalRect.top + finalRect.height / 2, top: finalRect.top};
        }""",
        {"tplId": tpl_id, "label": str(module_key)},
    )
    if not box or not (80 <= float(box["top"]) <= 880):
        raise SafetyError(f"module-not-in-safe-viewport:{module_key}")
    return box


def active_config_panel(page):
    """Isolate inner .cd-module-form-overlay:visible inside .J_moduleConfigContainer:visible (Pitfall 17)."""
    inner = page.locator(".J_moduleConfigContainer:visible .cd-module-form-overlay:visible")
    if inner.count() > 0:
        return inner.last
    return page.locator(".J_moduleConfigContainer:visible").last


def active_pc_config_panel(page):
    """Isolate centered PC modal config panel .cd-module-form-wrap.show / .J_modalOverlay.show (Calibration 6)."""
    pc_modal = page.locator(".cd-module-form-wrap.show, .J_modalOverlay.show")
    if pc_modal.count() > 0:
        return pc_modal.last
    return page.locator(".J_moduleConfigContainer:visible").last


def _click_modal_overlay_confirm_if_present(page) -> bool:
    """Click OK strictly inside a visible modal overlay (never hit an open config panel's .J_btnOK)."""
    ok_btn = page.locator(
        ".J_modalOverlay:visible .J_btnOK:visible, "
        ".J_modalOverlay:visible .cd-btn-ok:visible, "
        ".jd-modal:visible button:has-text('确定'):visible, "
        ".ant-modal:visible button:has-text('确定'):visible"
    ).last
    if ok_btn.count() > 0:
        ok_btn.click()
        time.sleep(0.45)
        return True
    return False


def clear_default_placeholder_floors(page, *, max_removals: int = 12) -> int:
    """Remove removable default blank placeholder modules on brand-new drafts before assembling floors."""
    ensure_floor_drawer_open(page)
    removed = 0
    for _ in range(max_removals):
        did_remove = bool(
            page.evaluate(
                """() => {
                    const rows = Array.from(document.querySelectorAll('.J_layoutModule dd[data-module-floorid]'));
                    for (const dd of rows) {
                        const rm = dd.querySelector('i[data-type="remove"]');
                        if (rm) {
                            rm.click();
                            return true;
                        }
                    }
                    return false;
                }"""
            )
        )
        if not did_remove:
            break
        removed += 1
        time.sleep(0.25)
        _click_modal_overlay_confirm_if_present(page)
    return removed


def hide_floor_bottom_margin(panel, *, hide_all_margins: bool = True) -> bool:
    """Click all '隐藏' labels (bottom margin, left/right margin, corner radius) for 0px seamless stitching."""
    return bool(
        panel.evaluate(
            """(root, all) => {
                const labels = Array.from(root.querySelectorAll('label')).filter(
                    l => /隐藏/.test((l.textContent || '').trim())
                );
                if (!labels.length) return false;
                const targets = all ? labels : [labels[0]];
                let clicked = false;
                for (const hit of targets) {
                    const inp = hit.querySelector('input[type="checkbox"], input[type="radio"]');
                    if (inp) {
                        if (!inp.checked) hit.click();
                        clicked = true;
                    } else {
                        hit.click();
                        clicked = true;
                    }
                }
                return clicked;
            }""",
            bool(hide_all_margins),
        )
    )


def save_current_floor_panel(panel) -> None:
    """Save single floor immediately via .cd-btn-ok.J_btnOK inside active config panel (Calibration 3)."""
    save_btn = panel.locator(".cd-btn-ok.J_btnOK:visible, .J_btnOK:visible").last
    if save_btn.count() == 0:
        raise SafetyError("floor-panel-save-btn-J_btnOK-not-found")
    save_btn.click()
    time.sleep(0.5)


def fill_config_input_with_events(panel, selector: str, value: str) -> None:
    """Fill input inside active config panel and dispatch keyup + change so SmartShop state commits (Pitfall 17)."""
    loc = panel.locator(selector).first
    loc.fill(str(value))
    loc.evaluate(
        """(el) => {
            el.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true}));
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
        }"""
    )


def clear_existing_hotspot_images(panel) -> int:
    """Loop-click ._deleteImg to clear existing .J_imgWap items so uploads never stack double images (Pitfall 18)."""
    removed = 0
    for _ in range(12):
        if panel.locator(".J_imgWap:visible").count() == 0:
            break
        del_btn = panel.locator("._deleteImg:visible").first
        if del_btn.count() == 0:
            break
        del_btn.click()
        removed += 1
        time.sleep(0.2)
    return removed


def wait_modal_overlays_cleared(page, *, timeout_ms: int = 10000) -> None:
    """Poll until visible .J_modalOverlay count reaches 0 so fade-out never swallows link clicks (Pitfall 18)."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        visible_count = page.evaluate(
            """() => Array.from(document.querySelectorAll('.J_modalOverlay')).filter(el => {
                const s = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.02 && r.width > 0;
            }).length"""
        )
        if visible_count == 0:
            return
        time.sleep(0.2)
    raise SafetyError("modal-overlay-fadeout-timeout")


def select_gallery_image_by_prefix(page, filename_prefix: str, *, timeout_ms: int = 20000) -> None:
    """Match .J_modalOverlay:visible .J_sourceList li via real click on J_picCheckbox/.cd-pic-show/.J_sourceInfo."""
    prefix = str(filename_prefix).strip()
    if not prefix:
        raise ValueError("filename_prefix 不能为空")
    deadline = time.monotonic() + timeout_ms / 1000.0
    matched_idx: int | None = None
    in_overlay = False
    while time.monotonic() < deadline:
        found = page.evaluate(
            """(pfx) => {
                const overlays = Array.from(document.querySelectorAll('.J_modalOverlay')).filter(el => {
                    const s = getComputedStyle(el);
                    return s.display !== 'none' && s.visibility !== 'hidden' && el.getBoundingClientRect().width > 0;
                });
                const useOverlay = overlays.length > 0;
                const root = useOverlay ? overlays[overlays.length - 1] : document;
                const items = Array.from(root.querySelectorAll('.J_sourceList li, .J_picList li'));
                for (let idx = 0; idx < items.length; idx++) {
                    const li = items[idx];
                    const info = li.querySelector('.J_sourceInfo');
                    const dataName = (info && info.getAttribute('data-name')) || li.getAttribute('data-name') || '';
                    const attrs = Array.from(li.querySelectorAll('[title],[alt],[data-name]')).map(
                        n => (n.getAttribute('data-name') || '') + ' ' + (n.getAttribute('title') || '') + ' ' + (n.getAttribute('alt') || '')
                    ).join(' ');
                    const text = dataName + ' ' + (li.textContent || '') + ' ' + (li.getAttribute('title') || '') + ' ' + attrs;
                    if (text.includes(pfx)) {
                        return {index: idx, inOverlay: useOverlay};
                    }
                }
                return null;
            }""",
            prefix,
        )
        if found is not None:
            matched_idx = int(found["index"])
            in_overlay = bool(found["inOverlay"])
            break
        time.sleep(0.35)
    if matched_idx is None:
        raise SafetyError(f"gallery-image-prefix-not-found:{prefix}")

    scope = page.locator(".J_modalOverlay:visible").last if in_overlay else page
    tile = scope.locator(".J_sourceList li, .J_picList li").nth(matched_idx)
    checkbox = tile.locator("input.J_picCheckbox").first
    if checkbox.count() > 0:
        try:
            if checkbox.is_visible():
                if not checkbox.is_checked():
                    checkbox.click()
            else:
                (tile.locator(".cd-pic-show:visible").first if tile.locator(".cd-pic-show:visible").count() > 0 else tile).click()
            if not checkbox.is_checked():
                checkbox.check(force=True)
        except Exception:
            (tile.locator(".J_sourceInfo:visible").first if tile.locator(".J_sourceInfo:visible").count() > 0 else tile).click()
    elif tile.locator(".J_sourceInfo:visible").count() > 0:
        tile.locator(".J_sourceInfo:visible").first.click()
    elif tile.locator(".cd-pic-show:visible").count() > 0:
        tile.locator(".cd-pic-show:visible").first.click()
    else:
        tile.click()
    time.sleep(0.2)

    ensure_btn = page.locator(
        ".J_modalOverlay:visible a.cd-btn-ok.J_sourceEnsureBtn:visible, "
        ".J_modalOverlay:visible .J_sourceEnsureBtn:visible, "
        ".J_sourceEnsureBtn:visible"
    ).last
    if ensure_btn.count() > 0:
        ensure_btn.click()
    else:
        confirm_btn = page.locator(".J_modalOverlay:visible .J_btnOK:visible, .J_modalOverlay:visible .cd-btn-ok.J_btnOK:visible").last
        confirm_btn.click()
    wait_modal_overlays_cleared(page)


def upload_file_to_gallery_and_select(page, panel, image_path: Path, *, add_carousel_frame: bool = False) -> None:
    """Open gallery via .J_openImgCenter (or .J_addImgBtn first), upload via input.J_fileUpload, select in .J_sourceList (Calibration 4)."""
    if add_carousel_frame:
        add_btn = panel.locator(".J_addImgBtn:visible").first
        if add_btn.count() > 0:
            add_btn.click()
            time.sleep(0.3)
    open_btn = panel.locator(".J_openImgCenter:visible").last
    if open_btn.count() == 0:
        raise SafetyError("gallery-trigger-J_openImgCenter-not-found")
    open_btn.click()
    time.sleep(0.45)
    file_input = page.locator(".J_modalOverlay:visible input.J_fileUpload, input.J_fileUpload").last
    if file_input.count() > 0:
        file_input.set_input_files(str(image_path))
        time.sleep(0.9)
    select_gallery_image_by_prefix(page, image_path.stem)


def open_link_tool_with_retry(page, trigger_locator, *, retries: int = 3) -> None:
    """Wait for .J_modalOverlay==0 then click link trigger with up to 3 retries until .cd-link-tool mounts (Pitfall 18)."""
    wait_modal_overlays_cleared(page)
    for _ in range(max(1, retries)):
        trigger_locator.click()
        time.sleep(0.35)
        if page.locator(".cd-link-tool:visible").count() > 0:
            return
    raise SafetyError("cd-link-tool-open-failed")


def _extract_sku_id_for_link(hotspot: dict[str, Any]) -> str:
    sku_id = str(hotspot.get("skuId") or "").strip()
    if sku_id.isdecimal():
        return sku_id
    match = _SKU_FROM_URL_RE.search(str(hotspot.get("url") or ""))
    if match:
        return match.group(1)
    raise ValueError(f"热区缺少可搜索的真实商品 SKU 编号：{hotspot}")


def bind_sku_in_cd_link_tool(page, sku_id: str) -> None:
    """Bind SKU inside .cd-link-tool: leaf '商品详情' tab -> J_searchInput -> .cd-sure-btn.J_searchBtn -> radio -> confirm."""
    sku = str(sku_id).strip()
    if not sku.isdecimal():
        raise ValueError(f"无效的 SKU 编号：{sku_id}")
    tool = page.locator(".cd-link-tool:visible").last
    tab = tool.locator(
        "label:has-text('商品详情'):visible, li:has-text('商品详情'):visible, "
        "a:has-text('商品详情'):visible, span:has-text('商品详情'):visible"
    ).first
    if tab.count() > 0:
        tab.click()
        time.sleep(0.25)
    search_deadline = time.monotonic() + 4.0
    search_inp = tool.locator("input.J_searchInput:visible").first
    while search_inp.count() == 0 and time.monotonic() < search_deadline:
        time.sleep(0.15)
        search_inp = tool.locator("input.J_searchInput:visible").first
    if search_inp.count() == 0:
        search_inp = tool.locator("input.J_searchInput").first
    search_inp.fill(sku)
    search_inp.press("Enter")
    search_btn = tool.locator(
        ".cd-sure-btn.J_searchBtn:visible, button.J_searchBtn:visible, a.J_searchBtn:visible, "
        "span.J_searchBtn:visible, button:has-text('搜索'):visible, a:has-text('搜索'):visible"
    ).first
    if search_btn.count() > 0:
        search_btn.click()
    deadline = time.monotonic() + 10.0
    radio_checked = False
    while time.monotonic() < deadline:
        row_items = tool.locator("tr, li, .cd-simulink-item").filter(has=page.locator("input.cd-simulink-radio:visible"))
        if row_items.count() > 0:
            target_row = row_items.filter(has_text=sku).first
            if target_row.count() == 0:
                target_row = tool.locator(
                    f"tr[data-sku='{sku}'], li[data-sku='{sku}'], .cd-simulink-item[data-sku='{sku}']"
                ).filter(has=page.locator("input.cd-simulink-radio:visible")).first
            if target_row.count() > 0:
                target_row.locator("input.cd-simulink-radio:visible").first.click()
                radio_checked = True
                break
        else:
            radio = tool.locator("input.cd-simulink-radio:visible").first
            if radio.count() > 0:
                radio.click()
                radio_checked = True
                break
        time.sleep(0.25)
    if not radio_checked:
        raise SafetyError(f"cd-link-tool-sku-radio-not-found:{sku}")
    ok_btn = tool.locator(
        ".cd-footer .cd-ok.J_ok:visible, .cd-ok.J_ok:visible, .J_ok:visible, "
        ".J_btnOK:visible, .cd-btn-ok:visible, button:has-text('确定'):visible, a:has-text('确定'):visible"
    ).last
    if ok_btn.count() == 0:
        ok_btn = page.locator(
            ".J_modalOverlay:visible .cd-ok.J_ok:visible, "
            ".J_modalOverlay:visible .cd-btn-ok:visible, "
            ".J_modalOverlay:visible .J_btnOK:visible"
        ).last
    ok_btn.click()
    time.sleep(0.25)


def configure_smart_products_manual_skus(page, panel, title: str, sku_ids: list[str]) -> None:
    """Configure 智能商品 supporting both brand-new 新建商品组 direct modal & existing .J_edit-item comma-SKU flow."""
    valid_title = validate_smart_shelf_title(title)
    clean_skus = [str(s).strip() for s in (sku_ids or []) if str(s).strip().isdecimal()]
    if not clean_skus:
        raise ValueError("智能商品模块需要至少 1 个在售有货 SKU 编号")

    title_sel = "input[placeholder*='20个字符']:visible, input[placeholder*='标题']:visible, input[name*='title']:visible"
    if panel.locator(title_sel).count() == 0:
        title_sel = "input[type='text']:visible:not([placeholder*='模块名称'])"
    if panel.locator(title_sel).count() > 0:
        fill_config_input_with_events(panel, title_sel, valid_title)

    manual_opt = panel.locator(
        "span.cd-btn-gray.J_addGoodsGroup:visible, .J_addGoodsGroup:visible, "
        "label:has-text('手动录入商品'):visible, span:has-text('手动录入商品'):visible"
    ).first
    if manual_opt.count() > 0:
        manual_opt.click()
        time.sleep(0.35)

    # Brand-new smart-products module pops 新建商品组 modal directly (with '添加商品' button or span.J_edit-item);
    # existing modules open via panel .J_edit-item.
    modal_open = page.locator(
        ".J_modalOverlay:visible button:has-text('添加商品'):visible, "
        ".J_modalOverlay:visible a:has-text('添加商品'):visible, "
        ".J_modalOverlay:visible span:has-text('添加商品'):visible, "
        ".J_modalOverlay:visible span.J_edit-item:visible, "
        "textarea.J_sku-textarea:visible, .J_modalOverlay:visible .J_my-confirm-ok:visible"
    ).count() > 0
    if not modal_open:
        edit_btn = panel.locator(".J_edit-item:visible").first
        if edit_btn.count() == 0:
            raise SafetyError("smart-products-J_edit-item-not-found")
        edit_btn.click()
        time.sleep(0.4)

    add_prod_btn = page.locator(
        ".J_modalOverlay:visible span.J_edit-item:visible, "
        ".J_modalOverlay:visible button:has-text('添加商品'):visible, "
        ".J_modalOverlay:visible a:has-text('添加商品'):visible, "
        ".J_modalOverlay:visible span:has-text('添加商品'):visible, "
        "button:has-text('添加商品'):visible"
    ).last
    if add_prod_btn.count() > 0 and page.locator("textarea.J_sku-textarea:visible").count() == 0:
        add_prod_btn.click()
        time.sleep(0.35)

    sku_tab = page.locator(
        "li:has-text('SKU ID录入'):visible, a:has-text('SKU ID录入'):visible, span:has-text('SKU ID录入'):visible, "
        "label:has-text('SKU ID录入'):visible, "
        "li:has-text('SKU录入'):visible, a:has-text('SKU录入'):visible, span:has-text('SKU录入'):visible"
    ).last
    if sku_tab.count() > 0:
        sku_tab.click()
        time.sleep(0.25)

    sku_box = page.locator("textarea.J_sku-textarea:visible").last
    if sku_box.count() == 0:
        raise SafetyError("smart-products-J_sku-textarea-not-found")
    sku_box.fill(",".join(clean_skus))

    add_sku_btn = page.locator(".J_add-sku:visible").last
    if add_sku_btn.count() > 0:
        add_sku_btn.click()
        time.sleep(0.4)

    submit_btn = page.locator(
        ".J_submit:visible, "
        ".J_modalOverlay:visible button:has-text('提交'):visible, .J_modalOverlay:visible a:has-text('提交'):visible, "
        ".J_modalOverlay:visible button:has-text('查询'):visible, .J_modalOverlay:visible .J_submitSku:visible"
    ).last
    if submit_btn.count() > 0:
        submit_btn.click()
        time.sleep(0.5)

    confirm_ok = page.locator(".J_my-confirm-ok:visible").last
    if confirm_ok.count() == 0:
        raise SafetyError("smart-products-J_my-confirm-ok-not-found")
    confirm_ok.click()
    wait_modal_overlays_cleared(page)
    save_current_floor_panel(panel)


def remove_sku_from_smart_products_group(page, panel, sku_id: str) -> dict[str, Any]:
    """Delete a single SKU inside a saved smart-products group modal, confirming non-button popup and asserting count drop."""
    sku = str(sku_id).strip()
    if not sku.isdecimal():
        raise ValueError(f"无效的 SKU 编号：{sku_id}")
    if page.locator(".J_modalOverlay:visible .J_my-confirm-ok:visible").count() == 0:
        edit_btn = panel.locator(".J_edit-item:visible").first
        if edit_btn.count() == 0:
            raise SafetyError("smart-products-J_edit-item-not-found")
        edit_btn.click()
        time.sleep(0.4)

    modal = page.locator(".J_modalOverlay:visible").last
    row_sel = "tbody tr, .sku-item, li[data-sku]"
    before_count = modal.locator(row_sel).count()
    target_row = modal.locator(f"tr:has-text('{sku}'), [data-sku='{sku}']").first
    if target_row.count() == 0:
        raise SafetyError(f"smart-products-sku-row-not-found:{sku}")
    del_btn = target_row.locator(".J_del-sku, [data-action='delete'], a:has-text('删除'), span:has-text('删除'), button:has-text('删除')").first
    if del_btn.count() == 0:
        raise SafetyError(f"smart-products-sku-delete-trigger-not-found:{sku}")
    del_btn.click()
    time.sleep(0.3)

    # Confirm non-button secondary confirmation popup ("确定删除吗？")
    page.evaluate(
        """() => {
            const nodes = Array.from(document.querySelectorAll('a, button, span, div')).filter(el => {
                if (el.children.length > 0) return false;
                const t = (el.textContent || '').trim();
                const s = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return t === '确定' && s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
            });
            const hit = nodes[nodes.length - 1];
            if (hit) hit.click();
        }"""
    )
    time.sleep(0.35)
    after_count = modal.locator(row_sel).count()
    if before_count > 0 and after_count >= before_count:
        raise SafetyError(f"smart-products-sku-delete-count-unchanged:before={before_count},after={after_count}")

    confirm_ok = page.locator(".J_my-confirm-ok:visible").last
    if confirm_ok.count() == 0:
        raise SafetyError("smart-products-J_my-confirm-ok-not-found")
    confirm_ok.click()
    wait_modal_overlays_cleared(page)
    save_current_floor_panel(panel)
    return {"ok": True, "removedSku": sku, "beforeCount": before_count, "afterCount": after_count}


def open_hotspot_editor_and_draw_zones(
    page,
    panel,
    hotspots: list[dict[str, Any]],
    *,
    source_width: int,
    source_height: int,
    ultra_flat_banner: bool = False,
) -> int:
    """Mount .J_openHotedit with 3 retries, target visible canvas img clamped to viewport, bind SKU via .cd-link-tool."""
    opened = False
    for _ in range(3):
        panel.locator(".J_openHotedit:visible").first.click()
        time.sleep(0.45)
        if page.locator(".J_modalOverlay:visible .J_hotContainer:visible, .J_hotContainer img:visible, .J_hotContainer:visible").count() > 0:
            opened = True
            break
    if not opened:
        raise SafetyError("hotspot-editor-mount-failed")

    def _measure_visible_canvas() -> dict[str, float] | None:
        return page.evaluate(
            """() => {
                const isVis = el => {
                    if (!el) return false;
                    const s = getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return s.display !== 'none' && s.visibility !== 'hidden' && r.width >= 20 && r.height >= 16;
                };
                const overlays = Array.from(document.querySelectorAll('.J_modalOverlay')).filter(isVis);
                const roots = overlays.length ? [overlays[overlays.length - 1]] : [document];
                let best = null;
                let bestArea = -1;
                for (const root of roots) {
                    const imgs = Array.from(root.querySelectorAll('.J_hotContainer img')).filter(isVis);
                    const cands = imgs.length ? imgs : Array.from(root.querySelectorAll('.J_hotContainer')).filter(isVis);
                    for (const el of cands) {
                        const r = el.getBoundingClientRect();
                        const area = r.width * r.height;
                        if (area > bestArea) {
                            bestArea = area;
                            const container = el.closest('.J_hotContainer') || el;
                            const cr = container.getBoundingClientRect();
                            best = {
                                left: r.left,
                                top: r.top,
                                width: r.width,
                                height: r.height,
                                visLeft: Math.max(r.left, cr.left, 2),
                                visTop: Math.max(r.top, cr.top, 2),
                                visRight: Math.min(r.right, cr.right, window.innerWidth - 16),
                                visBottom: Math.min(r.bottom, cr.bottom, window.innerHeight - 80),
                            };
                        }
                    }
                }
                return best;
            }"""
        )

    canvas_box = None
    stab_deadline = time.monotonic() + 2.5
    while time.monotonic() < stab_deadline:
        canvas_box = _measure_visible_canvas()
        if canvas_box and canvas_box["width"] >= 30 and canvas_box["height"] >= 20:
            break
        time.sleep(0.2)
    if not canvas_box:
        raise SafetyError("hotspot-editor-visible-canvas-not-found")

    hot_scope = page.locator(".J_modalOverlay:visible").last if page.locator(".J_modalOverlay:visible .J_hotContainer:visible").count() > 0 else page
    created = hot_scope.locator(".J_openUrlCenter").count()
    for hs in hotspots:
        drag = compute_safe_hotspot_drag_box(
            hs["pixelRect"],
            source_width=source_width,
            source_height=source_height,
            canvas_width=canvas_box["width"],
            canvas_height=canvas_box["height"],
            ultra_flat_banner=ultra_flat_banner,
        )
        now_count = created
        for attempt_inset in (0.0, 6.0):
            vl, vt = canvas_box["visLeft"] + 2.0, canvas_box["visTop"] + 2.0
            vr, vb = max(vl + 4.0, canvas_box["visRight"] - 2.0), max(vt + 4.0, canvas_box["visBottom"] - 2.0)
            sx = max(vl, min(vr - 4.0, canvas_box["left"] + drag["startX"] + attempt_inset))
            sy = max(vt, min(vb - 4.0, canvas_box["top"] + drag["startY"] + attempt_inset))
            ex = max(sx + 4.0, min(vr, canvas_box["left"] + drag["endX"] - attempt_inset))
            ey = max(sy + 4.0, min(vb, canvas_box["top"] + drag["endY"] - attempt_inset))
            page.mouse.move(sx, sy)
            page.mouse.down()
            page.mouse.move((sx + ex) / 2.0, (sy + ey) / 2.0, steps=4)
            page.mouse.move(ex, ey, steps=4)
            page.mouse.up()
            time.sleep(0.25)
            now_count = hot_scope.locator(".J_openUrlCenter").count()
            if now_count > created:
                break
        if now_count <= created:
            raise SafetyError(f"hotspot-drag-did-not-increment-url-center:{hs.get('label')}")
        created = now_count
        url_trigger = hot_scope.locator(".J_openUrlCenter").nth(created - 1)
        url_trigger.click()
        time.sleep(0.3)
        if page.locator(".cd-link-tool:visible").count() == 0:
            open_link_tool_with_retry(page, url_trigger, retries=3)
        bind_sku_in_cd_link_tool(page, _extract_sku_id_for_link(hs))

    hot_ok = page.locator(".J_modalOverlay:visible .J_btnOK:visible, .J_hotContainer ~ * .J_btnOK:visible").last
    if hot_ok.count() > 0:
        hot_ok.click()
        wait_modal_overlays_cleared(page)
    return created


def reload_and_verify_floor_persistence(page, expected_floor_count: int) -> list[str]:
    """Force page.reload() and verify persisted floors via window._ModuleBarV2.state.floorDatas.floors (Calibration 3)."""
    page.reload(wait_until="domcontentloaded")
    time.sleep(1.5)
    dismiss_new_shop_guide_overlay(page)
    ensure_floor_drawer_open(page)
    floors = read_module_bar_floors(page)
    if len(floors) < expected_floor_count:
        raise SafetyError(f"reload-persistence-floor-count-mismatch:expected>={expected_floor_count},got={len(floors)}")
    return floors


# ---------------------------------------------------------------------------
# Pitfalls 21-24 + Calibration 6: Independent 1920px PC editor protections
# ---------------------------------------------------------------------------
def pc_open_floor_config_modal(page, floor_id_or_instance: str):
    """Open PC floor centered modal (.cd-module-form-wrap.show) via .J_layoutModule dd i[data-type='set'] or instanceid (Calibration 6)."""
    if not click_drawer_floor_action(page, floor_id_or_instance, action="set"):
        loc = page.locator(f'[data-module-instanceid="{floor_id_or_instance}"]').first
        if loc.count() == 0:
            raise SafetyError(f"pc-floor-not-found:{floor_id_or_instance}")
        loc.scroll_into_view_if_needed()
        loc.hover()
        loc.click()
    time.sleep(0.4)
    return active_pc_config_panel(page)


def pc_switch_shop_sign_to_hotspot_tab(panel) -> bool:
    """Switch PC shop-sign modal to '热区' tab before editing shop-sign hotspots (Calibration 6)."""
    tab = panel.locator("li:has-text('热区'), a:has-text('热区'), span:has-text('热区')").first
    if tab.count() > 0:
        tab.click()
        time.sleep(0.25)
        return True
    return False


def pc_replace_or_upload_single_image(page, panel, image_path: Path) -> str:
    """Hover .J_imgWap and call set_input_files directly on .J_imgHandle input[type='file'][data-action='_replaseImg'] (Calibration 6)."""
    img_waps = panel.locator(".J_imgWap:visible")
    if img_waps.count() == 1:
        img_waps.first.hover()
        repl_input = panel.locator(
            '.J_imgHandle input[type="file"][data-action="_replaseImg"], input[type="file"][data-action="_replaseImg"]'
        ).first
        if repl_input.count() > 0:
            repl_input.set_input_files(str(image_path))
            time.sleep(0.9)
            return "in-place-file-input-_replaseImg"
    clear_existing_hotspot_images(panel)
    upload_file_to_gallery_and_select(page, panel, image_path)
    return "gallery-upload"


def pc_set_nav_color_and_close_picker(page, hex_color: str) -> None:
    """Set PC nav color via native HTMLInputElement.prototype.value setter and hide .canvas-color-picker.popup (Pitfall 23)."""
    page.evaluate(
        """(color) => {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            document.querySelectorAll('.canvas-color-picker input, .canvas-color-picker.popup input').forEach(inp => {
                setter.call(inp, color);
                inp.dispatchEvent(new Event('input', {bubbles: true}));
                inp.dispatchEvent(new Event('change', {bubbles: true}));
            });
            document.querySelectorAll('.canvas-color-picker.popup').forEach(pop => {
                pop.style.display = 'none';
            });
        }""",
        str(hex_color),
    )


def pc_enforce_1920_zero_gap(panel) -> None:
    """Force width=1920 and marginBottom=0 on PC full-screen carousel & nav bar (Pitfall 24)."""
    panel.evaluate(
        """(root) => {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            root.querySelectorAll('input').forEach(inp => {
                const label = ((inp.closest('label, .form-item, .config-row') || {}).textContent || '').trim();
                if (/宽度|width/i.test(label) && inp.value !== '1920') {
                    setter.call(inp, '1920');
                    inp.dispatchEvent(new Event('input', {bubbles: true}));
                    inp.dispatchEvent(new Event('change', {bubbles: true}));
                }
                if (/下边距|底边距|margin/i.test(label) && inp.value !== '0') {
                    setter.call(inp, '0');
                    inp.dispatchEvent(new Event('input', {bubbles: true}));
                    inp.dispatchEvent(new Event('change', {bubbles: true}));
                }
            });
        }"""
    )


# ---------------------------------------------------------------------------
# Pitfall 20 + Calibration 7: Official preview child iframe[src*="preview/m"] & 3-click publish
# ---------------------------------------------------------------------------
def resolve_mobile_preview_frame(page):
    """Locate nested mobile simulator child iframe (/preview/m?), strictly excluding main_frame modular-preview shell."""
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        f_url = str(frame.url or "").lower()
        if "/preview/m?" in f_url or ("/preview/m" in f_url and "modular-preview" not in f_url):
            return frame
    iframe_el = page.locator('iframe[src*="/preview/m?"], iframe[src*="/preview/m"]').first
    if iframe_el.count() > 0:
        handle = iframe_el.element_handle()
        if handle is not None:
            content = handle.content_frame()
            if content is not None and content != page.main_frame:
                return content
    return page.main_frame


def export_official_preview_and_qr(page, output_dir: Path) -> dict[str, Any]:
    """Scroll inside child iframe[src*='preview/m'] past virtual .png placeholders to first real floor + export QR (Calibration 7)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    target_frame = resolve_mobile_preview_frame(page)
    img_rows = target_frame.evaluate(
        """() => Array.from(document.querySelectorAll('img')).map(img => {
            const r = img.getBoundingClientRect();
            return {src: img.currentSrc || img.src || '', top: r.top + window.scrollY, width: r.width, height: r.height};
        }).filter(x => x.src && x.width >= 100 && x.height >= 30)"""
    )
    skipped_png = 0
    first_real_top = 0.0
    for row in img_rows:
        if is_virtual_preview_placeholder_url(row["src"]):
            skipped_png += 1
            continue
        first_real_top = max(0.0, float(row["top"]))
        break
    if first_real_top > 0:
        target_frame.evaluate(
            """(y) => {
                window.scrollTo(0, y);
                document.querySelectorAll('taro-scroll-view-core, .taro-scroll-view-core, [class*="scroll"]').forEach(el => {
                    if (el.scrollHeight > el.clientHeight) {
                        el.scrollTop = y;
                        el.dispatchEvent(new Event('scroll', {bubbles: true}));
                    }
                });
                if (document.scrollingElement) document.scrollingElement.scrollTop = y;
            }""",
            first_real_top,
        )
        time.sleep(0.35)

    preview_shot = output_dir / "official-preview-aligned.png"
    iframe_loc = page.locator('iframe[src*="preview/m"]:visible, iframe[src*="preview/m"]').first
    if iframe_loc.count() > 0:
        try:
            iframe_loc.screenshot(path=str(preview_shot), timeout=10000)
        except Exception:
            page.screenshot(path=str(preview_shot), full_page=False)
    else:
        page.screenshot(path=str(preview_shot), full_page=False)

    qr_shot = output_dir / "jd-app-preview-qrcode.png"
    qr_loc = page.locator("canvas:visible, img[src*='qr']:visible, .qrcode img:visible, [class*='qrcode'] canvas:visible").first
    if qr_loc.count() > 0:
        try:
            qr_loc.screenshot(path=str(qr_shot), timeout=10000)
        except Exception:
            page.screenshot(path=str(qr_shot), full_page=False)
    else:
        page.screenshot(path=str(qr_shot), full_page=False)
    return {
        "previewScreenshots": [str(preview_shot)],
        "qrCodePath": str(qr_shot),
        "skippedVirtualPngCount": skipped_png,
        "alignedTopPx": round(first_real_top, 2),
        "usedNestedPreviewIframe": target_frame != page.main_frame,
    }


def click_confirm_modal_if_present(page) -> bool:
    """Click secondary confirmation modal OK (.J_btnOK / 确定) after publish or sync-switch toggle (Calibration 7)."""
    ok_btn = page.locator(
        ".J_modalOverlay:visible .J_btnOK:visible, .cd-btn-ok.J_btnOK:visible, "
        ".jd-modal button:has-text('确定'):visible, .ant-modal button:has-text('确定'):visible, "
        "button:has-text('确定'):visible"
    ).last
    if ok_btn.count() > 0:
        ok_btn.click()
        time.sleep(0.5)
        return True
    return False


def trigger_editor_three_step_publish(page) -> None:
    """Execute SmartShop editor 3-step publish: hover div.J_publishShop (click only if menu stays hidden) -> a.J_atOnce -> modal .J_btnOK."""
    dismiss_new_shop_guide_overlay(page)
    step2_sel = (
        ".cd-publish-select a.J_atOnce:visible, a.J_atOnce:visible, "
        ".J_publishNow:visible, .J_publishPage:visible, "
        "li:has-text('立即发布'):visible, a:has-text('立即发布'):visible, button:has-text('立即发布'):visible"
    )
    step1 = page.locator(
        "div.J_publishShop:visible, .J_publishShop:visible, "
        "button:has-text('发布店铺'):visible, a:has-text('发布店铺'):visible, span:has-text('发布店铺'):visible"
    ).first
    if step1.count() > 0:
        try:
            step1.hover()
            time.sleep(0.25)
        except Exception:
            pass
        if page.locator(step2_sel).count() == 0:
            step1.click()
            time.sleep(0.35)
    step2 = page.locator(step2_sel).first
    if step2.count() == 0:
        raise SafetyError("editor-publish-now-button-not-found")
    step2.click()
    time.sleep(0.45)
    if not _click_modal_overlay_confirm_if_present(page):
        click_confirm_modal_if_present(page)
    time.sleep(1.5)


def verify_draft_published_on_list(
    page,
    draft_title: str,
    *,
    list_url: str = SMARTSHOP_LIST_URL,
    captured_index_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Re-open /jdm/smartshop/list and verify target draft row switched from 未发布 to 已发布/使用中."""
    page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
    wait_smartshop_list_ready(page, captured_index_data=captured_index_data)
    clean_title = str(draft_title or "").strip()
    info = page.evaluate(
        """(title) => {
            const rows = Array.from(document.querySelectorAll('table tbody tr, .jd-table tbody tr, .decorate-list-item, .page-list-item'));
            const texts = rows.map(r => (r.textContent || '').replace(/\\s+/g, ' ').trim());
            const matched = title ? texts.find(t => t.includes(title)) : null;
            return {rowCount: texts.length, matched: matched || ''};
        }""",
        clean_title,
    )
    matched_text = str(info.get("matched") or "")
    if matched_text and ("未发布" in matched_text) and ("已发布" not in matched_text) and ("使用中" not in matched_text):
        raise SafetyError(f"smartshop-publish-status-not-confirmed:{clean_title}")
    return {
        "verified": bool(matched_text and ("已发布" in matched_text or "使用中" in matched_text)) or not clean_title,
        "matchedRowText": matched_text[:200],
        "rowCount": int(info.get("rowCount") or 0),
    }


def set_list_sync_to_pc_switch(page, *, enabled: bool, captured_index_data: dict[str, Any] | None = None) -> bool:
    """Toggle .jd-switch / .ant-switch on /jdm/smartshop/list and auto-confirm secondary popup modal (Calibrations 1 & 7)."""
    wait_smartshop_list_ready(page, captured_index_data=captured_index_data)
    toggled = bool(
        page.evaluate(
            """(wantOn) => {
                const sw = document.querySelector('.jd-switch, .ant-switch, [role="switch"]');
                if (!sw) return false;
                const isOff = sw.hasAttribute('disabled') || sw.classList.contains('jd-switch-disabled') || sw.classList.contains('ant-switch-disabled');
                if (isOff) return false;
                const isChecked = sw.classList.contains('jd-switch-checked') || sw.classList.contains('ant-switch-checked') || sw.getAttribute('aria-checked') === 'true';
                if (Boolean(isChecked) !== Boolean(wantOn)) {
                    sw.click();
                    return true;
                }
                return false;
            }""",
            bool(enabled),
        )
    )
    if toggled:
        time.sleep(0.4)
        click_confirm_modal_if_present(page)
    return toggled


# ---------------------------------------------------------------------------
# High-level headless runner entrypoints wired to CLI
# ---------------------------------------------------------------------------
def run_headless_probe(
    *,
    run_dir: Path,
    profile_dir: Path | None,
    benchmark: str | None,
    target_platform: str,
    pc_choice: str | None,
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    receipt: dict[str, Any] = {"ok": True, "targetPlatform": target_platform}
    if profile_dir is not None:
        list_url = smartshop_list_url(target_platform)
        with SmartShopHeadlessSession(profile_dir, platform_kind=target_platform) as sess:
            receipt["flushReceipt"] = sess.flush_receipt
            sess.page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
            access_pre = evaluate_smartshop_access(sess.page.url, explicit_pc_choice=pc_choice)
            if not access_pre["ok"]:
                return {**receipt, **access_pre}
            list_state = wait_smartshop_list_ready(sess.page, captured_index_data=sess.index_page_data)
            access = evaluate_smartshop_access(
                sess.page.url,
                list_state.get("indexPageData"),
                explicit_pc_choice=pc_choice,
                page_text=_page_body_text_snippet(sess.page),
            )
            # Read-only check: sub-accounts may open /list yet redirect to noOperateAuth only upon opening editor
            if access.get("ok"):
                edit_entry = sess.page.locator(
                    "table tbody tr a:has-text('装修'):visible, .jd-table tbody tr a:has-text('装修'):visible, "
                    "table tbody tr button:has-text('装修'):visible, .decorate-list-item a:has-text('装修'):visible"
                ).first
                if edit_entry.count() > 0:
                    probed_page = None
                    try:
                        with sess.context.expect_page(timeout=6000) as popup_info:
                            edit_entry.click()
                        probed_page = popup_info.value
                        probed_page.wait_for_load_state("domcontentloaded", timeout=15000)
                        time.sleep(0.6)
                        editor_perm = probe_editor_write_permission(probed_page)
                    except Exception:
                        time.sleep(0.6)
                        editor_perm = probe_editor_write_permission(sess.page)
                    finally:
                        if probed_page is not None:
                            try:
                                probed_page.close()
                            except Exception:
                                pass
                    if not editor_perm.get("ok"):
                        access = editor_perm
            receipt["listState"] = list_state
            receipt["access"] = access
            receipt["ok"] = bool(access.get("ok"))

    if benchmark:
        plan = resolve_benchmark_capture_plan(target_platform, benchmark)
        receipt["capturePlan"] = plan
        with sync_playwright() as pw:
            binfo = plan["benchmark"]
            shop_id = binfo.get("shopId")
            if binfo.get("needsItemPageLookup") and binfo.get("itemUrl"):
                br = _launch_anonymous_headless_browser(pw, "mobile")
                try:
                    pg = br.new_page(user_agent=IPHONE_UA)
                    pg.goto(binfo["itemUrl"], wait_until="domcontentloaded", timeout=20000)
                    resolved = extract_benchmark_shop_id(benchmark, html_text=pg.content())
                    shop_id = resolved.get("shopId")
                finally:
                    br.close()
            if not shop_id:
                raise SafetyError("benchmark-shop-id-unresolved")
            if plan["capturePlatform"] == "mobile-msite":
                receipt["benchmarkCapture"] = capture_benchmark_msite(pw, shop_id, Path(run_dir) / "benchmark")
            else:
                receipt["benchmarkCapture"] = capture_benchmark_pc(pw, shop_id, Path(run_dir) / "benchmark")
    return receipt


def create_new_unpublished_draft(
    page,
    draft_title: str,
    *,
    captured_index_data: dict[str, Any] | None = None,
    wait_row_timeout_s: float = 12.0,
) -> str:
    """Always create a brand-new unpublished draft on /jdm/smartshop/list and enter its editor; never return list URL."""
    safe_title = sanitize_draft_title(draft_title)
    wait_smartshop_list_ready(page, captured_index_data=captured_index_data)
    new_btn = page.locator("button:has-text('新建页面'):visible, a:has-text('新建页面'):visible, button:has-text('新建'):visible").first
    if new_btn.count() == 0:
        raise SafetyError("smartshop-new-draft-button-not-found")
    new_btn.click()
    time.sleep(0.35)
    title_inp = page.locator(
        "input[placeholder*='页面名称']:visible, .jd-modal input[type='text']:visible, .ant-modal input[type='text']:visible"
    ).first
    if title_inp.count() > 0:
        title_inp.fill(safe_title)
    confirm_btn = page.locator(
        ".jd-modal button:has-text('确认'):visible, .ant-modal button:has-text('确认'):visible, button:has-text('确认'):visible, "
        ".jd-modal button:has-text('确定'):visible, .ant-modal button:has-text('确定'):visible, "
        "button:has-text('立即创建'):visible, .J_btnOK:visible"
    ).last
    editor_page = None
    if confirm_btn.count() > 0:
        try:
            with page.context.expect_page(timeout=4000) as maybe_popup:
                confirm_btn.click()
            editor_page = maybe_popup.value
        except Exception:
            editor_page = None
    if editor_page is not None:
        try:
            editor_page.wait_for_load_state("domcontentloaded", timeout=20000)
            assert_not_subaccount_blocked(editor_page)
            return editor_page.url
        finally:
            try:
                editor_page.close()
            except Exception:
                pass

    err_loc = page.locator(
        ".jd-message-error:visible, .ant-message-error:visible, .ant-form-item-explain-error:visible, .jd-form-item-explain-error:visible"
    ).first
    if err_loc.count() > 0:
        err_msg = (err_loc.text_content() or "").strip()
        if err_msg:
            raise SafetyError(f"smartshop-create-draft-failed:{err_msg[:80]}")

    # Live SmartShop typically inserts the new unpublished draft row into the list table first.
    deadline = time.monotonic() + max(0.1, float(wait_row_timeout_s))
    row_edit = None
    while time.monotonic() < deadline:
        cand = page.locator(
            f"tr:has-text('{safe_title}') a:has-text('装修'):visible, "
            f"tr:has-text('{safe_title}') button:has-text('装修'):visible, "
            f"tr:has-text('{safe_title}') a:has-text('编辑'):visible, "
            f".decorate-list-item:has-text('{safe_title}') a:has-text('装修'):visible"
        ).first
        if cand.count() > 0:
            row_edit = cand
            break
        time.sleep(0.35)
    if row_edit is not None:
        try:
            with page.context.expect_page(timeout=4000) as edit_popup:
                row_edit.click()
            editor_page = edit_popup.value
            try:
                editor_page.wait_for_load_state("domcontentloaded", timeout=20000)
                assert_not_subaccount_blocked(editor_page)
                return editor_page.url
            finally:
                try:
                    editor_page.close()
                except Exception:
                    pass
        except Exception:
            page.wait_for_load_state("domcontentloaded", timeout=20000)
            assert_not_subaccount_blocked(page)
            if "/smartshop/list" in str(page.url or "").lower():
                raise SafetyError("smartshop-create-draft-failed:editor-did-not-open")
            return page.url
    page.wait_for_load_state("domcontentloaded", timeout=20000)
    assert_not_subaccount_blocked(page)
    if "/smartshop/list" in str(page.url or "").lower():
        raise SafetyError("smartshop-create-draft-failed:stayed-on-list-page")
    return page.url


def _compute_mobile_drop_target(page, *, bottom: bool = False) -> dict[str, float]:
    """Dynamically compute drop anchor below locked top modules (handles both 2-locked & 4-locked shops)."""
    coords = page.evaluate(
        """(wantBottom) => {
            const canvas = document.querySelector('.J_moduleContainer, .J_canvas, .cd-canvas, #J_canvas, .phone-preview, .canvas-wrap');
            const cr = canvas ? canvas.getBoundingClientRect() : null;
            const cx = cr && cr.width > 120 ? (cr.left + cr.width / 2) : 720;
            const vh = window.innerHeight || 960;
            if (wantBottom) {
                if (canvas && canvas.scrollHeight > canvas.clientHeight) {
                    canvas.scrollTop = canvas.scrollHeight;
                }
                const allNodes = Array.from((canvas || document).querySelectorAll('.J_moduleTag, [data-module-instanceid]'));
                const memberNode = allNodes.find(el => /会员内购会/.test(el.textContent || ''));
                if (memberNode) {
                    const mr = memberNode.getBoundingClientRect();
                    return {x: cx, y: Math.max(180, Math.min(vh - 120, mr.top - 12))};
                }
                const bottomY = cr ? Math.min(vh - 120, Math.max(360, cr.bottom - 80)) : 680;
                return {x: cx, y: bottomY};
            }
            const locked = Array.from((canvas || document).querySelectorAll('.J_moduleTag')).filter(el => {
                const r = el.getBoundingClientRect();
                return r.width > 40 && r.height > 10 && r.top >= 0 && r.top < vh - 120;
            });
            let maxLockedBottom = 336;
            for (const el of locked) {
                const r = el.getBoundingClientRect();
                if (r.bottom > maxLockedBottom) maxLockedBottom = r.bottom;
            }
            const dropY = Math.max(360, Math.min(vh - 140, maxLockedBottom + 24));
            return {x: cx, y: dropY};
        }""",
        bool(bottom),
    )
    return {"x": float(coords["x"]), "y": float(coords["y"])}


def _drag_module_and_assert_mounted(page, mod_type: str, *, bottom: bool = False) -> None:
    """Drag left library item to computed canvas anchor and fail fast if editor rejects drop (e.g. jshopx)."""
    before_floors = len(read_module_bar_floors(page))
    before_panels = page.locator(".J_moduleConfigContainer:visible").count()
    box = scroll_left_module_into_viewport(page, mod_type)
    target = _compute_mobile_drop_target(page, bottom=bottom)
    for dy in (0.0, 48.0):
        page.mouse.move(box["x"], box["y"])
        page.mouse.down()
        page.mouse.move(target["x"], target["y"] + dy, steps=8)
        page.mouse.up()
        time.sleep(0.5)
        after_floors = len(read_module_bar_floors(page))
        after_panels = page.locator(".J_moduleConfigContainer:visible").count()
        if after_floors > before_floors or after_panels > before_panels or (after_panels > 0 and after_floors > 0):
            return
    raise SafetyError(f"smartshop-editor-drop-not-accepted:{mod_type}")


def assemble_mobile_floors(
    page,
    floors: list[dict[str, Any]],
    slices_by_id: dict[str, dict[str, Any]],
    *,
    clear_default_placeholders: bool = True,
) -> None:
    """Assemble mobile floors in reverse order using calibrated .J_dragItem[data-tpl-id] & .cd-btn-ok.J_btnOK."""
    dismiss_new_shop_guide_overlay(page)
    if clear_default_placeholders:
        clear_default_placeholder_floors(page)
    visual_floors = [f for f in floors if f.get("moduleType") != "smart-products"]
    shelf_floors = [f for f in floors if f.get("moduleType") == "smart-products"]

    for floor in reversed(visual_floors):
        mod_type = floor.get("moduleType") or "hotspot"
        _drag_module_and_assert_mounted(page, mod_type, bottom=False)

        panel = active_config_panel(page)
        if floor.get("role"):
            name_inp = panel.locator("input[placeholder*='模块名称'], input[name*='name']")
            if name_inp.count() > 0:
                fill_config_input_with_events(panel, "input[placeholder*='模块名称'], input[name*='name']", floor["role"][:12])
        hide_floor_bottom_margin(panel)

        slice_ids = floor.get("sliceIds") or ([floor["sliceId"]] if floor.get("sliceId") else [])
        for idx, raw_sid in enumerate(slice_ids):
            sid = str(raw_sid)
            if sid not in slices_by_id:
                continue
            sinfo = slices_by_id[sid]
            spath = Path(sinfo["path"])
            if mod_type == "hotspot" and idx == 0:
                clear_existing_hotspot_images(panel)
            upload_file_to_gallery_and_select(page, panel, spath, add_carousel_frame=(mod_type == "carousel" and idx > 0))
            hotspots = sinfo.get("hotspots") or floor.get("hotspots") or []
            if mod_type == "hotspot" and hotspots:
                open_hotspot_editor_and_draw_zones(
                    page,
                    panel,
                    hotspots,
                    source_width=int(sinfo.get("width") or MOBILE_SLICE_WIDTH),
                    source_height=int(sinfo.get("height") or 800),
                )
            elif mod_type == "carousel" and hotspots:
                link_trig = panel.locator(".J_openUrlCenter:visible, .J_linkBtn:visible, input.J_imgLinkValue:visible").last
                if link_trig.count() > 0:
                    open_link_tool_with_retry(page, link_trig, retries=3)
                    bind_sku_in_cd_link_tool(page, _extract_sku_id_for_link(hotspots[0]))
        save_current_floor_panel(panel)

    for shelf in shelf_floors:
        _drag_module_and_assert_mounted(page, "smart-products", bottom=True)
        panel = active_config_panel(page)
        if panel.count() == 0:
            ensure_floor_drawer_open(page)
            page.evaluate(
                """() => {
                    const rows = Array.from(document.querySelectorAll('.J_layoutModule dd[data-module-floorid]'));
                    const last = rows[rows.length - 1];
                    const icon = last && last.querySelector('i[data-type="set"]');
                    if (icon) icon.click();
                }"""
            )
            time.sleep(0.35)
            panel = active_config_panel(page)
        configure_smart_products_manual_skus(
            page,
            panel,
            shelf.get("title") or "本店热销精选",
            shelf.get("skuIds") or [],
        )


def assemble_pc_1920_floors(page, floors: list[dict[str, Any]], slices_by_id: dict[str, dict[str, Any]], *, nav_color: str | None = None) -> None:
    """Assemble 1920px independent PC floors via .cd-module-form-wrap.show & input[data-action='_replaseImg'] (Calibration 6)."""
    dismiss_new_shop_guide_overlay(page)
    if nav_color:
        pc_set_nav_color_and_close_picker(page, nav_color)
    for floor in floors:
        target_key = str(floor.get("floorId") or floor.get("instanceId") or "").strip()
        panel = pc_open_floor_config_modal(page, target_key) if target_key else active_pc_config_panel(page)
        pc_enforce_1920_zero_gap(panel)
        slice_id = str(floor.get("sliceId") or "")
        if slice_id and slice_id in slices_by_id:
            sinfo = slices_by_id[slice_id]
            spath = Path(sinfo["path"])
            pc_replace_or_upload_single_image(page, panel, spath)
            hotspots = sinfo.get("hotspots") or floor.get("hotspots") or []
            s_height = int(sinfo.get("height") or 600)
            is_shop_sign = bool(floor.get("isShopSign") or s_height <= 160)
            if hotspots:
                if is_shop_sign:
                    pc_switch_shop_sign_to_hotspot_tab(panel)
                open_hotspot_editor_and_draw_zones(
                    page,
                    panel,
                    hotspots,
                    source_width=int(sinfo.get("width") or PC_SLICE_WIDTH),
                    source_height=s_height,
                    ultra_flat_banner=is_shop_sign,
                )
        save_current_floor_panel(panel)


def build_unpublished_draft_headless(*, run_dir: Path, profile_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
    """Create brand-new unpublished draft, apply all 24 calibrated DOM guards, reload-verify, and create preview gate."""
    platform_kind = str(spec.get("platform") or "mobile")
    list_url = smartshop_list_url(platform_kind)
    shop = dict(spec.get("shop") or {})
    draft_title = str(spec.get("draftTitle") or f"黑灯智铺草稿-{int(time.time())}")
    out_dir = Path(run_dir) / "preview"
    out_dir.mkdir(parents=True, exist_ok=True)
    slices_by_id = {str(s["sliceId"]): s for s in (spec.get("slices") or []) if "sliceId" in s}

    with SmartShopHeadlessSession(profile_dir, platform_kind=platform_kind) as sess:
        page = sess.page
        editor_url = str(spec.get("editorUrl") or "").strip()
        if not editor_url:
            page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
            assert_not_subaccount_blocked(page)
            editor_url = create_new_unpublished_draft(page, draft_title, captured_index_data=sess.index_page_data)
        page.goto(editor_url, wait_until="domcontentloaded", timeout=25000)
        assert_not_subaccount_blocked(page)
        floors = spec.get("floors") or []
        if platform_kind == "pc-1920":
            assemble_pc_1920_floors(page, floors, slices_by_id, nav_color=spec.get("navColor"))
        else:
            assemble_mobile_floors(
                page,
                floors,
                slices_by_id,
                clear_default_placeholders=bool(spec.get("clearDefaultPlaceholders", True)),
            )
        reloaded = reload_and_verify_floor_persistence(page, expected_floor_count=max(1, len(floors)))

        preview_url = str(spec.get("previewUrl") or "").strip()
        preview_page = page
        opened_preview_tab = False
        if preview_url:
            page.goto(preview_url, wait_until="domcontentloaded", timeout=25000)
            time.sleep(1.0)
        else:
            prev_btn = page.locator(
                "a.cd-sub-button.J_preview:visible, a.J_preview:visible, .J_preview:visible, "
                "button:has-text('预览'):visible, a:has-text('预览'):visible"
            ).first
            if prev_btn.count() > 0:
                try:
                    with page.context.expect_page(timeout=8000) as prev_popup:
                        prev_btn.click()
                    preview_page = prev_popup.value
                    preview_page.wait_for_load_state("domcontentloaded", timeout=20000)
                    time.sleep(1.0)
                    opened_preview_tab = True
                except Exception:
                    preview_page = page
        try:
            preview = export_official_preview_and_qr(preview_page, out_dir)
        finally:
            if opened_preview_tab and preview_page is not page:
                try:
                    preview_page.close()
                except Exception:
                    pass

        page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
        wait_smartshop_list_ready(page, captured_index_data=sess.index_page_data)
        list_shot = out_dir / "unpublished-draft-list.png"
        page.screenshot(path=str(list_shot))

        draft_id = str(spec.get("draftPageId") or f"draft-{int(time.time())}")
        return create_preview_gate(
            run_dir,
            shop=shop,
            platform_kind=platform_kind,
            draft_page_id=draft_id,
            draft_title=draft_title,
            editor_url=editor_url,
            preview_screenshots=preview["previewScreenshots"],
            qr_code_path=preview["qrCodePath"],
            unpublished_list_screenshot=str(list_shot),
            skipped_virtual_png_count=preview["skippedVirtualPngCount"],
            reloaded_floors=reloaded,
        )


def verify_buyer_dual_end_anonymous(
    playwright,
    shop_id: str,
    output_dir: Path,
    *,
    check_mobile: bool = True,
    check_pc: bool = True,
    non_fatal: bool = False,
) -> dict[str, Any]:
    """Capture anonymous headless buyer screenshots on mobile M-site and PC shop homepage (Step 7)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    evidence: dict[str, Any] = {"shopId": str(shop_id), "anonymous": True}
    if check_mobile:
        try:
            msite = capture_benchmark_msite(playwright, str(shop_id), output_dir)
            evidence["mobileBuyerScreenshot"] = msite["screenshot"]
            evidence["mobileFloorCount"] = msite["floorImageCount"]
            if msite.get("ok") is False:
                evidence["mobileCaptureStatus"] = msite.get("status")
        except Exception as exc:
            if not non_fatal:
                raise
            evidence["mobileCaptureError"] = str(exc)[:240]
    if check_pc:
        try:
            pc = capture_benchmark_pc(playwright, str(shop_id), output_dir)
            evidence["pcBuyerScreenshot"] = pc["screenshot"]
            evidence["pcFloorCount"] = pc["floorImageCount"]
        except Exception as exc:
            if not non_fatal:
                raise
            evidence["pcCaptureError"] = str(exc)[:240]
    return evidence


def publish_and_verify_dual_end_headless(
    *,
    run_dir: Path,
    profile_dir: Path,
    gate: dict[str, Any],
    has_independent_pc_page: bool,
    want_sync_to_pc: bool,
    source_ref: str,
) -> dict[str, Any]:
    """Execute confirmed 3-step headless publish + list readback + new-shop PC sync loop + resilient buyer dual-end verify."""
    from playwright.sync_api import sync_playwright

    platform_kind = str(gate.get("platform") or "mobile")
    list_url = smartshop_list_url(platform_kind)
    shop = dict(gate.get("shop") or {})
    shop_id = str(shop.get("shopId") or "")
    executed_steps: list[str] = []
    list_readback: dict[str, Any] = {}

    with SmartShopHeadlessSession(profile_dir, platform_kind=platform_kind) as sess:
        page = sess.page
        page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
        wait_smartshop_list_ready(page, captured_index_data=sess.index_page_data)
        switch_disabled = bool(
            page.evaluate(
                """() => {
                    const sw = document.querySelector('.jd-switch, .ant-switch, [role="switch"]');
                    return sw ? (
                        sw.hasAttribute('disabled') ||
                        sw.classList.contains('jd-switch-disabled') ||
                        sw.classList.contains('ant-switch-disabled')
                    ) : false;
                }"""
            )
        )
        sync_plan = plan_pc_sync_publish_sequence(
            platform_kind=platform_kind,
            has_independent_pc_page=has_independent_pc_page,
            sync_switch_initially_disabled=switch_disabled,
            want_sync_to_pc=want_sync_to_pc,
        )
        for step_name in sync_plan["steps"]:
            if "enable_sync_to_pc_switch" in step_name or "ensure_sync_to_pc_switch_on" in step_name:
                page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
                set_list_sync_to_pc_switch(page, enabled=True, captured_index_data=sess.index_page_data)
            elif "switch_off" in step_name:
                page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
                set_list_sync_to_pc_switch(page, enabled=False, captured_index_data=sess.index_page_data)
            elif "publish" in step_name:
                editor_url = str(gate.get("editorUrl") or "").strip()
                if editor_url:
                    page.goto(editor_url, wait_until="domcontentloaded", timeout=25000)
                    assert_not_subaccount_blocked(page)
                else:
                    page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
                    wait_smartshop_list_ready(page, captured_index_data=sess.index_page_data)
                    row_edit = page.locator(
                        f"tr:has-text('{gate['draftTitle']}') a:has-text('装修'), "
                        f"tr:has-text('{gate['draftTitle']}') button:has-text('编辑')"
                    ).first
                    if row_edit.count() > 0:
                        row_edit.click()
                        page.wait_for_load_state("domcontentloaded", timeout=20000)
                        assert_not_subaccount_blocked(page)
                trigger_editor_three_step_publish(page)
            executed_steps.append(step_name)
        list_readback = verify_draft_published_on_list(
            page,
            str(gate.get("draftTitle") or ""),
            list_url=list_url,
            captured_index_data=sess.index_page_data,
        )

    buyer_verification = {}
    if shop_id.isdecimal():
        with sync_playwright() as pw:
            buyer_verification = verify_buyer_dual_end_anonymous(
                pw,
                shop_id,
                Path(run_dir) / "buyer-verification",
                check_mobile=True,
                check_pc=bool(want_sync_to_pc or platform_kind == "pc-1920"),
                non_fatal=True,
            )

    return {
        "status": "published",
        "draftPageId": gate["draftPageId"],
        "platform": platform_kind,
        "previewToken": gate["previewToken"],
        "merchantConfirmationRef": str(source_ref)[:200],
        "pcSyncPlan": sync_plan,
        "executedSteps": executed_steps,
        "listReadback": list_readback,
        "buyerVerification": buyer_verification,
        "publishedAt": int(time.time()),
    }
