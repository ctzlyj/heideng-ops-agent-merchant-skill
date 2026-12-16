"""Shop-verified browser views. No direct calls to private web endpoints."""
from contextlib import contextmanager, suppress
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import re
import sys

from .image_evidence import canonical, checked_id
from .mature_runtime import source_path, unique_browser_directory
from .safety import read_json, safe_join
from .state import FileLock


@contextmanager
def workspace(client):
    from .series_workbench import _owned_context
    row=client.row
    root=client.state
    channel=row.get('browserChannel')
    if not client.checked or channel not in ('chrome','msedge','chromium') or not row.get('browserProfileDir'):
        raise ValueError('请先核对本店官方身份和专用工作台')
    directory=Path(row['browserProfileDir']).resolve()
    profiles=read_json(safe_join(root,'linker/shops.json'))['profiles']
    if (not directory.is_dir() or not directory.is_relative_to(root/'browser-profiles')
            or directory==root/'browser-profiles' or not unique_browser_directory(profiles,directory,row)):
        raise ValueError('店铺专用目录不唯一')
    entry,_=source_path('materials')
    sys.path.insert(0,str(entry.parent))
    try:
        import pop_browser as adapter
        if Path(adapter.__file__).resolve().parent != entry.parent.resolve():
            raise ValueError('工作台组件来源不符')
    finally:
        sys.path.pop(0)
    lock=sha256(str(directory).encode()).hexdigest()
    with FileLock(safe_join(root,'browser-locks/'+lock+'.lock'),timeout=4), _owned_context(directory,channel) as ctx:
        tab=ctx.new_page()
        try:
            evidence=adapter._observe_identity(tab,row['shopName'],row['shopId'])
            tab.goto(adapter.WARE_LIST_URL,wait_until='domcontentloaded',timeout=30000)
            for _ in range(36):
                if adapter._has_shop_identity(tab,evidence):
                    break
                if evidence['conflict'] or adapter._is_login_document(tab.url):
                    break
                tab.wait_for_timeout(400)
            def verify():
                if not adapter._has_shop_identity(tab,evidence) or evidence['conflict']:
                    raise ValueError('无法核实当前店铺工作台')
            verify()
            yield ctx,tab,verify
        finally:
            with suppress(Exception):
                tab.close()


def buyer_pages(client,identity,ids,*,click_labels=None):
    from .buyer_browser import REASONS
    reader=getattr(client,'buyer_reader',None)
    if not client.checked or reader is None:
        return [],REASONS['missing']
    return reader.pages(client,identity,ids,click_labels)


def check_url(url,pid,category):
    split=urlsplit(url)
    q=parse_qs(split.query)
    if (split.scheme!='https' or split.netloc!='wares-jdm.jd.com' or split.path.rstrip('/')!='/popPublish'
            or q.get('productId')!=[str(pid)] or q.get('categoryId')!=[str(category)]):
        raise ValueError('编辑页与本商品或原类目不符')


@contextmanager
def editor(client,pid,category):
    pid=checked_id(pid)
    with workspace(client) as (ctx,tab,verify):
        field=tab.locator('.jd-form-item').filter(has_text='商品编码').locator('input.jd-input__inner:visible')
        field.fill(pid,timeout=7000)
        tab.get_by_role('button',name='查询',exact=True).click(timeout=5000)
        row=tab.locator('tbody > tr').filter(has_text=re.compile('商品编码\\s*[:：]\\s*'+pid+r'(?!\d)'))
        btn=row.get_by_role('button',name='修改商品',exact=True)
        btn.wait_for(state='visible',timeout=9000)
        verify()
        with ctx.expect_page(timeout=12000) as opening:
            btn.click(timeout=5000)
        pg=opening.value
        try:
            pg.wait_for_load_state('domcontentloaded',timeout=20000)
            pg.locator('.wares-publish-sku-table .shop-sku-id').first.wait_for(state='visible',timeout=16000)
            def guard():
                verify()
                check_url(pg.url,pid,category)
            guard()
            yield Editor(pg,guard)
        finally:
            with suppress(Exception):
                pg.close()


class Editor:
    """Re-locate by exact SKU, table header and old JFS key after every virtual scroll."""
    def __init__(self,page,guard):
        self.page,self.guard=page,guard

    def _cell(self,sid):
        self.guard()
        table=self.page.locator('.wares-publish-sku-table table:visible').filter(has=self.page.locator('thead .anchor_ggtImage'))
        if table.count()!=1:
            raise ValueError('规格图表格不唯一')
        heads=table.locator('thead th').filter(has=self.page.locator('.anchor_ggtImage'))
        if heads.count()!=1 or '规格图' not in heads.inner_text():
            raise ValueError('找不到独立规格图列')
        column=heads.evaluate('e=>e.cellIndex')
        row=table.locator('tbody tr').filter(has=self.page.locator('.shop-sku-id').filter(has_text=re.compile(r'^\s*'+checked_id(sid)+r'\s*$')))
        if not row.count():
            return None
        if row.count()!=1 or row.locator('.shop-sku-id').inner_text().strip()!=sid:
            raise ValueError('规格行不唯一')
        cell=row.locator('td').nth(column)
        if cell.evaluate('e=>e.cellIndex')!=column:
            raise ValueError('规格列已移动')
        return cell

    def locate(self,sid):
        pane=self.page.locator('.wares-publish-sku-table .jd-scrollbar__wrap').filter(has=self.page.locator('thead .anchor_ggtImage'))
        cell=self._cell(sid)
        if cell is not None:
            return cell
        if pane.count()!=1:
            raise ValueError('无法确认规格表滚动区域')
        pane.evaluate('e=>e.scrollTop=0')
        for _ in range(130):
            self.page.wait_for_timeout(120)
            cell=self._cell(sid)
            if cell is not None:
                return cell
            if not pane.evaluate("""e=>{const y=e.scrollTop;e.scrollTop+=Math.max(80,Math.floor(e.clientHeight*.7));return e.scrollTop>y}"""):
                break
        raise ValueError('编辑页未定位到已核实的原规格')

    def picture(self,sid):
        cell=self._cell(sid)
        if cell is None:
            raise ValueError('规格行已离开视图')
        urls=cell.locator('img').evaluate_all("els=>els.map(x=>x.src)")
        keys=[canonical(x) for x in urls if 'jfs/' in x]
        if len(keys)!=1 or not keys[0]:
            raise ValueError('规格图旧资源无法唯一核实')
        return keys[0]

    def controls(self,sid,before):
        cell=self.locate(sid)
        if self.picture(sid)!=before:
            raise ValueError('桌面规格图和线上旧图不一致')
        img=cell.locator('img[src*="jfs/"]')
        img.evaluate("e=>e.scrollIntoView({block:'center'})")
        self.page.wait_for_timeout(300)
        cell=self._cell(sid)
        if cell is None or self.picture(sid)!=before:
            raise ValueError('滚动后规格或图片发生变化')
        rect=cell.locator('img[src*="jfs/"]').bounding_box()
        if not rect or min(rect['width'],rect['height'])<20:
            raise ValueError('本店未显示规格图控件')
        self.page.mouse.move(rect['x']+12,rect['y']+12)
        pop=self.page.locator('.shop-img-upload-popover:visible').filter(has_text='本地替换')
        pop.wait_for(state='visible',timeout=3500)
        owner=pop.get_attribute('id')
        current=self._cell(sid)
        if (not owner or current is None or not current.evaluate(
                "(c,id)=>[...c.querySelectorAll('[aria-describedby]')].filter(e=>e.getAttribute('aria-describedby')===id && e.querySelector('img')).length===1", owner)):
            raise ValueError('本地替换控件未绑定到目标规格')
        upload=pop.locator('input[type=file]')
        if (upload.count()!=1 or self.picture(sid)!=before or
                self.page.locator('.btn-box-content:visible').get_by_role('button',name='保存',exact=True).count()!=1):
            raise ValueError('无法定位此规格的独立替换入口')
        return upload

    def dismiss(self):
        self.guard()
        self.page.mouse.move(8,8)
        self.page.locator('.shop-img-upload-popover:visible').filter(
            has_text='本地替换').first.wait_for(state='hidden',timeout=4000)

    def inspect_row(self,sid,expected):
        import json
        self.locate(sid).locator('img[src*="jfs/"]').evaluate(
            "e=>e.scrollIntoView({block:'center'})")
        self.page.wait_for_timeout(150)
        if self.picture(sid)!=expected:
            raise ValueError('本店实际规格图与本次清单不符')
        return sha256(json.dumps(self._untouched(sid),ensure_ascii=False).encode()).hexdigest()

    def _untouched(self,sid):
        # Recheck the exact live row on both sides of the file chooser. Never
        # serialize form values or credentials to the merchant receipt.
        row=self._cell(sid).locator('xpath=..')
        return row.evaluate("""r=>Array.from(r.cells).map(c=>[c.cellIndex,
          Array.from(c.querySelectorAll('input:not([type=file]),textarea,select')).map(x=>
            [x.type,x.checked,x.value,x.disabled])])""")

    def stage(self,sid,before,blob):
        upload=self.controls(sid,before)
        self.untouched=self._untouched(sid)
        if self.picture(sid)!=before:
            raise ValueError('更换前原规格已变化')
        upload.set_input_files(blob,timeout=10000)
        for _ in range(40):
            self.page.wait_for_timeout(400)
            self.guard()
            try:
                after=self.picture(sid)
            except ValueError:
                continue
            if after!=before:
                return after
        raise ValueError('图片上传结果未明，请核原单，不重复上传')

    def save(self,sid,expected):
        if self.picture(sid)!=expected or self._untouched(sid)!=self.untouched:
            raise ValueError('保存前目标规格或候选图已经变化')
        btn=self.page.locator('.btn-box-content:visible').get_by_role('button',name='保存',exact=True)
        if btn.count()!=1 or not btn.is_enabled():
            raise ValueError('未找到唯一保留在售状态的保存按钮')
        self.guard()
        btn.click(timeout=4500)
        # A saved edit can remain in the review queue. Never close a form on a
        # fixed short timer or click again because the redirect is slow.
        for _ in range(40):
            if self.page.is_closed():
                return
            self.page.wait_for_timeout(500)
            if (self.page.get_by_text('商品提交成功',exact=True).first.is_visible()
                    or self.page.get_by_text('保存成功',exact=True).first.is_visible()):
                return
            if urlsplit(self.page.url).path.rstrip('/')!='/popPublish':
                self.page.wait_for_timeout(1500)
                return
