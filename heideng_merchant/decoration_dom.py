"""Headless Playwright DOM driver for JD SmartShop (智铺) POP mobile & 1920px independent PC editors.

Encapsulates all 24 production-verified DOM & session guards from 4 live POP shops (HD-a21c380117a47773):
- Graceful CloseMainWindow + 3s disk flush before --headless=new launch (zero focus stealing).
- Sub-account noOperateAuth detection & FuseDecoratePageService.indexPageData.hideTabPlatform inspection.
- M-site 2-step warm-up (m.jd.com/?shopId=<id> 3s -> shop.m.jd.com/?shopId=<id>) + window & .taro-scroll-view-core
  dual-container scrolling + .avif stripping.
- Mobile editor guards (#15-#20): .J_editorGuideOverlay removal, .J_layoutModule rect.left < innerWidth - 40
  drawer check + JS click, left 2512px library scroll into 120..820px viewport & reverse drag,
  .J_moduleConfigContainer:visible .last isolation + keyup/change dispatch, ._deleteImg pre-clear of .J_imgWap,
  exact filename-prefix gallery li match, .J_modalOverlay==0 poll before 3-retry .cd-link-tool click,
  .J_openHotedit 3-retry mount until .J_hotContainer visible, >=44px drag & >64px 8px inset + .J_openUrlCenter
  increment assertion, <=7-char smart shelf title & pin below last visual floor + mandatory page.reload() readback,
  and official preview screenshot alignment skipping virtual .png marketing placeholders.
- Independent 1920px PC editor guards (#21-#24): [data-module-instanceid] floor targeting, hover .J_imgHandle
  click ._replaseImg in-place swap when 1 image remains + ultra-flat shop-sign hotspot stretch,
  native HTMLInputElement.prototype.value setter on .canvas-color-picker + hide .canvas-color-picker.popup,
  and 1920px width + marginBottom=0 zero-seam enforcement.
- New-shop 3-step 'sync to PC' unlock -> toggle ON -> re-enter editor 2nd publish loop (or sync-OFF protection
  when independent PC page exists) + anonymous headless buyer mobile & PC verification screenshots.
"""
from __future__ import annotations

import os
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
    is_virtual_preview_placeholder_url,
    plan_pc_sync_publish_sequence,
    resolve_benchmark_capture_plan,
    strip_avif_url,
    validate_slice_spec,
    validate_smart_shelf_title,
)
from .existing_shop_browser import dedicated_directory
from .host_connection_controller import prepare_isolated_browser_home
from .mature_runtime import browser_profile_channel
from .safety import SafetyError

SMARTSHOP_LIST_URL = "https://smartshop.jd.com/decorate/index"
IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)


class SmartShopHeadlessSession:
    """Context manager for zero-focus --headless=new persistent shop browser (Pitfalls 1-3)."""

    def __init__(self, profile_dir: str | Path, *, platform_kind: str = "mobile", flush_wait_seconds: float = 3.0):
        self.directory = dedicated_directory(str(profile_dir))
        self.platform_kind = platform_kind
        self.flush_wait_seconds = flush_wait_seconds
        self.flush_receipt: dict[str, Any] = {}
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


# ---------------------------------------------------------------------------
# Pitfalls 4, 7, 9: Auth check & async skeleton list readiness
# ---------------------------------------------------------------------------
def assert_not_subaccount_blocked(page) -> None:
    access = evaluate_smartshop_access(page.url)
    if not access["ok"]:
        raise SafetyError(access["nextAction"])


def wait_smartshop_list_ready(page, *, timeout_ms: int = 25000) -> dict[str, Any]:
    """Wait until SmartShop list skeleton disappears and real table rows/buttons/switches mount (Pitfall 9)."""
    assert_not_subaccount_blocked(page)
    deadline = time.monotonic() + timeout_ms / 1000.0
    state: dict[str, Any] = {}
    while time.monotonic() < deadline:
        assert_not_subaccount_blocked(page)
        state = page.evaluate(
            """() => {
                const skeletonVisible = Array.from(document.querySelectorAll(
                    '.ant-skeleton, .jd-skeleton, .loading-mask, .ant-spin-spinning'
                )).some(el => {
                    const r = el.getBoundingClientRect();
                    return r.width > 8 && r.height > 8 && getComputedStyle(el).display !== 'none';
                });
                const rows = document.querySelectorAll('table tbody tr, .decorate-list-item, .page-list-item').length;
                const buttons = Array.from(document.querySelectorAll('button, a')).filter(el => {
                    const t = (el.textContent || '').trim();
                    return /新建|创建|装修|编辑/.test(t) && el.getBoundingClientRect().width > 0;
                }).length;
                const switches = document.querySelectorAll('[role="switch"], .ant-switch, input[type="checkbox"]').length;
                const svc = window.FuseDecoratePageService || window.__INITIAL_STATE__ || {};
                const idx = svc.indexPageData || window.indexPageData || {};
                return {
                    ready: !skeletonVisible && (rows > 0 || buttons > 0),
                    skeletonVisible,
                    rows,
                    buttons,
                    switches,
                    indexPageData: typeof idx === 'object' && idx ? {hideTabPlatform: idx.hideTabPlatform} : {},
                };
            }"""
        )
        if state.get("ready"):
            return state
        time.sleep(0.35)
    raise SafetyError("smartshop-list-skeleton-timeout")


# ---------------------------------------------------------------------------
# Pitfalls 5 & 6: M-site 2-step warm-up + window & taro dual-scroll capture
# ---------------------------------------------------------------------------
def capture_benchmark_msite(playwright, shop_id: str, output_dir: Path, *, warmup_seconds: float = 3.0) -> dict[str, Any]:
    """Capture real mobile M-site benchmark via 2-step warm-up + dual scroll (Pitfalls 5 & 6)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    opts = headless_launch_options("mobile", headless=True)
    browser = playwright.chromium.launch(headless=True, args=opts["args"])
    try:
        context = browser.new_context(
            user_agent=IPHONE_UA,
            viewport={"width": 390, "height": 844},
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
        )
        page = context.new_page()
        warmup_url = f"https://m.jd.com/?shopId={shop_id}"
        target_url = f"https://shop.m.jd.com/?shopId={shop_id}"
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
                    document.querySelectorAll('.taro-scroll-view-core, [class*="scroll-view"]').forEach(el => {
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
        return {
            "capturePlatform": "mobile-msite",
            "shopId": str(shop_id),
            "finalUrl": page.url,
            "floorImageCount": len(cleaned_floors),
            "floors": cleaned_floors,
            "screenshot": str(shot),
        }
    finally:
        browser.close()


def capture_benchmark_pc(playwright, shop_id: str, output_dir: Path) -> dict[str, Any]:
    """Capture 1920px PC benchmark shop ONLY when decorating target independent 1920px PC."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    opts = headless_launch_options("pc-1920", headless=True)
    browser = playwright.chromium.launch(headless=True, args=opts["args"])
    try:
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = context.new_page()
        page.goto(f"https://mall.jd.com/index-{shop_id}.html", wait_until="domcontentloaded", timeout=25000)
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
    opts = headless_launch_options("pc-1920", headless=True)
    results: list[dict[str, Any]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=opts["args"])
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
# Pitfalls 15-20: Mobile SmartShop editor DOM protections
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
    """Dismiss guide overlay and open .J_layoutModule via direct JS click on set trigger (Pitfall 16)."""
    dismiss_new_shop_guide_overlay(page)
    if is_floor_drawer_open(page):
        return True
    page.evaluate(
        """() => {
            const btn = document.querySelector(
                '.J_openLayoutModule, [data-action="layoutModule"], ._ModuleBarV2 .set, .editor-right-bar .set'
            );
            if (btn) btn.click();
        }"""
    )
    time.sleep(0.35)
    return is_floor_drawer_open(page)


def scroll_left_module_into_viewport(page, module_label: str) -> dict[str, float]:
    """Scroll left 2512px module library container so target module rect.top is in [120, 820] (Pitfall 17)."""
    dismiss_new_shop_guide_overlay(page)
    box = page.evaluate(
        """(label) => {
            const items = Array.from(document.querySelectorAll(
                '.J_moduleList li, .module-list-item, [draggable="true"], .left-module-item'
            ));
            const target = items.find(el => (el.textContent || '').trim().includes(label));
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
        module_label,
    )
    if not box or not (80 <= float(box["top"]) <= 880):
        raise SafetyError(f"module-not-in-safe-viewport:{module_label}")
    return box


def active_config_panel(page):
    """Always isolate the :visible .last .J_moduleConfigContainer to avoid stale underlying panels (Pitfall 17)."""
    return page.locator(".J_moduleConfigContainer:visible").last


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
    """Wait for gallery li matching exact filename_prefix before selecting and confirming (Pitfall 18)."""
    prefix = str(filename_prefix).strip()
    if not prefix:
        raise ValueError("filename_prefix 不能为空")
    deadline = time.monotonic() + timeout_ms / 1000.0
    matched = False
    while time.monotonic() < deadline:
        matched = bool(
            page.evaluate(
                """(pfx) => {
                    const items = Array.from(document.querySelectorAll('.J_picList li, .pic-list li, .gallery-list li, .img-item'));
                    const hit = items.find(li => {
                        const text = (li.textContent || '') + ' ' + (li.getAttribute('title') || '') + ' ' +
                                     Array.from(li.querySelectorAll('[title],[alt]')).map(n => (n.getAttribute('title') || '') + ' ' + (n.getAttribute('alt') || '')).join(' ');
                        return text.includes(pfx);
                    });
                    if (hit) {
                        hit.click();
                        return true;
                    }
                    return false;
                }""",
                prefix,
            )
        )
        if matched:
            break
        time.sleep(0.35)
    if not matched:
        raise SafetyError(f"gallery-image-prefix-not-found:{prefix}")
    confirm_btn = page.locator(".J_confirmSelect:visible, .J_modalConfirm:visible, button:has-text('确定'):visible").last
    confirm_btn.click()
    wait_modal_overlays_cleared(page)


def open_link_tool_with_retry(page, trigger_locator, *, retries: int = 3) -> None:
    """Wait for .J_modalOverlay==0 then click link trigger with up to 3 retries until .cd-link-tool mounts (Pitfall 18)."""
    wait_modal_overlays_cleared(page)
    for _ in range(max(1, retries)):
        trigger_locator.click()
        time.sleep(0.35)
        if page.locator(".cd-link-tool:visible").count() > 0:
            return
    raise SafetyError("cd-link-tool-open-failed")


def open_hotspot_editor_and_draw_zones(
    page,
    panel,
    hotspots: list[dict[str, Any]],
    *,
    source_width: int,
    source_height: int,
    ultra_flat_banner: bool = False,
) -> int:
    """Mount .J_openHotedit with 3 retries, draw safe >=44px / 8px-inset boxes, and assert .J_openUrlCenter increments (Pitfall 19)."""
    wait_modal_overlays_cleared(page)
    opened = False
    for _ in range(3):
        panel.locator(".J_openHotedit:visible").first.click()
        time.sleep(0.45)
        if page.locator(".J_hotContainer img:visible, .J_hotContainer:visible").count() > 0:
            opened = True
            break
    if not opened:
        raise SafetyError("hotspot-editor-mount-failed")

    canvas_box = page.evaluate(
        """() => {
            const el = document.querySelector('.J_hotContainer img') || document.querySelector('.J_hotContainer');
            const r = el.getBoundingClientRect();
            return {left: r.left, top: r.top, width: r.width, height: r.height};
        }"""
    )
    created = page.locator(".J_openUrlCenter").count()
    for hs in hotspots:
        drag = compute_safe_hotspot_drag_box(
            hs["pixelRect"],
            source_width=source_width,
            source_height=source_height,
            canvas_width=canvas_box["width"],
            canvas_height=canvas_box["height"],
            ultra_flat_banner=ultra_flat_banner,
        )
        sx = canvas_box["left"] + drag["startX"]
        sy = canvas_box["top"] + drag["startY"]
        ex = canvas_box["left"] + drag["endX"]
        ey = canvas_box["top"] + drag["endY"]
        page.mouse.move(sx, sy)
        page.mouse.down()
        page.mouse.move((sx + ex) / 2.0, (sy + ey) / 2.0, steps=4)
        page.mouse.move(ex, ey, steps=4)
        page.mouse.up()
        time.sleep(0.25)
        now_count = page.locator(".J_openUrlCenter").count()
        if now_count <= created:
            raise SafetyError(f"hotspot-drag-did-not-increment-url-center:{hs.get('label')}")
        created = now_count
        url_trigger = page.locator(".J_openUrlCenter").nth(created - 1)
        open_link_tool_with_retry(page, url_trigger, retries=3)
        link_input = page.locator(".cd-link-tool:visible input[type='text']").last
        link_input.fill(hs["url"])
        page.locator(".cd-link-tool:visible button:has-text('确定'), .cd-link-tool:visible .J_confirm").last.click()
        wait_modal_overlays_cleared(page)
    return created


def pin_smart_shelf_below_last_visual_floor_and_reload(page, expected_floor_count: int) -> list[str]:
    """Move dynamic smart-products shelf directly below last visual floor, save, reload, and verify _ModuleBarV2 (Pitfall 20)."""
    ensure_floor_drawer_open(page)
    page.evaluate(
        """() => {
            const bar = document.querySelector('._ModuleBarV2, .J_layoutModule ul');
            if (!bar) return;
            const items = Array.from(bar.querySelectorAll('li'));
            const shelfIdx = items.findIndex(li => /智能商品|推荐商品/.test(li.textContent || ''));
            if (shelfIdx >= 0 && shelfIdx < items.length - 1) {
                const downBtn = items[shelfIdx].querySelector('.move-down, .J_moveDown, [title*="下移"]');
                if (downBtn) downBtn.click();
            }
        }"""
    )
    save_btn = page.locator(".J_savePage:visible, button:has-text('保存'):visible").first
    save_btn.click()
    time.sleep(1.2)
    page.reload(wait_until="domcontentloaded")
    time.sleep(1.5)
    dismiss_new_shop_guide_overlay(page)
    ensure_floor_drawer_open(page)
    floors = page.evaluate(
        """() => Array.from(document.querySelectorAll('._ModuleBarV2 li, .J_layoutModule li, [data-module-instanceid]'))
            .map(el => (el.textContent || el.getAttribute('data-module-instanceid') || '').trim())
            .filter(Boolean)"""
    )
    if len(floors) < expected_floor_count:
        raise SafetyError(f"reload-persistence-floor-count-mismatch:expected>={expected_floor_count},got={len(floors)}")
    return floors


# ---------------------------------------------------------------------------
# Pitfalls 21-24: Independent 1920px PC editor exclusive protections
# ---------------------------------------------------------------------------
def pc_select_floor_by_instance_id(page, instance_id: str) -> dict[str, float]:
    """Locate independent PC floor via [data-module-instanceid] and activate its centered floating toolbar (Pitfall 21)."""
    loc = page.locator(f'[data-module-instanceid="{instance_id}"]').first
    loc.scroll_into_view_if_needed()
    loc.hover()
    loc.click()
    box = loc.bounding_box()
    if not box:
        raise SafetyError(f"pc-module-instance-not-visible:{instance_id}")
    return box


def pc_replace_or_upload_single_image(page, panel, filename_prefix: str) -> str:
    """Use hover .J_imgHandle -> ._replaseImg (JD PC typo!) when 1 image remains so images never stack (Pitfall 22)."""
    img_items = panel.locator(".J_imgWap:visible, .J_imgHandle:visible")
    mode = "upload"
    if img_items.count() == 1:
        img_items.first.hover()
        replace_btn = panel.locator("._replaseImg:visible, ._replaceImg:visible").first
        if replace_btn.count() > 0:
            replace_btn.click()
            mode = "in-place-_replaseImg"
        else:
            panel.locator(".J_uploadImg:visible, .J_selectImg:visible").first.click()
    else:
        clear_existing_hotspot_images(panel)
        panel.locator(".J_uploadImg:visible, .J_selectImg:visible").first.click()
    select_gallery_image_by_prefix(page, filename_prefix)
    return mode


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
# Pitfall 20: Official preview alignment skipping virtual .png placeholders
# ---------------------------------------------------------------------------
def export_official_preview_and_qr(page, output_dir: Path) -> dict[str, Any]:
    """Capture SmartShop official preview skipping leading virtual .png placeholders + export QR code (Pitfall 20)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    img_rows = page.evaluate(
        """() => Array.from(document.querySelectorAll('img')).map(img => {
            const r = img.getBoundingClientRect();
            return {src: img.currentSrc || img.src || '', top: r.top + window.scrollY, width: r.width, height: r.height};
        }).filter(x => x.src && x.width >= 120 && x.height >= 30)"""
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
        page.evaluate("(y) => window.scrollTo(0, y)", first_real_top)
        time.sleep(0.3)
    preview_shot = output_dir / "official-preview-aligned.png"
    page.screenshot(path=str(preview_shot), full_page=False)

    qr_shot = output_dir / "jd-app-preview-qrcode.png"
    qr_loc = page.locator("canvas, img[src*='qr'], .qrcode img, [class*='qrcode'] canvas").first
    if qr_loc.count() > 0:
        qr_loc.screenshot(path=str(qr_shot))
    else:
        page.screenshot(path=str(qr_shot), full_page=False)
    return {
        "previewScreenshots": [str(preview_shot)],
        "qrCodePath": str(qr_shot),
        "skippedVirtualPngCount": skipped_png,
        "alignedTopPx": round(first_real_top, 2),
    }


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
        with SmartShopHeadlessSession(profile_dir, platform_kind=target_platform) as sess:
            receipt["flushReceipt"] = sess.flush_receipt
            sess.page.goto(SMARTSHOP_LIST_URL, wait_until="domcontentloaded", timeout=25000)
            access_pre = evaluate_smartshop_access(sess.page.url, explicit_pc_choice=pc_choice)
            if not access_pre["ok"]:
                return {**receipt, **access_pre}
            list_state = wait_smartshop_list_ready(sess.page)
            access = evaluate_smartshop_access(sess.page.url, list_state.get("indexPageData"), explicit_pc_choice=pc_choice)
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
                opts = headless_launch_options("mobile", headless=True)
                br = pw.chromium.launch(headless=True, args=opts["args"])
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


def create_new_unpublished_draft(page, draft_title: str) -> str:
    """Always create a brand-new unpublished draft on SmartShop list page; never overwrite active live page."""
    wait_smartshop_list_ready(page)
    new_btn = page.locator("button:has-text('新建页面'):visible, button:has-text('新建'):visible, a:has-text('新建页面'):visible").first
    if new_btn.count() == 0:
        raise SafetyError("smartshop-new-draft-button-not-found")
    with page.context.expect_page(timeout=8000) as maybe_popup:
        new_btn.click()
        title_inp = page.locator("input[placeholder*='页面名称']:visible, .ant-modal input[type='text']:visible").first
        if title_inp.count() > 0:
            title_inp.fill(draft_title)
            page.locator(".ant-modal button:has-text('确定'):visible, button:has-text('立即创建'):visible").last.click()
    try:
        editor_page = maybe_popup.value
        editor_page.wait_for_load_state("domcontentloaded", timeout=20000)
        return editor_page.url
    except Exception:
        page.wait_for_load_state("domcontentloaded", timeout=20000)
        return page.url


def upload_file_to_gallery_and_select(page, panel, image_path: Path) -> None:
    """Upload local verified slice into SmartShop gallery and select by exact filename stem (Pitfall 18)."""
    upload_trigger = panel.locator(".J_uploadImg:visible, .J_selectImg:visible, button:has-text('选择图片'):visible").first
    if upload_trigger.count() > 0:
        upload_trigger.click()
        time.sleep(0.4)
    file_input = page.locator("input[type='file']").last
    if file_input.count() > 0:
        file_input.set_input_files(str(image_path))
        time.sleep(0.8)
    select_gallery_image_by_prefix(page, image_path.stem)


def assemble_mobile_floors(page, floors: list[dict[str, Any]], slices_by_id: dict[str, dict[str, Any]]) -> None:
    """Assemble mobile floors in reverse order with all #15-#20 DOM guards."""
    dismiss_new_shop_guide_overlay(page)
    visual_floors = [f for f in floors if f.get("moduleType") != "smart-products"]
    shelf_floors = [f for f in floors if f.get("moduleType") == "smart-products"]

    # Pitfall 17: reverse-order drag of visual modules so top floor ends at index 0
    for floor in reversed(visual_floors):
        mod_type = floor.get("moduleType") or "hotspot"
        label = "轮播" if mod_type == "carousel" else "热区"
        box = scroll_left_module_into_viewport(page, label)
        page.mouse.move(box["x"], box["y"])
        page.mouse.down()
        page.mouse.move(720, 360, steps=8)
        page.mouse.up()
        time.sleep(0.5)

        panel = active_config_panel(page)
        if floor.get("role"):
            name_inp = panel.locator("input[placeholder*='模块名称'], input[name*='name']")
            if name_inp.count() > 0:
                fill_config_input_with_events(panel, "input[placeholder*='模块名称'], input[name*='name']", floor["role"][:12])
        # Hide bottom margin for seamless 0px floor stitching
        panel.evaluate(
            """(root) => {
                root.querySelectorAll('input[type="checkbox"], .ant-checkbox-input').forEach(cb => {
                    const txt = ((cb.closest('label, .config-row') || {}).textContent || '');
                    if (/隐藏下边距|无边距|无缝/.test(txt) && !cb.checked) cb.click();
                });
            }"""
        )
        slice_id = str(floor.get("sliceId") or "")
        if slice_id and slice_id in slices_by_id:
            sinfo = slices_by_id[slice_id]
            spath = Path(sinfo["path"])
            if mod_type == "hotspot":
                clear_existing_hotspot_images(panel)
            upload_file_to_gallery_and_select(page, panel, spath)
            hotspots = sinfo.get("hotspots") or floor.get("hotspots") or []
            if mod_type == "hotspot" and hotspots:
                open_hotspot_editor_and_draw_zones(
                    page,
                    panel,
                    hotspots,
                    source_width=int(sinfo.get("width") or MOBILE_SLICE_WIDTH),
                    source_height=int(sinfo.get("height") or 800),
                )

    for shelf in shelf_floors:
        title = validate_smart_shelf_title(shelf.get("title") or "本店热销精选")
        box = scroll_left_module_into_viewport(page, "智能商品")
        page.mouse.move(box["x"], box["y"])
        page.mouse.down()
        page.mouse.move(720, 680, steps=8)
        page.mouse.up()
        time.sleep(0.5)
        panel = active_config_panel(page)
        title_inp = panel.locator("input[placeholder*='标题'], input[type='text']")
        if title_inp.count() > 0:
            fill_config_input_with_events(panel, "input[placeholder*='标题'], input[type='text']", title)


def assemble_pc_1920_floors(page, floors: list[dict[str, Any]], slices_by_id: dict[str, dict[str, Any]], *, nav_color: str | None = None) -> None:
    """Assemble 1920px independent PC floors with all #21-#24 DOM guards."""
    dismiss_new_shop_guide_overlay(page)
    if nav_color:
        pc_set_nav_color_and_close_picker(page, nav_color)
    for floor in floors:
        inst_id = str(floor.get("instanceId") or "").strip()
        if inst_id:
            pc_select_floor_by_instance_id(page, inst_id)
        panel = active_config_panel(page)
        pc_enforce_1920_zero_gap(panel)
        slice_id = str(floor.get("sliceId") or "")
        if slice_id and slice_id in slices_by_id:
            sinfo = slices_by_id[slice_id]
            spath = Path(sinfo["path"])
            file_input = page.locator("input[type='file']").last
            if file_input.count() > 0:
                file_input.set_input_files(str(spath))
                time.sleep(0.8)
            pc_replace_or_upload_single_image(page, panel, spath.stem)
            hotspots = sinfo.get("hotspots") or floor.get("hotspots") or []
            s_height = int(sinfo.get("height") or 600)
            if hotspots:
                open_hotspot_editor_and_draw_zones(
                    page,
                    panel,
                    hotspots,
                    source_width=int(sinfo.get("width") or PC_SLICE_WIDTH),
                    source_height=s_height,
                    ultra_flat_banner=(s_height <= 160),
                )


def build_unpublished_draft_headless(*, run_dir: Path, profile_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
    """Create brand-new unpublished draft, apply all 24 DOM guards, reload-verify, and create preview gate."""
    platform_kind = str(spec.get("platform") or "mobile")
    shop = dict(spec.get("shop") or {})
    draft_title = str(spec.get("draftTitle") or f"黑灯智铺草稿-{int(time.time())}")
    out_dir = Path(run_dir) / "preview"
    out_dir.mkdir(parents=True, exist_ok=True)
    slices_by_id = {str(s["sliceId"]): s for s in (spec.get("slices") or []) if "sliceId" in s}

    with SmartShopHeadlessSession(profile_dir, platform_kind=platform_kind) as sess:
        page = sess.page
        editor_url = str(spec.get("editorUrl") or "").strip()
        if not editor_url:
            page.goto(SMARTSHOP_LIST_URL, wait_until="domcontentloaded", timeout=25000)
            assert_not_subaccount_blocked(page)
            editor_url = create_new_unpublished_draft(page, draft_title)
        page.goto(editor_url, wait_until="domcontentloaded", timeout=25000)
        assert_not_subaccount_blocked(page)
        floors = spec.get("floors") or []
        if platform_kind == "pc-1920":
            assemble_pc_1920_floors(page, floors, slices_by_id, nav_color=spec.get("navColor"))
        else:
            assemble_mobile_floors(page, floors, slices_by_id)
        reloaded = pin_smart_shelf_below_last_visual_floor_and_reload(page, expected_floor_count=max(1, len(floors)))
        preview = export_official_preview_and_qr(page, out_dir)

        page.goto(SMARTSHOP_LIST_URL, wait_until="domcontentloaded", timeout=25000)
        wait_smartshop_list_ready(page)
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
) -> dict[str, Any]:
    """Capture anonymous headless buyer screenshots on mobile M-site and PC shop homepage (Step 7)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    evidence: dict[str, Any] = {"shopId": str(shop_id), "anonymous": True}
    if check_mobile:
        msite = capture_benchmark_msite(playwright, str(shop_id), output_dir)
        evidence["mobileBuyerScreenshot"] = msite["screenshot"]
        evidence["mobileFloorCount"] = msite["floorImageCount"]
    if check_pc:
        pc = capture_benchmark_pc(playwright, str(shop_id), output_dir)
        evidence["pcBuyerScreenshot"] = pc["screenshot"]
        evidence["pcFloorCount"] = pc["floorImageCount"]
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
    """Execute confirmed headless publish + new-shop 3-step PC sync loop + anonymous buyer dual-end verification."""
    from playwright.sync_api import sync_playwright

    platform_kind = str(gate.get("platform") or "mobile")
    shop = dict(gate.get("shop") or {})
    shop_id = str(shop.get("shopId") or "")
    executed_steps: list[str] = []

    with SmartShopHeadlessSession(profile_dir, platform_kind=platform_kind) as sess:
        page = sess.page
        page.goto(SMARTSHOP_LIST_URL, wait_until="domcontentloaded", timeout=25000)
        wait_smartshop_list_ready(page)
        switch_disabled = bool(
            page.evaluate(
                """() => {
                    const sw = document.querySelector('[role="switch"], .ant-switch');
                    return sw ? (sw.hasAttribute('disabled') || sw.classList.contains('ant-switch-disabled')) : false;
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
                page.goto(SMARTSHOP_LIST_URL, wait_until="domcontentloaded", timeout=25000)
                wait_smartshop_list_ready(page)
                page.evaluate(
                    """() => {
                        const sw = document.querySelector('[role="switch"], .ant-switch');
                        if (sw && !sw.classList.contains('ant-switch-checked') && sw.getAttribute('aria-checked') !== 'true') {
                            sw.click();
                        }
                    }"""
                )
            elif "switch_off" in step_name:
                page.goto(SMARTSHOP_LIST_URL, wait_until="domcontentloaded", timeout=25000)
                wait_smartshop_list_ready(page)
                page.evaluate(
                    """() => {
                        const sw = document.querySelector('[role="switch"], .ant-switch');
                        if (sw && (sw.classList.contains('ant-switch-checked') || sw.getAttribute('aria-checked') === 'true')) {
                            sw.click();
                        }
                    }"""
                )
            elif "publish" in step_name:
                editor_url = str(gate.get("editorUrl") or "").strip()
                if editor_url:
                    page.goto(editor_url, wait_until="domcontentloaded", timeout=25000)
                else:
                    page.goto(SMARTSHOP_LIST_URL, wait_until="domcontentloaded", timeout=25000)
                    wait_smartshop_list_ready(page)
                    row_edit = page.locator(f"tr:has-text('{gate['draftTitle']}') a:has-text('装修'), tr:has-text('{gate['draftTitle']}') button:has-text('编辑')").first
                    if row_edit.count() > 0:
                        row_edit.click()
                        page.wait_for_load_state("domcontentloaded", timeout=20000)
                dismiss_new_shop_guide_overlay(page)
                pub_btn = page.locator(".J_publishPage:visible, button:has-text('立即发布'):visible, button:has-text('发布'):visible").first
                if pub_btn.count() == 0:
                    raise SafetyError(f"publish-button-not-found:{step_name}")
                pub_btn.click()
                time.sleep(1.8)
            executed_steps.append(step_name)

    buyer_verification = {}
    if shop_id.isdecimal():
        with sync_playwright() as pw:
            buyer_verification = verify_buyer_dual_end_anonymous(
                pw,
                shop_id,
                Path(run_dir) / "buyer-verification",
                check_mobile=True,
                check_pc=bool(want_sync_to_pc or platform_kind == "pc-1920"),
            )

    return {
        "status": "published",
        "draftPageId": gate["draftPageId"],
        "platform": platform_kind,
        "previewToken": gate["previewToken"],
        "merchantConfirmationRef": str(source_ref)[:200],
        "pcSyncPlan": sync_plan,
        "executedSteps": executed_steps,
        "buyerVerification": buyer_verification,
        "publishedAt": int(time.time()),
    }
