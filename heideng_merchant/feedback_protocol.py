"""V1 and V2 contain closed categories and buckets only. Shared by sender and receiver."""
import re

KINDS = frozenset('connection materials short-title listing photo-listing link-replica shop-copy video-handoff matrix-listing images psd-template image-refresh collection comparison price-update diagnosis video-binding ops desk other'.split())
STEPS = frozenset('audit plan repair reconcile import generate upload bind verify login execute rating'.split())
RESULTS = frozenset('completed prepared receipts-checked needs-reconciliation needs-merchant-action needs-agent-action waiting-review submitted command-returned command-error interrupted resolved slow wrong-image not-resolved fee-question'.split())
ERRORS = frozenset('none needs-reconciliation environment-preparation retryable-environment merchant-decision agent-diagnosis validation network timeout rejected interrupted tool-error'.split())
BINS = ('elapsed','total','failed','pending','rejected','image_ok','text_ok','generated')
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

def validate(row):
    if type(row) is not dict or type(row.get('schema')) is not int or row['schema'] not in (1,2):
        raise ValueError('revision')
    rules=V2 if row['schema']==2 else ALLOWED
    if set(row)!=set(rules)|set(BINS)|{'version','id','schema'}|({'steps'} if row['schema']==2 else set()):
        raise ValueError('shape')
    if row['schema']==2:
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
