#!/usr/bin/env python3
"""Portable LTS4AI image-model client."""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import getpass
import hashlib
import http.client
import io
import json
import math
import os
import re
import socket
import ssl
import threading
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


DEFAULT_BASE_URL = "https://api.lts4ai.com/v1"
from .image_models import DEFAULT_MODEL
from . import image_presets
MODEL_GUIDE = [
    {"id":DEFAULT_MODEL,"label":"gpt-image-2.6（默认）","description":"Images API，生图和参考图编辑按实时人民币价格核算。"},
    {"id":"gpt-image-2.5","label":"gpt-image-2.5","description":"仅限明确指定或原任务。"},
]
MIN_CANVAS_PIXELS = 655_360
MAX_CANVAS_PIXELS = 8_294_400
MAX_CANVAS_SIDE = 3840
UNKNOWN_RESULT = "Result unknown; check task/billing status before resubmitting to avoid duplicate charges."
MAX_REFERENCE_IMAGES = 12
MAX_REFERENCE_BYTES = 15 * 1024 * 1024
SAVED_CREDENTIAL_RELATIVE_PATH = Path("JoyCode") / "credentials" / "sufy-image2.dpapi"

SUPPORTED_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

# Only the ordinary 2.6 release accepts the verified exceptions to custom canvas limits.
def _fixed(width, height, presets):
    if width<=0 or height<=0:raise SkillError('Invalid reference dimensions.')
    for name in presets:
        a,b=map(int,name.split(':'))
        if width*b==height*a:return name
    return None


class SkillError(RuntimeError):
    """A safe, user-facing skill error."""


class ImageValidationFailure(SkillError):
    """Local check with a fixed code and numeric evidence; never copy response text."""

    def __init__(self, code, **facts):
        message=code
        if code=='image_dimensions_mismatch':
            message=f"原图尺寸不符，目标 {facts['expectedSize']}，实测 {facts['observedSize']}。禁止放大或自动重发。"
        super().__init__(message)
        self.validation = {'code':code, **facts}


class TransportFailure(SkillError):
    """A bounded, public receipt. External response bodies never enter task logs."""

    def __init__(self, category, disposition, receipt, *, safe_retry=False, retry_after=None):
        super().__init__(f'LTS4AI {category}' + (f" (HTTP {receipt['httpStatus']})" if 'httpStatus' in receipt else ''))
        self.category = category
        self.disposition = disposition
        self.receipt = dict(receipt)
        self.safe_retry = safe_retry
        self.retry_after = retry_after


_IMAGE_ERROR_CATEGORIES = {
    'IMAGE_RESPONSE_UNRECOGNIZED': 'invalid-result',
    'IMAGE_RESOLUTION_MISMATCH': 'invalid-result',
    'IMAGE_CONTENT_REJECTED': 'content-rejected',
    'IMAGE_REQUEST_REJECTED': 'invalid-request',
    'IMAGE_AUTH_FAILED': 'authentication',
    'IMAGE_QUOTA_EXHAUSTED': 'quota',
    'IMAGE_MODEL_UNAVAILABLE': 'model-unavailable',
    'IMAGE_RATE_LIMITED': 'rate-limited',
    'IMAGE_UPSTREAM_ERROR': 'upstream',
    'IMAGE_UPSTREAM_RETRY_EXHAUSTED': 'upstream',
    'LTS4AI_IMAGE_OUTCOME_UNKNOWN': 'upstream',
    'INSUFFICIENT_QUOTA': 'quota',
    'INVALID_API_KEY': 'authentication',
    'CONTENT_POLICY_VIOLATION': 'content-rejected',
    'MODEL_NOT_FOUND': 'model-unavailable',
}


@dataclass(frozen=True)
class ReferenceImage:
    path: Path
    mime_type: str
    size: int


@dataclass(frozen=True)
class OutputImage:
    path: Path
    mime_type: str
    size: int


@dataclass(frozen=True)
class ImagePayload:
    data: bytes | None = None
    mime_type: str | None = None
    url: str | None = None


_OPERATION_ERRORS = {
    "operation_not_found", "operation_storage_unavailable", "result_expired", "no_result_retained",
    "producer_outcome_unknown", "result_not_retainable", "result_storage_failed", "result_integrity_failed",
    "result_not_retained",
}
_MAX_RETAINED_RESPONSE = 128 << 20


def validate_image_operation(operation_id: str, size: str, model=DEFAULT_MODEL, *, recovery=False):
    if not isinstance(operation_id, str) or not re.fullmatch(
            r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', operation_id):
        raise SkillError("Image recovery requires the original lowercase operation UUID.")
    if not recovery or not image_presets.recovery_size(size,model):validate_resolution(size,model)
    if size == "auto":
        raise SkillError("A tracked image needs a concrete size for delivery verification.")


def verify_operation_image(raw: bytes, size: str, model=DEFAULT_MODEL):
    from PIL import Image
    if not image_presets.recovery_size(size,model):validate_resolution(size,model)
    if size=='auto':raise SkillError('A concrete size is required for acceptance.')
    dimensions = tuple(map(int, size.split("x")))
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.size != dimensions:
                raise ImageValidationFailure("image_dimensions_mismatch", expectedSize=size,
                                             observedSize=f"{image.width}x{image.height}")
            if getattr(image, "n_frames", 1) != 1:
                raise ImageValidationFailure("image_frame_count_mismatch", expectedFrames=1,
                                             observedFrames=image.n_frames)
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, EOFError, struct.error, Image.DecompressionBombError) as exc:
        raise ImageValidationFailure("image_decode_failed") from exc


def resolve_size(ratio: str, quality: str, first_image: Path | None = None,
                 explicit_resolution: str | None = None, model: str = DEFAULT_MODEL) -> str:
    """Resolve once, before any approval, reservation or request."""
    if explicit_resolution is not None:
        validate_resolution(explicit_resolution,model)
        return explicit_resolution
    quality=quality.upper()
    if quality not in ('1K','2K','4K'):raise SkillError('Quality must be 1K, 2K or 4K.')
    options=image_presets.rules()['presets'] if quality=='4K' and model==image_presets.MODEL else image_presets.bundled()['presets']
    if ratio=='Adaptive':
        if first_image is None:raise SkillError('跟随参考图需要原图，不能猜测比例。')
        try:dimensions=read_image_dimensions(Path(first_image))
        except OSError:dimensions=None
        if not dimensions:raise SkillError('无法核实参考图尺寸，请提供原图或明确像素。')
        ratio=_fixed(*dimensions,options)
        if not ratio:
            return calculate_custom_canvas(*map(str,dimensions),quality,model)['size']
    if ratio not in options:raise SkillError('不支持的固定画幅，请指定像素或提供准确的自定义宽高。')
    if quality=='4K':
        if model==image_presets.MODEL:return options[ratio]
        return calculate_custom_canvas(*ratio.split(':'),quality,model)['size']
    if ratio=='1:1':return '1024x1024'
    if ratio in ('16:9','4:3','3:2'):return '1536x1024'
    if ratio in ('9:16','3:4','2:3','4:5'):return '1024x1536'
    return 'auto'


def validate_resolution(resolution: str, model: str = DEFAULT_MODEL) -> None:
    if resolution=='auto':return
    if not isinstance(resolution,str) or not re.fullmatch(r'[1-9][0-9]{0,3}x[1-9][0-9]{0,3}',resolution):
        raise SkillError('Resolution must look like 1024x1024 or be auto.')
    width,height=map(int,resolution.split('x'))
    if (width%16==height%16==0 and max(width,height)<=MAX_CANVAS_SIDE
        and MIN_CANVAS_PIXELS<=width*height<=MAX_CANVAS_PIXELS and max(width,height)<=min(width,height)*3):
        return
    if model==image_presets.MODEL and resolution in image_presets.rules()['presets'].values():return
    raise SkillError('尺寸超限或未按 16 像素对齐。只有普通 gpt-image-2.6 的官方 4K 预设可突破自定义画布上限。')


def request_size(size,model=DEFAULT_MODEL,*,ratio=None,reference=None):
    """A literal pixel size is never silently replaced by a tier or a reference."""
    if isinstance(size,str) and size.upper() in ('1K','2K','4K'):
        return resolve_size(ratio or '1:1',size,reference,model=model)
    validate_resolution(size,model)
    return size


def _centimeter_integer(value: str) -> int:
    text = unicodedata.normalize("NFKC", value).strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", text):
        raise SkillError("Centimeters must be positive decimals with at most 9 integer and 6 decimal digits.")
    whole, _, fraction = text.partition(".")
    integer = int(whole) * 1_000_000 + int(fraction.ljust(6, "0"))
    if integer <= 0:
        raise SkillError("Centimeters must be greater than zero.")
    return integer


def calculate_custom_canvas(width_cm: str, height_cm: str, quality: str, model=DEFAULT_MODEL) -> dict[str, Any]:
    width_integer = _centimeter_integer(width_cm)
    height_integer = _centimeter_integer(height_cm)
    divisor = math.gcd(width_integer, height_integer)
    numerator, denominator = width_integer // divisor, height_integer // divisor
    if numerator > denominator * 3 or denominator > numerator * 3:
        raise SkillError("Canvas aspect ratio must be between 1:3 and 3:1; it will not be approximated.")
    if quality.upper()=='4K' and model==image_presets.MODEL:
        presets=image_presets.rules()['presets']
        fixed=_fixed(numerator,denominator,presets)
        if fixed:
            size=presets[fixed]
            width,height=map(int,size.split('x'))
            return dict(widthCm=width_cm,heightCm=height_cm,width=width,height=height,
                        size=size,ratio=f'{numerator}:{denominator}')
    unit_width, unit_height = numerator * 16, denominator * 16
    unit_pixels = unit_width * unit_height
    minimum = math.isqrt((MIN_CANVAS_PIXELS - 1) // unit_pixels) + 1
    maximum = min(MAX_CANVAS_SIDE // max(unit_width, unit_height), math.isqrt(MAX_CANVAS_PIXELS // unit_pixels))
    if minimum > maximum:
        raise SkillError("These centimeters cannot map exactly to a supported pixel canvas; adjust width/height.")
    target = {"1K": 1_048_576, "2K": 3_145_728, "4K": MAX_CANVAS_PIXELS}.get(quality.upper())
    if target is None:
        raise SkillError("Quality must be one of 1K, 2K, or 4K.")
    multiplier = max(minimum, min(maximum, math.isqrt(target // unit_pixels)))
    width, height = unit_width * multiplier, unit_height * multiplier
    return {"widthCm": width_cm, "heightCm": height_cm, "width": width, "height": height,
            "size": f"{width}x{height}", "ratio": f"{numerator}:{denominator}"}


def resolve_cli_canvas(arguments: argparse.Namespace, first_image: Path | None = None) -> tuple[str, dict[str, Any] | None]:
    model=getattr(arguments,'model',None) or DEFAULT_MODEL
    if arguments.width_cm is not None or arguments.height_cm is not None:
        if arguments.width_cm is None or arguments.height_cm is None:
            raise SkillError("Provide both --width-cm and --height-cm.")
        if arguments.ratio is not None or arguments.resolution is not None:
            raise SkillError("Centimeter dimensions cannot be combined with --ratio or --resolution.")
        canvas = calculate_custom_canvas(arguments.width_cm, arguments.height_cm, arguments.quality,model)
        return canvas["size"], canvas
    if arguments.ratio is not None and arguments.resolution is not None:
        raise SkillError("Choose --ratio or --resolution, not both.")
    return resolve_size(arguments.ratio or "1:1", arguments.quality, first_image, arguments.resolution,model), None


def build_canvas_prompt(prompt: str, canvas: dict[str, Any] | None) -> str:
    _require_prompt(prompt)
    if canvas is None:
        return prompt
    return (f"{prompt}\n\n画布规格：宽{canvas['widthCm']}厘米、高{canvas['heightCm']}厘米，"
            f"整张图片宽:高={canvas['ratio']}，输出{canvas['width']}×{canvas['height']}像素。"
            "按此画布直接构图，不拉伸、不压扁、不裁切或添加边框凑比例；保留用户全部指定文案，"
            "不把画布尺寸当成商品尺寸或新增画面文案。")


def nearest_ratio(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        raise SkillError("Image dimensions must be positive.")
    value = width / height
    def delta(item):
        a,b=map(int,item.split(':'))
        return abs(a/b-value)
    return min(image_presets.bundled()['presets'],key=delta)


def validate_reference_images(paths: list[Path]) -> list[ReferenceImage]:
    if not paths:
        raise SkillError("At least one reference image is required.")
    if len(paths) > MAX_REFERENCE_IMAGES:
        raise SkillError(f"At most {MAX_REFERENCE_IMAGES} reference images are supported.")

    references: list[ReferenceImage] = []
    total_size = 0
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_file():
            raise SkillError(f"Reference image does not exist: {path}")
        mime_type = SUPPORTED_MIME_TYPES.get(path.suffix.lower())
        if mime_type is None:
            raise SkillError("Only supported JPEG, PNG, GIF, and WebP images may be uploaded.")
        size = path.stat().st_size
        total_size += size
        references.append(ReferenceImage(path=path, mime_type=mime_type, size=size))

    if total_size > MAX_REFERENCE_BYTES:
        raise SkillError("Reference images exceed the 15 MB total input limit.")
    return references


def read_image_dimensions(path: Path) -> tuple[int, int] | None:
    try:
        from PIL import Image
        with Image.open(path) as im:
            w,h=im.size
            return (h,w) if im.getexif().get(274) in (5,6,7,8) else (w,h)
    except (ImportError, OSError, ValueError, SyntaxError):pass
    with path.open('rb') as stream:data=stream.read(65536)
    suffix = path.suffix.lower()
    if suffix == ".png" and len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return struct.unpack(">II", data[16:24])
    if suffix == ".gif" and len(data) >= 10 and data[:6] in {b"GIF87a", b"GIF89a"}:
        return struct.unpack("<HH", data[6:10])
    if suffix in {".jpg", ".jpeg"}:
        return _jpeg_dimensions(data)
    if suffix == ".webp":
        return _webp_dimensions(data)
    return None


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    offset = 2
    while offset + 9 <= len(data):
        if data[offset] != 0xFF:
            offset += 1
            continue
        marker = data[offset + 1]
        offset += 2
        if marker in {0xD8, 0xD9}:
            continue
        if offset + 2 > len(data):
            return None
        segment_length = struct.unpack(">H", data[offset : offset + 2])[0]
        if segment_length < 2 or offset + segment_length > len(data):
            return None
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            height, width = struct.unpack(">HH", data[offset + 3 : offset + 7])
            return width, height
        offset += segment_length
    return None


def _webp_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X":
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return width, height
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    return None


class SfImage2Client:
    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        timeout: float = 600,
        retries: int = 0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        trimmed_key = api_key.strip()
        if not trimmed_key:
            raise SkillError("An LTS4AI API key is required.")
        if timeout <= 0:
            raise SkillError("Timeout must be greater than zero.")
        if retries < 0:
            raise SkillError("Retries cannot be negative.")
        self.api_key = trimmed_key
        self.api_root = normalize_api_root(base_url)
        self.model = model.strip() or DEFAULT_MODEL
        self.timeout = timeout
        self.retries = retries
        self.sleep = sleep
        self._local = threading.local()

    def last_receipt(self):
        return dict(getattr(self._local, 'receipt', {}))

    def _capture_receipt(self, status, headers, error=None):
        record = {'httpStatus':status}
        error = error or {}
        values = {
            'requestId':headers.get('X-Request-Id') or headers.get('X-Oneapi-Request-Id'),
            'upstreamRequestId':error.get('upstream_request_id'),
            'recoveryId':error.get('recovery_id') or error.get('recovery_receipt'),
        }
        for key, value in values.items():
            if (isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value)
                    and self.api_key not in value and not value.lower().startswith(('sk-', 'bearer','api_key'))):
                record[key] = value
        self._local.receipt = record
        return record

    def _operation_timing(self, stage):
        if getattr(self._local, 'operation_started', None) is not None:
            self._local.operation_timing[stage] = round((time.monotonic() - self._local.operation_started) * 1000, 2)
            self._local.receipt['operationTimingMs'] = dict(self._local.operation_timing)

    def generate(
        self,
        prompt: str,
        size: str,
        output_dir: Path,
        stem: str = "generated",
        *, operation_id: str | None = None,
    ) -> OutputImage:
        size=request_size(size,self.model)
        cleaned_prompt = _require_prompt(prompt)
        body = json.dumps(
            {
                "model": self.model,
                "n": 1,
                "prompt": cleaned_prompt,
                "size": size,
                "output_format": "png",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        response_body, content_type = self._request(
            "POST",
            f"{self.api_root}/images/generations",
            body,
            self._image_headers("application/json", operation_id, size),
        )
        return self._save_image_response(response_body, content_type, output_dir, stem, operation_id, size)

    def edit(
        self,
        prompt: str,
        images: list[ReferenceImage],
        size: str,
        output_dir: Path,
        stem: str = "edited",
        *, operation_id: str | None = None,
    ) -> OutputImage:
        size=request_size(size,self.model)
        cleaned_prompt = _require_prompt(prompt)
        if not images:
            raise SkillError("At least one reference image is required for editing.")
        boundary = f"----sufy-image2-{uuid.uuid4().hex}"
        body = build_multipart_body(
            boundary,
            {
                "model": self.model,
                "n": "1",
                "prompt": cleaned_prompt,
                "size": size,
                "output_format": "png",
            },
            images,
        )
        response_body, content_type = self._request(
            "POST",
            f"{self.api_root}/images/edits",
            body,
            self._image_headers(f"multipart/form-data; boundary={boundary}", operation_id, size),
        )
        return self._save_image_response(response_body, content_type, output_dir, stem, operation_id, size)

    def _save_image_response(self, body, content_type, output_dir, stem, operation_id, size):
        if operation_id is not None and self.last_receipt().get("httpStatus") != 200:
            raise SkillError("Tracked operation requires a read-only status lookup.")
        try:
            payload = extract_image_payload(body, content_type)
        except SkillError:
            if operation_id is not None:
                raise ImageValidationFailure("no_usable_image_payload") from None
            raise
        return self._save_payload(payload, Path(output_dir), stem, expected_size=None if size=="auto" else size)

    def _image_headers(self, content_type, operation_id, size):
        headers = {"Content-Type": content_type}
        if operation_id is not None:
            validate_image_operation(operation_id, size, self.model)
            if self.model not in ("gpt-image-2.5", "gpt-image-2.6"):
                raise SkillError("This model does not support tracked image operations.")
            headers["X-LTS4AI-Operation-ID"] = operation_id
        return headers

    def recover_operation(self, operation_id, *, size):
        """Read the original operation and, when available, verify the exact retained Images response."""
        validate_image_operation(operation_id, size, self.model,recovery=True)
        url = f"{self.api_root}/images/operations/{operation_id}"
        receipt = {"operation_id": operation_id, "acceptance": "unknown", "settlement": "unknown",
                   "recovery": "unknown"}
        try:
            body, _ = self._request("GET", url, None, {}, read_limit=65536)
            receipt["httpStatus"] = self.last_receipt().get("httpStatus")
            status = json.loads(body)
            if (receipt["httpStatus"] != 200 or not isinstance(status, dict) or
                    status.get("operation_id") != operation_id or status.get("acceptance") != "accepted" or
                    status.get("recovery") not in ("accepted", "available", "unavailable")):
                raise ImageValidationFailure("invalid_status_fields")
            receipt.update(acceptance="accepted", recovery=status["recovery"])
            request_id = status.get("request_id")
            if (isinstance(request_id,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request_id)
                    and not request_id.lower().startswith(('sk-', 'bearer','api_key')) and self.api_key not in request_id):
                receipt["request_id"] = request_id
            if status.get("client_received") == "unknown":
                receipt["client_received"] = "unknown"
            if status.get("settlement") in ("reserved","dispatching","submitted","uncertain","settled","refunded"):
                receipt["settlement"] = status["settlement"]
            from .media_catalog import settled_cny
            receipt.update(currency='CNY',actualAmount=None)
            try:
                receipt['actualAmount']=settled_cny(status)
            except (ValueError,KeyError,ArithmeticError,RuntimeError,OSError):
                pass  # An unavailable billing rate cannot block recovery of a paid image.
            for name in ("created_at", "expires_at"):
                if type(status.get(name)) is int:
                    receipt[name] = status[name]
            if isinstance(status.get("reason"),str) and status["reason"] in _OPERATION_ERRORS:
                receipt["reason"] = status["reason"]
                receipt["providerReason"] = status["reason"]
            if receipt["recovery"] != "available":
                return receipt, None
            digest, length = status.get("sha256"), status.get("size_bytes")
            if (not isinstance(digest,str) or not re.fullmatch(r'[0-9a-f]{64}', digest)
                    or type(length) is not int or not 0 < length <= _MAX_RETAINED_RESPONSE):
                raise ImageValidationFailure("invalid_result_metadata")
            receipt.update(sha256=digest, size_bytes=length)
            body, _ = self._request("GET", url + "/result", None, {}, read_limit=length)
            receipt["httpStatus"] = self.last_receipt().get("httpStatus")
            if receipt["httpStatus"] == 202:
                receipt["recovery"] = "accepted"
                return receipt, None
            if receipt["httpStatus"] != 200:
                raise ImageValidationFailure("unexpected_result_http_status")
            if len(body) != length:
                raise ImageValidationFailure("response_length_mismatch", expectedBytes=length, observedBytes=len(body))
            actual_digest = hashlib.sha256(body).hexdigest()
            if actual_digest != digest:
                raise ImageValidationFailure("response_sha256_mismatch", observedSha256=actual_digest)
            try:
                document = json.loads(body)
            except (ValueError, UnicodeError, RecursionError):
                raise ImageValidationFailure("invalid_result_json") from None
            images = document.get("data") if isinstance(document,dict) else None
            if (not isinstance(images,list) or len(images) != 1 or not isinstance(images[0],dict)
                    or "url" in images[0] or not isinstance(images[0].get("b64_json"),str)):
                raise ImageValidationFailure("invalid_images_envelope")
            try:
                image_bytes = base64.b64decode(images[0]["b64_json"], validate=True)
            except ValueError:
                raise ImageValidationFailure("invalid_image_base64") from None
            self._accept(image_bytes,size)
            return receipt, image_bytes
        except TransportFailure as exc:
            http_status = exc.receipt.get("httpStatus")
            fallback = {404:'operation_not_found', 410:'result_unavailable',
                        503:'operation_service_unavailable'}.get(http_status, exc.category)
            receipt.update(httpStatus=http_status, recovery="unavailable" if http_status == 410 else "unknown",
                           reason=exc.receipt.get("operationReason", fallback))
            if exc.receipt.get("operationReason"):
                receipt["providerReason"] = exc.receipt["operationReason"]
            for key in ("transportPhase", "transportReason"):
                if key in exc.receipt:
                    receipt[key] = exc.receipt[key]
            if exc.retry_after is not None:
                receipt["retryAfter"] = exc.retry_after
        except (SkillError, ValueError, UnicodeError, RecursionError) as exc:
            receipt.update(httpStatus=self.last_receipt().get("httpStatus"), recovery="unknown",
                           reason="result_integrity_failed" if "sha256" in receipt else "invalid_operation_status")
            receipt["localValidation"] = (exc.validation if isinstance(exc, ImageValidationFailure) else
                                          {"code":"invalid_status_json"})
            if getattr(exc,'original',None):
                receipt.update(originalPath=exc.original,message=str(exc),retryAllowed=False)
        return receipt, None

    def list_models(self) -> list[str]:
        response_body, content_type = self._request(
            "GET",
            f"{self.api_root}/models",
            None,
            {},
        )
        if "json" not in content_type.lower():
            raise SkillError("Model list response was not JSON.")
        try:
            payload = json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SkillError("Model list response was invalid JSON.") from error
        raw_models = payload.get("data", []) if isinstance(payload, dict) else []
        models = []
        for item in raw_models if isinstance(raw_models, list) else []:
            model_id = item.get("id") if isinstance(item, dict) else item
            if isinstance(model_id, str) and model_id.strip():
                models.append(model_id.strip())
        return sorted(set(models), key=str.casefold)

    def _request(
        self,
        method: str,
        url: str,
        body: bytes | None,
        headers: dict[str, str],
        *, read_limit: int | None = None,
    ) -> tuple[bytes, str]:
        self._local.receipt = {}
        tracked = method == 'POST' and 'X-LTS4AI-Operation-ID' in headers
        self._local.operation_started = time.monotonic() if tracked else None
        self._local.operation_timing = {}
        request_headers = {"Authorization": f"Bearer {self.api_key}",
                           "Accept":"application/json, text/event-stream, image/*", **headers}
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
            try:
                with urllib.request.build_opener(_NoRedirect()).open(request, timeout=self.timeout) as response:
                    self._capture_receipt(response.status, response.headers)
                    self._operation_timing('headersAfterMs')
                    data = response.read() if read_limit is None else response.read(read_limit + 1)
                    self._operation_timing('bodyAfterMs')
                    if read_limit is not None and len(data) > read_limit:
                        # The read stops at limit + 1; the actual response could be larger.
                        raise ImageValidationFailure("response_length_exceeded", limitBytes=read_limit,
                                                     observedBytesAtLeast=len(data))
                    return data, response.headers.get("Content-Type", "")
            except urllib.error.HTTPError as error:
                self._operation_timing('headersAfterMs')
                try:
                    body_bytes = error.read(65536)
                    self._operation_timing('bodyAfterMs')
                except (http.client.HTTPException, OSError):
                    body_bytes = b""
                finally:
                    error.close()
                if method == "GET" and attempt < self.retries and (error.code == 429 or error.code >= 500):
                    self.sleep(_retry_delay(attempt))
                    continue
                failure = self._http_error(error.code, body_bytes, error.headers or {})
                if tracked:
                    failure.receipt['operationTimingMs'] = dict(self._local.operation_timing)
                raise failure from None
            except (http.client.HTTPException, OSError) as error:
                reason = getattr(error, 'reason', error)
                receipt = self.last_receipt()
                not_sent = not receipt and isinstance(reason, (socket.gaierror, ConnectionRefusedError))
                receipt['transportPhase'] = 'reading-response-body' if receipt else 'before-response-headers'
                for exc_type, label in ((socket.gaierror,'dns'), (ConnectionRefusedError,'connection-refused'),
                                        (http.client.RemoteDisconnected,'remote-disconnected'),
                                        (TimeoutError,'timeout'), (ConnectionResetError,'connection-reset'),
                                        (ConnectionAbortedError,'connection-aborted'), (ssl.SSLError,'tls'),
                                        (http.client.IncompleteRead,'incomplete-response')):
                    if isinstance(reason, exc_type):
                        receipt['transportReason'] = label
                        break
                else:
                    receipt['transportReason'] = 'other-network-error'
                if tracked:
                    self._operation_timing('interruptedAfterMs')
                    receipt['operationTimingMs'] = dict(self._local.operation_timing)
                raise TransportFailure('transport', 'not-submitted' if not_sent else 'unknown', receipt,
                                       safe_retry=not_sent) from None
        raise SkillError("LTS4AI request failed after retries.")

    def _http_error(self, status, body, headers):
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            payload = {}
        err = payload.get('error') if isinstance(payload, dict) else None
        err = err if isinstance(err,dict) else {}
        receipt = self._capture_receipt(status, headers, err)
        if isinstance(err.get("code"), str) and err["code"] in _OPERATION_ERRORS:
            receipt["operationReason"] = err["code"]
        code = str(err.get('code','')).upper()
        category = _IMAGE_ERROR_CATEGORIES.get(code)
        if category is not None:
            receipt['providerCode'] = code
        if category is None:
            if status == 402 or status == 403 and 'quota' in _provider_error_message(body).lower():
                category = 'quota'
            else:
                category = {400:'invalid-request',401:'authentication',403:'authentication',404:'model-unavailable',
                            413:'invalid-request',415:'invalid-request',422:'invalid-request',429:'rate-limited'}.get(status, 'upstream')
        # A rejection describes delivery, not billing. A router can have submitted to a paid provider before a 4xx.
        terminal = err.get('outcome') == 'rejected' and code in _IMAGE_ERROR_CATEGORIES
        uncertain = ((status >= 500 or status in (408,409)) and not terminal or err.get('outcome') == 'unknown'
                     or code in ('LTS4AI_IMAGE_OUTCOME_UNKNOWN','IMAGE_RESPONSE_UNRECOGNIZED','IMAGE_RESOLUTION_MISMATCH'))
        disposition = 'unknown' if uncertain or status == 429 and err.get('outcome') != 'rejected' else 'rejected'
        # Some responses carry the router's explicit all-attempts-never-submitted receipt.
        # An outer gateway may omit it. HTTP status or lack of an ID alone is insufficient.
        known_unsent = (headers.get('X-Lts4ai-Upstream-Submission') == 'not_submitted'
                        and err.get('outcome') != 'unknown' and code != 'LTS4AI_IMAGE_OUTCOME_UNKNOWN'
                        and not (receipt.get('upstreamRequestId') or receipt.get('recoveryId'))
                        and category != 'invalid-result')
        if known_unsent:
            disposition = 'not-submitted'
        safe_retry = (known_unsent and category in ('rate-limited', 'upstream')
                      and err.get('retryable') is not False)
        # A completed POST is never retried by the HTTP client, including a gateway 429.
        from .image_concurrency import retry_after_seconds
        retry_after = retry_after_seconds(headers.get('Retry-After'))
        return TransportFailure(category, disposition, receipt, safe_retry=safe_retry, retry_after=retry_after)

    def _accept(self,raw,size,output_dir=None):
        try:
            verify_operation_image(raw,size,self.model)
        except ImageValidationFailure as error:
            if error.validation.get('code')=='image_dimensions_mismatch':
                from .state import installed_state
                from .safety import is_linked
                root=getattr(self,'retain_dir',None) or output_dir or installed_state(Path(__file__).resolve().parents[1])
                folder=Path(root).absolute()/'unverified-images'
                try:
                    if any(is_linked(p) for p in (folder,*folder.parents)):raise OSError('unsafe retention directory')
                    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
                    original=folder/(uuid.uuid4().hex+extension_for_mime(detect_image_mime(raw) or 'image/png'))
                    with original.open('xb') as stream:stream.write(raw)
                    error.original=str(original)
                    error.args=(str(error)+' 原件已单独保存至 '+error.original,)
                except OSError:
                    error.args=(str(error)+' 原件保存失败，请保留原单并检查本机存储。',)
                self._local.receipt=dict(self.last_receipt(),localValidation=error.validation,
                                         originalPath=getattr(error,'original',None),retryAllowed=False)
            raise

    def _save_payload(self, payload: ImagePayload, output_dir: Path, stem: str, *, expected_size=None) -> OutputImage:
        if payload.url is not None:
            data, content_type = download_remote_image(payload.url, self.timeout)
            payload = ImagePayload(data=data, mime_type=content_type)
        if payload.data is None:
            raise SkillError("Provider response did not contain image bytes.")
        mime_type = detect_image_mime(payload.data)
        if mime_type is None:
            if expected_size is not None:
                raise ImageValidationFailure("image_decode_failed")
            raise SkillError("Provider response was not a valid image.")
        if expected_size is not None:
            self._accept(payload.data,expected_size,output_dir)
            self._operation_timing('decodedAfterMs')
        extension = extension_for_mime(mime_type)
        output_dir.mkdir(parents=True, exist_ok=True)
        destination = available_output_path(output_dir, sanitize_stem(stem), extension)
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_bytes(payload.data)
        temporary.replace(destination)
        return OutputImage(path=destination.resolve(), mime_type=mime_type, size=len(payload.data))


def normalize_api_root(base_url: str) -> str:
    value = base_url.strip()
    if not value:
        raise SkillError("Base URL is required.")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SkillError("Base URL must be an absolute HTTP or HTTPS URL.")
    path = parsed.path.rstrip("/")
    endpoint_suffixes = (
        "/v1/images/generations",
        "/v1/images/edits",
        "/v1/models",
    )
    for suffix in endpoint_suffixes:
        if path.endswith(suffix):
            path = path[: -len(suffix)] + "/v1"
            break
    if not path.endswith("/v1"):
        path = f"{path}/v1" if path else "/v1"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).rstrip("/")


def build_multipart_body(
    boundary: str,
    fields: dict[str, str],
    images: list[ReferenceImage],
) -> bytes:
    chunks: list[bytes] = []
    boundary_bytes = boundary.encode("ascii")
    for name, value in fields.items():
        chunks.extend(
            [
                b"--" + boundary_bytes + b"\r\n",
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"),
                value.encode("utf-8"),
                b"\r\n",
            ]
        )
    for image in images:
        safe_name = image.path.name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        chunks.extend(
            [
                b"--" + boundary_bytes + b"\r\n",
                (
                    f'Content-Disposition: form-data; name="image"; filename="{safe_name}"\r\n'
                    f"Content-Type: {image.mime_type}\r\n\r\n"
                ).encode("utf-8"),
                image.path.read_bytes(),
                b"\r\n",
            ]
        )
    chunks.append(b"--" + boundary_bytes + b"--\r\n")
    return b"".join(chunks)


def extract_image_payload(response_body: bytes, content_type: str = "") -> ImagePayload:
    if content_type.lower().startswith("image/"):
        return ImagePayload(data=response_body, mime_type=content_type.split(";", 1)[0].strip())
    text = response_body.decode("utf-8", errors="replace").strip()
    payloads: list[Any] = []
    if text:
        try:
            payloads.append(json.loads(text))
        except json.JSONDecodeError:
            for block in re.split(r"\r?\n\r?\n", text):
                data = "\n".join(
                    line.strip()[5:].strip()
                    for line in block.splitlines()
                    if line.strip().startswith("data:")
                ).strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    payloads.append(json.loads(data))
                except json.JSONDecodeError:
                    continue
    for payload in payloads:
        found = _find_image_payload(payload)
        if found is not None:
            return found
    raise SkillError("Provider response did not contain usable image data.")


def _find_image_payload(value: Any) -> ImagePayload | None:
    if isinstance(value, str):
        if value.startswith("data:"):
            match = re.fullmatch(r"data:([^;,]+);base64,(.+)", value, flags=re.DOTALL)
            if match is not None:
                try:
                    return ImagePayload(data=base64.b64decode(match.group(2), validate=True), mime_type=match.group(1))
                except ValueError:
                    return None
        if value.startswith("https://") or value.startswith("http://"):
            return ImagePayload(url=value)
        return None
    if isinstance(value, list):
        for item in value:
            found = _find_image_payload(item)
            if found is not None:
                return found
        return None
    if not isinstance(value, dict):
        return None
    encoded = value.get("b64_json", value.get("b64Json"))
    if isinstance(encoded, str) and encoded.strip():
        try:
            decoded = base64.b64decode(encoded.strip(), validate=True)
        except ValueError:
            decoded = b""
        if decoded:
            mime_type = value.get("mime_type", value.get("mimeType"))
            return ImagePayload(data=decoded, mime_type=mime_type if isinstance(mime_type, str) else None)
    preferred_keys = ("data", "images", "image", "url", "image_url", "choices", "content", "message", "output")
    for key in preferred_keys:
        if key in value:
            found = _find_image_payload(value[key])
            if found is not None:
                return found
    return None


def download_remote_image(url: str, timeout: float) -> tuple[bytes, str]:
    parsed = urllib.parse.urlsplit(url)
    from .external_endpoint import validate_external_endpoint
    # Signed result query parameters are used only for this GET, never logged.
    validate_external_endpoint(urllib.parse.urlunsplit(parsed._replace(query="")))
    request = urllib.request.Request(url, headers={"Accept": "image/*"}, method="GET")
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            data = response.read()
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as error:
        raise SkillError(f"Unable to download provider image: {_safe_network_reason(error)}") from None
    if not data:
        raise SkillError("Provider image URL returned an empty body.")
    return data, content_type or detect_image_mime(data) or "application/octet-stream"


def detect_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def extension_for_mime(mime_type: str) -> str:
    return {
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
    }.get(mime_type.lower(), ".png")


def sanitize_stem(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip(".-")
    return cleaned or "generated"


def available_output_path(output_dir: Path, stem: str, extension: str) -> Path:
    candidate = output_dir / f"{stem}{extension}"
    index = 2
    while candidate.exists():
        candidate = output_dir / f"{stem}-{index}{extension}"
        index += 1
    return candidate


def _require_prompt(prompt: str) -> str:
    cleaned = prompt.strip()
    if not cleaned:
        raise SkillError("Prompt cannot be empty.")
    return cleaned


def _retry_delay(attempt: int) -> float:
    return 1.0 if attempt == 0 else 3.0


def _provider_error_message(body: bytes) -> str:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"][:240]
        if isinstance(payload.get("message"), str):
            return payload["message"][:240]
    return ""


def _safe_network_reason(error: BaseException) -> str:
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, urllib.error.URLError):
        reason = error.reason
        return str(reason)[:160] if reason else "network unavailable"
    return error.__class__.__name__



class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
