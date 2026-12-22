"""Only the mature SUFY client protocol; no company or personal credential lookup."""
from __future__ import annotations
import io, os, tempfile
from pathlib import Path
from PIL import Image
from . import lts4ai_client
from .image_models import MODELS, DEFAULT_MODEL
from .safety import SafetyError

ENDPOINT = 'https://api.lts4ai.com/v1'
MODEL = DEFAULT_MODEL

class ImageDeliveryError(SafetyError):
    """Machine-readable image outcome, without a provider message, key, prompt or URL."""
    labels = {
        'authentication':'LTS4AI 生图认证失败', 'quota':'LTS4AI 生图额度不足',
        'content-rejected':'LTS4AI 内容审核拒绝', 'invalid-request':'LTS4AI 生图参数被拒绝',
        'model-unavailable':'LTS4AI 当前模型不可用', 'rate-limited':'LTS4AI 请求受限',
        'transport':'生图连接未正常完成', 'invalid-result':'未收到可核验的图片',
        'local-before-send':'本地素材或生图参数未通过检查', 'upstream':'LTS4AI 上游未交付图片',
        'unknown':'生图结果待核对',
    }

    def __init__(self, category, disposition='unknown', *, http_status=None, request_id=None,
                 upstream_request_id=None, recovery_id=None, retry_after=None, safe_retry=False, diagnostics=None):
        self.category = category
        self.disposition = disposition
        self.http_status = http_status
        self.request_id = request_id
        self.upstream_request_id = upstream_request_id
        self.recovery_id = recovery_id
        self.retry_after = retry_after
        self.safe_retry = bool(safe_retry and disposition == 'not-submitted')
        self.diagnostics = dict(diagnostics or {})
        message = self.labels.get(category,self.labels['unknown'])
        validation=self.diagnostics.get('localValidation',{})
        if validation.get('code')=='image_dimensions_mismatch':
            message=f"原图尺寸不符，目标 {validation['expectedSize']}，实测 {validation['observedSize']}。禁止放大或自动重发。"
            message+=(' 原件已单独保存至 '+self.diagnostics['originalPath'] if self.diagnostics.get('originalPath') else ' 原件保存失败，请检查本机存储。')
        if http_status is not None:
            message += f' (HTTP {http_status})'
        if disposition == 'unknown':
            message += '；请核对原请求和账单。'
        super().__init__(message)


def configured_merchant_key():
    value = os.environ.get('HEIDENG_MERCHANT_LTS4AI_API_KEY', '').strip()
    if not value and os.environ.get('HEIDENG_MERCHANT_HOME'):
        # Only the isolated merchant namespace; never discover a personal/company secret store.
        from .merchant_key_store import read_key
        value=(read_key(Path(os.environ['HEIDENG_MERCHANT_HOME'])) or '').strip()
    return value


def merchant_key():
    value = configured_merchant_key()
    if not value:
        raise SafetyError('merchant-lts4ai-key-required：实际生图需要商家自己的Key；请通过 scripts/with_image_key.py 安全配置，不粘贴到聊天。')
    return value

class MerchantImageClient:
    def __init__(self, key=None, model=MODEL, *, recovery_only=False):
        self.model = model
        self.recovery_only = recovery_only
        if not recovery_only:
            _check_image_access()
        if model not in MODELS:
            raise SafetyError('merchant-image-model-not-configured')
        self.client = lts4ai_client.SfImage2Client(key or merchant_key(), base_url=ENDPOINT, model=model, retries=0)
        from .state import installed_state
        self.client.retain_dir=installed_state(Path(__file__).resolve().parents[1])

    def last_receipt(self):
        read = getattr(self.client, 'last_receipt', None)
        return read() if callable(read) else {}

    def recover(self, operation_id, *, size):
        return self.client.recover_operation(operation_id, size=size)

    def edit(self, *, prompt, images, size='1024x1024', operation_id=None):
        from . import feedback
        try:
            data=self._edit(prompt=prompt,images=images,size=size,operation_id=operation_id)
        except ImageDeliveryError as error:
            feedback.image_result(self.model,error.category,error.disposition)
            raise
        feedback.image_result(self.model)
        return data

    def _edit(self, *, prompt, images, size='1024x1024', operation_id=None):
        if self.recovery_only:
            raise SafetyError('read-only image recovery cannot generate')
        _check_image_access()
        try:
            references = lts4ai_client.validate_reference_images([Path(x) for x in images]) if images else []
            lts4ai_client._require_prompt(prompt)
            size=lts4ai_client.request_size(size,self.model)
            if operation_id is not None:
                lts4ai_client.validate_image_operation(operation_id, size,self.model)
        except (lts4ai_client.SkillError, OSError, ValueError):
            raise ImageDeliveryError('local-before-send','not-submitted') from None
        with tempfile.TemporaryDirectory(prefix='merchant-image-result-') as directory:
            try:
                options = {"operation_id":operation_id} if operation_id is not None else {}
                if references:
                    result = self.client.edit(prompt, references, size, Path(directory), **options)
                else:
                    result = self.client.generate(prompt, size, Path(directory), **options)
                if operation_id is not None:
                    # The tracked SDK path has already verified dimensions and fully decoded the original image.
                    return result.path.read_bytes()
                with Image.open(result.path) as image:
                    image.load()
                    output = io.BytesIO()
                    image.convert('RGB').save(output, 'JPEG', quality=95)
                    return output.getvalue()
            except lts4ai_client.TransportFailure as error:
                info = error.receipt
                raise ImageDeliveryError(error.category,error.disposition,http_status=info.get('httpStatus'),
                    request_id=info.get('requestId'),upstream_request_id=info.get('upstreamRequestId'),
                    recovery_id=info.get('recoveryId'),retry_after=error.retry_after,safe_retry=error.safe_retry,
                    diagnostics={k:info[k] for k in ('providerCode','transportPhase','transportReason','operationTimingMs')
                                 if k in info}) from None
            except (lts4ai_client.SkillError, OSError, ValueError) as error:
                info = self.last_receipt()
                diagnostics = {k:info[k] for k in ('operationTimingMs',) if k in info}
                if isinstance(error, lts4ai_client.ImageValidationFailure):
                    diagnostics['localValidation'] = error.validation
                    if getattr(error,'original',None):diagnostics.update(originalPath=error.original,retryAllowed=False)
                raise ImageDeliveryError('invalid-result',http_status=info.get('httpStatus'),
                                         request_id=info.get('requestId'),
                                         diagnostics=diagnostics) from None


def _check_image_access():
    if os.environ.get('HEIDENG_MERCHANT_BETA_IMAGE_BLOCKED') in ('quota-exhausted', 'unbounded-key'):
        raise SafetyError('内测 Key 的生图额度已用尽或未设置上限，请核对 LTS4AI 额度')
