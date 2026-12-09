"""Synthetic browser regression for the current and older Jingmai repair flows."""

from collections import defaultdict
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'mature/materials/scripts' if (ROOT / 'mature').exists() else ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import pop_browser as browser


SHOP = {'shopName': '样例灯具店', 'shopId': '101'}
IDENTITY = {'code': 200, 'data': {'venderData': {'venderBasicInfo': SHOP}}}
API = 'https://wares-jdm.jd.com/api?api=dsm.gmall.vender.data.get'
SKU = '1234567890'
SIBLING = '1234567891'


def test_frame_identity_requires_current_trusted_ancestry():
    events = defaultdict(list)
    page = Mock(url=browser.MATERIAL_URL)
    page.on.side_effect = lambda event, handler: events[event].append(handler)
    root = page.main_frame

    def emit(event, item):
        for handler in events[event]:
            handler(item)

    def frame(parent, url='https://jingmai.jd.com/material'):
        return SimpleNamespace(url=url, parent_frame=parent, is_detached=lambda: False)

    def reply(owner, data=IDENTITY):
        req = SimpleNamespace(url=API, frame=owner, resource_type='xhr')
        return SimpleNamespace(request=req, url=API, status=200, json=Mock(return_value=data))

    evidence = browser._observe_identity(page, SHOP['shopName'], SHOP['shopId'])
    wrong_parent = frame(root, 'https://shop.jd.com.invalid/frame')
    for untrusted in (frame(wrong_parent), frame(root, 'http://jingmai.jd.com/material'), frame(None)):
        response = reply(untrusted)
        emit('request', response.request)
        emit('response', response)
        response.json.assert_not_called()
    assert not browser._has_shop_identity(page, evidence)

    parent = frame(root)
    child = frame(parent, browser.MATERIAL_URL)
    stale = reply(child)
    emit('request', stale.request)
    emit('framenavigated', parent)
    emit('response', stale)
    stale.json.assert_not_called()

    current = reply(child)
    emit('request', current.request)
    emit('response', current)
    assert browser._has_shop_identity(page, evidence)
    emit('framedetached', parent)
    assert not browser._has_shop_identity(page, evidence)

    other_shop = reply(root, {'data': {**SHOP, 'shopId': '202'}})
    same_shop = reply(child)
    emit('request', other_shop.request)
    emit('request', same_shop.request)
    emit('response', same_shop)
    assert browser._has_shop_identity(page, evidence)
    emit('response', other_shop)
    assert not browser._has_shop_identity(page, evidence)


def test_null_create_task_receipt_separates_trace_from_task_number():
    assert browser.validate_batch_receipt({'code': '200', 'data': None, 'traceId': 'request-a1'}) == {
        'code': 200, 'accepted': True, 'traceId': 'request-a1',
    }
    assert browser.validate_batch_receipt(
        {'code': 200, 'data': None, 'traceId': 'https://invalid.example/private'},
        headers={'X-Trace-Id': 'request-b2', 'Set-Cookie': 'never record'},
    ) == {'code': 200, 'accepted': True, 'traceId': 'request-b2'}
    assert browser.validate_batch_receipt({'code': 200, 'data': {'taskId': 12}})['taskId'] == '12'
    with pytest.raises(ValueError):
        browser.validate_batch_receipt({'code': 200, 'data': None, 'success': False})


PAGE = r"""<!doctype html><meta charset="utf-8">
<iframe src="/material-frame"></iframe>
<input placeholder="多个可" hidden><input id="query" placeholder="多个可">
<button onclick="document.querySelector('table').hidden=false">查询</button>
<table hidden>
  <thead><tr><th>商品编码：11 <input type="checkbox" id="header"></th></tr></thead>
  <tbody>
    <tr><td><input type="checkbox" id="parent"></td><td>商品编码：11</td></tr>
    <tr><td><input type="checkbox" id="other" checked></td><td>商品编码：110</td></tr>
    <tr><td><input type="checkbox" id="child"></td><td>商品编码：11 SKU：1234567890</td></tr>
    <tr><td><input type="checkbox" id="different"></td><td>商品编码：111</td></tr>
    <tr><td colspan="2"><table><tbody><tr><td><input type="checkbox" id="nested"></td>
      <td>商品编码：11</td></tr></tbody></table></td></tr>
    <tr><td>SKU：1234567899</td></tr>
  </tbody>
</table>
<button onclick="document.querySelector('#active').hidden=false">批量图片</button>
<button onclick="window.wrongClicks++">保存</button>
<div role="dialog" hidden><div class="smart-setting"><button onclick="window.wrongClicks++">确定</button></div></div>
<div role="dialog" id="active" hidden>
  <div class="smart-setting">
    <label><input type="checkbox" id="protect">通过及审核中的图片不替换</label>
    <div class="smart-setting-row"><span class="label">透明图</span>
      <input type="__CONTROL__" id="wanted" name="transparent"><label for="wanted">使用SKU白底图抠图</label>
      <label><input type="__CONTROL__" id="unwanted" name="transparent" checked>第1张主图抠图</label>
    </div>
  </div>
  <button onclick="preview()">生成预览</button>
  <table id="preview" hidden><tbody><tr><td>SKU：1234567890</td></tr>
    <tr><td>SKU：1234567891</td></tr></tbody></table>
  <button onclick="save()">__SUBMIT__</button>
</div>
<script>
window.wrongClicks = 0;
function preview() {
    if (document.querySelector('#query').value !== '11'
        || !document.querySelector('#parent').checked
        || ['header','child','other','different','nested'].some(id => document.getElementById(id).checked)
        || !document.querySelector('#wanted').checked
        || document.querySelector('#unwanted').checked
        || !document.querySelector('#protect').checked) throw Error('Unexpected UI selection');
    document.querySelector('#preview').hidden = false;
}
function save() {
    const body = JSON.stringify({param: {taskType:1, srcId:37,
        businessIdList:['1234567890','1234567891'],
        contentMap:{excitMaterialNotReplace:'0', transparentImageUseImageType:'1'}}});
    for (let i = 0; i < 2; i++) {
        fetch('/api?method=materialTaskApiService.createTask', {method:'POST',body}).catch(() => {});
    }
}
</script>"""


@pytest.mark.parametrize(('control', 'submit', 'protected'), [
    ('checkbox', '保存', [SIBLING]), ('radio', '确定', None), ('checkbox', '保存', []),
])
def test_repair_via_official_iframe_exact_rows_scoped_modal_and_null_receipt(tmp_path, control, submit, protected):
    playwright = pytest.importorskip('playwright.sync_api')
    with playwright.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).exists():
            pytest.skip('install Playwright Chromium to exercise the DOM fixture')
        with runtime.chromium.launch() as chromium:
            context = chromium.new_context(service_workers='block')
            page = context.new_page()
            observed = {}
            forwarded = []

            def synthetic(route):
                url = urlsplit(route.request.url)
                if url.hostname != 'wares-jdm.jd.com':
                    return route.abort()
                if url.path == urlsplit(browser.MATERIAL_URL).path:
                    html = PAGE.replace('__CONTROL__', control).replace('__SUBMIT__', submit)
                    return route.fulfill(body=html, content_type='text/html; charset=utf-8')
                if url.path == '/material-frame':
                    return route.fulfill(body=f'<script>fetch({json.dumps(API)})</script>', content_type='text/html')
                if route.request.url == API:
                    return route.fulfill(json=IDENTITY)
                route.abort()

            page.route('**/*', synthetic)

            class Page:
                def __getattr__(self, name):
                    return getattr(page, name)

                def wait_for_timeout(self, ms):
                    page.wait_for_timeout(min(ms, 100))

                def route(self, pattern, guard):
                    def invoke(route):
                        def forward():
                            forwarded.append(json.loads(route.request.post_data))
                            return SimpleNamespace(status=200, headers={'x-trace-id': 'trace-batch-11'},
                                                   json=lambda: {'code': 200, 'data': None})

                        guard(SimpleNamespace(request=route.request, fetch=forward, abort=route.abort,
                                              fulfill=lambda response: route.fulfill(json=response.json())))
                    page.route(pattern, invoke)

            def finish():
                observed['wrongClicks'] = page.evaluate('window.wrongClicks')
                observed['controls'] = page.locator('thead input, #child, #nested').evaluate_all(
                    '(inputs) => inputs.map(input => input.checked)'
                )

            receipt = tmp_path / 'receipt.json'
            with (
                patch.object(browser, '_playwright', return_value=lambda: nullcontext(runtime)),
                patch.object(browser, '_open', return_value=SimpleNamespace(pages=[Page()], close=finish)),
            ):
                options = dict(expected_shop_name=SHOP['shopName'], expected_shop_id=SHOP['shopId'],
                               receipt_path=receipt, wait_ms=0, preview_timeout=0, protected_skus=protected)
                if protected == []:
                    with pytest.raises(RuntimeError, match='unverified sibling SKU'):
                        browser.submit_jingmai_repair_batch(str(tmp_path), {'11':[SKU]}, 'transparent-sku-white', **options)
                    assert not forwarded and not receipt.exists()
                    return
                result = browser.submit_jingmai_repair_batch(str(tmp_path), {'11':[SKU]}, 'transparent-sku-white', **options)
            assert observed == {'wrongClicks': 0, 'controls': [False, False, False]}
            assert len(forwarded) == 1
            saved = json.loads(receipt.read_text(encoding='utf-8'))
            assert result['status'] == saved['status'] == 'task-accepted'
            assert saved['skuIds'] == [SKU, SIBLING]
            assert saved['receipt'] == {'code': 200, 'accepted': True, 'httpStatus': 200, 'traceId': 'trace-batch-11'}
