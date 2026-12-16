"""A profile-bound read client. Never accepts arbitrary commands or URLs."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

from .mature_runtime import child_environment, checked_command
from .official import OfficialClient, identity_from_response, validate_profile
from .safety import read_json, safe_join, SafetyError

_PATHS = {
    'jdo-seller-info': ('seller', ('venderinfo',)),
    'jdo-product-status': ('product', ('products', 'products/{productId}', 'skus', 'sku-stocks')),
    'jdo-product-price': ('product', ('price-stars', 'health-infos',
                                     'health-infos/{healthInfoId}', 'penalty-infos')),
    'jdo-api-830': ('product', ('violating-products',)),
    'jdo-product-update': ('product', ('product-apply/{applyId}',)),
    'jdo-product-publish': ('seller', ('vender-brands', 'vender-categories')),
    'jdo-order-manage': ('order', ('orders',)),
    'jdo-support-data': ('support', ('dongdong-waiters', 'dongdong-waiter-performance')),
}
READS = frozenset((skill, f'/rest/sp-{area}/v0/{name}')
                  for skill,(area,names) in _PATHS.items() for name in names)


def shop_key(shop):
    return hashlib.sha256(f"shop|{shop['shopId']}|{shop['venderId']}".encode()).hexdigest()[:16]


def check_registry(state, request):
    profile = validate_profile(request.get('profile'))
    data = read_json(safe_join(state, 'linker/shops.json'), {})
    row = data.get('profiles', {}).get(profile)
    if not isinstance(row, dict) or row.get('status') != 'ok' or not row.get('shopName'):
        raise SafetyError('desk-profile-not-ready')
    if not all(isinstance(request.get(k),str) and request[k].isascii() and request[k].isdigit()
               and request[k] == str(row.get(k)) for k in ('shopId', 'venderId')):
        raise SafetyError('desk-shop-mismatch')
    return row


class ReadClient:
    def __init__(self, state, request):
        self.state = Path(state)
        self.row = check_registry(self.state, request)
        self.profile = request['profile']
        self.shop_name = self.row['shopName']
        self.exe = str(OfficialClient(self.state).executable())
        self.env = child_environment(self.state)
        for key in ('HEIDENG_MERCHANT_LTS4AI_API_KEY', 'HEIDENG_MERCHANT_BROWSER_CONFIG',
                    'HEIDENG_MERCHANT_WEBCLI_BIN'):
            self.env.pop(key, None)
        self.calls = 0
        self.checked = False
        self.stopped = False

    def verify(self):
        self.checked = False
        response = self.get('jdo-seller-info', '/rest/sp-seller/v0/venderinfo', {'scopeSet':'baseInfo'})
        live = identity_from_response(response)
        if any(str(live[k]) != str(self.row[k]) for k in ('shopId','venderId','shopName')):
            raise SafetyError('desk-live-identity-mismatch')
        self.checked = True
        return shop_key(live)

    def get(self, skill, path, params):
        if self.stopped or (skill, path) not in READS or not isinstance(params, dict):
            raise SafetyError('desk-read-not-allowed')
        if not self.checked and skill != 'jdo-seller-info':
            raise SafetyError('desk-identity-required')
        if self.calls >= 120 or (self.calls >= 119 and skill != 'jdo-seller-info'):
            raise ValueError('desk-request-limit')
        cmd = [self.exe, 'invoke', '--skill-id', skill, '--url', path, '--method', 'GET',
               '--params', json.dumps(params,ensure_ascii=False,separators=(',',':'),allow_nan=False),
               '--profile', self.profile, '--request-identity','vender']
        checked_command(cmd)
        self.calls += 1
        try:
            p = subprocess.run(cmd, env=self.env, timeout=55, capture_output=True,
                               encoding='utf8',errors='replace',stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('official-read-unavailable') from None
        try:
            obj = json.loads(p.stdout or '')
        except (ValueError, RecursionError):
            obj = None
        envelope = obj if isinstance(obj, dict) else {}
        # Inspect diagnostics only. Order numbers and other business values are not error codes.
        errors = [envelope.get(k) for k in ('error', 'errors', 'errorList')]
        codes = [envelope[k] for k in ('code', 'httpCode', 'statusCode', 'errorCode') if envelope.get(k) is not None]
        failed = (p.returncode or envelope.get('success') is not True or envelope.get('ok') is False
                  or any(errors) or any(str(code) not in ('0','200') for code in codes))
        diagnostics = ' '.join(map(str, [getattr(p,'stderr','') or '', *codes, *errors,
                                        envelope.get('status'), envelope.get('msg'), envelope.get('message'),
                                        p.stdout if failed else '']))
        if re.search(r'(?<![0-9])(?:401|403|429)(?![0-9])|限流|频繁|登录失效|未登录|未授权|授权过期|'
                     r'unauthorized|too many requests|rate[ _-]?limit|token[ _-]?expired|auth[ _-]?required',
                     diagnostics, re.I):
            self.stopped = True
            self.checked = False
            raise SafetyError('desk-check-auth-or-rate')
        if failed:
            raise ValueError('official-read-unavailable')
        return obj
