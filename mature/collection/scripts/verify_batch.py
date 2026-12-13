"""Independent batch validation against original inputs, live checkpoints and filesystem."""

# Help is offline and has no runtime/browser side effects.
import sys as _sys
if __name__ == '__main__' and ('--help' in _sys.argv or '-h' in _sys.argv):
    import argparse as _argparse
    _help = _argparse.ArgumentParser(description='Independently validate workbook and media against source checkpoints and URL caches.')
    _help.add_argument('--root', required=True)
    _help.add_argument('--state-dir')
    _help.print_help()
    raise SystemExit(0)

import json,hashlib,collections
from pathlib import Path
from openpyxl import load_workbook
from PIL import Image
from collector_guard import atomic_json
from package_live import ROOT,STAGE,live_data,verify_table
from package_contract import table_matrix,error_state
from media_guard import inspect_mp4
from checkpoint_status import pending_checkpoint_status,required_variants,check_variant_scope
from image_variants import readback_entries
from asset_paths import safe_name,image_url
from media_evidence import verify_media_evidence,expected_media_entries

def run():
 tasks=json.loads((STAGE/'keyword_tasks.json').read_text(encoding='utf-8'));results=[]
 for kw,items in tasks.items():
  for item in items:
   sku=item['pid'];rp=STAGE/'receipts'/f'{sku}.json';r={'keyword':kw,'sourceSku':sku,'row':item['row'],'complete':False}
   try:
    if not rp.exists():
     r.update(pending_checkpoint_status(STAGE,sku));results.append(r);continue
    receipt=json.loads(rp.read_text(encoding='utf-8'))
    folder=Path(receipt['folder'])
    metadata_path=STAGE/'packages'/sku/'package_metadata.json'
    metadata_bytes=metadata_path.read_bytes()
    metadata=json.loads(metadata_bytes)
    if (receipt.get('state')!='COMPLETE' or receipt.get('sourceSku')!=sku
        or metadata.get('sourceSku')!=sku or metadata.get('keyword')!=kw
        or folder.resolve()!=Path(metadata['finalFolder']).resolve()
        or not folder.resolve().is_relative_to(ROOT.resolve())):
     raise ValueError('PACKAGE_IDENTITY_MISMATCH')
    main=live_data(sku)
    if not main:raise ValueError('SOURCE_LIVE_DATA_MISSING')
    _,rows=required_variants(STAGE,sku,main)
    prices={v['sku']:live_data(v['sku']) for v in rows}
    check_variant_scope(main,prices)
    if any(v is None for v in prices.values()):raise ValueError('SKU_PRICE_EVIDENCE_MISSING')
    detail_cache=STAGE/'details_ordered'/(str(main['realSpuId'])+'.json')
    if not detail_cache.is_file():raise ValueError('DETAIL_SOURCE_CACHE_MISSING')
    detail_urls=json.loads(detail_cache.read_text(encoding='utf-8-sig'))
    entries=expected_media_entries(main,rows,prices,detail_urls,safe_name,image_url)
    # Detail links that were dead on the source CDN are recorded per product; they must
    # be absent from both the expected media set and the delivered folder.
    dead_detail=set(metadata.get('deadDetailUrls') or [])
    entries=[e for e in entries if e['url'] not in dead_detail]
    entries=readback_entries(entries,metadata.get("sourceNotes", []))
    verified_media=verify_media_evidence(folder,STAGE,entries)
    # Rebuild the table independently. A matching edit to the workbook and its
    # metadata must still be reported as a disagreement with the source rows.
    expected=table_matrix(main,rows,prices)
    wb=load_workbook(folder/'商品信息.xlsx',read_only=True,data_only=False)
    try:actual=list(wb.active.values)[1:]
    finally:wb.close()
    if len(actual)!=len(expected):raise ValueError('WORKBOOK_SKU_COUNT_MISMATCH')
    for a,e in zip(actual,expected):
     if list(a)!=[x if x!='' else None for x in e]:raise ValueError('FULL_ROW_CONTENT_MISMATCH')
    if (metadata.get('variants')!=rows or metadata.get('arrivalPrices')!={k:v['pp'] for k,v in prices.items()}
        or metadata.get('priceSources')!={k:v.get('priceSource','bestPromotion.purchasePrice') for k,v in prices.items()}):
     raise ValueError('SKU_METADATA_MISMATCH')
    verify_table(folder/'商品信息.xlsx',metadata)
    if receipt['keyword']!=kw or folder.parent.name!=kw:raise ValueError('KEYWORD_FOLDER_WRONG')
    if receipt['skuCount']!=len(rows) or receipt['images']!=metadata['expectedImages']:raise ValueError('MANIFEST_COUNT_WRONG')
    for name in ['主图','详情图','SKU图','主图视频']:
     if not (folder/name).is_dir():raise ValueError('REQUIRED_FOLDER_MISSING')
    images=list(folder.rglob('*.jpg'))
    if len(images)!=metadata['expectedImages']:raise ValueError('IMAGE_COUNT_WRONG')
    for p in images:
     with Image.open(p) as im:
      if im.format!='JPEG':raise ValueError('IMAGE_ENCODING_WRONG')
      im.verify()
    videos=list((folder/'主图视频').glob('*.mp4'))
    if len(videos)!=len(metadata['videos']):raise ValueError('VIDEO_COUNT_WRONG')
    for p in videos:inspect_mp4(p.read_bytes())
    r.update(complete=True,state='VERIFIED',folder=str(folder),skuCount=len(rows),images=len(images),videos=len(videos),
             sourceMediaHashesVerified=verified_media,metadataSha256=hashlib.sha256(metadata_bytes).hexdigest(),
             workbookSha256=hashlib.sha256((folder/'商品信息.xlsx').read_bytes()).hexdigest())
   except Exception as e:r.update(state='VALIDATION_ERROR',error=str(e))
   results.append(r)
 counts=dict(collections.Counter(x['state'] for x in results));report={'scope':len(results),'keywords':len(tasks),'counts':counts,'complete':bool(results) and all(x['complete'] for x in results),'results':results}
 atomic_json(STAGE/'independent_validation.json',report);print(json.dumps({k:v for k,v in report.items() if k!='results'},ensure_ascii=False))
 return report
if __name__=='__main__':run()

