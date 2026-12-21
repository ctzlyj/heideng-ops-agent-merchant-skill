"""CNY-only image plans. Keep the exact model and price evidence in each grant."""
import re
from decimal import Decimal
from .media_catalog import fmt, money

DEFAULT_MODEL = 'gpt-image-2.6'
DEFAULT_MODELS = (DEFAULT_MODEL,)
MODELS = (DEFAULT_MODEL, 'gpt-image-2.5')


def _allowed(models):
    if isinstance(models, str):
        models = (models,)
    models = tuple(models)
    if not models or len(set(models)) != len(models) or any(m not in MODELS for m in models):
        raise ValueError('LTS4AI 生图模型未配置')
    return models


def model_for(index, models=DEFAULT_MODELS):
    models = _allowed(models)
    return models[index % len(models)]


def model_scope(models=DEFAULT_MODELS):
    models = _allowed(models)
    return {'models':list(models)} if len(models) > 1 else {'model':models[0]}


def resolution_tier(size):
    """Use LTS4AI's requested pixel-area tiers (including non-square retail images)."""
    size = str(size).strip().lower()
    if size in ('1k','2k','4k'):
        return size.upper()
    if size == 'auto':
        return '1K'
    if not re.fullmatch(r'[1-9][0-9]{1,4}x[1-9][0-9]{1,4}', size):
        raise ValueError('无法核对生图尺寸对应的人民币价格档位')
    w, h = map(int,size.split('x'))
    pixels = w*h
    return '4K' if pixels > 4_700_000 else '2K' if pixels > 2_000_000 else '1K'


def totals(costs,units,limit):
    if (not units or type(limit)!=int or limit<len(units) or len(set(units))!=len(units)
            or not set(units)<=set(costs)):
        raise ValueError('待生成图位与请求上限不符')
    amounts=[money(costs[k]) for k in units]
    total=sum(amounts,Decimal(0))
    return fmt(total),fmt(total+(limit-len(units))*max(amounts))


def rates_for(scope,book):
    names=_allowed(scope.get('models') or scope.get('model') or DEFAULT_MODEL)
    if not all(n in book for n in names):
        raise ValueError('当前账号或公开目录没有所选生图模型，未切换模型')
    if any(book[n]!=book[names[0]] for n in names):
        raise ValueError('不同型号价格有差异，须按单一型号分别报价')
    return book[names[0]]


def canvas_sizes(unit_sizes,scope=None):
    from .lts4ai_client import request_size,SkillError
    scope=scope or {}
    names=_allowed(scope.get('models') or scope.get('model') or DEFAULT_MODEL)
    values={}
    for unit,size in unit_sizes.items():
        assignments=scope.get('modelAssignments') or {}
        model=assignments.get(unit,names[0])
        if model not in names:raise ValueError('图位与已选模型不一致')
        try:
            # Historic tier-only 1K/2K receipts are still priced as originally approved.
            if size in ('1K','2K','1k','2k'):values[unit]=size
            else:
                values[unit]=request_size(size,model,ratio=scope.get('ratio'))
                if len(names)>1 and not assignments:
                    for alternate in names[1:]:request_size(values[unit],alternate)
        except SkillError as exc:raise ValueError(str(exc)) from None
    return values


def image_quote(unit_sizes,scope=None,*,book=None):
    from .media_catalog import image_rates
    unit_sizes=canvas_sizes(unit_sizes,scope)
    tiers={u:resolution_tier(size) for u,size in unit_sizes.items()}
    result=dict(currency='CNY',sizeByUnit=unit_sizes,qualityByUnit=tiers,actualAmount=None,
                priceEvidence='LTS4AI /api/pricing + /api/status',billing='amount')
    if not tiers:return dict(result,unitAmountsCny={},estimatedAmount='0',maxAmount='0',pricingStatus='no-charge')
    if book is None:
        try:book=image_rates(refresh=False)
        except (ValueError,OSError,KeyError,TypeError,RuntimeError):
            return dict(result,estimatedAmount=None,maxAmount=None,pricingStatus='requires-live-quote')
    rates=rates_for(scope or {},book)
    costs={u:rates[t] for u,t in tiers.items()}
    total,cap=totals(costs,list(costs),len(costs))
    return dict(result,unitAmountsCny=costs,estimatedAmount=total,maxAmount=cap,pricingStatus='quoted',
                unitPriceUpperBound=fmt(max(map(money,costs.values()))))


def current_costs(scope,units,key=None,*,refresh=True):
    from .media_catalog import image_rates
    sizes=scope.get('imageSizes') or {}
    values={u:sizes.get(u) or scope.get('imageSize') for u in units}
    if not all(values.values()):raise ValueError('缺少原始生图尺寸，请从原任务重新核价')
    values=canvas_sizes(values,scope)
    return image_quote(values,scope,book=image_rates(key,refresh=refresh))['unitAmountsCny']


def estimate_amount(count,size):
    if not count:return '0'
    rate=image_quote({'sample':size}).get('estimatedAmount')
    return fmt(Decimal(rate)*count) if rate is not None else None
