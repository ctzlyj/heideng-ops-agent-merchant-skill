"""Run the production fee receipt path with a synthetic merchant decision."""
from contextlib import contextmanager
from functools import wraps
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from heideng_merchant.fee_consent import confirm_fee
from heideng_merchant.state import merchant_home

def synthetic_rates(*args,**kwargs):
    return {m:{'1K':'0.06','2K':'0.09','4K':'0.11'} for m in ('gpt-image-2.6','gpt-image-2.5')}

def offline_prices():
    import unittest
    unittest.enterModuleContext(patch('heideng_merchant.media_catalog.image_rates',synthetic_rates))



@contextmanager
def confirmed_fee(terms, *, state=None):
    with tempfile.TemporaryDirectory() as directory:
        state = Path(state or directory)
        with patch.dict(os.environ, {'HEIDENG_MERCHANT_HOME': str(state)}):
            yield signed_fixture(terms)


def isolated_fees(fn):
    @wraps(fn)
    def test(*args, **kwargs):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'HEIDENG_MERCHANT_HOME': directory}):
            return fn(*args, **kwargs)
    return test


def signed_fixture(terms):
    with tempfile.TemporaryDirectory() as directory, patch('heideng_merchant.fee_consent._ask_merchant', return_value=True):
        return confirm_fee(terms, merchant_home(), Path(directory)/'decision.json',
            max_requests=terms['maxRequests'], billing=terms['billing'],
            price=None if terms['scope'].get('imageSizes') or terms['scope'].get('imageSize') else dict(currency='CNY',maxAmount='20',unitPriceUpperBound='0.11',priceEvidence='offline fixture'))
