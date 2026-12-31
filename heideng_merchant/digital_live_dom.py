"""Headless Playwright DOM driver for JD Official Digital Human (JoyAvatar) 0-yuan activation & 7x24 auto-live.

Implements all live-verified engineering safeguards:
1. /live/free/open disabled inputs: click '编辑' first, then target input:not([disabled]):not([type="checkbox"]).
2. /live/free/open custom div protocol checkbox: click checkbox icon child (never <a>) and assert '确定' enabled.
3. Non-blocking WeCom QR HTTP 500 (/live/api/webLiveCrm/app/getQrCode): judge solely by app/recharge + getAccountInfo.
   Also handles textless background-image hero CTA and JFE 302 -> error.html via same-session webLiveCrm API fallback.
4. Service Market FW_GOODS-1914003 fallback: wait for Vue SPA hydration, select .sale-value '一年' (assert .is-check),
   bypass popup blocking via confirmOrder URL navigation, hard-assert ElementUI .settlement__price == ¥0.00,
   and sync JoyAvatar activation via app/recharge if still nopermission.
5. Nested embedded-app-frame (/ailive/) & survey modal ('调研邀请' -> '我不愿作答'), plus zero-sleep Playwright event pumping.
6. Template selection via Ant Design input.ant-checkbox-input (excluding bottom protocol box) + legacy card fallback.
7. Edit-text modal async blocking: skip '修改文字' by default; only open when merchant explicitly requests overlay text.
8. Paginated product screening/weighting via SKU search + ant-radio-input[value="multiple"], data.chooseProductList & spec.productPlan.
9. Accurate validName (boolean data) & checkCover (code=200 & data.hit=false) contract verification.
10. Four-way readback supporting data.result, nested oneClickStart, exact '预约记录' tab & liveStartTime/liveEndTime.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from .decoration import graceful_flush_foreground_browser
from .digital_live import (
    DEFAULT_MULTI_LIVE_COUNT,
    FW_MARKET_DIGITAL_LIVE_URL,
    JLIVE_INDEX_URL,
    JLIVE_NUMBER_SQUARE_URL,
    JOYAVATAR_ALIVE_URL,
    JOYAVATAR_APP_RECHARGE_URL,
    JOYAVATAR_CREATE_URL,
    JOYAVATAR_GET_ACCOUNT_INFO_URL,
    JOYAVATAR_GET_CURRENT_VENDER_INFO_URL,
    JOYAVATAR_HOME_URL,
    YANXI_APP_RECHARGE_URL,
    YANXI_GET_CURRENT_VENDER_INFO_URL,
    assert_shop_identity_match,
    assert_zero_yuan_order_amount,
    build_onboarding_consent_prompt,
    evaluate_four_way_verification,
    extract_active_lives_from_payload,
    extract_schedules_from_payload,
    headless_launch_options,
    parse_account_info_payload,
    parse_check_cover_payload,
    parse_product_list_payload,
    parse_recharge_payload,
    parse_shop_identity_payload,
    parse_valid_name_payload,
    screen_and_weight_live_products,
    validate_live_title,
)
from .existing_shop_browser import dedicated_directory
from .host_connection_controller import prepare_isolated_browser_home
from .mature_runtime import browser_profile_channel
from .safety import SafetyError, atomic_json, read_json

_LOGIN_WALL_MARKERS = ("passport.jd.com", "passport.shop.jd.com", "plogin.m.jd.com")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)


def _pump_wait(target, ms: int) -> None:
    """Pump Playwright sync event loop instead of blocking time.sleep() so page.on('response') delivers events."""
    page = getattr(target, "page", None) or target
    if hasattr(page, "wait_for_timeout"):
        page.wait_for_timeout(max(0, int(ms)))
    else:
        time.sleep(max(0.0, ms / 1000.0))


# ---------------------------------------------------------------------------
# Safe Main-Fiber XHR Queue (avoids playwright.sync_api callback re-entrancy)
# ---------------------------------------------------------------------------
class XhrCaptureQueue:
    """Queue matching Playwright Response objects in page.on('response') and drain safely on main fiber."""

    def __init__(self) -> None:
        self._pending: list[tuple[str, Any]] = []
        self.events: dict[str, list[dict[str, Any]]] = {}

    def attach(self, page, routes: dict[str, str]) -> None:
        def _on_response(resp) -> None:
            try:
                url = str(resp.url or "")
                low = url.lower()
                for key, needle in routes.items():
                    if needle.lower() in low:
                        self._pending.append((key, resp))
            except Exception:
                pass

        page.on("response", _on_response)

    def drain(self) -> dict[str, list[dict[str, Any]]]:
        while self._pending:
            key, resp = self._pending.pop(0)
            entry: dict[str, Any] = {
                "url": str(getattr(resp, "url", "") or ""),
                "status": int(getattr(resp, "status", 0) or 0),
            }
            try:
                entry["json"] = resp.json()
            except Exception:
                entry["json"] = None
            self.events.setdefault(key, []).append(entry)
        return self.events

    def latest(self, key: str) -> dict[str, Any] | None:
        self.drain()
        rows = self.events.get(key) or []
        return rows[-1] if rows else None

    def all_events(self, key: str) -> list[dict[str, Any]]:
        self.drain()
        return list(self.events.get(key) or [])


class DigitalLiveHeadlessSession:
    """Zero-focus --headless=new persistent browser bound exclusively to verified merchant shop Chrome Profile."""

    def __init__(self, profile_dir: str | Path, *, flush_wait_seconds: float = 3.0):
        self.directory = dedicated_directory(str(profile_dir))
        self.flush_wait_seconds = flush_wait_seconds
        self.flush_receipt: dict[str, Any] = {}
        self.xhr = XhrCaptureQueue()
        self._pw = None
        self.context = None
        self.page = None

    def __enter__(self) -> "DigitalLiveHeadlessSession":
        from playwright.sync_api import sync_playwright

        self.flush_receipt = graceful_flush_foreground_browser(self.directory, wait_seconds=self.flush_wait_seconds)
        prepare_isolated_browser_home()
        opts = headless_launch_options(headless=True)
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
            self.xhr.attach(self.page, {
                "getShopInfo": "getShopInfo",
                "getCurrentVenderInfo": "/live/api/webLiveCrm/app/getCurrentVenderInfo",
                "getAccountInfo": "/live/api/webLiveMgmt/liveAccount/v1/getAccountInfo",
                "recharge": "/live/api/webLiveCrm/app/recharge",
                "getQrCode": "/live/api/webLiveCrm/app/getQrCode",
                "confirmOrder": "confirmOrder",
                "validName": "live/v1/validName",
                "checkCover": "rule/v1/checkCover",
                "getProductList": "oneClickStart/v1/getProductList",
                "start": "oneClickStart/v2/start",
                "getActiveLiveList": "getActiveLiveList",
                "queryStatusList": "queryStatusList",
                "scheduleProcess": "schedule/v2/processCreate",
                "schedulePageList": "pageList",
            })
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


def _assert_logged_in(page) -> None:
    url = str(page.url or "").lower()
    if any(m in url for m in _LOGIN_WALL_MARKERS):
        raise SafetyError("digital-live-login-required: 当前本店专用浏览器登录态已失效，请先完成本店京麦登录再继续")


# ---------------------------------------------------------------------------
# Pitfall 5: Nested Iframe Resolvers & Survey/Guide Dismissal
# ---------------------------------------------------------------------------
def resolve_ailive_iframe(page, *, timeout_ms: int = 15000):
    """Locate JoyAvatar nested <iframe class='embedded-app-frame' src='.../ailive/...'> (Pitfall 5)."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            if "/ailive/" in str(frame.url or "").lower():
                return frame
        iframe_el = page.locator('iframe.embedded-app-frame, iframe[src*="/ailive/"]').first
        if iframe_el.count() > 0:
            handle = iframe_el.element_handle()
            if handle is not None:
                content = handle.content_frame()
                if content is not None and content != page.main_frame:
                    return content
        _pump_wait(page, 250)
    return page.main_frame


def resolve_yanxi_iframe(page, *, timeout_ms: int = 15000):
    """Locate yanxi-aigc.jd.com child iframe inside jlive.jd.com/my/AILive/numberSquare."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            low = str(frame.url or "").lower()
            if "yanxi-aigc" in low or "/live/free/open" in low or "ailive" in low:
                return frame
        iframe_el = page.locator('iframe[src*="yanxi-aigc"], iframe[src*="ailive"], iframe.embedded-app-frame').first
        if iframe_el.count() > 0:
            handle = iframe_el.element_handle()
            if handle is not None:
                content = handle.content_frame()
                if content is not None and content != page.main_frame:
                    return content
        _pump_wait(page, 250)
    return page.main_frame


def dismiss_survey_and_guide_overlays(target) -> int:
    """Auto-dismiss '调研邀请' ('我不愿作答') and onboarding guide overlays inside frame/page (Pitfall 5)."""
    dismissed = 0
    selectors = (
        "button:has-text('我不愿作答'):visible",
        "a:has-text('我不愿作答'):visible",
        "span:has-text('我不愿作答'):visible",
        "button:has-text('跳过'):visible",
        "button:has-text('跳过引导'):visible",
        "button:has-text('我知道了'):visible",
        "button:has-text('知道了'):visible",
        ".guide-skip:visible",
    )
    for _ in range(3):
        hit_any = False
        for sel in selectors:
            loc = target.locator(sel).first
            try:
                if loc.count() > 0:
                    loc.click(timeout=2000)
                    dismissed += 1
                    hit_any = True
                    _pump_wait(target, 250)
            except Exception:
                continue
        if not hit_any:
            break
    return dismissed


# ---------------------------------------------------------------------------
# Pitfalls 1, 2, 3: Direct 0-Yuan Free Activation (/live/free/open & CRM API fallback)
# ---------------------------------------------------------------------------
def click_free_list_cta_if_present(target, *, timeout_ms: int = 5000) -> dict[str, Any]:
    """Click '立即使用' CTA on free-list page, supporting textless CSS background-image hero buttons."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        url_low = str(getattr(target, "url", "") or "").lower()
        if "error.html" in url_low or url_low.startswith("chrome-error://"):
            raise SafetyError("direct-free-list-iframe-redirected-to-error")
        if "/live/free/open" in url_low:
            return {"clicked": False, "alreadyOnFreeOpen": True}
        text_btn = target.locator(
            "button:has-text('立即使用'):visible, a:has-text('立即使用'):visible, "
            "button:has-text('免费开通'):visible, a:has-text('免费开通'):visible, "
            "button:has-text('立即开通'):visible"
        ).first
        if text_btn.count() > 0:
            text_btn.click()
            _pump_wait(target, 800)
            return {"clicked": True, "mode": "text-cta"}
        bg_clicked = bool(
            target.evaluate(
                """() => {
                    const cands = Array.from(document.querySelectorAll(
                        'button, a, [role="button"], [class*="btn"], [class*="cta"], [class*="use"], [class*="open"]'
                    )).filter(el => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 60 || r.height < 24) return false;
                        const st = getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                        const hasBg = st.backgroundImage && st.backgroundImage !== 'none';
                        const cursorPtr = st.cursor === 'pointer' || el.tagName === 'BUTTON' || el.tagName === 'A';
                        return hasBg && cursorPtr;
                    });
                    if (!cands.length) return false;
                    // Prefer prominent hero CTA button by area
                    cands.sort((a, b) => {
                        const ra = a.getBoundingClientRect();
                        const rb = b.getBoundingClientRect();
                        return (rb.width * rb.height) - (ra.width * ra.height);
                    });
                    cands[0].click();
                    return true;
                }"""
            )
        )
        if bg_clicked:
            _pump_wait(target, 800)
            return {"clicked": True, "mode": "background-image-hero-cta"}
        _pump_wait(target, 300)
    return {"clicked": False, "mode": "none"}


def fill_free_open_form_and_submit(target, contact_phone: str) -> dict[str, Any]:
    """Execute Pitfalls 1 & 2 on /live/free/open: click '编辑' -> non-disabled input -> custom div checkbox -> '确定'."""
    url_low = str(getattr(target, "url", "") or "").lower()
    if "error.html" in url_low or url_low.startswith("chrome-error://"):
        raise SafetyError("free-open-iframe-redirected-to-error")

    edit_btn = target.locator(
        "button:has-text('编辑'):visible, a:has-text('编辑'):visible, span:has-text('编辑'):visible"
    ).first
    if edit_btn.count() > 0:
        edit_btn.click()
        _pump_wait(target, 300)

    # Pitfall 1: first 3 inputs (shopName/venderId/account) are disabled; strictly select enabled non-checkbox input
    phone_inp = target.locator('input:not([disabled]):not([type="checkbox"]):not([type="radio"]):visible').first
    if phone_inp.count() == 0:
        raise SafetyError("free-open-enabled-phone-input-not-found")
    phone_inp.fill(contact_phone)
    phone_inp.evaluate(
        """(el) => {
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            el.dispatchEvent(new Event('blur', {bubbles: true}));
        }"""
    )
    _pump_wait(target, 200)

    # Pitfall 2: custom div checkbox (NEVER click <a> protocol link); click icon child and assert '确定' enabled
    checked_protocol = bool(
        target.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('div, label, p, section')).filter(el => {
                    const t = (el.textContent || '').trim();
                    return /协议|同意/.test(t) && t.length < 160 && el.getBoundingClientRect().width > 0;
                });
                rows.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                for (const row of rows) {
                    const nativeCb = row.querySelector('input[type="checkbox"]');
                    if (nativeCb) {
                        if (!nativeCb.checked) nativeCb.click();
                        return true;
                    }
                    const specific = row.querySelector(
                        '.checkbox, [class*="checkbox"], [class*="check-box"], [class*="checkIcon"]'
                    );
                    if (specific && !specific.closest('a')) {
                        specific.click();
                        return true;
                    }
                    const firstChild = row.firstElementChild;
                    if (firstChild && firstChild.tagName !== 'A' && !firstChild.querySelector('a')) {
                        firstChild.click();
                        return true;
                    }
                    const icon = row.querySelector('i, span');
                    if (icon && !icon.closest('a') && !icon.querySelector('a')) {
                        icon.click();
                        return true;
                    }
                }
                return false;
            }"""
        )
    )
    if not checked_protocol:
        raise SafetyError("free-open-protocol-checkbox-not-found")
    _pump_wait(target, 250)

    confirm_btn = target.locator("button:has-text('确定'):visible, button:has-text('立即开通'):visible").last
    if confirm_btn.count() == 0:
        raise SafetyError("free-open-confirm-button-not-found")
    is_disabled = bool(
        confirm_btn.evaluate(
            """(el) => Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || el.classList.contains('disabled'))"""
        )
    )
    if is_disabled:
        raise SafetyError("free-open-confirm-button-still-disabled-after-protocol-check")
    confirm_btn.click()
    _pump_wait(target, 900)
    return {"submitted": True, "contactPhoneProvided": True, "contactPhoneRedacted": True}


def _extract_url_from_confirm_order(payload: Any) -> str:
    """Extract checkout redirect URL from Service Market confirmOrder response."""
    if isinstance(payload, str):
        m = _URL_IN_TEXT_RE.search(payload)
        return m.group(0) if m else ""
    if isinstance(payload, dict):
        for key in ("payUrl", "checkoutUrl", "orderUrl", "redirectUrl", "url", "jumpUrl", "data"):
            val = payload.get(key)
            if isinstance(val, str):
                m = _URL_IN_TEXT_RE.search(val)
                if m:
                    return m.group(0)
            elif isinstance(val, dict):
                nested = _extract_url_from_confirm_order(val)
                if nested:
                    return nested
    return ""


# ---------------------------------------------------------------------------
# Pitfall 4 & 5: Service Market FW_GOODS-1914003 & ElementUI jmtrade 0-Yuan Checkout
# ---------------------------------------------------------------------------
def select_market_one_year_promo_and_order(page, xhr: XhrCaptureQueue | None = None, *, timeout_ms: int = 15000):
    """Wait for FW_GOODS-1914003 Vue SPA, select .sale-value '一年' (assert .is-check), handle popup/confirmOrder."""
    order_selector = "button:has-text('立即订购'):visible, a:has-text('立即订购'):visible, div:has-text('立即订购'):visible"
    deadline = time.monotonic() + timeout_ms / 1000.0
    ready = False
    while time.monotonic() < deadline:
        has_order = page.locator(order_selector).count() > 0
        has_period = bool(
            page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('.sale-value, div, li, button, span, label'));
                    return els.some(el => {
                        const t = (el.textContent || '').trim();
                        const r = el.getBoundingClientRect();
                        return t.includes('一年') && t.length <= 24 && r.width > 16 && r.height > 12;
                    });
                }"""
            )
        )
        if has_order and has_period:
            ready = True
            break
        _pump_wait(page, 300)
    if not ready:
        raise SafetyError("fw-market-one-year-promo-period-not-found")

    pick_res = page.evaluate(
        """() => {
            function isChecked(el) {
                return Boolean(
                    el.classList.contains('is-check') ||
                    el.classList.contains('is-checked') ||
                    el.classList.contains('active') ||
                    el.classList.contains('selected') ||
                    el.getAttribute('aria-checked') === 'true' ||
                    el.getAttribute('aria-selected') === 'true' ||
                    (el.closest && el.closest('.is-check, .is-checked, .active, .selected'))
                );
            }
            const saleValues = Array.from(document.querySelectorAll('.sale-value')).filter(el => {
                const t = (el.textContent || '').trim();
                const r = el.getBoundingClientRect();
                return t.includes('一年') && r.width > 16 && r.height > 12;
            });
            let target = saleValues.find(el => (el.textContent || '').includes('惠')) || saleValues[0] || null;
            let strictSaleValue = Boolean(target);
            if (!target) {
                const nodes = Array.from(document.querySelectorAll('div, li, button, span, label')).filter(el => {
                    const t = (el.textContent || '').trim();
                    const r = el.getBoundingClientRect();
                    return t.includes('一年') && t.includes('惠') && t.length <= 24 && r.width > 16 && r.height > 12;
                });
                nodes.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                target = nodes[0] || null;
            }
            if (!target) return {ok: false, reason: 'not-found'};
            target.click();
            return {ok: true, strictSaleValue, checked: isChecked(target)};
        }"""
    )
    if not isinstance(pick_res, dict) or not pick_res.get("ok"):
        raise SafetyError("fw-market-one-year-promo-period-not-found")
    _pump_wait(page, 350)
    if pick_res.get("strictSaleValue") and not pick_res.get("checked"):
        recheck = bool(
            page.evaluate(
                """() => {
                    const sv = Array.from(document.querySelectorAll('.sale-value')).find(el => (el.textContent || '').includes('一年'));
                    if (!sv) return false;
                    if (!sv.classList.contains('is-check')) sv.click();
                    return sv.classList.contains('is-check') || sv.classList.contains('active') || sv.classList.contains('selected');
                }"""
            )
        )
        if not recheck:
            raise SafetyError("fw-market-one-year-period-not-checked")
        _pump_wait(page, 250)

    order_btn = page.locator("button:has-text('立即订购'):visible, a:has-text('立即订购'):visible").first
    if order_btn.count() == 0:
        order_btn = page.locator(order_selector).last
    if order_btn.count() == 0:
        raise SafetyError("fw-market-order-now-button-not-found")

    before_pages = list(page.context.pages) if getattr(page, "context", None) else [page]
    initial_url = str(page.url or "")
    order_btn.click()

    # Wait for either popup tab, same-page navigation, or confirmOrder XHR redirect URL
    nav_deadline = time.monotonic() + 8.0
    checkout_page = page
    while time.monotonic() < nav_deadline:
        _pump_wait(page, 350)
        if getattr(page, "context", None):
            new_pages = [p for p in page.context.pages if p not in before_pages]
            if new_pages:
                checkout_page = new_pages[-1]
                try:
                    checkout_page.wait_for_load_state("domcontentloaded", timeout=15000)
                except Exception:
                    pass
                return checkout_page
        cur_url = str(page.url or "")
        if cur_url != initial_url and "/market/new/detail/" not in cur_url.lower():
            return page
        if xhr is not None:
            ev = xhr.latest("confirmOrder")
            if ev and ev.get("json") is not None:
                target_url = _extract_url_from_confirm_order(ev["json"])
                if target_url:
                    page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                    return page
    return checkout_page


def verify_and_submit_zero_yuan_market_checkout(
    page,
    *,
    contact_name: str,
    contact_phone: str,
    timeout_ms: int = 15000,
) -> dict[str, Any]:
    """Hard-assert ElementUI .settlement__price (or legacy .pay-amount) == ¥0.00 before filling contact & submitting."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    payable_text = ""
    while time.monotonic() < deadline:
        payable_text = str(
            page.evaluate(
                """() => {
                    // ElementUI jmtrade checkout: span.el-tooltip.settlement__price / .settlement__price
                    const settlementPrices = Array.from(document.querySelectorAll('.settlement__price')).filter(el => {
                        const r = el.getBoundingClientRect();
                        return (el.textContent || '').trim() && r.width > 0 && r.height > 0;
                    });
                    if (settlementPrices.length) {
                        for (const el of settlementPrices) {
                            const row = el.closest('div, li, tr, section');
                            const rowTxt = (row && row.textContent) ? row.textContent.trim() : '';
                            if (/应付总额|实付金额|实付款/.test(rowTxt)) {
                                return (el.textContent || '').trim();
                            }
                        }
                        return (settlementPrices[settlementPrices.length - 1].textContent || '').trim();
                    }
                    const sels = [
                        '.pay-amount', '.total-price', '.actual-pay', '[class*="payable"]',
                        '[class*="totalPrice"]', '[class*="payPrice"]', '[data-testid="payable-amount"]'
                    ];
                    for (const s of sels) {
                        const el = document.querySelector(s);
                        if (el && (el.textContent || '').trim()) return el.textContent.trim();
                    }
                    const nodes = Array.from(document.querySelectorAll('div, span, p, strong')).filter(el => {
                        const t = (el.textContent || '').trim();
                        return /应付总额|实付金额|总计/.test(t) && /[0-9]/.test(t) && t.length < 60;
                    });
                    return nodes.length ? nodes[nodes.length - 1].textContent.trim() : '';
                }"""
            )
            or ""
        )
        if payable_text:
            break
        _pump_wait(page, 300)

    zero_check = assert_zero_yuan_order_amount(payable_text)

    # Fill contact name & phone (supports ElementUI el-input__inner with placeholder='请输入' via label adjacency)
    filled = page.evaluate(
        """({name, phone}) => {
            function setInputVal(inp, val) {
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                setter.call(inp, val);
                inp.dispatchEvent(new Event('input', {bubbles: true}));
                inp.dispatchEvent(new Event('change', {bubbles: true}));
                inp.dispatchEvent(new Event('blur', {bubbles: true}));
            }
            const visibleInputs = Array.from(document.querySelectorAll('input.el-input__inner, input')).filter(el => {
                const t = (el.type || 'text').toLowerCase();
                if (['checkbox', 'radio', 'hidden', 'file', 'submit', 'button'].includes(t) || el.disabled) return false;
                const r = el.getBoundingClientRect();
                return r.width > 20 && r.height > 10;
            });
            let nameInp = null;
            let phoneInp = null;
            for (const inp of visibleInputs) {
                const ph = (inp.placeholder || '') + ' ' + (inp.name || '');
                const item = inp.closest('.el-form-item, .form-item, tr, li, div');
                const labelEl = item ? item.querySelector('label, .el-form-item__label, span, th') : null;
                const labelTxt = ((labelEl && labelEl.textContent) || (item && item.textContent) || '').slice(0, 40);
                const hay = ph + ' ' + labelTxt;
                if (!phoneInp && /手机|联系方式|联系电话|电话|phone|mobile/i.test(hay)) {
                    phoneInp = inp;
                } else if (!nameInp && /姓名|联系人|name/i.test(hay)) {
                    nameInp = inp;
                }
            }
            const elInputs = visibleInputs.filter(el => el.classList.contains('el-input__inner'));
            if (!nameInp && !phoneInp && elInputs.length >= 2) {
                nameInp = elInputs[0];
                phoneInp = elInputs[1];
            } else if (!phoneInp && elInputs.length >= 2 && nameInp === elInputs[0]) {
                phoneInp = elInputs[1];
            } else if (!nameInp && elInputs.length >= 2 && phoneInp === elInputs[1]) {
                nameInp = elInputs[0];
            }
            if (nameInp) setInputVal(nameInp, name);
            if (phoneInp) setInputVal(phoneInp, phone);
            return {nameFilled: Boolean(nameInp), phoneFilled: Boolean(phoneInp)};
        }""",
        dict(name=contact_name, phone=contact_phone),
    )
    _pump_wait(page, 250)

    # Agreement checkbox: ElementUI .el-checkbox__inner in service-agreement row, fallback native checkbox
    checked_agreement = bool(
        page.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('label, div, p, section')).filter(el => {
                    const t = (el.textContent || '').trim();
                    return /服务订购协议|订购协议|协议/.test(t) && t.length < 220 && el.getBoundingClientRect().width > 0;
                });
                rows.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                for (const row of rows) {
                    const elBox = row.querySelector('.el-checkbox') || (row.classList.contains('el-checkbox') ? row : null);
                    if (elBox) {
                        const orig = elBox.querySelector('input[type="checkbox"]');
                        const already = elBox.classList.contains('is-checked') || (orig && orig.checked);
                        if (!already) {
                            const inner = elBox.querySelector('.el-checkbox__inner') || elBox;
                            inner.click();
                        }
                        return Boolean(elBox.classList.contains('is-checked') || (orig && orig.checked));
                    }
                    const cb = row.querySelector('input[type="checkbox"]');
                    if (cb) {
                        if (!cb.checked) cb.click();
                        return Boolean(cb.checked);
                    }
                }
                const anyInner = document.querySelector('.el-checkbox__inner');
                if (anyInner) {
                    const wrap = anyInner.closest('.el-checkbox');
                    const orig = wrap && wrap.querySelector('input[type="checkbox"]');
                    if (!(wrap && wrap.classList.contains('is-checked')) && !(orig && orig.checked)) {
                        anyInner.click();
                    }
                    return Boolean((wrap && wrap.classList.contains('is-checked')) || (orig && orig.checked));
                }
                const anyCb = Array.from(document.querySelectorAll('input[type="checkbox"]')).pop();
                if (anyCb) {
                    if (!anyCb.checked) anyCb.click();
                    return Boolean(anyCb.checked);
                }
                return true;
            }"""
        )
    )
    if not checked_agreement:
        raise SafetyError("fw-market-checkout-agreement-not-checked")
    _pump_wait(page, 250)

    # Submit button: ElementUI div.settlement__button ('同意协议并付款') or legacy button
    submit_btn = page.locator(
        "div.settlement__button:visible, .settlement__button:visible, "
        ":text('同意协议并付款'):visible, "
        "button:has-text('提交订单'):visible, button:has-text('立即支付'):visible, button:has-text('确认订购'):visible"
    ).first
    if submit_btn.count() == 0:
        raise SafetyError("fw-market-checkout-submit-button-not-found")
    submit_btn.click()
    _pump_wait(page, 1000)
    return {
        **zero_check,
        "submitted": True,
        "contactFieldsFilled": dict(filled or {}),
        "agreementChecked": checked_agreement,
        "contactPhoneRedacted": True,
    }


# ---------------------------------------------------------------------------
# Pitfalls 6 & 7: AntD Template Checkboxes, Cover Check, Product Screening & Toggles
# ---------------------------------------------------------------------------
def select_template_by_corner_checkbox(frame, *, template_index: int | None = None, template_name: str = "") -> dict[str, Any]:
    """Select non-default template via AntD input.ant-checkbox-input (or legacy card corner checkbox) and assert red checkmark moved."""
    if template_index is None and not template_name:
        return {"changed": False, "mode": "keep-default-template"}
    result = frame.evaluate(
        """({idx, name}) => {
            // Strategy 1: Real JoyAvatar Ant Design template checkboxes (exclude bottom protocol checkbox)
            const allAntCbs = Array.from(document.querySelectorAll('input.ant-checkbox-input')).filter(cb => {
                const wrap = cb.closest('label, .ant-checkbox-wrapper, div, p');
                const txt = (wrap && wrap.textContent) ? wrap.textContent.trim() : '';
                if (/一键开播委托协议|委托协议|服务协议|我已阅读并同意/.test(txt) && txt.length < 220) {
                    return false;
                }
                const box = (cb.closest('.ant-checkbox') || cb).getBoundingClientRect();
                return box.width > 0 && box.height > 0;
            });
            if (allAntCbs.length > 0) {
                let targetIdx = -1;
                if (name) {
                    targetIdx = allAntCbs.findIndex(cb => {
                        let node = cb.parentElement;
                        for (let i = 0; i < 4 && node; i++) {
                            if ((node.textContent || '').includes(name)) return true;
                            node = node.parentElement;
                        }
                        return false;
                    });
                }
                if (targetIdx < 0 && Number.isInteger(idx) && idx >= 1 && idx <= allAntCbs.length) {
                    targetIdx = idx - 1;
                }
                if (targetIdx < 0) {
                    return {ok: false, reason: 'target-template-not-found', mode: 'antd-checkbox', total: allAntCbs.length};
                }
                const targetCb = allAntCbs[targetIdx];
                if (!targetCb.checked) {
                    targetCb.click();
                }
                const targetChecked = Boolean(targetCb.checked || (targetCb.closest('.ant-checkbox') && targetCb.closest('.ant-checkbox').classList.contains('ant-checkbox-checked')));
                const firstStillChecked = (targetIdx > 0 && allAntCbs.length > 1)
                    ? Boolean(allAntCbs[0].checked || (allAntCbs[0].closest('.ant-checkbox') && allAntCbs[0].closest('.ant-checkbox').classList.contains('ant-checkbox-checked')))
                    : false;
                if (!targetChecked || firstStillChecked) {
                    return {
                        ok: false,
                        reason: firstStillChecked ? 'first-template-still-checked' : 'checkmark-did-not-move-to-target',
                        mode: 'antd-checkbox',
                        total: allAntCbs.length,
                    };
                }
                const card = targetCb.closest('div') || targetCb.parentElement;
                return {
                    ok: true,
                    reason: 'selected',
                    mode: 'antd-checkbox',
                    selectedIndex: targetIdx + 1,
                    selectedLabel: ((card && card.textContent) || '').trim().slice(0, 60),
                    total: allAntCbs.length,
                };
            }

            // Strategy 2: Legacy template card corner checkbox structure
            const cards = Array.from(document.querySelectorAll(
                '.template-card, [class*="templateCard"], [class*="template-item"], [data-template-id]'
            )).filter(el => el.getBoundingClientRect().width > 40);
            if (!cards.length) return {ok: false, reason: 'no-template-cards'};
            let target = null;
            if (name) {
                target = cards.find(c => (c.textContent || '').includes(name));
            }
            if (!target && Number.isInteger(idx) && idx >= 1 && idx <= cards.length) {
                target = cards[idx - 1];
            }
            if (!target) return {ok: false, reason: 'target-template-not-found', total: cards.length};
            const cornerBox = target.querySelector(
                '[class*="corner-check"], [class*="check-box"], [class*="checkbox"], input[type="checkbox"], [data-role="template-checkbox"]'
            );
            if (!cornerBox) return {ok: false, reason: 'corner-checkbox-not-found'};
            cornerBox.click();
            const isSelected = Boolean(
                target.classList.contains('selected') ||
                target.classList.contains('active') ||
                target.getAttribute('aria-selected') === 'true' ||
                target.getAttribute('data-selected') === 'true' ||
                (cornerBox.tagName === 'INPUT' && cornerBox.checked) ||
                target.querySelector('.checked, .is-checked, [class*="red-check"], [data-checked="true"]')
            );
            return {
                ok: isSelected,
                reason: isSelected ? 'selected' : 'checkmark-did-not-move-to-target',
                mode: 'card-corner-checkbox',
                selectedLabel: (target.textContent || '').trim().slice(0, 60),
                total: cards.length,
            };
        }""",
        {"idx": int(template_index) if template_index is not None else None, "name": str(template_name or "").strip()},
    )
    if not isinstance(result, dict) or not result.get("ok"):
        raise SafetyError(f"template-selection-failed:{(result or {}).get('reason', 'unknown')}")
    return {"changed": True, **result}


def edit_template_overlay_text_if_requested(
    frame,
    *,
    edit_overlay_text: bool = False,
    overlay_text: str = "",
    timeout_ms: int = 30000,
) -> dict[str, Any]:
    """Skip slow async '修改文字' modal by default; only open & wait disabled/aria-busy clear when requested (Pitfall 7)."""
    if not edit_overlay_text or not str(overlay_text or "").strip():
        return {"skipped": True, "reason": "default-skip-slow-edit-text-modal"}
    btn = frame.locator("button:has-text('修改文字'):visible, a:has-text('修改文字'):visible, span:has-text('修改文字'):visible").first
    if btn.count() == 0:
        raise SafetyError("edit-overlay-text-button-not-found")
    btn.click()
    _pump_wait(frame, 400)
    inp = frame.locator(".modal textarea:visible, .ant-modal textarea:visible, .modal input[type='text']:visible, textarea:visible").last
    if inp.count() > 0:
        inp.fill(str(overlay_text).strip())
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        ok_btn = frame.locator(
            ".modal button:has-text('确定'):visible, .ant-modal button:has-text('确定'):visible, button:has-text('确定'):visible"
        ).last
        if ok_btn.count() > 0:
            ready = bool(
                ok_btn.evaluate(
                    """(el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true' && el.getAttribute('aria-busy') !== 'true'"""
                )
            )
            if ready:
                ok_btn.click()
                _pump_wait(frame, 400)
                return {"skipped": False, "updated": True}
        _pump_wait(frame, 350)
    raise SafetyError("edit-overlay-text-confirm-timeout-aria-busy")


def assert_cover_check_passed(frame, xhr: XhrCaptureQueue | None = None, *, timeout_ms: int = 20000) -> dict[str, Any]:
    """Assert rule/v1/checkCover (code=200 & data.hit=false) and visible '封面图暂无问题 / 可放心使用' banner."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        api_ok = False
        if xhr is not None:
            latest = xhr.latest("checkCover")
            if latest and latest.get("status") == 200 and isinstance(latest.get("json"), dict):
                parsed = parse_check_cover_payload(latest["json"])
                if parsed["explicitlyFailed"]:
                    raise SafetyError(f"live-cover-ai-check-rejected:{parsed['reason']}")
                api_ok = bool(parsed["passed"])
        page_ok = bool(
            frame.evaluate(
                """() => {
                    const txt = (document.body && document.body.innerText) || '';
                    return txt.includes('封面图暂无问题') || txt.includes('可放心使用');
                }"""
            )
        )
        if page_ok:
            return {"ok": True, "apiVerified": api_ok, "bannerVerified": True}
        _pump_wait(frame, 350)
    raise SafetyError("live-cover-ai-check-not-passed")


def _search_sku_in_product_panel(frame, search_inp, sku_id: str) -> None:
    """Type SKU ID into JoyAvatar product search box and trigger search/filter."""
    search_inp.fill(sku_id)
    search_inp.evaluate(
        """(el) => {
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
            el.dispatchEvent(new KeyboardEvent('keyup', {key: 'Enter', bubbles: true}));
        }"""
    )
    try:
        search_btn = frame.locator(".ant-input-search-button:visible, button:has-text('搜索'):visible, button:has-text('查询'):visible").first
        if search_btn.count() > 0:
            search_btn.click(timeout=1500)
    except Exception:
        pass
    _pump_wait(frame, 350)


def apply_product_screening_and_weighting(frame, product_plan: dict[str, Any]) -> dict[str, Any]:
    """Remove excluded trap SKUs and set hero SKUs to '单轮讲解多次' via direct rows OR paginated SKU search + ant-radio-input."""
    excluded_ids = [str(item.get("skuId") or "").strip() for item in (product_plan.get("excluded") or []) if item.get("skuId")]
    hero_ids = [str(sid).strip() for sid in (product_plan.get("heroSkuIds") or []) if str(sid).strip()]

    # Strategy 1: Direct DOM rows with [data-sku-id]
    direct = frame.evaluate(
        """({excludedIds, heroIds}) => {
            const excludedSet = new Set(excludedIds);
            const heroSet = new Set(heroIds);
            let removed = 0;
            let weighted = 0;
            const rows = Array.from(document.querySelectorAll('[data-sku-id], .product-item, .live-product-row'));
            for (const row of rows) {
                const sid = String(row.getAttribute('data-sku-id') || '').trim();
                if (!sid) continue;
                if (excludedSet.has(sid)) {
                    const delBtn = row.querySelector('[data-action="remove"], .remove-sku, .delete-btn, button');
                    if (delBtn && /删除|移除|剔除/.test((delBtn.textContent || '') + (delBtn.getAttribute('aria-label') || '') + (delBtn.getAttribute('data-action') || ''))) {
                        delBtn.click();
                        removed += 1;
                    }
                    continue;
                }
                if (heroSet.has(sid)) {
                    const radio = row.querySelector('input.ant-radio-input[value="multiple"], input[type="radio"][value="multiple"]');
                    if (radio) {
                        if (!radio.checked) radio.click();
                        if (radio.checked) weighted += 1;
                    } else {
                        const sel = row.querySelector('select[data-role="explain-mode"], select');
                        if (sel) {
                            const multiOpt = Array.from(sel.options).find(o => /多次|multiple/i.test(o.text + ' ' + o.value));
                            if (multiOpt) {
                                sel.value = multiOpt.value;
                                sel.dispatchEvent(new Event('change', {bubbles: true}));
                                weighted += 1;
                            }
                        } else {
                            const multiBtn = Array.from(row.querySelectorAll('button, label, span')).find(el =>
                                (el.textContent || '').includes('单轮讲解多次')
                            );
                            if (multiBtn) {
                                multiBtn.click();
                                weighted += 1;
                            }
                        }
                    }
                }
            }
            return {domRowsScanned: rows.length, removedInDom: removed, weightedInDom: weighted, mode: 'direct-rows'};
        }""",
        {"excludedIds": excluded_ids, "heroIds": hero_ids},
    )
    if isinstance(direct, dict) and direct.get("domRowsScanned", 0) > 0:
        return dict(direct)

    # Strategy 2: Real JoyAvatar paginated 5-row custom product block + SKU search + ant-radio-input (multiple/once/onlyBag)
    search_inp = frame.locator(
        'input[placeholder*="SKU" i]:visible, input[placeholder*="sku" i]:visible, '
        'input[placeholder*="商品ID"]:visible, input[placeholder*="商品名称"]:visible, .ant-input-search input:visible'
    ).first
    if search_inp.count() == 0:
        return {"domRowsScanned": 0, "removedInDom": 0, "weightedInDom": 0, "mode": "no-product-controls"}

    removed = 0
    weighted = 0
    for sid in excluded_ids:
        _search_sku_in_product_panel(frame, search_inp, sid)
        did_remove = bool(
            frame.evaluate(
                """(skuId) => {
                    const all = Array.from(document.querySelectorAll('div, li')).filter(el => {
                        const t = (el.textContent || '');
                        return t.includes(skuId) && t.length < 3000 && el.querySelector('button, a, [role="button"], .anticon-delete');
                    });
                    const exactRow = all.filter(el => el.querySelectorAll('input.ant-radio-input, input[type="radio"]').length === 3);
                    const blocks = exactRow.length ? exactRow : all;
                    blocks.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                    for (const blk of blocks) {
                        const del = Array.from(blk.querySelectorAll('button, a, span, [role="button"]')).find(el =>
                            /删除|移除|剔除/.test((el.textContent || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('data-action') || ''))
                            || el.classList.contains('anticon-delete')
                        );
                        if (del) {
                            del.click();
                            return true;
                        }
                    }
                    return false;
                }""",
                sid,
            )
        )
        if did_remove:
            _pump_wait(frame, 250)
            pop_ok = frame.locator(".ant-popover button:has-text('确定'):visible, .ant-popconfirm button:has-text('确定'):visible, .ant-modal-confirm button:has-text('确定'):visible").last
            if pop_ok.count() > 0:
                pop_ok.click()
                _pump_wait(frame, 250)
            removed += 1

    for sid in hero_ids:
        _search_sku_in_product_panel(frame, search_inp, sid)
        did_weight = bool(
            frame.evaluate(
                """(skuId) => {
                    const all = Array.from(document.querySelectorAll('div, li')).filter(el => {
                        const t = (el.textContent || '');
                        return t.includes(skuId) && t.length < 3000 && el.querySelector('input.ant-radio-input, input[type="radio"]');
                    });
                    const exactRow = all.filter(el => el.querySelectorAll('input.ant-radio-input, input[type="radio"]').length === 3);
                    const blocks = exactRow.length ? exactRow : all;
                    blocks.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                    for (const blk of blocks) {
                        const radio = blk.querySelector('input.ant-radio-input[value="multiple"], input[type="radio"][value="multiple"]');
                        if (radio) {
                            if (!radio.checked) {
                                const lbl = radio.closest('label, .ant-radio-wrapper');
                                if (lbl) lbl.click();
                                if (!radio.checked) radio.click();
                            }
                            return Boolean(radio.checked || (radio.closest('.ant-radio') && radio.closest('.ant-radio').classList.contains('ant-radio-checked')));
                        }
                    }
                    return false;
                }""",
                sid,
            )
        )
        if did_weight:
            weighted += 1

    # Clear search box so full product list restores cleanly
    _search_sku_in_product_panel(frame, search_inp, "")
    return {
        "domRowsScanned": len(excluded_ids) + len(hero_ids),
        "removedInDom": removed,
        "weightedInDom": weighted,
        "mode": "sku-search-paginated",
    }


def ensure_slice_and_multi_live_toggles(frame, *, session_count: int = DEFAULT_MULTI_LIVE_COUNT) -> dict[str, Any]:
    """Ensure smart slice (videoSliceStatus=1) and auto multi-live (default 4 x 7x24h) switches are ON."""
    state = frame.evaluate(
        """(wantCount) => {
            function ensureToggle(pattern) {
                const rows = Array.from(document.querySelectorAll('div, label, li, section')).filter(el => {
                    const t = (el.textContent || '').trim();
                    return pattern.test(t) && t.length < 120;
                });
                rows.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                for (const row of rows) {
                    const sw = row.querySelector('[role="switch"], .ant-switch, .jd-switch, input[type="checkbox"]');
                    if (!sw) continue;
                    const checked = Boolean(
                        (sw.tagName === 'INPUT' && sw.checked) ||
                        sw.getAttribute('aria-checked') === 'true' ||
                        sw.classList.contains('ant-switch-checked') ||
                        sw.classList.contains('jd-switch-checked')
                    );
                    if (!checked) sw.click();
                    return {found: true, enabled: true};
                }
                return {found: false, enabled: false};
            }
            const sliceSw = ensureToggle(/智能切片|直播切片/);
            const multiSw = ensureToggle(/自动创建多场|连续.*直播|多场直播/);
            const countInp = document.querySelector('input[name*="count"], input[placeholder*="场次"], input[type="number"]');
            if (countInp && String(countInp.value) !== String(wantCount)) {
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                setter.call(countInp, String(wantCount));
                countInp.dispatchEvent(new Event('input', {bubbles: true}));
                countInp.dispatchEvent(new Event('change', {bubbles: true}));
            }
            return {sliceService: sliceSw, autoMultiLive: multiSw, sessionCount: wantCount};
        }""",
        int(session_count),
    )
    return dict(state or {})


def _merge_active_lives(primary: list[dict[str, Any]], secondary: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge getActiveLiveList and queryStatusList (oneClickStart) rows by liveId so titles/statuses stay complete."""
    by_id: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for row in (*primary, *secondary):
        lid = str(row.get("liveId") or "").strip()
        if lid and lid in by_id:
            existing = by_id[lid]
            for k, v in row.items():
                if v not in (None, "") and not existing.get(k):
                    existing[k] = v
        else:
            copy_row = dict(row)
            if lid:
                by_id[lid] = copy_row
            ordered.append(copy_row)
    return ordered


def read_live_management_and_schedules(page, xhr: XhrCaptureQueue | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read '活跃中的直播' (data.result + oneClickStart) & '预约记录' (exact tab click + liveStartTime/liveEndTime)."""
    page.goto(JOYAVATAR_ALIVE_URL, wait_until="domcontentloaded", timeout=25000)
    _pump_wait(page, 1000)
    _assert_logged_in(page)
    frame = resolve_ailive_iframe(page)
    dismiss_survey_and_guide_overlays(page)
    dismiss_survey_and_guide_overlays(frame)
    _pump_wait(page, 800)

    active_lives: list[dict[str, Any]] = []
    embedded_schedules: list[dict[str, Any]] = []
    if xhr is not None:
        # Wait briefly if neither active-live API arrived yet
        wait_end = time.monotonic() + 3.0
        while time.monotonic() < wait_end:
            if xhr.latest("getActiveLiveList") or xhr.latest("queryStatusList"):
                break
            _pump_wait(page, 250)
        for key in ("getActiveLiveList", "queryStatusList"):
            ev = xhr.latest(key)
            if ev and isinstance(ev.get("json"), dict):
                rows, scheds = extract_active_lives_from_payload(ev["json"])
                if rows:
                    active_lives = _merge_active_lives(active_lives, rows)
                if scheds:
                    embedded_schedules.extend(scheds)

    if not active_lives:
        active_lives = list(
            frame.evaluate(
                """() => Array.from(document.querySelectorAll('.active-live-card, [class*="activeLive"], [data-live-id]')).map(el => ({
                    liveId: el.getAttribute('data-live-id') || '',
                    roomId: el.getAttribute('data-room-id') || '',
                    title: (el.textContent || '').trim().slice(0, 80),
                    status: el.getAttribute('data-status') || ((el.textContent || '').includes('直播中') ? '直播中' : '创建中'),
                })).filter(x => x.liveId || x.title)"""
            )
            or []
        )

    # Click exact leaf '预约记录' tab (never match an outer container div via broad :has-text().first)
    clicked_sched = bool(
        frame.evaluate(
            """() => {
                const preferred = Array.from(document.querySelectorAll('[role="tab"], .ant-tabs-tab, button, li, a, span, div')).filter(el => {
                    const t = (el.textContent || '').trim();
                    const r = el.getBoundingClientRect();
                    return t === '预约记录' && r.width > 10 && r.height > 10;
                });
                if (preferred.length) {
                    // Prefer semantic tab/button/leaf node (fewest descendants)
                    preferred.sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
                    preferred[0].click();
                    return true;
                }
                const tabLike = Array.from(document.querySelectorAll('[role="tab"], .ant-tabs-tab')).find(el =>
                    (el.textContent || '').includes('预约记录') && el.getBoundingClientRect().width > 10
                );
                if (tabLike) {
                    tabLike.click();
                    return true;
                }
                return false;
            }"""
        )
    )
    if clicked_sched:
        _pump_wait(page, 900)
        dismiss_survey_and_guide_overlays(frame)

    schedules: list[dict[str, Any]] = []
    if xhr is not None:
        wait_end = time.monotonic() + 3.0
        while time.monotonic() < wait_end:
            for key in ("scheduleProcess", "schedulePageList"):
                ev = xhr.latest(key)
                if ev and isinstance(ev.get("json"), dict):
                    parsed = extract_schedules_from_payload(ev["json"])
                    if parsed:
                        schedules = parsed
                        break
            if schedules:
                break
            _pump_wait(page, 300)

    if not schedules and embedded_schedules:
        schedules = embedded_schedules

    if not schedules:
        schedules = list(
            frame.evaluate(
                """() => Array.from(document.querySelectorAll('table tbody tr, .schedule-row, [data-schedule-id]')).map(tr => ({
                    scheduleId: tr.getAttribute('data-schedule-id') || '',
                    summary: (tr.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                })).filter(x => x.scheduleId || x.summary)"""
            )
            or []
        )
    return active_lives, schedules


# ---------------------------------------------------------------------------
# Same-Session API Helpers (Findings 1, 2, 3, 4)
# ---------------------------------------------------------------------------
def _context_request_json(sess: DigitalLiveHeadlessSession, method: str, url: str, payload: dict[str, Any] | None = None) -> tuple[int, Any]:
    """Execute a same-session Playwright context API call safely without logging sensitive payload values."""
    req = getattr(sess.context, "request", None)
    if req is None:
        return 0, None
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    try:
        if method.upper() == "POST":
            resp = req.post(url, data=payload if payload is not None else {}, headers=headers, timeout=8000)
        else:
            resp = req.get(url, headers=headers, timeout=8000)
        status = int(getattr(resp, "status", 0) or 0)
        try:
            body = resp.json()
        except Exception:
            body = None
        return status, body
    except Exception:
        return 0, None


def _fetch_pre_activation_identity(sess: DigitalLiveHeadlessSession) -> dict[str, Any]:
    """Read authoritative shop identity (including pin/venderType for CRM recharge) via getShopInfo or getCurrentVenderInfo."""
    merged: dict[str, Any] = {"venderId": "", "shopId": "", "shopName": ""}

    def _merge_parsed(parsed: dict[str, Any]) -> None:
        for k in ("venderId", "shopId", "shopName", "pin", "venderType"):
            val = parsed.get(k)
            if val not in (None, "") and not merged.get(k):
                merged[k] = val

    for key in ("getCurrentVenderInfo", "getShopInfo"):
        ev = sess.xhr.latest(key)
        if ev and isinstance(ev.get("json"), dict):
            _merge_parsed(parse_shop_identity_payload(ev["json"]))

    if not merged["venderId"] or not merged["shopId"] or not merged.get("pin") or merged.get("venderType") in (None, ""):
        for url in (YANXI_GET_CURRENT_VENDER_INFO_URL, JOYAVATAR_GET_CURRENT_VENDER_INFO_URL):
            for method in ("GET", "POST"):
                status, body = _context_request_json(sess, method, url)
                if status == 200 and isinstance(body, dict):
                    parsed = parse_shop_identity_payload(body)
                    _merge_parsed(parsed)
                    if parsed.get("venderId") or parsed.get("pin"):
                        return merged
    return merged


def _fetch_account_info(sess: DigitalLiveHeadlessSession, *, wait_seconds: float = 4.0) -> dict[str, Any]:
    """Fetch JoyAvatar account state via fast same-session context.request.post first, then page XHR fallback with event pumping."""
    status, body = _context_request_json(sess, "POST", JOYAVATAR_GET_ACCOUNT_INFO_URL, {})
    if status == 200 and isinstance(body, dict):
        parsed = parse_account_info_payload(body)
        if parsed.get("activated") or parsed.get("venderId") or parsed.get("shopId") or parsed.get("versionEndTime"):
            return parsed

    sess.page.goto(JOYAVATAR_HOME_URL, wait_until="domcontentloaded", timeout=25000)
    _assert_logged_in(sess.page)
    deadline = time.monotonic() + wait_seconds
    started = time.monotonic()
    while time.monotonic() < deadline:
        latest = sess.xhr.latest("getAccountInfo")
        if latest and latest.get("json") is not None:
            return parse_account_info_payload(latest["json"])
        if "nopermission" in str(sess.page.url or "").lower() and (time.monotonic() - started) >= 1.0:
            break
        _pump_wait(sess.page, 300)
    return {"activated": False}


def _poll_account_info_until_activated(
    sess: DigitalLiveHeadlessSession,
    *,
    max_wait_seconds: float = 10.0,
    interval_ms: int = 1500,
) -> dict[str, Any]:
    """Poll same-session POST getAccountInfo up to max_wait_seconds to absorb 3-5s backend entitlement sync lag."""
    info = _fetch_account_info(sess, wait_seconds=3.0)
    if info.get("activated"):
        return info
    deadline = time.monotonic() + max_wait_seconds
    while time.monotonic() < deadline:
        _pump_wait(sess.page, interval_ms)
        status, body = _context_request_json(sess, "POST", JOYAVATAR_GET_ACCOUNT_INFO_URL, {})
        if status == 200 and isinstance(body, dict):
            parsed = parse_account_info_payload(body)
            if parsed.get("activated"):
                return parsed
            if parsed.get("venderId") or parsed.get("shopId") or parsed.get("versionEndTime"):
                info = parsed
        elif getattr(sess.context, "request", None) is None:
            latest = _fetch_account_info(sess, wait_seconds=1.5)
            if latest.get("activated"):
                return latest
    return info


def direct_api_recharge_zero_yuan(
    sess: DigitalLiveHeadlessSession,
    *,
    contact_phone: str,
    contact_name: str = "",
    expected_vender_id: str | None = None,
    expected_shop_id: str | None = None,
) -> dict[str, Any]:
    """Same-session webLiveCrm app/getCurrentVenderInfo + POST app/recharge fallback with official source/pin/venderType fields."""
    identity = _fetch_pre_activation_identity(sess)
    assert_shop_identity_match(
        identity,
        expected_vender_id=expected_vender_id,
        expected_shop_id=expected_shop_id,
    )
    p = contact_phone
    req_body: dict[str, Any] = dict(
        source="jd_live_new_link",
        phone=p,
        mobile=p,
        contactPhone=p,
        contactName=contact_name,
    )
    if identity.get("venderId"):
        req_body["venderId"] = identity["venderId"]
    if identity.get("venderType") not in (None, ""):
        req_body["venderType"] = identity["venderType"]
    if identity.get("pin"):
        req_body["pin"] = identity["pin"]
    if identity.get("shopId"):
        req_body["shopId"] = identity["shopId"]
    if identity.get("shopName"):
        req_body["shopName"] = identity["shopName"]

    safe_identity = {k: identity.get(k, "") for k in ("venderId", "shopId", "shopName")}
    for url in (YANXI_APP_RECHARGE_URL, JOYAVATAR_APP_RECHARGE_URL):
        status, body = _context_request_json(sess, "POST", url, req_body)
        if status == 200 and isinstance(body, dict) and parse_recharge_payload(body):
            return {
                "rechargeConfirmed": True,
                "channel": "direct-api-webLiveCrm-recharge",
                "identity": safe_identity,
                "contactPhoneRedacted": True,
            }
    return {
        "rechargeConfirmed": False,
        "channel": "direct-api-webLiveCrm-recharge",
        "identity": safe_identity,
        "contactPhoneRedacted": True,
    }


# ---------------------------------------------------------------------------
# High-Level 5-Step Runners
# ---------------------------------------------------------------------------
def run_headless_check(
    *,
    run_dir: Path,
    profile_dir: Path,
    expected_vender_id: str | None = None,
    expected_shop_id: str | None = None,
    shop_name: str = "",
) -> dict[str, Any]:
    with DigitalLiveHeadlessSession(profile_dir) as sess:
        sess.page.goto(JLIVE_INDEX_URL, wait_until="domcontentloaded", timeout=25000)
        _assert_logged_in(sess.page)
        _pump_wait(sess.page, 1000)
        jlive_url = sess.page.url
        jlive_ok = "jlive.jd.com" in jlive_url.lower()

        pre_identity = _fetch_pre_activation_identity(sess)
        account_info = _fetch_account_info(sess)
        merged_identity = {
            "venderId": account_info.get("venderId") or pre_identity.get("venderId") or "",
            "shopId": account_info.get("shopId") or pre_identity.get("shopId") or "",
            "shopName": account_info.get("shopName") or pre_identity.get("shopName") or shop_name,
        }
        assert_shop_identity_match(
            merged_identity,
            expected_vender_id=expected_vender_id,
            expected_shop_id=expected_shop_id,
        )
        # Enrich account_info with verified identity when JoyAvatar redirected to nopermission
        enriched_account = {
            **account_info,
            "venderId": merged_identity["venderId"],
            "shopId": merged_identity["shopId"],
            "shopName": merged_identity["shopName"],
        }
        out: dict[str, Any] = {
            "ok": True,
            "jliveLoggedIn": jlive_ok,
            "jliveUrl": jlive_url,
            "accountInfo": enriched_account,
            "activated": bool(account_info.get("activated")),
            "flushReceipt": sess.flush_receipt,
        }
        if not out["activated"]:
            out["onboardingPrompt"] = build_onboarding_consent_prompt(merged_identity["shopName"] or shop_name)
        return out


def run_headless_activate(
    *,
    run_dir: Path,
    profile_dir: Path,
    contact_phone: str,
    contact_name: str,
    expected_vender_id: str | None = None,
    expected_shop_id: str | None = None,
    fallback_market_only: bool = False,
    auth_ref: str = "",
) -> dict[str, Any]:
    with DigitalLiveHeadlessSession(profile_dir) as sess:
        sess.page.goto(JLIVE_INDEX_URL, wait_until="domcontentloaded", timeout=25000)
        _assert_logged_in(sess.page)
        _pump_wait(sess.page, 800)

        pre_identity = _fetch_pre_activation_identity(sess)
        pre_info = _fetch_account_info(sess)
        merged_pre = {
            "venderId": pre_info.get("venderId") or pre_identity.get("venderId") or "",
            "shopId": pre_info.get("shopId") or pre_identity.get("shopId") or "",
            "shopName": pre_info.get("shopName") or pre_identity.get("shopName") or "",
        }
        assert_shop_identity_match(
            merged_pre,
            expected_vender_id=expected_vender_id,
            expected_shop_id=expected_shop_id,
        )
        if pre_info.get("activated"):
            return {
                "ok": True,
                "status": "already-activated",
                "channel": "existing",
                "feeCny": "0.00",
                "accountInfo": pre_info,
                "authRef": auth_ref,
            }

        channel_used = "direct-jlive-free-open"
        qr_500_ignored = False
        recharge_ok = False

        if not fallback_market_only:
            try:
                sess.page.goto(JLIVE_NUMBER_SQUARE_URL, wait_until="domcontentloaded", timeout=25000)
                _assert_logged_in(sess.page)
                frame = resolve_yanxi_iframe(sess.page)
                click_free_list_cta_if_present(frame)
                frame = resolve_yanxi_iframe(sess.page)
                fill_free_open_form_and_submit(frame, contact_phone)
                _pump_wait(sess.page, 1200)
                recharge_ev = sess.xhr.latest("recharge")
                if recharge_ev and isinstance(recharge_ev.get("json"), dict):
                    recharge_ok = parse_recharge_payload(recharge_ev["json"])
                qr_ev = sess.xhr.latest("getQrCode")
                if qr_ev and int(qr_ev.get("status") or 0) >= 500:
                    qr_500_ignored = True
            except SafetyError:
                recharge_ok = False

            # Finding 3: JFE 302 -> error.html / ERR_ABORTED fallback via same-session official webLiveCrm app/recharge
            if not recharge_ok:
                api_res = direct_api_recharge_zero_yuan(
                    sess,
                    contact_phone=contact_phone,
                    contact_name=contact_name,
                    expected_vender_id=expected_vender_id,
                    expected_shop_id=expected_shop_id,
                )
                if api_res["rechargeConfirmed"]:
                    recharge_ok = True
                    channel_used = "direct-api-webLiveCrm-recharge"
                else:
                    channel_used = "fallback-fw-market-zero-yuan"
        else:
            channel_used = "fallback-fw-market-zero-yuan"

        if channel_used == "fallback-fw-market-zero-yuan":
            sess.page.goto(FW_MARKET_DIGITAL_LIVE_URL, wait_until="domcontentloaded", timeout=25000)
            _assert_logged_in(sess.page)
            checkout_page = select_market_one_year_promo_and_order(sess.page, sess.xhr)
            verify_and_submit_zero_yuan_market_checkout(
                checkout_page,
                contact_name=contact_name,
                contact_phone=contact_phone,
            )

        post_info = _poll_account_info_until_activated(sess, max_wait_seconds=10.0, interval_ms=1500) if recharge_ok else _fetch_account_info(sess, wait_seconds=5.0)
        # Finding 4 #3: 0-yuan market order completion may not sync JoyAvatar access until app/recharge is triggered
        if not post_info.get("activated") and channel_used == "fallback-fw-market-zero-yuan":
            sync_res = direct_api_recharge_zero_yuan(
                sess,
                contact_phone=contact_phone,
                contact_name=contact_name,
                expected_vender_id=expected_vender_id,
                expected_shop_id=expected_shop_id,
            )
            if sync_res["rechargeConfirmed"]:
                recharge_ok = True
            post_info = _poll_account_info_until_activated(sess, max_wait_seconds=10.0, interval_ms=1500)

        merged_post = {
            **post_info,
            "venderId": post_info.get("venderId") or merged_pre["venderId"],
            "shopId": post_info.get("shopId") or merged_pre["shopId"],
            "shopName": post_info.get("shopName") or merged_pre["shopName"],
        }
        assert_shop_identity_match(
            merged_post,
            expected_vender_id=expected_vender_id,
            expected_shop_id=expected_shop_id,
        )
        ok = bool(post_info.get("activated") or recharge_ok)
        return {
            "ok": ok,
            "status": "activated" if ok else "activation-unconfirmed",
            "channel": channel_used,
            "feeCny": "0.00",
            "rechargeConfirmed": recharge_ok,
            "qrCode500Ignored": qr_500_ignored,
            "accountInfo": merged_post,
            "authRef": auth_ref,
        }


def run_headless_create(
    *,
    run_dir: Path,
    profile_dir: Path,
    spec: dict[str, Any],
    expected_vender_id: str | None = None,
    expected_shop_id: str | None = None,
    auth_ref: str = "",
) -> dict[str, Any]:
    title = validate_live_title(str(spec.get("title") or ""))
    cover_path = Path(str((spec.get("cover") or {}).get("path") or spec.get("coverPath") or ""))
    if not cover_path.is_file():
        raise SafetyError(f"live-cover-file-required:{cover_path}")

    intent_path = Path(run_dir) / "create-intent.json"
    with DigitalLiveHeadlessSession(profile_dir) as sess:
        account_info = _fetch_account_info(sess)
        assert_shop_identity_match(
            account_info,
            expected_vender_id=expected_vender_id,
            expected_shop_id=expected_shop_id,
        )
        if not account_info.get("activated"):
            raise SafetyError("joyavatar-not-activated: 请先完成 0 元开通并确认 versionEndTime 生效后再建播")

        sess.page.goto(JOYAVATAR_CREATE_URL, wait_until="domcontentloaded", timeout=25000)
        _assert_logged_in(sess.page)
        frame = resolve_ailive_iframe(sess.page)
        title_selector = "input[maxlength='15']:visible, input[placeholder*='标题']:visible, input[name*='title']:visible"
        try:
            frame.wait_for_selector(title_selector, timeout=20000)
        except Exception:
            pass
        dismiss_survey_and_guide_overlays(sess.page)
        dismiss_survey_and_guide_overlays(frame)

        # Fill title & validate via live/v1/validName (Finding 8: handles boolean data=false)
        title_inp = frame.locator(title_selector).first
        if title_inp.count() == 0:
            raise SafetyError("create-live-title-input-not-found")
        title_inp.fill(title)
        title_inp.evaluate("(el) => { el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('blur', {bubbles:true})); }")
        _pump_wait(sess.page, 700)
        valid_ev = sess.xhr.latest("validName")
        if valid_ev and isinstance(valid_ev.get("json"), dict):
            parsed_valid = parse_valid_name_payload(valid_ev["json"])
            if parsed_valid["explicitlyRejected"]:
                raise SafetyError(f"live-title-rejected-by-validName:{parsed_valid['reason']}")

        # Upload cover & assert AI checkCover compliance (Finding 8: code=200 & data.hit=false)
        file_inp = frame.locator("input[type='file']").first
        if file_inp.count() == 0:
            raise SafetyError("create-live-cover-input-not-found")
        file_inp.set_input_files(str(cover_path))
        _pump_wait(sess.page, 800)
        crop_ok = frame.locator(".modal button:has-text('确定'):visible, .ant-modal button:has-text('确定'):visible, button:has-text('确认裁切'):visible").last
        if crop_ok.count() > 0:
            crop_ok.click()
            _pump_wait(sess.page, 800)
        cover_check = assert_cover_check_passed(frame, sess.xhr)

        # Wait briefly for getProductList XHR if still in flight, then parse data.chooseProductList & spec.productPlan
        prod_wait_end = time.monotonic() + 4.0
        while time.monotonic() < prod_wait_end and not sess.xhr.latest("getProductList"):
            _pump_wait(sess.page, 300)
        prod_ev = sess.xhr.latest("getProductList")
        live_products = parse_product_list_payload(prod_ev["json"]) if (prod_ev and prod_ev.get("json") is not None) else []
        prep_plan = spec.get("productPlan") if isinstance(spec.get("productPlan"), dict) else {}
        hero_sku_ids = spec.get("heroSkuIds") or prep_plan.get("heroSkuIds")
        fallback_products = spec.get("products") or prep_plan.get("products") or []
        product_plan = screen_and_weight_live_products(
            live_products or fallback_products,
            hero_sku_ids=hero_sku_ids,
            hero_count=int(spec.get("heroCount") or 5),
            extra_exclude_keywords=spec.get("excludeKeywords"),
        )
        # Preserve any excluded SKU IDs already flagged by prepare step
        seen_excl = {str(x.get("skuId") or "") for x in product_plan.get("excluded") or []}
        for ex in prep_plan.get("excluded") or []:
            if isinstance(ex, dict) and str(ex.get("skuId") or "") not in seen_excl:
                product_plan["excluded"].append(ex)
                seen_excl.add(str(ex.get("skuId") or ""))
        product_dom_actions = apply_product_screening_and_weighting(frame, product_plan)

        # Finding 6: AntD template checkboxes (or legacy card corner checkbox)
        tpl_pref = spec.get("templatePreference") or {}
        tpl_receipt = select_template_by_corner_checkbox(
            frame,
            template_index=tpl_pref.get("index"),
            template_name=str(tpl_pref.get("name") or ""),
        )

        # Pitfall 7: Skip slow '修改文字' modal unless explicitly requested
        overlay_receipt = edit_template_overlay_text_if_requested(
            frame,
            edit_overlay_text=bool(tpl_pref.get("editOverlayText", False)),
            overlay_text=str(tpl_pref.get("overlayText") or ""),
        )

        # Ensure smart slicing (videoSliceStatus=1) & 4x 7x24 multi-live ON
        multi_cfg = spec.get("autoMultiLive") or {}
        toggles_receipt = ensure_slice_and_multi_live_toggles(
            frame,
            session_count=int(multi_cfg.get("sessionCount") or DEFAULT_MULTI_LIVE_COUNT),
        )

        # Check entrust protocol & write intent before clicking '一键创建'
        frame.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('label, div, p')).filter(el =>
                    /一键开播委托协议|委托协议/.test((el.textContent || '').trim()) && (el.textContent || '').length < 180
                );
                rows.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                if (rows.length) {
                    const cb = rows[0].querySelector('input[type="checkbox"]');
                    if (cb) { if (!cb.checked) cb.click(); }
                    else if (rows[0].firstElementChild && rows[0].firstElementChild.tagName !== 'A') {
                        rows[0].firstElementChild.click();
                    }
                }
            }"""
        )
        _pump_wait(sess.page, 300)

        atomic_json(intent_path, {
            "status": "submitting",
            "title": title,
            "submittedAt": int(time.time()),
            "authRef": auth_ref,
        })
        start_btn = frame.locator("button:has-text('一键创建'):visible, a:has-text('一键创建'):visible").last
        if start_btn.count() == 0:
            atomic_json(intent_path, {"status": "aborted-before-click", "title": title, "at": int(time.time())})
            raise SafetyError("create-live-submit-button-not-found")
        start_btn.click()

        start_receipt: dict[str, Any] = {}
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            ev = sess.xhr.latest("start")
            if ev and isinstance(ev.get("json"), dict):
                body = ev["json"]
                data = body.get("data") if isinstance(body.get("data"), dict) else body
                lid = str(data.get("liveId") or body.get("liveId") or (body.get("data") if isinstance(body.get("data"), (str, int)) else "") or "").strip()
                ok_flag = bool(
                    body.get("success") is True
                    or str(body.get("code") or "").upper() in ("0", "200", "SUCCESS")
                    or str(body.get("status") or "").upper() == "SUCCESS"
                )
                start_receipt = {"status": "SUCCESS" if (ok_flag and lid) else "UNKNOWN", "liveId": lid}
                break
            _pump_wait(sess.page, 400)

        if start_receipt.get("status") == "SUCCESS":
            atomic_json(intent_path, {"status": "submitted", "liveId": start_receipt["liveId"], "title": title, "at": int(time.time())})
        else:
            atomic_json(intent_path, {"status": "unknown", "title": title, "at": int(time.time())})

        active_lives, schedules = read_live_management_and_schedules(sess.page, sess.xhr)
        verify = evaluate_four_way_verification(
            start_receipt=start_receipt,
            account_info=account_info,
            active_lives=active_lives,
            schedule_records=schedules,
            check_live=False,
        )
        return {
            "ok": verify["ok"],
            "title": title,
            "coverCheck": cover_check,
            "productPlanSummary": {
                "eligibleCount": product_plan["eligibleCount"],
                "excludedCount": product_plan["excludedCount"],
                "heroSkuIds": product_plan["heroSkuIds"],
                "sopRangeOk": product_plan["sopRangeOk"],
                "domActions": product_dom_actions,
            },
            "template": tpl_receipt,
            "overlayText": overlay_receipt,
            "toggles": toggles_receipt,
            "startReceipt": start_receipt,
            "verification": verify,
            "authRef": auth_ref,
        }


def run_headless_verify(
    *,
    run_dir: Path,
    profile_dir: Path,
    expected_vender_id: str | None = None,
    expected_shop_id: str | None = None,
    check_live: bool = False,
) -> dict[str, Any]:
    prev_create = read_json(Path(run_dir) / "create-receipt.json", {})
    start_receipt = (prev_create.get("startReceipt") if isinstance(prev_create, dict) else None) or {}
    with DigitalLiveHeadlessSession(profile_dir) as sess:
        account_info = _fetch_account_info(sess)
        pre_identity = _fetch_pre_activation_identity(sess) if (not account_info.get("venderId") or not account_info.get("shopId")) else {}
        merged_account = {
            **account_info,
            "venderId": account_info.get("venderId") or pre_identity.get("venderId") or "",
            "shopId": account_info.get("shopId") or pre_identity.get("shopId") or "",
            "shopName": account_info.get("shopName") or pre_identity.get("shopName") or "",
        }
        assert_shop_identity_match(
            merged_account,
            expected_vender_id=expected_vender_id,
            expected_shop_id=expected_shop_id,
        )
        active_lives, schedules = read_live_management_and_schedules(sess.page, sess.xhr)
        verify = evaluate_four_way_verification(
            start_receipt=start_receipt,
            account_info=merged_account,
            active_lives=active_lives,
            schedule_records=schedules,
            check_live=check_live,
        )
        intent_path = Path(run_dir) / "create-intent.json"
        if intent_path.is_file() and (verify["activeLiveCount"] > 0 or verify["scheduleCount"] > 0):
            intent = read_json(intent_path, {})
            if isinstance(intent, dict) and intent.get("status") in ("submitting", "unknown"):
                intent["status"] = "reconciled-present"
                intent["liveId"] = verify.get("liveId") or ""
                atomic_json(intent_path, intent)
        return verify
