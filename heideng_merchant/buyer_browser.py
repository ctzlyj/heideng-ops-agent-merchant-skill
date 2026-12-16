"""Read public product views in an explicitly authorized buyer browser.
A fresh agent window belongs to one audit. No borrowing, credential transfer
or fallback to another account after a failed check.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.parse import urlsplit

from .image_evidence import canonical, checked_id, norm

REASONS={
    'missing':'请先明确获准的买家浏览器实例，不使用商家工作台代替',
    'tool':'未找到可用的 BrowserSkill 或本机服务，请先检查连接',
    'browser':'指定的买家浏览器未连接、协议不兼容或身份不唯一',
    'limited':'京东商品页访问受限，已停止本批前台操作',
    'login':'京东买家页需要本人登录，已停止本批操作',
    'challenge':'京东买家页要求验证，保留原浏览器交由本人处理',
    'redirect':'页面跳转或链接与原 SKU 不符，停止访问',
    'shop':'未能在商品页核实原店铺名称',
    'timeout':'商品页面或浏览器响应超时，未推断图片是否生效',
    'loading':'未取全商品图或规格控件，可能仍在加载或页面结构变化',
    'ambiguous':'未能唯一匹配目标规格名称，未继续点选',
    'covered':'目标规格被遮挡或已失去控制，不重复点选',
    'selected':'点击后未确认原规格选中状态',
    'image':'选中图片未加载或无法核对其资源',
    'context':'浏览器页面发生变化或无法确认当前标签归属',
    'transport':'未取得可校验的浏览器回执，当前页面待复核',
    'cleanup':'浏览器未确认关闭任务窗口，请检查原会话',
}
OPTIONS='.specification-item-sku.has-image > img.specification-item-sku-image'
SELECTED='.specification-item-sku--selected > img.specification-item-sku-image'
LABELS=[dict(key='name',read='attribute',attribute='alt'),dict(key='src',read='attribute',attribute='src')]
SHOP=[dict(key='name',read='text')]

# BSK read handles text and attributes. These layout and load-state properties
# require a fixed expression. No merchant text is interpolated into script.
_LAYOUT="""(()=>Array.from(document.querySelectorAll('.specification-item-sku.has-image > img.specification-item-sku-image')).map(img=>{
 const r=img.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
 const safe=!img.closest('button,form,input,a[href],[aria-disabled=true],.disabled');
 return [safe&&r.width>0&&r.height>0&&getComputedStyle(img).visibility!=='hidden',
         document.elementFromPoint(x,y)===img, img.complete&&img.naturalWidth>0,
         img.currentSrc||img.src, y, innerHeight, img.alt];
}))()"""
_GALLERY="""(()=>{const all=Array.from(document.querySelectorAll('img.image')).filter(
 e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden');
 if(all[0]?.parentElement.querySelector('.thumbnails-play-icon'))all.shift();
 return all.map(e=>e.currentSrc||e.src);})()"""


class BuyerStop(Exception):
    def __init__(self,code):
        self.code=code
        super().__init__(REASONS[code])


def check_page(url, expected, text=''):
    if not isinstance(url,str):
        raise BuyerStop('context')
    host=urlsplit(url).hostname
    if host=='pc-frequent-pro.pf.jd.com' or re.search('暂时无法展示该商品的信息|访问过于频繁|访问频繁',text):
        raise BuyerStop('limited')
    if host in ('passport.jd.com','passport.shop.jd.com','plogin.m.jd.com'):
        raise BuyerStop('login')
    if host in ('cfe.m.jd.com','safe.jd.com','verify.jd.com') or re.search('拖动滑块|安全验证|完成验证|请输入验证码',text):
        raise BuyerStop('challenge')
    if url!=expected:
        raise BuyerStop('redirect')


def unique(items,name,code):
    matches=[r for r in items if norm(r['values'].get('name'))==norm(name)]
    if not norm(name) or len(matches)!=1 or not re.fullmatch('@e[0-9]+',matches[0].get('ref','')):
        raise BuyerStop(code)
    return matches[0]


def _json(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def _guard(ref,key,value):
    return dict(target=ref,field='attribute',attribute=key,equals=value)


def _binary():
    filename='bsk.exe' if os.name=='nt' else 'bsk'
    path=Path.home()/'.local'/'bin'/filename
    if not path.is_file():
        found=shutil.which(filename)
        if not found or not Path(found).is_absolute() or Path(found).resolve().parent==Path.cwd().resolve():
            raise BuyerStop('tool')
        path=Path(found)
    return str(path)


class BuyerSession:
    def __init__(self,instance):
        if not isinstance(instance,str) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{3,63}',instance):
            raise ValueError('请指定已授权的买家浏览器实例编号')
        self.instance=instance
        self.session=None
        self.tab=None
        self.stop=None

    def call(self,*args):
        argv=[_binary(),*args]
        if self.session:
            argv.extend(['--session',self.session])
        env={k:v for k,v in os.environ.items() if k.upper() in {
            'HOME','USERPROFILE','SYSTEMROOT','WINDIR','LOCALAPPDATA','APPDATA','TEMP','TMP',
            'LANG','PATH','XDG_RUNTIME_DIR','XDG_CONFIG_HOME','BSK_HOME'}}
        env['BSK_AUTO_START']='0'
        try:
            p=subprocess.run([*argv,'--json'],stdin=subprocess.DEVNULL,capture_output=True,
                             timeout=40,encoding='utf8',errors='replace',env=env)
        except subprocess.TimeoutExpired:
            raise BuyerStop('timeout') from None
        except OSError:
            raise BuyerStop('tool') from None
        try:
            obj=json.loads(p.stdout or p.stderr)
        except ValueError:
            raise BuyerStop('transport') from None
        if p.returncode or isinstance(obj,dict) and obj.get('ok') is False:
            code=obj.get('code') if isinstance(obj,dict) else None
            if code=='permission_denied':
                raise BuyerStop('covered' if args[0]=='click' else 'context')
            raise BuyerStop('tool' if args[0]=='browsers' else 'transport')
        return obj

    def start(self):
        rows=self.call('browsers')
        found=[row for row in rows if row.get('instance_id')==self.instance and not row.get('unresponsive')]
        if len(found)!=1 or str(found[0].get('extension_protocol_version'))!='2.0':
            raise BuyerStop('browser')
        reply=self.call('session','start','--browser',self.instance,'--no-focus',
                        '--width','1560','--height','1800','--agent-name','商品前台核验')
        sid=reply.get('session_id')
        if not isinstance(sid,str) or not re.fullmatch('[a-zA-Z0-9_-]{1,80}',sid):
            raise BuyerStop('context')
        self.session=sid
        if reply.get('browser_instance_id')!=self.instance:
            raise BuyerStop('browser')

    def close(self):
        if self.session:
            try:
                return self.call('close').get('closed') is True
            except (BuyerStop,AttributeError):
                return False
            finally:
                self.session=None
        return True

    def read(self,selector,fields):
        doc=self.call('read','--selector',selector,'--fields-json',_json(fields),'--max-nodes','1000')
        check_page(doc.get('page_url'),self.url,doc.get('title',''))
        if doc.get('tab_id')!=self.tab or doc.get('truncated') or any(r.get('redacted') for r in doc['items']):
            raise BuyerStop('context')
        return doc['items']

    def sync(self):
        snap=self.call('cooperate','sync')
        if snap.get('tab_id')!=self.tab or snap.get('control_policy')!='target':
            raise BuyerStop('context')
        check_page(self.url,self.url,snap.get('observation',{}).get('text',''))
        return snap['context_id']

    def inspect(self,shop,label,selected=False):
        context=self.sync()
        heads=self.read('.top-name',SHOP)
        merchant=unique(heads,shop,'shop')
        rows=self.read(OPTIONS,LABELS)
        if not rows:
            raise BuyerStop('loading')
        conditions=[dict(target=merchant['ref'],field='text',equals=merchant['values']['name'])]
        target=None
        if label:
            target=unique(rows,label,'ambiguous')
            name,src=target['values']['name'],target['values']['src']
            if not canonical(src):
                raise BuyerStop('image')
            conditions.extend([_guard(target['ref'],'alt',name),_guard(target['ref'],'src',src)])
            if selected:
                chosen=self.read(SELECTED,LABELS)
                if len(chosen)!=1 or unique(chosen,label,'selected')['values']!=target['values']:
                    raise BuyerStop('selected')
        return rows,target,['--context',context,'--expect',_json(conditions)]

    def layout(self,rows,target,args):
        reply=self.call('evaluate',_LAYOUT,*args)
        if reply.get('tab_id')!=self.tab:
            raise BuyerStop('context')
        layout=reply['value']
        if len(layout)!=len(rows) or any(row['values']['name']!=a[6] for row,a in zip(rows,layout)):
            raise BuyerStop('context')
        cell=layout[rows.index(target)]
        if not cell[0]:
            raise BuyerStop('covered')
        if not cell[2] or not canonical(cell[3]) or canonical(cell[3])!=canonical(target['values']['src']):
            raise BuyerStop('image')
        return cell

    def reveal(self,shop,label,rows,target,args,remaining=5):
        """Scroll around a fixed footer using a visible option, never a purchase control."""
        cell=self.layout(rows,target,args)
        if cell[1]:
            return rows,target,args
        if not remaining or not (cell[4] > cell[5]*.68 or cell[4] < cell[5]*.22):
            raise BuyerStop('covered')
        response=self.call('evaluate',_LAYOUT,*args)
        layout=response['value']
        if response.get('tab_id')!=self.tab or len(layout)!=len(rows):
            raise BuyerStop('context')
        anchor=next((r for r,v in zip(rows,layout)
                     if v[0] and v[1] and v[2] and r['values']['name']==v[6]
                     and canonical(v[3]) and canonical(v[3])==canonical(r['values']['src'])),None)
        if not anchor:
            raise BuyerStop('covered')
        ref=unique(rows,anchor['values']['name'],'ambiguous')['ref']
        # Move a short distance at a time. Re-locate both rows after each scroll.
        guards=[json.loads(args[-1])[0],_guard(ref,'alt',anchor['values']['name']),
                _guard(ref,'src',anchor['values']['src'])]
        amount=max(-240,min(240,round(cell[4] - cell[5]*.48)))
        self.call('wheel',ref,'--delta-y='+str(amount),*args[:-1],_json(guards))
        time.sleep(.5)
        fresh,item,guard=self.inspect(shop,label)
        if item['values']!=target['values']:
            raise BuyerStop('context')
        moved=self.layout(fresh,item,guard)
        if moved[1]:
            return fresh,item,guard
        if abs(moved[4]-cell[4])<10:
            raise BuyerStop('covered')
        return self.reveal(shop,label,fresh,item,guard,remaining-1)

    def page(self,shop,identity,sku,label):
        # The extension allows open on the untouched initial tab. Never overwrite
        # a previously navigated tab or assume that it still belongs to this job.
        if self.session and not self.close():
            raise BuyerStop('cleanup')
        self.start()
        self.url='https://item.jd.com/'+checked_id(sku)+'.html'
        opened=self.call('open',self.url,'--browser',self.instance,'--no-focus')
        check_page(opened.get('url'),self.url,opened.get('title',''))
        self.tab=opened['tab_id']
        time.sleep(1.2)
        # The storefront can hydrate its shop badge after the SKU image list.
        # Poll the same document only; never reload a restricted page.
        for trial in range(10):
            try:
                rows,target,args=self.inspect(shop,label)
                break
            except BuyerStop as exc:
                if trial==9 or exc.code not in ('shop','loading','ambiguous','image'):
                    raise
                time.sleep(.8)
        selected=None
        if label is not None:
            if not norm(label):
                raise BuyerStop('ambiguous')
            rows,target,args=self.reveal(shop,label,rows,target,args)
            click=self.call('click',target['ref'],*args)
            # BrowserSkill read returns @eNN, while native click echoes eNN.
            if click.get('tab_id')!=self.tab or click.get('used_ref') not in (target['ref'],target['ref'][1:]):
                raise BuyerStop('context')
            time.sleep(1.1)
            # Some storefronts rebuild the badge and the list after the click.
            # Poll that same page. Never repeat a click or follow a redirect.
            for attempt in range(5):
                try:
                    rows,target,args=self.inspect(shop,label,selected=True)
                    break
                except BuyerStop as exc:
                    if attempt==4 or exc.code not in ('shop','loading','image','selected'):
                        raise
                    time.sleep(.7)
            selected=canonical(self.layout(rows,target,args)[3])
        gallery=self.call('evaluate',_GALLERY,*args)
        if gallery.get('tab_id')!=self.tab or not gallery.get('value'):
            raise BuyerStop('loading')
        options=[dict(name=r['values']['name'],src=r['values']['src']) for r in rows]
        final=self.read(OPTIONS,LABELS)
        if [r['values'] for r in final]!=[r['values'] for r in rows]:
            raise BuyerStop('context')
        record=dict(identity,skuId=sku,pageUrl=self.url,gallery=gallery['value'],options=options,
                    capturedAt=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        if selected:
            record['selectedOption']=selected
        return record

    def pages(self,client,identity,ids,click_labels=None):
        pages=[]
        if self.stop:
            return [],REASONS[self.stop]
        for sku in ids:
            try:
                label=click_labels[sku] if click_labels is not None else None
                pages.append(self.page(client.shop_name,identity,sku,label))
            except BuyerStop as exc:
                self.stop=exc.code
                break
            except (ValueError,KeyError,TypeError,IndexError,AttributeError):
                self.stop='transport'
                break
        return pages,REASONS.get(self.stop)
