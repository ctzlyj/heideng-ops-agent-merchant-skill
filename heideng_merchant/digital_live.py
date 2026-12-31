"""JD Official Digital Human (JoyAvatar) 0-yuan activation & 7x24 one-click auto-live core rules and CLI.

Built from live POP verification with pure public Jingmai/JoyAvatar/Service-Market browser interfaces
(zero intranet dependency). Enforces:
- Headless zero-focus execution (--headless=new, verified shop Chrome profile only, graceful CloseMainWindow flush)
- Minimal 1-shot merchant consent contract (phone + contact name + explicit written protocol consent, ¥0.00 disclosure)
- Hard ¥0.00 circuit breaker on Service Market fallback checkout
- Cross-shop venderId/shopId identity lock
- Non-main-sales SKU trap filtering (补差价/补邮费/定金/专拍/赠品等) + hero SKU multi-round weighting
- 1000x1000 (<2MB) square RGB JPEG cover preparation + checkCover compliance gate
- 4-way post-create readback verification & truthful cloud-rendering vs live-broadcast status separation
- Memory-only phone handling (never written to stdout, logs, receipts, or feedback)
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .decoration import graceful_flush_foreground_browser
from .safety import SafetyError, atomic_json, is_linked, read_json

# ---------------------------------------------------------------------------
# Public Portal URLs & Constants
# ---------------------------------------------------------------------------
JLIVE_INDEX_URL = "https://jlive.jd.com/index"
JLIVE_NUMBER_SQUARE_URL = "https://jlive.jd.com/my/AILive/numberSquare?tab=0"
JOYAVATAR_HOME_URL = "https://joyavatar.jd.com/avatar/ailive/console/home"
JOYAVATAR_CREATE_URL = "https://joyavatar.jd.com/avatar/ailive/console/one-click-live/create"
JOYAVATAR_ALIVE_URL = "https://joyavatar.jd.com/avatar/ailive/console/alive"
JOYAVATAR_GET_ACCOUNT_INFO_URL = "https://joyavatar.jd.com/live/api/webLiveMgmt/liveAccount/v1/getAccountInfo"
YANXI_GET_CURRENT_VENDER_INFO_URL = "https://yanxi-aigc.jd.com/live/api/webLiveCrm/app/getCurrentVenderInfo"
JOYAVATAR_GET_CURRENT_VENDER_INFO_URL = "https://joyavatar.jd.com/live/api/webLiveCrm/app/getCurrentVenderInfo"
YANXI_APP_RECHARGE_URL = "https://yanxi-aigc.jd.com/live/api/webLiveCrm/app/recharge"
JOYAVATAR_APP_RECHARGE_URL = "https://joyavatar.jd.com/live/api/webLiveCrm/app/recharge"
FW_MARKET_DIGITAL_LIVE_URL = "https://fw.jd.com/market/new/detail/FW_GOODS-1914003"

MIN_TITLE_CHARS = 5
MAX_TITLE_CHARS = 15
MIN_COVER_SIDE = 800
TARGET_COVER_SIDE = 1000
MAX_COVER_BYTES = 2 * 1024 * 1024  # 2 MiB hard upper bound
SAFE_COVER_BYTES = int(1.9 * 1024 * 1024)
DEFAULT_MULTI_LIVE_COUNT = 4  # 4 consecutive 7x24h sessions = 28 days continuous relay
SOP_MIN_PRODUCTS = 150
SOP_MAX_PRODUCTS = 500
DEFAULT_HERO_COUNT = 5

CONFIRM_ZERO_YUAN_WORD = "YES_ZERO_YUAN"
CONFIRM_START_LIVE_WORD = "YES_START_LIVE"

_FORBIDDEN_TITLE_WORDS = (
    "全网最低", "全网第一", "销量第一", "排名第一", "绝对", "国家级", "最高级",
    "最便宜", "史无前例", "万能", "包治", "根治", "100%有效", "独家垄断",
)

TRAP_PRODUCT_KEYWORDS = (
    "补差价", "差价", "补邮费", "邮费", "运费", "定金", "订金", "尾款",
    "专拍", "补拍", "赠品", "非卖品", "联系客服拍", "勿拍", "测试链接", "样品链接",
)

_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_MONEY_RE = re.compile(r"[¥￥]?\s*([0-9]+(?:\.[0-9]+)?)")

# ---------------------------------------------------------------------------
# Standard 5-Step Workflow & 7 Verified Engineering Pitfalls
# ---------------------------------------------------------------------------
WORKFLOW_STEPS = [
    {
        "step": 1,
        "id": "check",
        "title": "无头只读体检（直播资质 + JoyAvatar 开通状态/有效期 + 店铺身份核对）",
    },
    {
        "step": 2,
        "id": "activate",
        "title": "0 元免费开通（首选直播中控台直达，服务市场 FW_GOODS-1914003 一年惠 ¥0.00 熔断兜底）",
    },
    {
        "step": 3,
        "id": "prepare",
        "title": "智能备料与选品排雷（5–15 字合规标题、1000×1000 <2MB 封面、剔除非主销品 + 爆品加权）",
    },
    {
        "step": 4,
        "id": "create",
        "title": "一键开播自动配置与提交（/ailive/ 子 iframe、智能切片 ON、4 场连续 7×24 自动排期）",
    },
    {
        "step": 5,
        "id": "verify",
        "title": "四重回读验收（start liveId + getAccountInfo + 直播管理活跃卡片 + 预约记录场次）",
    },
]

PITFALL_REGISTRY = [
    {
        "id": 1,
        "area": "开通页禁用输入框",
        "symptom": "/live/free/open 有 4 个 <input>，前 3 个（店名/商家ID/账号）为 disabled，直接填首个会超时",
        "rule": "必须先点「编辑」按钮，再严格定位 input:not([disabled]):not([type=\"checkbox\"]) 填入联系手机号",
    },
    {
        "id": 2,
        "area": "自定义协议复选框",
        "symptom": "/live/free/open 协议框为自定义 div，点击文本易点中 <a> 弹出协议页而不勾选",
        "rule": "点击协议行首个勾选框子元素，并强断言「确定」按钮 disabled == false 后再提交",
    },
    {
        "id": 3,
        "area": "企微二维码非阻塞 500",
        "symptom": "开通成功页 /live/api/webLiveCrm/app/getQrCode 偶发 HTTP 500（wecom errcode=60020）",
        "rule": "非阻塞错误不误判失败；以 POST /live/api/webLiveCrm/app/recharge 成功 + getAccountInfo 有效期生效为准",
    },
    {
        "id": 4,
        "area": "服务市场未选周期无响应",
        "symptom": "FW_GOODS-1914003 详情页未先选带「惠」标的「一年」周期时点击「立即订购」静默无跳转",
        "rule": "必须先选中带「惠」标的「一年」周期再点「立即订购」，进入结算页硬断言应付总额 == ¥0.00，非 0 元立即熔断",
    },
    {
        "id": 5,
        "area": "双层 iframe 与调研弹窗遮罩",
        "symptom": "JoyAvatar 业务全在 embedded-app-frame (/ailive/) 内，且直播管理弹出「调研邀请」遮罩",
        "rule": "所有控制台与建播操作锁定在 /ailive/ 子 iframe；进入直播管理自动检测并点击「我不愿作答」关闭遮罩",
    },
    {
        "id": 6,
        "area": "模板切换红勾未生效",
        "symptom": "点击推荐模板卡片本体可能不切换选中红勾，导致仍使用默认第 1 号模板",
        "rule": "切换非默认模板必须点击目标卡片右上角复选框，并断言选中红勾已移至目标卡片再提交",
    },
    {
        "id": 7,
        "area": "修改文字弹窗异步阻塞",
        "symptom": "模板下方「修改文字」弹窗异步渲染极慢，确定按钮长时间 disabled + aria-busy",
        "rule": "默认不打开「修改文字」弹窗；仅商家明确要求改贴片文案时才打开并显式等待按钮解除禁用",
    },
]

TIER_2027Q1_RULES_SUMMARY = (
    "2027Q1 官方免费数字人实行 30 天滚动考核（B/A/S 档）："
    "本次 ¥0.00 首开即享 B 档免费数字人基础权益（7×24 自动开播）；"
    "后续每 30 天按官方三选一维度复核定档（① 直播整体 GMV / ② 真人有效开播时长 / ③ 直播广告消耗，任一项达标即可保级或升级）："
    "升级 A 档可享公域展示权，升级 S 档可享专属流量池等高阶权益；"
    "请注意：若复核周期内上述三项指标均未达到 B 档门槛，平台将降级并收回免费数字人权限（无隐藏强制扣费）。"
)


# ---------------------------------------------------------------------------
# Headless Zero-Focus, Consent & Redaction Guards
# ---------------------------------------------------------------------------
def headless_launch_options(*, headless: bool = True) -> dict[str, Any]:
    """Enforce mandatory --headless=new zero-focus launch for all digital-live browser tasks."""
    if not headless:
        raise SafetyError(
            "digital-live-requires-headless-zero-focus: 后台数字人开通/建播/核验任务禁止弹出前台窗口抢占焦点，必须使用 headless=True + --headless=new"
        )
    return {
        "headless": True,
        "viewport": {"width": 1440, "height": 960},
        "accept_downloads": False,
        "args": [
            "--headless=new",
            "--disable-popup-blocking",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-position=-32000,-32000",
        ],
    }


def validate_contact_phone(phone: str) -> str:
    """Validate 11-digit mainland China mobile number in memory only."""
    digits = re.sub(r"[\s\-]+", "", str(phone or "").strip())
    if not re.fullmatch(r"1[3-9]\d{9}", digits):
        raise ValueError("请输入有效的 11 位中国大陆联系手机号")
    return digits


def mask_phone(phone: str) -> str:
    digits = re.sub(r"\D+", "", str(phone or ""))
    if len(digits) == 11:
        return f"{digits[:3]}****{digits[-4:]}"
    return "***"


def redact_digital_live_receipt(obj: Any) -> Any:
    """Strip any mobile phone numbers or raw phone/contact secrets before saving receipts or printing output."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("phone", "mobile", "contactphone", "contact_phone", "telephone", "tel", "pin", "mainpin", "userpin"):
                cleaned[k] = "[REDACTED]"
                continue
            cleaned[k] = redact_digital_live_receipt(v)
        return cleaned
    if isinstance(obj, list):
        return [redact_digital_live_receipt(item) for item in obj]
    if isinstance(obj, str):
        return _PHONE_RE.sub(lambda m: f"{m.group(0)[:3]}****{m.group(0)[-4:]}", obj)
    return obj


def build_onboarding_consent_prompt(shop_name: str = "") -> dict[str, Any]:
    """Build the minimal 1-shot merchant consent request when JoyAvatar is not yet activated."""
    label = f"「{shop_name}」" if shop_name else "本店"
    return {
        "requiredFields": ["contactPhone", "contactName", "protocolConsent"],
        "feeCny": "0.00",
        "protocols": [
            "《京东官方数字人产品服务协议》",
            "《京东官方数字人直播一键开播委托协议》",
        ],
        "tierRules2027Q1": TIER_2027Q1_RULES_SUMMARY,
        "merchantPrompt": (
            f"检测到{label}尚未开通京东官方数字人直播（本次费用：¥0.00 免费权益）。\n"
            f"{TIER_2027Q1_RULES_SUMMARY}\n"
            "请一次性回复以下信息即可全自动完成开通与 7×24 自动开播配置：\n"
            "1. 联系手机号与联系人姓名（仅在内存中填表，不落盘、不外传）；\n"
            "2. 明确书面确认：同意以 ¥0.00 开通并勾选《京东官方数字人产品服务协议》与《京东官方数字人直播一键开播委托协议》"
            "（如有偏好的直播间标题、封面图或主播形象也可一并说明，不指定将按本店近期热销自动配置）。"
        ),
    }


def assert_shop_identity_match(
    observed: dict[str, Any] | None,
    *,
    expected_vender_id: str | None = None,
    expected_shop_id: str | None = None,
) -> dict[str, str]:
    """Prevent cross-shop contamination by verifying getAccountInfo venderId/shopId against target shop."""
    obs = observed if isinstance(observed, dict) else {}
    obs_vid = str(obs.get("venderId") or "").strip()
    obs_sid = str(obs.get("shopId") or "").strip()
    exp_vid = str(expected_vender_id or "").strip()
    exp_sid = str(expected_shop_id or "").strip()

    if exp_vid:
        if not obs_vid or obs_vid != exp_vid:
            raise SafetyError(
                f"digital-live-shop-identity-mismatch: expected venderId={exp_vid}, got venderId={obs_vid or 'missing'}"
            )
    if exp_sid:
        if not obs_sid or obs_sid != exp_sid:
            raise SafetyError(
                f"digital-live-shop-identity-mismatch: expected shopId={exp_sid}, got shopId={obs_sid or 'missing'}"
            )
    return {"venderId": obs_vid, "shopId": obs_sid}


_CST = timezone(timedelta(hours=8))


def _parse_expiry_timestamp_ms(value: Any) -> int | None:
    """Parse epoch seconds/ms or ISO/CN date strings into UTC epoch milliseconds."""
    if isinstance(value, (int, float)) and value > 0:
        return int(value * 1000) if value < 10_000_000_000 else int(value)
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or s.lower() in ("null", "none", "0", "-"):
        return None
    if s.isdecimal():
        val = int(s)
        if val <= 0:
            return None
        return val * 1000 if val < 10_000_000_000 else val
    norm = s.replace("/", "-")
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    # Date-only string (YYYY-MM-DD): treat as end of that CST calendar day
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", norm):
        try:
            dt = datetime.strptime(norm, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=_CST)
            return int(dt.timestamp() * 1000)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_CST)
        return int(dt.timestamp() * 1000)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(norm, fmt).replace(tzinfo=_CST)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    return None


def parse_shop_identity_payload(payload: Any) -> dict[str, Any]:
    """Extract venderId/shopId/shopName (plus optional pin/venderType) from getShopInfo or getCurrentVenderInfo."""
    if not isinstance(payload, dict):
        return {"venderId": "", "shopId": "", "shopName": ""}
    data = payload.get("data")
    candidates = [
        data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else None,
        data.get("result") if isinstance(data, dict) and isinstance(data.get("result"), dict) else None,
        data.get("shopInfo") if isinstance(data, dict) and isinstance(data.get("shopInfo"), dict) else None,
        data if isinstance(data, dict) else None,
        payload.get("result") if isinstance(payload.get("result"), dict) else None,
        payload,
    ]
    for node in candidates:
        if not isinstance(node, dict):
            continue
        vid = str(node.get("venderId") or node.get("vendorId") or "").strip()
        sid = str(node.get("shopId") or "").strip()
        sname = str(node.get("shopName") or node.get("venderName") or node.get("companyName") or "").strip()
        pin = str(node.get("pin") or node.get("mainPin") or node.get("userPin") or "").strip()
        vtype = node.get("venderType")
        if vid or sid or sname or pin:
            out: dict[str, Any] = {"venderId": vid, "shopId": sid, "shopName": sname}
            if pin:
                out["pin"] = pin
            if vtype not in (None, ""):
                out["venderType"] = vtype
            return out
    return {"venderId": "", "shopId": "", "shopName": ""}


def parse_recharge_payload(payload: Any) -> bool:
    """Verify webLiveCrm app/recharge response ({code:'200', data:{result:true}}), rejecting data.result=false."""
    if not isinstance(payload, dict):
        return False
    code = payload.get("code")
    code_bad = code is not None and str(code).upper() not in ("0", "200", "SUCCESS")
    if code_bad:
        return False
    data = payload.get("data")
    if isinstance(data, dict) and "result" in data:
        return data.get("result") is True
    if "result" in payload:
        return payload.get("result") is True
    if "success" in payload:
        return payload.get("success") is True
    return str(code or "").upper() in ("0", "200", "SUCCESS")


def parse_account_info_payload(payload: Any, *, now_ms: int | None = None) -> dict[str, Any]:
    """Extract normalized JoyAvatar account state from POST /live/api/webLiveMgmt/liveAccount/v1/getAccountInfo."""
    if not isinstance(payload, dict):
        return {"activated": False}
    candidates = [
        payload.get("data") if isinstance(payload.get("data"), dict) else None,
        ((payload.get("data") or {}).get("data") if isinstance(payload.get("data"), dict) and isinstance((payload.get("data") or {}).get("data"), dict) else None),
        payload,
    ]
    node: dict[str, Any] = {}
    for cand in candidates:
        if isinstance(cand, dict) and any(
            k in cand for k in ("versionEndTime", "versionBeginTime", "venderId", "shopId", "accountStatus", "isOpen")
        ):
            node = cand
            break
    if not node:
        return {"activated": False}
    begin_time = node.get("versionBeginTime") or node.get("beginTime") or ""
    end_time = node.get("versionEndTime") or node.get("endTime") or ""
    vender_id = str(node.get("venderId") or node.get("vendorId") or "").strip()
    shop_id = str(node.get("shopId") or "").strip()
    shop_name = str(node.get("shopName") or "").strip()
    ref_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)

    ts_ms = _parse_expiry_timestamp_ms(end_time)
    activated = bool(ts_ms is not None and ts_ms > ref_ms)

    return {
        "activated": activated,
        "venderId": vender_id,
        "shopId": shop_id,
        "shopName": shop_name,
        "versionBeginTime": begin_time,
        "versionEndTime": end_time,
        "tier": str(node.get("level") or node.get("grade") or node.get("versionName") or ""),
    }


def parse_valid_name_payload(payload: Any) -> dict[str, Any]:
    """Parse live/v1/validName response (real API returns boolean data=true/false)."""
    if not isinstance(payload, dict):
        return {"valid": True, "explicitlyRejected": False, "reason": ""}
    code = payload.get("code")
    data = payload.get("data")
    msg = str(payload.get("msg") or payload.get("message") or "").strip()
    if data is False or payload.get("success") is False:
        return {"valid": False, "explicitlyRejected": True, "reason": msg or "validName-returned-false"}
    if isinstance(data, dict) and (data.get("valid") is False or data.get("pass") is False):
        return {"valid": False, "explicitlyRejected": True, "reason": str(data.get("msg") or msg or "validName-invalid")}
    if code is not None and str(code).upper() not in ("0", "200", "SUCCESS"):
        return {"valid": False, "explicitlyRejected": True, "reason": msg or f"code:{code}"}
    return {"valid": bool(data is True or payload.get("success") is True or str(code) in ("0", "200")), "explicitlyRejected": False, "reason": ""}


def parse_check_cover_payload(payload: Any) -> dict[str, Any]:
    """Parse rule/v1/checkCover response (real API returns code=200 & data.hit=false on pass)."""
    if not isinstance(payload, dict):
        return {"passed": False, "explicitlyFailed": False, "reason": ""}
    code = payload.get("code")
    code_ok = code is None or str(code).upper() in ("0", "200", "SUCCESS")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    msg = str(payload.get("msg") or payload.get("message") or data.get("msg") or data.get("reason") or "").strip()
    if "hit" in data:
        if data.get("hit") is True:
            return {"passed": False, "explicitlyFailed": True, "reason": msg or "cover-check-hit-risk"}
        if data.get("hit") is False and code_ok:
            return {"passed": True, "explicitlyFailed": False, "reason": ""}
    if data.get("pass") is False or data.get("passed") is False or data.get("result") is False or payload.get("success") is False:
        return {"passed": False, "explicitlyFailed": True, "reason": msg or "cover-check-rejected"}
    if code_ok and (
        payload.get("success") is True
        or data.get("pass") is True
        or data.get("passed") is True
        or data.get("result") is True
    ):
        return {"passed": True, "explicitlyFailed": False, "reason": ""}
    return {"passed": False, "explicitlyFailed": False, "reason": msg}


def parse_product_list_payload(payload: Any) -> list[dict[str, Any]]:
    """Extract live product candidates from oneClickStart/v1/getProductList (real key: data.chooseProductList)."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        for key in ("chooseProductList", "list", "records", "products", "result", "skuList"):
            val = data.get(key)
            if isinstance(val, list):
                return [r for r in val if isinstance(r, dict)]
    for key in ("chooseProductList", "list", "records", "products", "result"):
        val = payload.get(key)
        if isinstance(val, list):
            return [r for r in val if isinstance(r, dict)]
    return []


def extract_active_lives_from_payload(payload: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse getActiveLiveList (data.result) and queryStatusList (nested oneClickStart) payloads."""
    if not isinstance(payload, dict):
        return [], []
    data = payload.get("data")
    rows: list[Any] = []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        for key in ("result", "list", "records", "activeLives", "rows"):
            val = data.get(key)
            if isinstance(val, list):
                rows = val
                break
        if not rows and any(k in data for k in ("oneClickStart", "liveId", "liveName")):
            rows = [data]
    elif isinstance(payload.get("result"), list):
        rows = payload["result"]

    active: list[dict[str, Any]] = []
    embedded_schedules: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        ocs = raw.get("oneClickStart") if isinstance(raw.get("oneClickStart"), dict) else {}
        live_id = str(raw.get("liveId") or ocs.get("liveId") or raw.get("id") or ocs.get("id") or "").strip()
        room_id = str(raw.get("roomId") or raw.get("frontLiveId") or ocs.get("roomId") or ocs.get("frontLiveId") or "").strip()
        title = str(
            raw.get("title") or raw.get("liveName") or ocs.get("liveName") or ocs.get("title") or ""
        ).strip()
        status = str(
            raw.get("statusName") or raw.get("statusDesc") or ocs.get("statusName") or ocs.get("statusDesc")
            or raw.get("status") or ocs.get("status") or ""
        ).strip()
        start_t = raw.get("liveStartTime") or raw.get("startTime") or raw.get("planStartTime") or ocs.get("liveStartTime") or ocs.get("startTime") or ""
        end_t = raw.get("liveEndTime") or raw.get("endTime") or raw.get("planEndTime") or ocs.get("liveEndTime") or ocs.get("endTime") or ""
        slice_st = raw.get("videoSliceStatus") if raw.get("videoSliceStatus") is not None else ocs.get("videoSliceStatus")
        if live_id or title or status:
            item: dict[str, Any] = {
                "liveId": live_id,
                "roomId": room_id,
                "title": title,
                "status": status,
                "startTime": start_t,
                "endTime": end_t,
            }
            if slice_st is not None:
                item["videoSliceStatus"] = slice_st
            active.append(item)
        sched_list = ocs.get("scheduleList") or raw.get("scheduleList")
        if isinstance(sched_list, list):
            for srow in sched_list:
                if isinstance(srow, dict):
                    embedded_schedules.append({
                        "scheduleId": str(srow.get("scheduleId") or srow.get("id") or ""),
                        "liveId": str(srow.get("liveId") or live_id),
                        "title": str(srow.get("liveName") or srow.get("title") or title),
                        "startTime": srow.get("liveStartTime") or srow.get("startTime") or srow.get("planStartTime") or "",
                        "endTime": srow.get("liveEndTime") or srow.get("endTime") or srow.get("planEndTime") or "",
                        "status": str(srow.get("statusName") or srow.get("statusDesc") or srow.get("status") or ""),
                    })
    return active, embedded_schedules


def extract_schedules_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Parse schedule/v2/processCreate and pageList payloads (mapping liveStartTime/liveEndTime)."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    rows: list[Any] = []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        for key in ("result", "list", "records", "scheduleList", "rows"):
            val = data.get(key)
            if isinstance(val, list):
                rows = val
                break
    elif isinstance(payload.get("result"), list):
        rows = payload["result"]

    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append({
            "scheduleId": str(r.get("scheduleId") or r.get("id") or r.get("taskId") or ""),
            "liveId": str(r.get("liveId") or ""),
            "title": str(r.get("liveName") or r.get("title") or ""),
            "startTime": r.get("liveStartTime") or r.get("startTime") or r.get("planStartTime") or "",
            "endTime": r.get("liveEndTime") or r.get("endTime") or r.get("planEndTime") or "",
            "status": str(r.get("statusName") or r.get("statusDesc") or r.get("status") or ""),
        })
    return out


def assert_zero_yuan_order_amount(payable_text: str) -> dict[str, Any]:
    """Hard ¥0.00 circuit breaker for Service Market checkout (Pitfall 4). Never submit if non-zero or unparseable."""
    raw = str(payable_text or "").strip()
    if not raw:
        raise SafetyError("nonzero-order-amount-circuit-breaker: 结算页应付总额为空，已立即熔断中止提交")
    matches = _MONEY_RE.findall(raw)
    if not matches:
        raise SafetyError(f"nonzero-order-amount-circuit-breaker: 无法解析应付总额「{raw[:40]}」，已立即熔断中止提交")
    # Use the last numeric amount in the payable string (e.g. "应付总额：¥0.00")
    try:
        amount = Decimal(matches[-1])
    except InvalidOperation:
        raise SafetyError(f"nonzero-order-amount-circuit-breaker: 无效金额格式「{raw[:40]}」，已立即熔断中止提交") from None
    if not amount.is_finite() or amount != Decimal("0"):
        raise SafetyError(
            f"nonzero-order-amount-circuit-breaker: 结算页应付总额为 ¥{amount}（非 ¥0.00），已立即熔断中止提交"
        )
    return {"ok": True, "amountCny": "0.00", "verifiedZeroYuan": True}


def verify_activation_authorization(
    *,
    confirm_word: str,
    agree_service_protocol: bool,
    source_ref: str,
) -> dict[str, Any]:
    if str(confirm_word or "").strip() != CONFIRM_ZERO_YUAN_WORD:
        raise SafetyError(f"activation-confirm-required: 须传入 --confirm-zero-yuan-activation {CONFIRM_ZERO_YUAN_WORD}")
    if not agree_service_protocol:
        raise SafetyError("service-protocol-consent-required: 须商家明确书面授权同意《京东官方数字人产品服务协议》")
    note = str(source_ref or "").strip()
    if len(note) < 2:
        raise SafetyError("merchant-source-ref-required: 须记录商家明确授权开通的原话摘要")
    return {"authorized": True, "feeCny": "0.00", "sourceRef": note[:200]}


def verify_create_authorization(
    *,
    confirm_word: str,
    agree_entrust_protocol: bool,
    source_ref: str,
) -> dict[str, Any]:
    if str(confirm_word or "").strip() != CONFIRM_START_LIVE_WORD:
        raise SafetyError(f"create-live-confirm-required: 须传入 --confirm-one-click-live {CONFIRM_START_LIVE_WORD}")
    if not agree_entrust_protocol:
        raise SafetyError("entrust-protocol-consent-required: 须商家明确书面授权同意《京东官方数字人直播一键开播委托协议》")
    note = str(source_ref or "").strip()
    if len(note) < 2:
        raise SafetyError("merchant-source-ref-required: 须记录商家明确授权一键开播的原话摘要")
    return {"authorized": True, "sourceRef": note[:200]}


# ---------------------------------------------------------------------------
# Step 3: Dynamic Title, 1000x1000 Cover Crop & Product Screening / Weighting
# ---------------------------------------------------------------------------
def validate_live_title(title: str) -> str:
    """Validate 5-15 character compliant live room title without forbidden extreme words."""
    clean = re.sub(r"\s+", " ", str(title or "").strip())
    if not (MIN_TITLE_CHARS <= len(clean) <= MAX_TITLE_CHARS):
        raise ValueError(
            f"直播间标题长度须在 {MIN_TITLE_CHARS}–{MAX_TITLE_CHARS} 字之间（当前 {len(clean)} 字：「{clean}」）"
        )
    for bad in _FORBIDDEN_TITLE_WORDS:
        if bad in clean:
            raise ValueError(f"直播间标题含违规极限词「{bad}」，请替换为合规卖点文案")
    return clean


def suggest_dynamic_live_title(
    shop_name: str = "",
    category_hint: str = "",
    season_hint: str = "",
) -> str:
    """Dynamically compose a compliant 5-15 char live title from shop category/season (never hardcoded)."""
    cat = re.sub(r"[\s\-_/]+", "", str(category_hint or "").strip())
    season = re.sub(r"[\s\-_/]+", "", str(season_hint or "").strip())
    shop_short = re.sub(r"(官方|品牌)?(旗舰店|专营店|专卖店|甄选店|优选店|自营|京东)$", "", str(shop_name or "").strip())
    shop_short = re.sub(r"[\s\-_/]+", "", shop_short)

    candidates = []
    if season and cat:
        candidates.append(f"{season}{cat}好物热销专场")
        candidates.append(f"{season}{cat}精选专场")
    if cat and shop_short:
        candidates.append(f"{shop_short}{cat}热销专场")
    if cat:
        candidates.append(f"{cat}热销好物专场")
        candidates.append(f"{cat}精选好物直播间")
    if shop_short:
        candidates.append(f"{shop_short}热销好物专场")
    candidates.append("本店热销好物精选专场")

    for cand in candidates:
        if MIN_TITLE_CHARS <= len(cand) <= MAX_TITLE_CHARS:
            try:
                return validate_live_title(cand)
            except ValueError:
                continue
    trimmed = candidates[0][:MAX_TITLE_CHARS]
    if len(trimmed) < MIN_TITLE_CHARS:
        trimmed = "热销好物精选专场"
    return validate_live_title(trimmed)


def prepare_live_cover_image(
    source_path: str | Path,
    output_path: str | Path,
    *,
    target_size: int = TARGET_COVER_SIDE,
) -> dict[str, Any]:
    """Center-crop source image to 1:1 square (>=800x800, default 1000x1000) RGB JPEG strictly < 2MB."""
    from PIL import Image

    if int(target_size) < MIN_COVER_SIDE:
        raise ValueError(f"直播封面边长不得小于 {MIN_COVER_SIDE}px（收到 {target_size}px）")
    src = Path(source_path)
    if not src.is_file():
        raise SafetyError(f"live-cover-source-not-found:{src}")
    dst = Path(output_path).with_suffix(".jpg")
    dst.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(src) as img:
        img.load()
        w, h = img.size
        if w <= 0 or h <= 0:
            raise ValueError("封面源图尺寸无效")
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        cropped = img.crop((left, top, left + side, top + side))
        if cropped.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", cropped.size, (255, 255, 255))
            rgba = cropped.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            rgb = bg
        else:
            rgb = cropped.convert("RGB")
        resized = rgb.resize((int(target_size), int(target_size)), Image.Resampling.LANCZOS)

        for quality in (94, 90, 86, 82, 76, 70):
            buf = io.BytesIO()
            resized.save(buf, format="JPEG", quality=quality, optimize=True)
            raw = buf.getvalue()
            if len(raw) < SAFE_COVER_BYTES:
                dst.write_bytes(raw)
                return {
                    "ok": True,
                    "path": str(dst),
                    "width": int(target_size),
                    "height": int(target_size),
                    "byteSize": len(raw),
                    "format": "JPEG",
                    "jpegQuality": quality,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "sourceSize": [w, h],
                }
    raise ValueError("直播封面压缩后仍超过 2MB 上限，请更换源图")


def screen_and_weight_live_products(
    products: list[dict[str, Any]],
    *,
    hero_sku_ids: list[str] | None = None,
    hero_count: int = DEFAULT_HERO_COUNT,
    extra_exclude_keywords: list[str] | None = None,
) -> dict[str, Any]:
    """Filter out non-main-sales trap listings (补差价/补邮费/定金/专拍/赠品等) and weight top 3-5 hero SKUs."""
    keywords = tuple(TRAP_PRODUCT_KEYWORDS) + tuple(
        str(k).strip() for k in (extra_exclude_keywords or []) if str(k).strip()
    )
    explicit_heroes = [str(s).strip() for s in (hero_sku_ids or []) if str(s).strip()]
    explicit_hero_set = set(explicit_heroes)
    max_heroes = max(1, min(int(hero_count or DEFAULT_HERO_COUNT), 10))

    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    seen: set[str] = set()

    for idx, raw in enumerate(products or []):
        if not isinstance(raw, dict):
            continue
        sku_id = str(raw.get("skuId") or raw.get("wareId") or raw.get("id") or "").strip()
        if not sku_id or sku_id in seen:
            continue
        seen.add(sku_id)
        title = str(raw.get("title") or raw.get("skuName") or raw.get("wareName") or raw.get("name") or "").strip()
        matched_kw = next((kw for kw in keywords if kw and kw in title), None)
        if matched_kw:
            excluded.append({"skuId": sku_id, "title": title, "reason": f"trap-keyword:{matched_kw}"})
            continue
        stock = raw.get("stockNum")
        if stock is None:
            stock = raw.get("stock")
        if stock is not None:
            try:
                if int(stock) <= 0:
                    excluded.append({"skuId": sku_id, "title": title, "reason": "out-of-stock"})
                    continue
            except (TypeError, ValueError):
                pass
        sales_val = 0.0
        for key in ("sales", "saleCount", "orderCount", "sales30d", "hotScore", "weight"):
            if raw.get(key) is not None:
                try:
                    sales_val = float(raw[key])
                    break
                except (TypeError, ValueError):
                    pass
        eligible.append({
            "skuId": sku_id,
            "title": title,
            "price": str(raw.get("price") or raw.get("jdPrice") or ""),
            "salesScore": sales_val,
            "originalIndex": idx,
        })

    # Choose 3-5 hero SKUs: merchant explicit overrides first, then top by salesScore / original order
    eligible_ids = {item["skuId"] for item in eligible}
    chosen_heroes = [sid for sid in explicit_heroes if sid in eligible_ids][:max_heroes]
    if len(chosen_heroes) < min(max_heroes, len(eligible)):
        ranked = sorted(
            [it for it in eligible if it["skuId"] not in chosen_heroes],
            key=lambda x: (-x["salesScore"], x["originalIndex"]),
        )
        for it in ranked:
            if len(chosen_heroes) >= min(max_heroes, len(eligible)):
                break
            chosen_heroes.append(it["skuId"])

    hero_set = set(chosen_heroes)
    weighted_products = []
    for it in eligible:
        mode = "multiple" if it["skuId"] in hero_set else "once"
        weighted_products.append({
            "skuId": it["skuId"],
            "title": it["title"],
            "price": it["price"],
            "explainMode": mode,
            "explainLabel": "单轮讲解多次" if mode == "multiple" else "单轮讲解一次",
        })

    count = len(weighted_products)
    return {
        "eligibleCount": count,
        "excludedCount": len(excluded),
        "sopRangeOk": SOP_MIN_PRODUCTS <= count <= SOP_MAX_PRODUCTS,
        "sopHint": (
            f"当前有效挂袋商品 {count} 款（官方 150–500 款 SOP 达标）"
            if SOP_MIN_PRODUCTS <= count <= SOP_MAX_PRODUCTS
            else f"当前有效挂袋商品 {count} 款（官方 SOP 建议 150–500 款，可按本店实际在售规模执行）"
        ),
        "heroSkuIds": chosen_heroes,
        "singleExplainSkuIds": [p["skuId"] for p in weighted_products if p["explainMode"] == "once"],
        "products": weighted_products,
        "excluded": excluded,
    }


# ---------------------------------------------------------------------------
# Unknown-Outcome Deduplication & 4-Way Verification Evaluator
# ---------------------------------------------------------------------------
def check_create_intent_guard(run_dir: Path, *, allow_retry_after_verify: bool = False) -> dict[str, Any] | None:
    """Prevent blind duplicate one-click live creation when prior submission status is submitting/unknown."""
    intent_path = Path(run_dir) / "create-intent.json"
    if not intent_path.is_file():
        return None
    prev = read_json(intent_path, {})
    if not isinstance(prev, dict):
        return None
    status = str(prev.get("status") or "")
    if status in ("submitting", "unknown") and not allow_retry_after_verify:
        raise SafetyError(
            "digital-live-create-outcome-unknown: 上一次一键创建提交尚未确认结果，禁止盲目重复创建；"
            "请先执行 digital-live verify 回查「直播管理」与「预约记录」确认原单是否已生效。"
        )
    if status == "reconciled-present" and not allow_retry_after_verify:
        raise SafetyError(
            "digital-live-create-already-reconciled: 后台回读已确认原一键创建任务存在有效直播或预约记录，"
            "禁止在同任务目录重复提交；如需新建独立任务请先核对直播管理页或使用新任务目录。"
        )
    return prev


def evaluate_four_way_verification(
    *,
    start_receipt: dict[str, Any] | None,
    account_info: dict[str, Any] | None,
    active_lives: list[dict[str, Any]] | None,
    schedule_records: list[dict[str, Any]] | None,
    check_live: bool = False,
) -> dict[str, Any]:
    """Evaluate 4-way verification receipt and keep cloud-rendering status strictly truthful."""
    start = start_receipt if isinstance(start_receipt, dict) else {}
    acct = account_info if isinstance(account_info, dict) else {}
    active = list(active_lives or [])
    schedules = list(schedule_records or [])

    live_id = str(start.get("liveId") or "").strip()
    start_ok = bool(live_id) and str(start.get("status") or "").upper() in ("SUCCESS", "OK", "CREATED", "SUBMITTED")
    account_ok = bool(acct.get("activated")) and bool(acct.get("versionEndTime"))
    active_ok = len(active) > 0
    schedule_ok = len(schedules) > 0

    # Truthful live status: never claim front-end live broadcast unless an active front broadcast room is explicitly verified
    front_live_rooms = [
        item for item in active
        if str(item.get("broadcastStatus") or item.get("status") or "").lower() in ("living", "broadcasting", "on_air", "直播中")
        and str(item.get("roomId") or item.get("frontLiveId") or item.get("liveId") or "").strip()
    ]
    if check_live and front_live_rooms:
        broadcast_phase = "live_confirmed"
        front_live_confirmed = True
        status_note = "已实测核验前台直播间进入「直播中」状态。"
    elif start_ok or active_ok or schedule_ok:
        broadcast_phase = "creating_or_scheduled"
        front_live_confirmed = False
        status_note = (
            "后台已确认创建/预约排期成功，当前处于「创建中 / 预约创建中」（云端数字人渲染约需数十分钟至 1 小时），"
            "尚未代表买家前台已开播；建议首场开播时间后运行 `digital-live verify --check-live` 复验前台直播间 ID 与实播状态。"
        )
    else:
        broadcast_phase = "unverified"
        front_live_confirmed = False
        status_note = "尚未在后台回读到有效直播或预约记录，请先核对直播管理页与账号有效期，勿盲目重提。"

    checks = {
        "startApiSuccess": start_ok,
        "accountValidityActive": account_ok,
        "activeLiveCardPresent": active_ok,
        "scheduleRecordsPresent": schedule_ok,
    }
    return {
        "ok": account_ok and (start_ok or active_ok or schedule_ok),
        "allFourVerified": all(checks.values()),
        "checks": checks,
        "liveId": live_id or (str(active[0].get("liveId") or "") if active else ""),
        "broadcastPhase": broadcast_phase,
        "frontLiveConfirmed": front_live_confirmed,
        "statusNote": status_note,
        "accountInfo": acct,
        "activeLiveCount": len(active),
        "activeLives": active,
        "scheduleCount": len(schedules),
        "schedules": schedules,
    }


# ---------------------------------------------------------------------------
# CLI Registration & Subcommand Dispatch
# ---------------------------------------------------------------------------
def _validate_run_dir(path: Path) -> Path:
    resolved = Path(path).absolute()
    if any(is_linked(p) for p in (resolved, *resolved.parents)):
        raise SafetyError("linked-digital-live-run-dir")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved.resolve()


def _resolve_contact_phone(args) -> str:
    """Read contact phone from env var, file, or argument strictly in memory."""
    raw = ""
    env_name = getattr(args, "contact_phone_env", None)
    if env_name:
        raw = os.environ.get(str(env_name), "")
    elif getattr(args, "contact_phone_file", None):
        raw = Path(args.contact_phone_file).read_text(encoding="utf-8").strip()
    elif getattr(args, "contact_phone", None):
        raw = str(args.contact_phone)
    return validate_contact_phone(raw)


def register(sub) -> None:
    p = sub.add_parser(
        "digital-live",
        help="京东官方数字人（JoyAvatar）0 元开通与一键 7×24 自动开播闭环（无头零抢占）",
        allow_abbrev=False,
    )
    ds = p.add_subparsers(dest="digital_live_action", required=True)

    ds.add_parser("pitfalls", help="输出数字人直播 5 步标准工作流与 7 项已验证 DOM/接口防坑清单")

    chk = ds.add_parser("check", help="步骤1：无头只读体检直播权限、JoyAvatar 开通状态/有效期并核对店铺身份")
    chk.add_argument("--run-dir", type=Path, required=True)
    chk.add_argument("--profile-dir", type=Path, required=True, help="已核验本店专用 Chrome Profile 目录")
    chk.add_argument("--vender-id", help="期望核对的数字 venderId（防串号）")
    chk.add_argument("--shop-id", help="期望核对的数字 shopId（防串号）")
    chk.add_argument("--shop-name", default="")

    act = ds.add_parser("activate", help="步骤2：0 元免费开通数字人权益（直达优先 + 服务市场 ¥0.00 熔断兜底）")
    act.add_argument("--run-dir", type=Path, required=True)
    act.add_argument("--profile-dir", type=Path, required=True)
    act.add_argument("--contact-name", required=True, help="联系人姓名（仅内存填写）")
    act.add_argument("--contact-phone", help="联系手机号（建议优先用 --contact-phone-env 传入）")
    act.add_argument("--contact-phone-env", help="存放联系手机号的环境变量名（内存中读取，不落盘）")
    act.add_argument("--contact-phone-file", type=Path, help="临时手机号文件（仅内存读取）")
    act.add_argument("--vender-id")
    act.add_argument("--shop-id")
    act.add_argument("--confirm-zero-yuan-activation", required=True, help=f"须传入 {CONFIRM_ZERO_YUAN_WORD}")
    act.add_argument("--agree-service-protocol", action="store_true", help="商家明确同意《京东官方数字人产品服务协议》")
    act.add_argument("--source-ref", required=True, help="商家明确书面授权开通的原话摘要")
    act.add_argument("--fallback-market-only", action="store_true", help="仅走服务市场 FW_GOODS-1914003 0 元兜底链路")

    prep = ds.add_parser("prepare", help="步骤3：生成/校验 5–15 字合规标题、1000×1000 <2MB 封面与选品排雷加权")
    prep.add_argument("--run-dir", type=Path, required=True)
    prep.add_argument("--input", type=Path, required=True, help="UTF-8 JSON：店铺/类目信息、封面源图、候选商品与可选覆盖")

    crt = ds.add_parser("create", help="步骤4：在 /ailive/ 子 iframe 自动配置并一键创建 4 场连续 7×24 数字人直播")
    crt.add_argument("--run-dir", type=Path, required=True)
    crt.add_argument("--profile-dir", type=Path, required=True)
    crt.add_argument("--spec", type=Path, required=True, help="UTF-8 JSON：标题、封面路径、选品加权、模板与多场排期配置")
    crt.add_argument("--vender-id")
    crt.add_argument("--shop-id")
    crt.add_argument("--confirm-one-click-live", required=True, help=f"须传入 {CONFIRM_START_LIVE_WORD}")
    crt.add_argument("--agree-entrust-protocol", action="store_true", help="商家明确同意《京东官方数字人直播一键开播委托协议》")
    crt.add_argument("--source-ref", required=True, help="商家明确书面授权一键开播的原话摘要")
    crt.add_argument("--retry-after-verify", action="store_true", help="已回查后台确认无原单后显式允许重新提交")

    ver = ds.add_parser("verify", help="步骤5：四重回读验收（start/getAccountInfo/活跃直播/预约记录，支持 --check-live）")
    ver.add_argument("--run-dir", type=Path, required=True)
    ver.add_argument("--profile-dir", type=Path, required=True)
    ver.add_argument("--vender-id")
    ver.add_argument("--shop-id")
    ver.add_argument("--check-live", action="store_true", help="复验首场开播后的前台直播间 ID 与实播状态")

    st = ds.add_parser("status", help="查看当前数字人直播任务目录的阶段回执与状态")
    st.add_argument("--run-dir", type=Path, required=True)


def handle(args, state: Path | None = None) -> int:
    action = args.digital_live_action
    if action == "pitfalls":
        print(json.dumps({
            "steps": WORKFLOW_STEPS,
            "pitfalls": PITFALL_REGISTRY,
            "count": len(PITFALL_REGISTRY),
            "tierRules2027Q1": TIER_2027Q1_RULES_SUMMARY,
        }, ensure_ascii=False))
        return 0

    run_dir = _validate_run_dir(args.run_dir)
    if action == "status":
        summary = {
            "runDir": str(run_dir),
            "checkReceipt": read_json(run_dir / "check-receipt.json"),
            "activateReceipt": read_json(run_dir / "activate-receipt.json"),
            "prepareReceipt": read_json(run_dir / "prepare-receipt.json"),
            "createIntent": read_json(run_dir / "create-intent.json"),
            "createReceipt": read_json(run_dir / "create-receipt.json"),
            "verifyReceipt": read_json(run_dir / "verify-receipt.json"),
        }
        print(json.dumps(redact_digital_live_receipt(summary), ensure_ascii=False))
        return 0

    if action == "prepare":
        try:
            payload = read_json(args.input)
            if not isinstance(payload, dict):
                raise SafetyError("invalid-digital-live-prepare-input")
            shop = payload.get("shop") or {}
            raw_title = str(payload.get("title") or "").strip()
            title = validate_live_title(raw_title) if raw_title else suggest_dynamic_live_title(
                shop_name=str(shop.get("shopName") or ""),
                category_hint=str(payload.get("categoryHint") or ""),
                season_hint=str(payload.get("seasonHint") or ""),
            )
            cover_receipt = None
            if payload.get("coverSource"):
                cover_receipt = prepare_live_cover_image(
                    payload["coverSource"],
                    run_dir / "cover" / "live-cover-1000x1000.jpg",
                    target_size=int(payload.get("coverSize") or TARGET_COVER_SIDE),
                )
            products_receipt = screen_and_weight_live_products(
                payload.get("products") or [],
                hero_sku_ids=payload.get("heroSkuIds"),
                hero_count=int(payload.get("heroCount") or DEFAULT_HERO_COUNT),
                extra_exclude_keywords=payload.get("excludeKeywords"),
            )
        except ValueError as exc:
            raise SafetyError(str(exc)) from None
        out = redact_digital_live_receipt({
            "ok": True,
            "title": title,
            "cover": cover_receipt,
            "productPlan": products_receipt,
            "sliceServiceEnabled": True,
            "videoSliceStatus": 1,
            "autoMultiLive": {
                "enabled": True,
                "sessionCount": int(payload.get("sessionCount") or DEFAULT_MULTI_LIVE_COUNT),
                "continuous7x24": True,
                "textAndVoiceInteraction": True,
                "llmAutoReply": True,
            },
            "templatePreference": {
                "index": payload.get("templateIndex"),
                "name": str(payload.get("templateName") or ""),
                "editOverlayText": bool(payload.get("editOverlayText", False)),
                "overlayText": str(payload.get("overlayText") or ""),
            },
        })
        atomic_json(run_dir / "prepare-receipt.json", out)
        print(json.dumps(out, ensure_ascii=False))
        return 0

    if action == "check":
        from .digital_live_dom import run_headless_check

        receipt = run_headless_check(
            run_dir=run_dir,
            profile_dir=args.profile_dir,
            expected_vender_id=args.vender_id,
            expected_shop_id=args.shop_id,
            shop_name=args.shop_name,
        )
        safe_receipt = redact_digital_live_receipt(receipt)
        atomic_json(run_dir / "check-receipt.json", safe_receipt)
        print(json.dumps(safe_receipt, ensure_ascii=False))
        return 0 if safe_receipt.get("ok") else 2

    if action == "activate":
        auth = verify_activation_authorization(
            confirm_word=args.confirm_zero_yuan_activation,
            agree_service_protocol=bool(args.agree_service_protocol),
            source_ref=args.source_ref,
        )
        try:
            phone = _resolve_contact_phone(args)
            contact_name = str(args.contact_name or "").strip()
            if not contact_name:
                raise ValueError("联系人姓名不能为空")
        except ValueError as exc:
            raise SafetyError(str(exc)) from None
        from .digital_live_dom import run_headless_activate

        receipt = run_headless_activate(
            run_dir=run_dir,
            profile_dir=args.profile_dir,
            contact_phone=phone,
            contact_name=contact_name,
            expected_vender_id=args.vender_id,
            expected_shop_id=args.shop_id,
            fallback_market_only=bool(args.fallback_market_only),
            auth_ref=auth["sourceRef"],
        )
        safe_receipt = redact_digital_live_receipt(receipt)
        atomic_json(run_dir / "activate-receipt.json", safe_receipt)
        print(json.dumps(safe_receipt, ensure_ascii=False))
        return 0 if safe_receipt.get("ok") else 2

    if action == "create":
        auth = verify_create_authorization(
            confirm_word=args.confirm_one_click_live,
            agree_entrust_protocol=bool(args.agree_entrust_protocol),
            source_ref=args.source_ref,
        )
        check_create_intent_guard(run_dir, allow_retry_after_verify=bool(args.retry_after_verify))
        spec = read_json(args.spec)
        if not isinstance(spec, dict):
            raise SafetyError("invalid-digital-live-create-spec")
        try:
            validate_live_title(str(spec.get("title") or ""))
        except ValueError as exc:
            raise SafetyError(str(exc)) from None
        from .digital_live_dom import run_headless_create

        receipt = run_headless_create(
            run_dir=run_dir,
            profile_dir=args.profile_dir,
            spec=spec,
            expected_vender_id=args.vender_id,
            expected_shop_id=args.shop_id,
            auth_ref=auth["sourceRef"],
        )
        safe_receipt = redact_digital_live_receipt(receipt)
        atomic_json(run_dir / "create-receipt.json", safe_receipt)
        print(json.dumps(safe_receipt, ensure_ascii=False))
        return 0 if safe_receipt.get("ok") else 2

    if action == "verify":
        from .digital_live_dom import run_headless_verify

        receipt = run_headless_verify(
            run_dir=run_dir,
            profile_dir=args.profile_dir,
            expected_vender_id=args.vender_id,
            expected_shop_id=args.shop_id,
            check_live=bool(args.check_live),
        )
        safe_receipt = redact_digital_live_receipt(receipt)
        atomic_json(run_dir / "verify-receipt.json", safe_receipt)
        print(json.dumps(safe_receipt, ensure_ascii=False))
        return 0 if safe_receipt.get("ok") else 2

    raise SafetyError(f"unknown-digital-live-action:{action}")
