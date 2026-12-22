"""No real merchant, model, upload or binding. Exercise the real reviewed planner and fee ledger."""
import copy,hashlib,io,json,os,sys,tempfile,unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch,Mock
from types import SimpleNamespace
from PIL import Image
from heideng_merchant import fee_consent,fee_wait,image_budget,reviewed_batch,cli
from heideng_merchant.safety import atomic_json,read_json
from tests.fee_consent import synthetic_rates
from tests.test_mature_materials import SOURCE,load


class WindowsFee(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state=self.root/'state'
        self.enterContext(patch.dict(os.environ,HEIDENG_MERCHANT_HOME=str(self.state)))
        self.enterContext(patch('socket.socket.connect',side_effect=AssertionError('no external network')))
        self.enterContext(patch('heideng_merchant.media_catalog.key_for',return_value=None))
        self.rates=self.enterContext(patch('heideng_merchant.media_catalog.image_rates',side_effect=synthetic_rates))
        self.quote=self.root/'quote.json'
        self.out=self.root/'decision.json'
        atomic_json(self.quote,dict(scope=dict(imageSize='1024x1024',shop='Fixture'),units=['one']))
        self.argv=['confirm-image-fee','--quote',str(self.quote),'--output',str(self.out),'--max-requests','1','--ui','native']

    def command(self,args):
        buf=io.StringIO()
        with redirect_stdout(buf):
            rc=cli.main(['--state',str(self.state),*args])
        self.assertEqual(rc,0,buf.getvalue())
        return json.loads(buf.getvalue())

    def test_breakaway_denied_reuses_original_request_in_foreground(self):
        denied=OSError('fixture')
        denied.winerror=5
        fake=SimpleNamespace(name='nt',environ=os.environ,getpid=os.getpid)
        with patch.object(fee_wait,'os',fake),patch.object(fee_wait.subprocess,'CREATE_NEW_PROCESS_GROUP',512,create=True),\
             patch.object(fee_wait.subprocess,'Popen',side_effect=denied) as spawn,\
             patch.object(fee_consent,'_ask_merchant',return_value=False) as prompt:
            result=self.command(self.argv)
            self.assertEqual(result['status'],'declined')
            self.assertEqual(result['diagnostic'],'breakaway-denied')
            self.assertEqual(result['presentation'],'foreground')
            self.assertEqual(self.command(self.argv)['requestId'],result['requestId'])
            self.assertEqual(spawn.call_count,1)
            self.assertEqual(prompt.call_count,1)
        self.assertFalse(self.out.exists())

    def test_explicit_foreground_single_prompt_query_and_expiry(self):
        def inspect(*args,**kw):
            request=next((self.state/'fee-waits').glob('*.json')).stem
            self.assertEqual(fee_wait.status(self.state,request)['status'],'awaiting-merchant')
            self.assertEqual(self.command(self.argv)['requestId'],request)
            return None
        with patch.object(fee_wait,'_start',side_effect=AssertionError('unexpected worker')),\
             patch.object(fee_consent,'_ask_merchant',side_effect=inspect) as ask:
            result=self.command(self.argv+['--foreground'])
            self.assertEqual(result['status'],'expired')
            self.assertEqual(ask.call_count,1)
            self.assertFalse(self.out.exists())

    def test_changed_quote_and_unavailable_desktop_cannot_authorize(self):
        with patch.object(fee_consent,'_ask_merchant',side_effect=OSError('private-detail')):
            result=self.command(self.argv+['--foreground'])
        self.assertEqual(result['status'],'ui-unavailable')
        self.assertNotIn('private-detail',str(result))
        def change(*args,**kw):
            atomic_json(self.quote,{'new':'fixture'})
            return True
        with patch.object(fee_consent,'_ask_merchant',side_effect=change):
            changed=self.command(self.argv+['--foreground','--new-request'])
        self.assertEqual(changed['status'],'quote-changed')
        self.assertFalse(self.out.exists())


class Joint(unittest.TestCase):
    command=WindowsFee.command

    def setUp(self):
        WindowsFee.setUp(self)
        self.enterContext(patch.object(sys,'path',[str(SOURCE/'scripts'),*sys.path]))
        self.agent=load('test_joint_agent',SOURCE/'scripts/jd_material_agent.py')
        self.parent=self.root/'plan'
        self.parent.mkdir()
        self.review=self.root/'review.json'
        self.seller=dict(shopName='Fixture',shopId='81',venderId='99',active=True,isPop=True,success=True)
        self.client=Mock()
        self.client.seller_info.side_effect=lambda:dict(self.seller)
        self.enterContext(patch.object(self.agent,'JdoClient',return_value=self.client))
        self.client.skus.side_effect=lambda ids:[row for row in self.online if row['productId'] in ids]
        self.client.sku_materials.side_effect=lambda ids,*a,**kw:[dict(skuId=s,materials=[]) for s in ids]
        self.client.resolve_category.return_value=123
        self.args=['reviewed-material-batch','--profile','fixture','--expected-shop-name','Fixture','--parent-dir',str(self.parent)]
        self.dialog=self.enterContext(patch.object(fee_consent,'_ask_merchant',return_value=True))

    def plan(self,n=2,split=False,slots=('scene2',)):
        a=self.agent
        rows=[];jobs=[];targets=[];groups=[];self.online=[]
        for i in range(n):
            pid=str(510+i)
            ids=[str(11000+i*2+j) for j in range(2)]
            image=self.root/f'source{i}.png'
            Image.new('RGB',(128,128),(i,40,100)).save(image)
            digest=hashlib.sha256(image.read_bytes()).hexdigest()
            refs={sid:'fixture-image-'+sid for sid in ids}
            for sid in ids:
                rows.append(a.SourceRow(sid,'Fixture',pid))
                self.online.append(dict(skuId=sid,productId=pid,skuStatus=103,status=103))
            targets.extend(dict(productId=pid,skuIds=ids,slot=k,references=refs) for k in slots)
            jobs.append(a.SpuJob(pid,ids[0],'Fixture',tuple(ids),tuple((sid,'Fixture') for sid in ids),
                        needs_white='white' in slots,needs_selling_points=False,needs_selling_image=False,needs_transparent='transparent' in slots,
                        needs_scenes='scene2' in slots,scene_orders=(2,),image_kinds=tuple(s for s in slots if s!='transparent'),target_slots={sid:list(slots) for sid in ids}))
            for j,selected in enumerate(([ids[0]],[ids[1]]) if split else (ids,)):
                evidence={sid:dict(path=image.name,sha256=digest,sourceUrl=refs[sid]) for sid in selected}
                groups.append(dict(groupId=f'g{i}-{j}',spuId=pid,skuIds=selected,slots=list(slots),
                         referencePath=image.name,referenceSha256=digest,
                         review=dict(appearance='blue',components='frame',quantity='one',
                                     slotApplicability={s:'visible in this view' for s in slots},skuReferences=evidence)))
        prepared=a.PreparedSource('jdo-pop','Fixture',('sku','title','spu','score'),tuple(rows),tuple(jobs),
                                  len(rows),len(rows),0,coverage=dict(imageReviewTargets=targets))
        wb=a._write_jdo_source(prepared,self.parent/'source.xlsx')
        path=a.write_pop_auto_maintain_plan(prepared,{},{},self.seller,self.parent,wb,target_spu_id=None)
        self.request=dict(parentPlanHash=read_json(path)['planHash'],groups=groups)
        atomic_json(self.review,self.request)
        self.original=path.read_bytes()
        return groups

    def run_args(self,argv):
        args=self.agent.build_parser().parse_args(argv)
        return reviewed_batch.run(args,self.agent)

    def quote_batch(self):
        return self.run_args(self.args+['--review-file',str(self.review)])

    def simulate(self):
        a=self.agent
        self.reserved=[]
        def generate(prepared,refs,folder,*,fee_context,**options):
            root,grant,q=fee_context
            for u in q['units']:
                self.reserved.append(image_budget.reserve_request(root,grant,scope=q['scope'],units=q['units'],request_id=u))
            return a.BatchResult(1,1,0,folder,folder/'manifest.xlsx',None,None)
        self.generation=self.enterContext(patch.object(a,'generate_batch',side_effect=generate))
        self.upload=self.enterContext(patch.object(a,'upload_generated_materials',side_effect=lambda c,b,d,*args:a.UploadResult(1,0,0,False,d/'urls.xlsx')))
        self.enterContext(patch.object(a,'finalize_uploaded_materials',return_value=None))
        self.enterContext(patch.object(a,'prepare_material_binding_plan',return_value=Mock()))
        self.bind=self.enterContext(patch.object(a,'execute_material_binding_plan',return_value=a.MaterialBindingResult(1,0,1,0,False,False,None,None,None,None)))

    def test_ten_products_one_decision_ten_reservations_and_no_duplicate(self):
        self.plan(10)
        self.simulate()
        quote=self.quote_batch()
        self.assertEqual((quote['productCount'],quote['groupCount'],quote['estimatedPaidImageCount']),(10,10,10))
        self.assertEqual((quote['estimatedAmount'],quote['maxAmount']),('0.6','0.6'))
        self.assertEqual(self.run_args(self.args+['--all-registered'])['orderId'],quote['orderId'])
        self.generation.assert_not_called()
        self.assertFalse(self.dialog.called)
        with self.assertRaises(ValueError):self.run_args(quote['nextArguments'])
        self.assertEqual(self.command(quote['confirmArguments'])['status'],'approved')
        self.assertEqual(self.command(quote['confirmArguments'])['status'],'approved')
        self.assertEqual(self.dialog.call_count,1)
        message=self.dialog.call_args.args[0]
        self.assertIn('10 款',message)
        self.assertIn('g9-0',message)
        result=self.run_args(quote['nextArguments'])
        self.assertEqual(result['status'],'submitted',result)
        self.assertEqual((self.generation.call_count,self.upload.call_count,self.bind.call_count),(10,10,10))
        self.assertEqual((result['budget']['reservedRequests'],result['budget']['remainingRequests']),(10,0))
        self.assertEqual(result['budget']['reservedAmountCny'],'0.6')
        self.assertFalse(result['wholeShopVerified'])
        with self.assertRaises(ValueError):self.run_args(quote['nextArguments'])
        self.assertEqual(self.generation.call_count,10)
        self.assertEqual((self.parent/self.agent.AUTO_MAINTAIN_PLAN_NAME).read_bytes(),self.original)

    def test_batch_hands_off_all_pending_groups_without_reporting_completion(self):
        import pop_visual_quality as visual
        self.plan(2)
        quote = self.quote_batch()
        self.command(quote['confirmArguments'])
        def pending(args):
            task = Path(args.output_dir) / '批次001'
            task.mkdir(parents=True, exist_ok=True)
            for name in ('source.png', 'image.png'):
                Image.new('RGB',(24,24),'green').save(task/name)
            visual.review(task, args.target_spu_id, ['8'], 'scene2', task/'source.png', task/'image.png', None)
            return {'status':'completed'}
        with patch.object(self.agent,'run_auto_maintain',side_effect=pending):
            result = self.run_args(quote['nextArguments'])
        self.assertEqual(result['status'], 'waiting-review')
        self.assertEqual(result['visualReview']['requestCount'], 2)
        self.assertEqual(len(result['visualReview']['queueFiles']), 2)
        self.assertIn('--batch-review-file', result['visualReview']['nextAction'])

    def test_two_appearances_in_same_product_do_not_share_paid_intent(self):
        self.plan(1,split=True)
        self.simulate()
        quote=self.quote_batch()
        self.assertEqual(quote['feeQuote']['units'],['g0-0/510/scene2','g0-1/510/scene2'])
        self.command(quote['confirmArguments'])
        result=self.run_args(quote['nextArguments'])
        self.assertEqual(result['status'],'submitted',result)
        self.assertEqual(len({r['reservationId'] for r in self.reserved}),2)

    def test_batch_uses_real_image_pipeline_and_local_alpha_without_charging_transparency(self):
        from PIL import ImageDraw
        import pop_visual_quality as visual
        self.plan(2,slots=('white','transparent','scene2'))
        self.args.append('--model-cutout-images')
        q=self.quote_batch()
        self.assertEqual(q['estimatedPaidImageCount'],4)
        self.assertTrue(all('transparent' not in unit for unit in q['feeQuote']['units']))
        self.command(q['confirmArguments'])
        a=self.agent
        image=Image.new('RGB',(1024,1024),'white')
        ImageDraw.Draw(image).rectangle((140,140,880,880),fill='navy')
        buf=io.BytesIO()
        image.save(buf,format='PNG')
        calls=[]
        class Model:
            def __init__(self,*args,**kw):pass
            def edit_image(self,prompt,source,*,model):
                calls.append(model)
                return buf.getvalue()
            def close(self):pass
        with patch.object(a,'ModelClient',Model),patch.object(visual,'open_pool',return_value=None),\
             patch.object(visual,'prepare_reviews',return_value={}),\
             patch.object(a,'upload_generated_materials',side_effect=lambda c,b,d,*x:a.UploadResult(3,0,0,False,d/'urls.xlsx')) as up,\
             patch.object(a,'finalize_uploaded_materials',return_value=None),patch.object(a,'prepare_material_binding_plan'),\
             patch.object(a,'execute_material_binding_plan',return_value=a.MaterialBindingResult(3,0,1,0,False,False,None,None,None,None)) as bind:
            result=self.run_args(q['nextArguments'])
        self.assertEqual((len(calls),result['budget']['reservedRequests'],up.call_count,bind.call_count),(4,4,2,2),result)
        self.assertEqual(self.dialog.call_count,1)
        for entry in result['groups']:
            base=Path(entry['outputDir'])/'批次001'
            path=base/'全部图片'/a.image_names(entry['spuId'])['transparent']
            self.assertTrue(a.valid_material_image(path,'transparent'))
            with Image.open(path) as im:self.assertEqual(im.getchannel('A').getextrema(),(0,255))
            receipts=list((base/'.state/image-requests').glob('*.json'))
            self.assertEqual(len(receipts),2)
            self.assertTrue(all(read_json(r)['status']=='received' for r in receipts))

    def test_shrinking_approved_scope_uses_one_grant_and_keeps_remaining_budget(self):
        self.plan()
        self.simulate()
        q=self.quote_batch()
        self.command(q['confirmArguments'])
        self.client.sku_materials.side_effect=lambda ids,*a,**kw:[
            dict(skuId=s,materials=([dict(skuId=s,materialType=32,order=2,status=4,
                    imageMaterial=dict(skuImages=[dict(index=1,imgUrl='jfs/fixture.jpg')]))] if int(s)<11002 else [])) for s in ids]
        result=self.run_args(q['nextArguments'])
        self.assertEqual((self.dialog.call_count,self.generation.call_count),(1,1))
        self.assertEqual((result['budget']['reservedRequests'],result['budget']['remainingRequests']),(1,1))

    def test_nonapproved_or_wrong_order_never_reaches_generation(self):
        self.plan()
        self.simulate()
        q=self.quote_batch()
        self.dialog.return_value=False
        self.assertEqual(self.command(q['confirmArguments'])['status'],'declined')
        with self.assertRaises(ValueError):self.run_args(q['nextArguments'])
        with self.assertRaises(ValueError):self.run_args([s if s!=q['orderId'] else '0'*32 for s in q['nextArguments']])
        self.generation.assert_not_called()

    def test_bad_last_review_cannot_partially_register(self):
        groups=self.plan()
        groups[-1]['review']['slotApplicability']={}
        atomic_json(self.review,self.request)
        with self.assertRaises(ValueError):self.quote_batch()
        self.assertFalse((self.parent/'reviewed-material-groups').exists())
        self.dialog.assert_not_called()

    def test_existing_individual_plans_and_fee_quotes_are_reused_unmodified(self):
        items=self.plan(2)
        a=self.agent
        snapshots={}
        for item in items:
            atomic_json(self.review,dict(group=item,parentPlanHash=self.request['parentPlanHash']))
            out=io.StringIO()
            with redirect_stdout(out):
                rc=a.main(['prepare-reviewed-material-group',*self.args[1:],'--review-file',str(self.review)])
            self.assertEqual(rc,0)
            previous=json.loads(out.getvalue())
            priced=a.run_auto_maintain(a.build_parser().parse_args(previous['nextArguments']))
            self.assertEqual(priced['status'],'fee-approval-required')
            value=Path(priced['feeQuoteFile'])
            snapshots[value]=value.read_bytes()
        out=io.StringIO()
        with redirect_stdout(out):rc=a.main([*self.args,'--all-registered'])
        self.assertEqual(rc,0)
        joint=json.loads(out.getvalue())
        self.assertEqual((joint['estimatedPaidImageCount'],joint['groupCount']),(2,2))
        self.assertTrue(all(path.read_bytes()==original for path,original in snapshots.items()))
        self.dialog.assert_not_called()
        self.assertEqual(self.command(joint['confirmArguments'])['status'],'approved')
        self.assertEqual(self.dialog.call_count,1)

    def test_pending_intent_or_unknown_upload_does_not_open_fee_window(self):
        self.plan()
        result=self.quote_batch()
        group=result['feeQuote']['scope']['groups'][0]
        path=self.parent/'reviewed-material-groups'/group['groupId']/'.state/paid-image-budget.json'
        atomic_json(path,dict(requests={'prior':{'unit':group['units'][0],'state':'reserved'}}))
        with self.assertRaises((ValueError,self.agent.JdoWriteUncertainError)):
            self.run_args(self.args+['--all-registered'])
        self.dialog.assert_not_called()

    def test_cross_shop_duplicate_and_expanded_slots_refused(self):
        groups=self.plan()
        self.seller['shopId']='777'
        with self.assertRaises(ValueError):self.quote_batch()
        self.seller['shopId']='81'
        groups.append(dict(groups[0],groupId='overlap'))
        atomic_json(self.review,self.request)
        with self.assertRaises(ValueError):self.quote_batch()
        groups.pop()
        groups[1]['slots'].append('white')
        atomic_json(self.review,self.request)
        with self.assertRaises(ValueError):self.quote_batch()
        self.dialog.assert_not_called()

    def test_frozen_tamper_or_price_change_stops_whole_batch_before_paid_call(self):
        self.plan()
        self.simulate()
        q=self.quote_batch()
        self.command(q['confirmArguments'])
        self.seller['venderId']='12'
        with self.assertRaises(ValueError):self.run_args(q['nextArguments'])
        self.seller['venderId']='99'
        rates=synthetic_rates()
        rates['gpt-image-2.6']['1K']='0.13'
        self.rates.side_effect=None
        self.rates.return_value=rates
        with self.assertRaisesRegex(ValueError,'价格'):self.run_args(q['nextArguments'])
        self.rates.return_value=synthetic_rates()
        image=next((self.parent/'reviewed-material-groups/g1-0/.state/reviewed-visual').glob('*.image'))
        image.write_bytes(b'changed')
        with self.assertRaises(ValueError):self.run_args(q['nextArguments'])
        self.generation.assert_not_called()

    def test_zero_fee_after_live_read_removes_completed_groups(self):
        self.plan()
        self.client.sku_materials.side_effect=lambda ids,*a,**kw:[
            dict(skuId=s,materials=[dict(skuId=s,materialType=32,order=2,status=4,imageMaterial=dict(skuImages=[dict(index=1,imgUrl='jfs/fixture.jpg')]))]) for s in ids]
        quote=self.quote_batch()
        self.assertEqual(quote['estimatedPaidImageCount'],0)
        self.assertEqual(quote['confirmArguments'],[])
        self.dialog.assert_not_called()

    def test_incomplete_read_and_increased_budget_are_blocked(self):
        self.plan()
        self.client.sku_materials.side_effect=lambda *a,**kw:[]
        with self.assertRaises(ValueError):self.quote_batch()
        self.client.sku_materials.side_effect=lambda ids,*a,**kw:[dict(skuId=s,materials=[]) for s in ids]
        q=self.quote_batch()
        with self.assertRaises(ValueError):fee_consent.confirm_fee(q['feeQuote'],self.state,self.out,max_requests=3)
        self.dialog.assert_not_called()
