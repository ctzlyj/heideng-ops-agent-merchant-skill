"""Exact-byte synthetic visual-review receipts for tests that exercise later platform stages."""
from pathlib import Path
from types import SimpleNamespace
import json

import pop_visual_quality as quality


def verdict(**overrides):
    checks = {field: True for field in quality.CHECKS}
    checks.update(overrides)
    return {'checks': checks, 'reason': 'Fixture reference and candidate show the same illustrated object'}


def approve(output, spu, skus, slot, reference, image, shop=None):
    rec = quality.review(output, spu, skus, slot, reference, image, None, shop=shop)
    request = Path(rec['requestFile'])
    path = request.with_suffix('.fixture-review.json')
    path.write_text(json.dumps({**verdict(), 'reviewedBy':'synthetic reviewer',
                                'requestFingerprint':rec['requestFingerprint']}), encoding='utf8')
    return quality.run(SimpleNamespace(request_file=request, review_file=path))


def original_approved_sources(state, spu, skus):
    return {**state, 'approvedImageSources':{kind:{'source':'platform-approved','spuId':str(spu),'kind':kind,
            'skuIds':list(map(str,skus)), 'url':url} for kind,url in state['uploaded_urls'].items()}}
