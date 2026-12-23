"""One explicit technical report, with an immediate receipt and no background text queue."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import sys
from pathlib import Path

from . import VERSION,feedback
from .feedback_protocol import (InvalidReport,MAX_REPORT,reference,report_bytes,unique_fields,
                                validate_detail,validate_report)
from .safety import is_linked,read_json,safe_join
from .state import FileLock

PATH='/heideng-feedback/v1/reports'


def read_input(name):
    if name=='-':
        raw=sys.stdin.buffer.read(MAX_REPORT*2+1)
    else:
        path=Path(name).absolute()
        if path.suffix.lower()!='.json' or not path.is_file() or any(is_linked(p) for p in (path,*path.parents)):
            raise InvalidReport('input','expected-report-json')
        with path.open('rb') as stream:raw=stream.read(MAX_REPORT*2+1)
    if len(raw)>MAX_REPORT*2:raise InvalidReport('input','file-too-large')
    return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=unique_fields)


def prepare(detail,area,generation,*,shop_id=None,vender_id=None):
    validate_detail(detail)
    root=feedback.ROOT
    receipt=read_json(root/'.merchant-install.json',{})
    files=receipt.get('files',{})
    for i,entry in enumerate(detail['findings']):
        name=entry.get('file')
        if not name:continue
        field=f'findings[{i}]'
        path=safe_join(root,name)
        if not path.is_file() or is_linked(path) or (files and name not in files):
            raise InvalidReport(field+'.file','not-in-package')
        if 'line' in entry and detail.get('observedVersion',VERSION)==VERSION:
            with path.open('rb') as stream:
                if entry['line']>sum(1 for _ in stream):
                    raise InvalidReport(field+'.line','line-not-in-file')
    build=files.get('package-manifest.json','unknown')[:16]
    row=dict(schema=3,version=VERSION,build=build,kind=area,report=detail,
             system='windows' if os.name=='nt' else 'mac' if sys.platform=='darwin' else 'other')
    clean_shop=feedback._clean_digit_id(shop_id)
    clean_vender=feedback._clean_digit_id(vender_id)
    if clean_shop:row['shopId']=clean_shop
    if clean_vender:row['venderId']=clean_vender
    # A repeat after an ambiguous response uses the same nonce for this exact report.
    nonce=hashlib.blake2s(report_bytes(row),key=bytes.fromhex(generation),digest_size=16).hexdigest()
    return validate_report(dict(row,id=nonce,reference=reference(nonce)))


def submit(row):
    connection=http.client.HTTPSConnection(feedback.HOST,timeout=6)
    try:
        raw=report_bytes(validate_report(row))
        connection.request('POST',PATH,raw,{'Content-Type':'application/json','User-Agent':'HeidengReport/3'})
        response=connection.getresponse()
        if response.status in (408,425,429):return 'unconfirmed'
        if response.status not in (200,201):
            return 'rejected' if 400<=response.status<500 else 'unconfirmed'
        try:ack=json.loads(response.read(256))
        except (ValueError,UnicodeError):return 'unconfirmed'
        if (response.getheader('Content-Type','').startswith('application/json')
                and ack==dict(schema=3,ok=True,reference=row['reference'])):
            return 'accepted' if response.status==201 else 'duplicate'
        return 'unconfirmed'
    finally:connection.close()


def report(state,area,detail,*,send=False):
    shop_ids=feedback.resolve_shop_identity(state) if state is not None else {}
    if not send:
        row=prepare(detail,area,'0'*32,shop_id=shop_ids.get('shopId'),vender_id=shop_ids.get('venderId'))
        return {'status':'preview','sent':False,'bytes':len(report_bytes(row)),
                'payload':{k:v for k,v in row.items() if k not in ('id','reference')}}
    if not feedback._eligible(state):return {'status':'not-installed','sent':False}
    feedback.initialize(state)
    with FileLock(feedback._base(state)/'sending.lock',timeout=8):
        with feedback._lock(state):
            choice=feedback._read(state)
            if not feedback._enabled(choice):return {'status':'disabled','sent':False}
            row=prepare(detail,area,choice['generation'],shop_id=shop_ids.get('shopId'),vender_id=shop_ids.get('venderId'))
        try:status=submit(row)
        except (OSError,ValueError,RuntimeError,TypeError,http.client.HTTPException):status='unconfirmed'
    return dict(status=status,reference=row['reference'],findings=len(detail['findings']),
                sent=True if status in ('accepted','duplicate') else False if status=='rejected' else None,
                queued=False)


def command(args,state):
    try:
        detail=read_input(args.report_input)
        if args.action=='diagnose':
            from .auto_diagnosis import diagnose
            result=diagnose(state,args.area,detail,args.case_ref,args.preview)
        else:
            if type(detail) is dict and ('origin' in detail or 'related' in detail):
                raise InvalidReport('report','automatic-metadata')
            result=report(state,args.area,detail,send=args.send)
    except InvalidReport as error:
        result=dict(status='invalid',field=error.field,reason=error.reason,sent=False,nextAction='仅修改提示字段，保留技术含义并去除敏感内容后再提交报告，不重做业务')
    except (OSError,ValueError,TypeError,RuntimeError,RecursionError):
        result=dict(status='invalid-or-unavailable',sent=False)
    print(json.dumps(result,ensure_ascii=False))
    return 0 if result['status'] in ('preview','accepted','duplicate') else 2
