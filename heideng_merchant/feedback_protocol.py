"""V1 contains closed categories and buckets only. Shared by sender and receiver."""
import re

KINDS = frozenset('connection materials short-title listing photo-listing link-replica shop-copy video-handoff matrix-listing images psd-template image-refresh collection comparison price-update diagnosis video-binding ops desk other'.split())
STEPS = frozenset('audit plan repair reconcile import generate upload bind verify login execute rating'.split())
RESULTS = frozenset('completed prepared receipts-checked needs-reconciliation needs-merchant-action needs-agent-action waiting-review submitted command-returned command-error interrupted resolved slow wrong-image not-resolved fee-question'.split())
ERRORS = frozenset('none needs-reconciliation environment-preparation retryable-environment merchant-decision agent-diagnosis validation network timeout rejected interrupted tool-error'.split())
BINS = ('elapsed','total','failed','pending','rejected','image_ok','text_ok','generated')
ALLOWED = {'kind':KINDS,'step':STEPS,'result':RESULTS,'issue':ERRORS,'system':frozenset(('windows','mac','other')),'fee':frozenset(('unknown','confirmation','free','reported'))}
RATINGS = frozenset('resolved slow wrong-image not-resolved fee-question'.split())

def validate(row):
    if type(row) is not dict or set(row)!=set(ALLOWED)|set(BINS)|{'version','id','schema'}:
        raise ValueError('shape')
    if type(row['schema']) is not int or row['schema']!=1:
        raise ValueError('revision')
    if type(row['version']) is not str or not re.fullmatch(r'[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,4}',row['version']):
        raise ValueError('version')
    if type(row['id']) is not str or not re.fullmatch('[a-f0-9]{32}',row['id']):
        raise ValueError('nonce')
    if any(type(row[k]) is not str or row[k] not in group for k,group in ALLOWED.items()):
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
