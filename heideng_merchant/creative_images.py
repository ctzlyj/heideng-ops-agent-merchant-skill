"""Bind commercial image work to the host's design and the original source bytes."""
from hashlib import sha256
import json
from pathlib import Path

from .image_budget import reserve_request, validate_approval
from .image_models import MODELS, DEFAULT_MODELS, image_quote, model_scope
from .safety import atomic_json


def host_prompt(prompts, image_id):
    entry = prompts.get(image_id) if isinstance(prompts, dict) else None
    if isinstance(entry, dict):
        prompt = entry.get('prompt')
    else:
        prompt = entry
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(f'宿主须根据真实商品与本次目标设计图片 {image_id} 的完整提示词')
    return prompt.strip()


def quoted_scope(directory, context, sizes, models=DEFAULT_MODELS):
    """Freeze model pool and dimensions; recognize an existing pre-pool 2.5 quote."""
    values = tuple(models)
    if not values or len(values) != len(set(values)) or not set(values).issubset(MODELS):
        raise ValueError('图像模型超出已配置的 LTS4AI 范围')
    from .image_models import canvas_sizes
    legacy = {**context, 'model':'gpt-image-2.5'}
    if directory is not None and (values==DEFAULT_MODELS or 'gpt-image-2.5' in values):
        path = Path(directory) / 'image-quote.json'
        if path.is_file():
            old = json.loads(path.read_text(encoding='utf-8-sig'))
            if old.get('scope') == legacy and all(
                not row.get('size') or row['size'] == sizes.get(key)
                for key, row in old.get('designs', {}).items()
            ):
                return dict(legacy,imageSizes=canvas_sizes(sizes,legacy)), ('gpt-image-2.5',)
    frozen={**context,**model_scope(values)}
    return dict(frozen,imageSizes=canvas_sizes(sizes,frozen)),values


class CreativeOrder:
    """Write the exact quote even if approval is still pending. Cached work costs zero."""

    def __init__(self, directory, context, designs, pending, approval_file, *, reused=None, models=DEFAULT_MODELS,
                 preserve_quote=False):
        self.directory = Path(directory)
        self.units = sorted(designs)
        sources = {key: row['sourceSha256'] for key, row in designs.items()}
        digest = sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
        context = {**context, 'sourceSetSha256': digest}
        sizes = {key:row.get('size') or '1024x1024' for key,row in designs.items()}
        self.scope, self.models = quoted_scope(self.directory, context, sizes, models)
        sizes=self.scope['imageSizes']
        for key,row in designs.items():
            if row.get('size'):row['size']=sizes[key]
        self.quote = {
            'scope': self.scope, 'units': self.units, 'pendingUnits': sorted(pending), 'canSelectUnits': True,
            'newImageCount': len(pending), 'suggestedMaxRequests': len(pending),
            'actualAmount': None, 'designs': designs, 'reusedSources': reused or {},
            **image_quote({key:sizes[key] for key in pending},self.scope),
        }
        self.preserve_quote = preserve_quote
        if preserve_quote:
            path = self.directory / 'image-quote.json'
            original = json.loads(path.read_bytes()) if path.is_file() else {}
            if (original.get('scope') != self.scope or original.get('designs') != designs
                    or set(original.get('units') or []) != set(self.units)):
                raise ValueError('指定图位须沿用原批次的报价、原图与设计')
        else:
            atomic_json(self.directory / 'image-quote.json', self.quote)
        from .commercial_tasks import register
        register('creative', self.directory, context.get('shop') or {}, context.get('kind'))
        self.approval_file = Path(approval_file) if approval_file else self.directory / 'fee-approval.json'

    def check(self):
        if not self.approval_file.is_file():
            raise ValueError('生图报价已保存到 image-quote.json，取得本次费用批准后传入 --fee-approval-file')
        self.approval = json.loads(self.approval_file.read_text(encoding='utf-8-sig'))
        units = self.approval.get('units')
        if not isinstance(units, list) or not set(units).issubset(self.units):
            raise ValueError('批准的图位不属于本任务')
        validate_approval(self.approval, scope=self.scope, units=units)
        self.selected = [key for key in self.quote['pendingUnits'] if key in units]
        self.deferred = [key for key in self.quote['pendingUnits'] if key not in units]
        if self.approval['maxRequests'] < len(self.selected):
            raise ValueError('计划新增图片数超过批准请求数，请缩小范围并核对报价')
        from .media_catalog import fmt, money
        costs=self.quote.get('unitAmountsCny') or {}
        def amount(items):
            return fmt(sum(money(costs[u]) for u in items)) if all(u in costs for u in items) else None
        self.quote.update(selectedUnits=self.selected, deferredUnits=self.deferred,
                          selectedAmountCny=amount(self.selected),deferredAmountCny=amount(self.deferred))
        if not self.preserve_quote:
            atomic_json(self.directory / 'image-quote.json', self.quote)

    def reserve(self, key, *, retry_of=None, operation=None):
        return reserve_request(self.directory, self.approval, scope=self.scope, units=self.approval['units'],
                               request_id=key, retry_of=retry_of, operation=operation)

    def remaining_attempts(self):
        from .fee_consent import verified_receipt
        recorded = json.loads(verified_receipt(self.approval).read_bytes())
        return max(0, self.approval['maxRequests'] - len(recorded['attempts']))
