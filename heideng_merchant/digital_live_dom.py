"""Headless Playwright DOM driver for JD Official Digital Human (JoyAvatar) 0-yuan activation & 7x24 auto-live.

Implements all 7 live-verified engineering safeguards:
1. /live/free/open disabled inputs: click '编辑' first, then target input:not([disabled]):not([type="checkbox"]).
2. /live/free/open custom div protocol checkbox: click checkbox icon child (never <a>) and assert '确定' enabled.
3. Non-blocking WeCom QR HTTP 500 (/live/api/webLiveCrm/app/getQrCode): judge solely by app/recharge + getAccountInfo.
4. Service Market FW_GOODS-1914003 fallback: click '一年' with '惠' badge first, hard-assert payable == ¥0.00.
5. Nested embedded-app-frame (/ailive/) & survey modal ('调研邀请' -> '我不愿作答').
6. Template selection red checkmark: click target card top-right checkbox and assert checkmark moved onto target card.
7. Edit-text modal async blocking: skip '修改文字' by default; only open when merchant explicitly requests overlay text.
"""
from __future__ import annotations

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
    JOYAVATAR_CREATE_URL,
    JOYAVATAR_HOME_URL,
    assert_shop_identity_match,
    assert_zero_yuan_order_amount,
    build_onboarding_consent_prompt,
    evaluate_four_way_verification,
    headless_launch_options,
    parse_account_info_payload,
    screen_and_weight_live_products,
    validate_live_title,
)
from .existing_shop_browser import dedicated_directory
from .host_connection_controller import prepare_isolated_browser_home
from .mature_runtime import browser_profile_channel
from .safety import SafetyError, atomic_json, read_json

_LOGIN_WALL_MARKERS = ("passport.jd.com", "passport.shop.jd.com", "plogin.m.jd.com")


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
            entry: dict[str, Any] = {"url": str(getattr(resp, "url", "") or ""), "status": int(getattr(resp, "status", 0) or 0)}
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
                "getAccountInfo": "/live/api/webLiveMgmt/liveAccount/v1/getAccountInfo",
                "recharge": "/live/api/webLiveCrm/app/recharge",
                "getQrCode": "/live/api/webLiveCrm/app/getQrCode",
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
        time.sleep(0.25)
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
        time.sleep(0.25)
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
                    time.sleep(0.25)
            except Exception:
                continue
        if not hit_any:
            break
    return dismissed


# ---------------------------------------------------------------------------
# Pitfalls 1, 2, 3: Direct 0-Yuan Free Activation (/live/free/open)
# ---------------------------------------------------------------------------
def fill_free_open_form_and_submit(target, contact_phone: str) -> dict[str, Any]:
    """Execute Pitfalls 1 & 2 on /live/free/open: click '编辑' -> non-disabled input -> custom div checkbox -> '确定'."""
    edit_btn = target.locator(
        "button:has-text('编辑'):visible, a:has-text('编辑'):visible, span:has-text('编辑'):visible"
    ).first
    if edit_btn.count() > 0:
        edit_btn.click()
        time.sleep(0.3)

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
    time.sleep(0.2)

    # Pitfall 2: custom div checkbox (NEVER click <a> protocol link); click icon child and assert '确定' enabled
    checked_protocol = bool(
        target.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('div, label, p, section')).filter(el => {
                    const t = (el.textContent || '').trim();
                    return /协议|同意/.test(t) && t.length < 160 && el.getBoundingClientRect().width > 0;
                });
                // Prefer the innermost row containing agreement text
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
    time.sleep(0.25)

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
    time.sleep(0.8)
    return {"submitted": True, "contactPhoneProvided": True, "contactPhoneRedacted": True}


# ---------------------------------------------------------------------------
# Pitfall 4: Service Market FW_GOODS-1914003 0-Yuan Fallback
# ---------------------------------------------------------------------------
def select_market_one_year_promo_and_order(page) -> None:
    """On FW_GOODS-1914003, MUST select '一年' carrying '惠' badge before clicking '立即订购' (Pitfall 4)."""
    selected = bool(
        page.evaluate(
            """() => {
                const nodes = Array.from(document.querySelectorAll('div, li, button, span, label')).filter(el => {
                    const t = (el.textContent || '').trim();
                    const r = el.getBoundingClientRect();
                    return t.includes('一年') && t.includes('惠') && t.length <= 24 && r.width > 16 && r.height > 12;
                });
                nodes.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                if (!nodes.length) return false;
                nodes[0].click();
                return true;
            }"""
        )
    )
    if not selected:
        raise SafetyError("fw-market-one-year-promo-period-not-found")
    time.sleep(0.35)
    order_btn = page.locator("button:has-text('立即订购'):visible, a:has-text('立即订购'):visible").first
    if order_btn.count() == 0:
        raise SafetyError("fw-market-order-now-button-not-found")
    order_btn.click()
    time.sleep(0.8)


def verify_and_submit_zero_yuan_market_checkout(page, *, contact_name: str, contact_phone: str) -> dict[str, Any]:
    """Hard-assert payable == ¥0.00 on checkout before filling contact & submitting (Pitfall 4)."""
    payable_text = str(
        page.evaluate(
            """() => {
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
    zero_check = assert_zero_yuan_order_amount(payable_text)

    name_inp = page.locator("input[placeholder*='姓名']:visible, input[name*='name']:visible").first
    if name_inp.count() > 0:
        name_inp.fill(contact_name)
    phone_inp = page.locator("input[placeholder*='手机']:visible, input[placeholder*='电话']:visible, input[name*='phone']:visible").first
    if phone_inp.count() > 0:
        phone_inp.fill(contact_phone)

    agree = page.locator("input[type='checkbox']:visible").last
    if agree.count() > 0 and not agree.is_checked():
        agree.click()
    time.sleep(0.25)

    submit_btn = page.locator(
        "button:has-text('提交订单'):visible, button:has-text('立即支付'):visible, button:has-text('确认订购'):visible"
    ).last
    if submit_btn.count() == 0:
        raise SafetyError("fw-market-checkout-submit-button-not-found")
    submit_btn.click()
    time.sleep(1.0)
    return {**zero_check, "submitted": True, "contactPhoneRedacted": True}


# ---------------------------------------------------------------------------
# Pitfalls 6 & 7: Template Top-Right Checkbox & Cover Check / Multi-Live Config
# ---------------------------------------------------------------------------
def select_template_by_corner_checkbox(frame, *, template_index: int | None = None, template_name: str = "") -> dict[str, Any]:
    """Select non-default template via target card's top-right checkbox and assert red checkmark moved (Pitfall 6)."""
    if template_index is None and not template_name:
        return {"changed": False, "mode": "keep-default-template"}
    result = frame.evaluate(
        """({idx, name}) => {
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
    time.sleep(0.4)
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
                time.sleep(0.4)
                return {"skipped": False, "updated": True}
        time.sleep(0.35)
    raise SafetyError("edit-overlay-text-confirm-timeout-aria-busy")


def assert_cover_check_passed(frame, xhr: XhrCaptureQueue | None = None, *, timeout_ms: int = 20000) -> dict[str, Any]:
    """Assert rule/v1/checkCover and visible '封面图暂无问题 / 可放心使用' compliance banner."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        api_ok = False
        if xhr is not None:
            latest = xhr.latest("checkCover")
            if latest and latest.get("status") == 200 and isinstance(latest.get("json"), dict):
                body = latest["json"]
                data = body.get("data") if isinstance(body.get("data"), dict) else body
                if body.get("success") is True or data.get("pass") is True or data.get("passed") is True or data.get("result") is True:
                    api_ok = True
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
        time.sleep(0.35)
    raise SafetyError("live-cover-ai-check-not-passed")


def apply_product_screening_and_weighting(frame, product_plan: dict[str, Any]) -> dict[str, Any]:
    """Remove excluded trap SKUs and set hero SKUs to '单轮讲解多次' in DOM when product controls exist."""
    excluded_ids = [str(item.get("skuId") or "") for item in (product_plan.get("excluded") or []) if item.get("skuId")]
    hero_ids = [str(sid) for sid in (product_plan.get("heroSkuIds") or []) if sid]
    result = frame.evaluate(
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
            return {domRowsScanned: rows.length, removedInDom: removed, weightedInDom: weighted};
        }""",
        {"excludedIds": excluded_ids, "heroIds": hero_ids},
    )
    return dict(result or {})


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


def read_live_management_and_schedules(page, xhr: XhrCaptureQueue | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read '活跃中的直播' cards and '预约记录' rows in /avatar/ailive/console/alive (dismissing survey modal)."""
    page.goto(JOYAVATAR_ALIVE_URL, wait_until="domcontentloaded", timeout=25000)
    time.sleep(1.0)
    _assert_logged_in(page)
    frame = resolve_ailive_iframe(page)
    dismiss_survey_and_guide_overlays(page)
    dismiss_survey_and_guide_overlays(frame)
    time.sleep(0.6)

    active_lives: list[dict[str, Any]] = []
    if xhr is not None:
        for key in ("getActiveLiveList", "queryStatusList"):
            latest = xhr.latest(key)
            if latest and isinstance(latest.get("json"), dict):
                data = latest["json"].get("data")
                rows = data if isinstance(data, list) else (data.get("list") or data.get("records") or [] if isinstance(data, dict) else [])
                if rows:
                    active_lives = [
                        {
                            "liveId": str(r.get("liveId") or r.get("id") or ""),
                            "roomId": str(r.get("roomId") or r.get("frontLiveId") or ""),
                            "title": str(r.get("title") or r.get("liveName") or ""),
                            "status": str(r.get("statusName") or r.get("status") or ""),
                            "startTime": r.get("startTime") or r.get("planStartTime") or "",
                        }
                        for r in rows
                        if isinstance(r, dict)
                    ]
                    break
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

    sched_tab = frame.locator("div:has-text('预约记录'):visible, li:has-text('预约记录'):visible, button:has-text('预约记录'):visible, span:has-text('预约记录'):visible").first
    if sched_tab.count() > 0:
        sched_tab.click()
        time.sleep(0.9)
        dismiss_survey_and_guide_overlays(frame)

    schedules: list[dict[str, Any]] = []
    if xhr is not None:
        for key in ("schedulePageList", "scheduleProcess"):
            latest = xhr.latest(key)
            if latest and isinstance(latest.get("json"), dict):
                data = latest["json"].get("data")
                rows = data if isinstance(data, list) else (data.get("list") or data.get("records") or [] if isinstance(data, dict) else [])
                if rows:
                    schedules = [
                        {
                            "scheduleId": str(r.get("scheduleId") or r.get("id") or ""),
                            "liveId": str(r.get("liveId") or ""),
                            "title": str(r.get("title") or r.get("liveName") or ""),
                            "startTime": r.get("startTime") or r.get("planStartTime") or "",
                            "endTime": r.get("endTime") or r.get("planEndTime") or "",
                            "status": str(r.get("statusName") or r.get("status") or ""),
                        }
                        for r in rows
                        if isinstance(r, dict)
                    ]
                    break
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
# High-Level 5-Step Runners
# ---------------------------------------------------------------------------
def _fetch_account_info(sess: DigitalLiveHeadlessSession, *, wait_seconds: float = 4.0) -> dict[str, Any]:
    sess.page.goto(JOYAVATAR_HOME_URL, wait_until="domcontentloaded", timeout=25000)
    _assert_logged_in(sess.page)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        latest = sess.xhr.latest("getAccountInfo")
        if latest and latest.get("json") is not None:
            return parse_account_info_payload(latest["json"])
        time.sleep(0.3)
    return {"activated": False}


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
        jlive_url = sess.page.url
        jlive_ok = "jlive.jd.com" in jlive_url.lower()
        account_info = _fetch_account_info(sess)
        assert_shop_identity_match(
            account_info,
            expected_vender_id=expected_vender_id,
            expected_shop_id=expected_shop_id,
        )
        out: dict[str, Any] = {
            "ok": True,
            "jliveLoggedIn": jlive_ok,
            "jliveUrl": jlive_url,
            "accountInfo": account_info,
            "activated": bool(account_info.get("activated")),
            "flushReceipt": sess.flush_receipt,
        }
        if not out["activated"]:
            out["onboardingPrompt"] = build_onboarding_consent_prompt(account_info.get("shopName") or shop_name)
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
        pre_info = _fetch_account_info(sess)
        assert_shop_identity_match(
            pre_info,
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
                use_btn = frame.locator("button:has-text('立即使用'):visible, a:has-text('立即使用'):visible").first
                if use_btn.count() > 0:
                    use_btn.click()
                    time.sleep(1.0)
                    frame = resolve_yanxi_iframe(sess.page)
                fill_free_open_form_and_submit(frame, contact_phone)
                time.sleep(1.2)
                recharge_ev = sess.xhr.latest("recharge")
                if recharge_ev and isinstance(recharge_ev.get("json"), dict):
                    rj = recharge_ev["json"]
                    recharge_ok = bool(rj.get("result") is True or rj.get("success") is True or rj.get("code") in (0, 200, "0", "200"))
                qr_ev = sess.xhr.latest("getQrCode")
                if qr_ev and int(qr_ev.get("status") or 0) >= 500:
                    qr_500_ignored = True
            except SafetyError:
                if not fallback_market_only:
                    channel_used = "fallback-fw-market-zero-yuan"
                else:
                    raise
        else:
            channel_used = "fallback-fw-market-zero-yuan"

        if channel_used == "fallback-fw-market-zero-yuan":
            sess.page.goto(FW_MARKET_DIGITAL_LIVE_URL, wait_until="domcontentloaded", timeout=25000)
            _assert_logged_in(sess.page)
            select_market_one_year_promo_and_order(sess.page)
            verify_and_submit_zero_yuan_market_checkout(
                sess.page,
                contact_name=contact_name,
                contact_phone=contact_phone,
            )

        post_info = _fetch_account_info(sess, wait_seconds=6.0)
        assert_shop_identity_match(
            post_info,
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
            "accountInfo": post_info,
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
        dismiss_survey_and_guide_overlays(sess.page)
        dismiss_survey_and_guide_overlays(frame)

        # Fill title
        title_inp = frame.locator("input[placeholder*='标题']:visible, input[name*='title']:visible, input[maxlength='15']:visible").first
        if title_inp.count() == 0:
            raise SafetyError("create-live-title-input-not-found")
        title_inp.fill(title)
        title_inp.evaluate("(el) => { el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('blur', {bubbles:true})); }")
        time.sleep(0.5)
        valid_ev = sess.xhr.latest("validName")
        if valid_ev and isinstance(valid_ev.get("json"), dict):
            vj = valid_ev["json"]
            vdata = vj.get("data") if isinstance(vj.get("data"), dict) else {}
            if vj.get("success") is False or vdata.get("valid") is False or vdata.get("pass") is False:
                raise SafetyError(f"live-title-rejected-by-validName:{vj.get('msg') or vj.get('message') or 'invalid-title'}")

        # Upload cover & assert AI checkCover compliance
        file_inp = frame.locator("input[type='file']").first
        if file_inp.count() == 0:
            raise SafetyError("create-live-cover-input-not-found")
        file_inp.set_input_files(str(cover_path))
        time.sleep(0.8)
        crop_ok = frame.locator(".modal button:has-text('确定'):visible, .ant-modal button:has-text('确定'):visible, button:has-text('确认裁切'):visible").last
        if crop_ok.count() > 0:
            crop_ok.click()
            time.sleep(0.8)
        cover_check = assert_cover_check_passed(frame, sess.xhr)

        # Screen live product list if captured
        prod_ev = sess.xhr.latest("getProductList")
        live_products = []
        if prod_ev and isinstance(prod_ev.get("json"), dict):
            pdata = prod_ev["json"].get("data")
            if isinstance(pdata, list):
                live_products = pdata
            elif isinstance(pdata, dict):
                live_products = pdata.get("list") or pdata.get("records") or pdata.get("products") or []
        product_plan = screen_and_weight_live_products(
            live_products or (spec.get("products") or []),
            hero_sku_ids=spec.get("heroSkuIds"),
            hero_count=int(spec.get("heroCount") or 5),
        )
        product_dom_actions = apply_product_screening_and_weighting(frame, product_plan)

        # Pitfall 6: Template selection via top-right checkbox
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
                    /一键开播委托协议|委托协议/.test((el.textContent || '').trim()) && (el.textContent || '').length < 160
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
        time.sleep(0.3)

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
                lid = str(data.get("liveId") or body.get("liveId") or "").strip()
                ok_flag = bool(
                    body.get("success") is True
                    or str(body.get("code") or "").upper() in ("0", "200", "SUCCESS")
                    or str(body.get("status") or "").upper() == "SUCCESS"
                )
                start_receipt = {"status": "SUCCESS" if (ok_flag and lid) else "UNKNOWN", "liveId": lid}
                break
            time.sleep(0.4)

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
        assert_shop_identity_match(
            account_info,
            expected_vender_id=expected_vender_id,
            expected_shop_id=expected_shop_id,
        )
        active_lives, schedules = read_live_management_and_schedules(sess.page, sess.xhr)
        verify = evaluate_four_way_verification(
            start_receipt=start_receipt,
            account_info=account_info,
            active_lives=active_lives,
            schedule_records=schedules,
            check_live=check_live,
        )
        # If previous intent was unknown and verify confirms active/scheduled live exists, mark intent settled
        intent_path = Path(run_dir) / "create-intent.json"
        if intent_path.is_file() and (verify["activeLiveCount"] > 0 or verify["scheduleCount"] > 0):
            intent = read_json(intent_path, {})
            if isinstance(intent, dict) and intent.get("status") in ("submitting", "unknown"):
                intent["status"] = "reconciled-present"
                intent["liveId"] = verify.get("liveId") or ""
                atomic_json(intent_path, intent)
        return verify
