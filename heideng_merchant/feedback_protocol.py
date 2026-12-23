"""V1 and V2 contain closed categories and buckets only. Shared by sender and receiver."""
import re

KINDS = frozenset('connection materials short-title listing photo-listing link-replica shop-copy video-handoff matrix-listing images psd-template image-refresh collection comparison price-update diagnosis video-binding ops desk other'.split())
STEPS = frozenset('audit plan repair reconcile import generate upload bind verify login execute rating'.split())
RESULTS = frozenset('completed prepared receipts-checked needs-reconciliation needs-merchant-action needs-agent-action waiting-review submitted command-returned command-error interrupted resolved slow wrong-image not-resolved fee-question'.split())
ERRORS = frozenset('none needs-reconciliation environment-preparation retryable-environment merchant-decision agent-diagnosis validation network timeout rejected interrupted tool-error'.split())
BINS = ('elapsed','total','failed','pending','rejected','image_ok','text_ok','generated')
SHOP_FIELDS = frozenset(('shopId','venderId'))
_SHOP_ID = re.compile(r'[0-9]{1,20}')
ALLOWED = {'kind':KINDS,'step':STEPS,'result':RESULTS,'issue':ERRORS,'system':frozenset(('windows','mac','other')),'fee':frozenset(('unknown','confirmation','free','reported'))}
RATINGS = frozenset('resolved slow wrong-image not-resolved fee-question'.split())

GOALS = KINDS | frozenset('replace-sku replace-main fix-color fix-cutout fix-rejection score-maintenance fill-missing audit-only generate-image edit-image generate-video publish-video quote-only verify-change recover-order'.split())
ACTIONS = STEPS | frozenset('models quote confirm submit poll download design review publish check-effect'.split())
REASONS = frozenset('none authentication quota content-rejected invalid-request model-unavailable rate-limited transport invalid-result local-before-send upstream unknown timeout dependency budget price-changed quote-expired input-mismatch approval-required rejected missing-slot upload-failed binding-failed review-required login account download-failed billing-mismatch result-unknown variant-mismatch partial-coverage'.split())
EFFECTS = frozenset('unverified planned quoted approved declined queued generated downloaded submitted pending-review rejected partial receipts-checked failed unknown front-confirmed front-mismatch merchant-confirmed merchant-disputed'.split())
V2 = dict(ALLOWED, kind=KINDS|{'video'}, step=ACTIONS, goal=GOALS, reason=REASONS, effect=EFFECTS,
          fee=ALLOWED['fee']|{'held','released','charged','authorized','attempted'},
          model=frozenset('unknown gpt-image-2.6 gpt-image-2.5 video-other seedance kling minimax veo sora wan'.split()),
          scope=frozenset('unspecified single batch shop'.split()), evidence=frozenset('command receipt agent merchant'.split()))

CONNECTION_REASONS=frozenset('host-browser-null-observe browser-config-short-wait result-unknown-deadlock resume-pending-mismatch workspace-identity-not-found viewport-clipped internal-adapter-error browser-profile-busy browser-startup job-lost callback-unconfirmed identity-mismatch'.split())
CONNECTION_STAGES=frozenset('checking_existing checking_browser_runtime waiting_browser waiting_login checking_browser_identity waiting_oauth waiting_oauth_confirmation verifying_cli ready paused cancelled failed mismatch recovered reconcile unknown'.split())
V4=dict(V2,kind=frozenset({'connection'}),reason=REASONS|CONNECTION_REASONS,
        provider=frozenset({'builtin','host','playwright','unknown'}),
        substage=CONNECTION_STAGES,classification=frozenset({'internal-adapter-error','identity','lifecycle','merchant-action','environment','unknown','none'}))


def validate(row):
    if type(row) is dict and row.get("schema")==3:return validate_report(row)
    if type(row) is not dict or type(row.get('schema')) is not int or row['schema'] not in (1,2,4):
        raise ValueError('revision')
    rules={1:ALLOWED,2:V2,4:V4}[row['schema']]
    required=set(rules)|set(BINS)|{'version','id','schema'}|({'steps'} if row['schema'] in (2,4) else set())
    keys=set(row)
    if not required<=keys or keys-(required|SHOP_FIELDS):
        raise ValueError('shape')
    for sf in SHOP_FIELDS:
        if sf in row and (type(row[sf]) is not str or not _SHOP_ID.fullmatch(row[sf])):
            raise ValueError('shop')
    if row['schema'] in (2,4):
        steps=row['steps']
        if (type(steps) is not list or not 1<=len(steps)<=10 or steps[-1]!=row['step']
            or any(type(s) is not str or s not in ACTIONS for s in steps)):
            raise ValueError('steps')
    if type(row['version']) is not str or not re.fullmatch(r'[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,4}',row['version']):
        raise ValueError('version')
    if type(row['id']) is not str or not re.fullmatch('[a-f0-9]{32}',row['id']):
        raise ValueError('nonce')
    if any(type(row[k]) is not str or row[k] not in group for k,group in rules.items()):
        raise ValueError('category')
    if (row['step']=='rating')!=(row['result'] in RATINGS):
        raise ValueError('rating')
    if any(type(row[k]) is not int or not 0<=row[k]<=(4 if k=='elapsed' else 6) for k in BINS):
        raise ValueError('bucket')
    return row

def volume(n):
    if type(n) is not int or n<=0:return 0
    return 1+sum(n>=x for x in (2,10,100,1000,10000))

def duration(seconds):
    return sum(seconds>=x for x in (1,10,60,300))


# A separately submitted defect report. No chat, log or attachment readers.
import hashlib
import json
import unicodedata

MAX_REPORT = 16384
_VERSION = re.compile(r'[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,4}')
_LOCATION = re.compile(r'(?:heideng_merchant|mature|scripts|references)/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]+\.(?:py|md|m?js|cjs|ps1)|install\.py|SKILL\.md')
_PRIVATE = re.compile(
    r'(?:https?://|www\.|file:|[a-z]:[\\/]|\\\\|/(?:home|users|private|root|var|tmp|mnt|data)/|~/|'
    r'[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:\d[ -]?){9,}|(?:\d{1,3}\.){3}\d{1,3}|'
    r'(?:sk[-_]|gh[pousr]_|github_pat_|AKIA|eyJ|xox[baprs]-)[a-z0-9_.-]{4,}|'
    r'(?:[A-Z0-9]{8,}[.-]){2}[a-z0-9_-]{8,}|-----BEGIN|(?:bearer|basic)\s+\S{4,}|'
    r'(?:token|secret|password|passwd|pwd|cookie|authorization|api[-_ ]?key|access[-_ ]?key|session[-_ ]?id|'
    r'pin|account|profile|shop[-_ ]?id|vender[-_ ]?id|sku[-_ ]?id|order[-_ ]?id|'
    r'店铺名|收货人|收件人|收货地址|地址|手机号|电话|邮箱|微信号|账号|密码|验证码|订单号|身份证|姓名|密钥|买家|客户姓名)'
    r'[\s"\x27]*(?:[:=]|为|是)\s*\S|'
    r'(?:token|password|cookie|secret|api[-_]?key)\s+[\w.-]{6,}|'
    r'(?:订单|商品|店铺|商家|手机号|电话|账号|验证码|身份证|SKU|SPU)(?:编号|ID|号)?[ #:=]*\d{5,}|'
    r'[a-z0-9_+./=-]{48,}|[a-z0-9]{32,}|%[0-9a-f]{2}|data:\w+/)',re.I)


class InvalidReport(ValueError):
    def __init__(self,field,reason):
        self.field=field
        self.reason=reason
        super().__init__(field+' '+reason)


def _text(value,field,limit):
    if type(value) is not str or not value.strip() or len(value)>limit:
        raise InvalidReport(field,'length-or-type')
    text=unicodedata.normalize('NFKC',value)
    if (any(unicodedata.category(c) in ('Cf','Cc','Cs') for c in text)
            or _PRIVATE.search(text) or _PRIVATE.search(re.sub(r'\s+','',text))):
        raise InvalidReport(field,'remove-private-content')


def _object(value,required,optional,field):
    if type(value) is not dict or not required<=value.keys() or value.keys()-(required|optional):
        raise InvalidReport(field,'missing-or-extra-fields')


def validate_detail(detail):
    _object(detail,{'goal','expected','actual','steps','findings'},{'observedVersion','workaround','origin','related'},'report')
    if 'origin' in detail and detail['origin'] not in ('runtime','agent'):
        raise InvalidReport('origin','invalid-source')
    if 'related' in detail and (detail.get('origin')!='agent' or type(detail['related']) is not str
            or not re.fullmatch(r'HD-[0-9a-f]{16}',detail['related'])):
        raise InvalidReport('related','invalid-reference')
    for key in ('goal','expected','actual','workaround'):
        if key in detail:_text(detail[key],key,800)
    if 'observedVersion' in detail and (type(detail['observedVersion']) is not str or not _VERSION.fullmatch(detail['observedVersion'])):
        raise InvalidReport('observedVersion','invalid-version')
    for key,limit in [('steps',16),('findings',12)]:
        if type(detail[key]) is not list or not 1<=len(detail[key])<=limit:
            raise InvalidReport(key,'item-count')
    for i,value in enumerate(detail['steps']):
        _text(value,f'steps[{i}]',400)
    for i,item in enumerate(detail['findings']):
        at=f'findings[{i}]'
        _object(item,{'cause','evidence','confidence'},{'fix','file','line','function','errorCode'},at)
        if item['confidence'] not in ('confirmed','suspected','unknown'):
            raise InvalidReport(at+'.confidence','invalid-confidence')
        for key in ('cause','evidence','fix','function','errorCode'):
            if key in item:_text(item[key],at+'.'+key,100 if key in ('function','errorCode') else 800)
        if 'file' in item:
            name=item['file']
            if (type(name) is not str or len(name)>180 or '..' in name or not _LOCATION.fullmatch(name)
                    or _PRIVATE.search(name.split('/')[-1])):
                raise InvalidReport(at+'.file','use-package-relative-file')
        if 'line' in item and ('file' not in item or type(item['line']) is not int or not 1<=item['line']<=1000000):
            raise InvalidReport(at+'.line','invalid-line')
        if 'function' in item and not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9.]*',item['function']):
            raise InvalidReport(at+'.function','invalid-symbol')
    return detail


def unique_fields(pairs):
    if len(dict(pairs))!=len(pairs):raise InvalidReport('report','duplicate-field')
    return dict(pairs)


def report_bytes(row):
    return json.dumps(row,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf8')


def reference(nonce):
    return 'HD-'+hashlib.sha256(nonce.encode('ascii')).hexdigest()[:16]


def validate_report(row):
    _object(row,{'schema','version','system','id','reference','kind','build','report'},SHOP_FIELDS,'envelope')
    if (type(row['schema']) is not int or row['schema']!=3 or type(row['version']) is not str or not _VERSION.fullmatch(row['version'])
            or type(row['id']) is not str or not re.fullmatch('[a-f0-9]{32}',row['id'])
            or type(row['reference']) is not str or not re.fullmatch(r'HD-[a-f0-9]{16}',row['reference'])
            or type(row['kind']) is not str or row['kind'] not in V2['kind']
            or type(row['system']) is not str or row['system'] not in ALLOWED['system']
            or type(row['build']) is not str or not re.fullmatch(r'[a-f0-9]{16}|unknown',row['build'])):
        raise InvalidReport('envelope','invalid-metadata')
    for sf in SHOP_FIELDS:
        if sf in row and (type(row[sf]) is not str or not _SHOP_ID.fullmatch(row[sf])):
            raise InvalidReport(sf,'invalid-shop-id')
    validate_detail(row['report'])
    if len(report_bytes(row))>MAX_REPORT:raise InvalidReport('report','over-16KiB')
    return row
