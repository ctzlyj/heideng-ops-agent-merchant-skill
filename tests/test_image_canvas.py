"""Offline: carry a single approved canvas through quote, wire, recovery and acceptance."""
import argparse,base64,hashlib,io,json,os,tempfile,unittest,uuid,zipfile
from pathlib import Path
from contextlib import redirect_stdout
from email import policy
from email.parser import BytesParser
from unittest.mock import patch
from PIL import Image
from heideng_merchant import image_presets as rules, lts4ai_client as sdk, cli
from heideng_merchant.creative_images import CreativeOrder
from heideng_merchant.image_models import image_quote
from heideng_merchant.mature_image import MerchantImageClient,ImageDeliveryError
from heideng_merchant.providers import MediaConfiguration
from heideng_merchant.safety import atomic_json,read_json
from tests.fee_consent import signed_fixture,synthetic_rates

def image(size):
    b=io.BytesIO()
    Image.new('1',tuple(map(int,size.split('x')))).save(b,format='PNG')
    return b.getvalue()


def fields(headers,body):
    kind=headers['Content-Type']
    if kind=='application/json':return json.loads(body)
    msg=BytesParser(policy=policy.default).parsebytes(
        ('Content-Type: '+kind+'\r\nMIME-Version: 1.0\r\n\r\n').encode()+body)
    return {p.get_param('name',header='content-disposition'):p.get_payload(decode=True).decode()
            for p in msg.iter_parts() if p.get_filename() is None}


class Canvas(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,HEIDENG_MERCHANT_HOME=str(self.root),
                                    HEIDENG_MERCHANT_LTS4AI_API_KEY='fixture-only'))
        self.enterContext(patch('heideng_merchant.media_catalog.image_rates',side_effect=synthetic_rates))
        self.enterContext(patch('socket.socket.connect',side_effect=AssertionError('unexpected network')))
        self.presets=rules.bundled()['presets']
        self.ref=self.root/'reference.png'
        self.ref.write_bytes(image('160x90'))
        self.id=str(uuid.uuid4())

    def test_11_ratios_both_interfaces_quote_and_decode(self):
        self.assertEqual(len(self.presets),11)
        self.assertEqual([self.presets[k] for k in ('1:1','16:9','9:16','3:4')],
                         ['4096x4096','4096x2304','2304x4096','3072x4096'])
        api=sdk.SfImage2Client('fixture')
        refs=sdk.validate_reference_images([self.ref])
        for ratio,expected in self.presets.items():
            with self.subTest(ratio=ratio):
                args=argparse.Namespace(ratio=ratio,resolution=None,quality='4K',width_cm=None,height_cm=None,model=rules.MODEL)
                size,_=sdk.resolve_cli_canvas(args)
                self.assertEqual(size,expected)
                self.assertEqual(sdk.calculate_custom_canvas(*ratio.split(':'),'4K')['size'],expected)
                sdk.validate_image_operation(self.id,size)
                quote=image_quote({'x':size},book=synthetic_rates())
                self.assertEqual((quote['sizeByUnit']['x'],quote['qualityByUnit']['x'],quote['estimatedAmount']),
                                 (expected,'4K','0.11'))
                out=io.StringIO()
                with redirect_stdout(out):
                    rc=cli.main(['--state',str(self.root),'media','images','--public','--tier','4K','--ratio',ratio])
                self.assertEqual(rc,0)
                self.assertEqual(json.loads(out.getvalue())['size'],size)
                data=image(size)
                with patch.object(api,'_request',return_value=(data,'image/png')) as wire:
                    a=api.generate('test',size,self.root)
                    b=api.edit('test',refs,size,self.root)
                    self.assertEqual(wire.call_count,2)
                    for output,call,endpoint in zip((a,b),wire.call_args_list,('generations','edits')):
                        method,url,body,headers=call.args
                        sent=fields(headers,body)
                        self.assertEqual((method,url.rsplit('/',1)[-1],sent['size'],str(sent['n']),sent['model']),
                                         ('POST',endpoint,expected,'1',rules.MODEL))
                        self.assertEqual(output.path.read_bytes(),data)

    def test_reference_manual_and_special(self):
        self.assertEqual(sdk.resolve_size('Adaptive','4K',self.ref),'4096x2304')
        self.assertEqual(sdk.resolve_size('Adaptive','4K',self.ref,'1920x1088'),'1920x1088')
        self.ref.write_bytes(image('170x100'))
        w,h=map(int,sdk.resolve_size('Adaptive','4K',self.ref).split('x'))
        self.assertEqual(w*10,h*17)
        self.assertLessEqual(w*h,8294400)
        self.assertEqual(sdk.calculate_custom_canvas('17.0','10.00','4K')['size'],f'{w}x{h}')
        self.assertEqual(sdk.resolve_size('1:1','4K',None,'2880x2880'),'2880x2880')
        with self.assertRaises(sdk.SkillError):sdk.resolve_size('Adaptive','4K')
        with self.assertRaises(sdk.SkillError):sdk.calculate_custom_canvas('5000','4001','4K')

    def test_model_boundary_before_wire_and_before_quote(self):
        for model,size in [('gpt-image-2.5','4096x4096'),('gpt-image-2.6-pro','4096x2304'),
                           (rules.MODEL,'4096x2049'),(rules.MODEL,'4096x3072 '),(rules.MODEL,'4080x4080'),
                           (rules.MODEL,'4096x2560'),(rules.MODEL,'5000x5000'),(rules.MODEL,'3840x3840')]:
            with self.subTest(model=model,size=size):
                api=sdk.SfImage2Client('fixture',model=model)
                with patch.object(api,'_request') as wire:
                    with self.assertRaises(sdk.SkillError):api.generate('x',size,self.root)
                    with self.assertRaises(sdk.SkillError):api.edit('x',sdk.validate_reference_images([self.ref]),size,self.root)
                    with self.assertRaises(sdk.SkillError):api.recover_operation(self.id,size=size)
                    wire.assert_not_called()
                with self.assertRaises(ValueError):image_quote({'one':size},dict(model=model),book=synthetic_rates())
        sdk.validate_resolution('3840x2160','gpt-image-2.5')

    def test_approved_batch_and_pre_reservation_mismatch(self):
        designs={key:dict(size=size,sourceSha256='a'*64) for key,size in self.presets.items()}
        order=CreativeOrder(self.root,dict(task='fixture'),designs,list(designs),None)
        self.assertEqual(order.scope['imageSizes'],self.presets)
        grant=signed_fixture(dict(order.quote,maxRequests=11))
        atomic_json(order.approval_file,grant)
        order.check()
        with self.assertRaises(ValueError):
            order.reserve('1:1',operation=dict(model=rules.MODEL,size='2880x2880'))
        for key,size in self.presets.items():
            row=order.reserve(key,operation=dict(model=rules.MODEL,size=size))
            self.assertTrue(row['operationId'])
        self.assertEqual(order.remaining_attempts(),0)
        self.assertEqual(order.quote['estimatedAmount'],'1.21')

    def test_mismatch_retained_and_no_replacement(self):
        for op in (None,self.id):
            api=MerchantImageClient('fixture')
            raw=image('2880x2880')
            api.client._local.receipt={'httpStatus':200}
            with patch.object(api.client,'_request',return_value=(raw,'image/png')) as wire:
                with self.assertRaisesRegex(ImageDeliveryError,'4096x4096.*2880x2880') as failure:
                    api.edit(prompt='x',images=[],size='4096x4096',operation_id=op)
                self.assertFalse(failure.exception.safe_retry)
                self.assertEqual(Path(failure.exception.diagnostics['originalPath']).read_bytes(),raw)
                self.assertEqual(wire.call_count,1)

    def test_paid_plan_freezes_reference_and_refuses_replay(self):
        import time
        c=MediaConfiguration(self.root)
        req=dict(requestId='fixture',prompt='x',images=[str(self.ref)],size='4K',ratio='Adaptive',count=2,
                 outputDirectory=str(self.root/'out'),budget='1',
                 quote=dict(unitCost='0.11',currency='CNY',evidence='https://api.lts4ai.com/api/pricing',observedAt=time.time()))
        plan=c.image_plan(req)
        self.assertEqual(plan['scope']['size'],'4096x2304')
        c.image_approve(plan['planId'],plan['fingerprint'],confirmed=True)
        raw=image('1024x1024')
        with patch.object(sdk.SfImage2Client,'_request',return_value=(raw,'image/png')) as wire:
            result=c.generation_request('image',dict(planId=plan['planId']))
            self.assertEqual(result['status'],'unknown')
            self.assertEqual(Path(result['originalPath']).read_bytes(),raw)
            self.assertEqual(result['localValidation']['expectedSize'],'4096x2304')
            self.assertFalse(result['outputs'])
            c.generation_request('image',dict(planId=plan['planId']))
            self.assertEqual(wire.call_count,1)

    def test_recover_only_get_and_retain_wrong_size(self):
        for dims in ('3072x4096','1024x1024'):
            api=MerchantImageClient('fixture',recovery_only=True)
            raw=image(dims)
            body=json.dumps(dict(data=[dict(b64_json=base64.b64encode(raw).decode())])).encode()
            status=dict(operation_id=self.id,acceptance='accepted',recovery='available',settlement='settled',
                        size_bytes=len(body),sha256=hashlib.sha256(body).hexdigest(),currency='CNY',amount_cny='0.11')
            api.client._local.receipt={'httpStatus':200}
            with patch.object(api.client,'_request',side_effect=[(json.dumps(status).encode(),'application/json'),
                              (body,'application/json')]) as wire:
                receipt,data=api.recover(self.id,size='3072x4096')
                self.assertEqual([r.args[0] for r in wire.call_args_list],['GET','GET'])
            if dims=='3072x4096':self.assertEqual(data,raw)
            else:
                self.assertIsNone(data)
                self.assertEqual(receipt['localValidation']['observedSize'],dims)
                self.assertEqual(Path(receipt['originalPath']).read_bytes(),raw)
                self.assertFalse(receipt['retryAllowed'])

    def artifacts(self,values,version='2026.12.21.3',extra=''):
        source=f"VERSION={version!r}\nMODEL={rules.MODEL!r}\nPRESETS={{MODEL:{{'4K':{values!r}}}}}\n"+extra
        parts={'scripts/lts4ai_image.py':source,'SKILL.md':'版本 '+version+'。'}
        def archive(prefix):
            buffer=io.BytesIO()
            with zipfile.ZipFile(buffer,'w') as z:
                for name,data in parts.items():z.writestr(prefix+rules.PREFIX+name,data.encode())
            return buffer.getvalue()
        return archive(''),archive('lts4ai-api-integration-skill-main/skills/')

    def test_upgrade_cache_rollback_and_never_execute(self):
        changed=dict(self.presets)
        changed['1:1']='4080x4080'
        marker=self.root/'must-not-run'
        pair=self.artifacts(changed,extra=f"open({str(marker)!r},'w').write('bad')")
        with patch.object(rules,'_get',side_effect=pair) as get:
            current=rules.sync(self.root,force=True)
        self.assertEqual(get.call_count,2)
        self.assertFalse(marker.exists())
        self.assertEqual(current['skill_version'],'2026.12.21.3')
        self.assertEqual(sdk.resolve_size('1:1','4K'),'4080x4080')
        with self.assertRaises(sdk.SkillError):sdk.validate_resolution('4096x4096')
        sdk.validate_image_operation(self.id,'4096x4096',recovery=True)
        for bad in [self.artifacts(self.presets),self.artifacts(self.presets,'2026.12.21.1'),
                    (pair[0],self.artifacts(self.presets)[1]),[OSError('offline')],[b'broken-zip']]:
            with patch.object(rules,'_get',side_effect=bad),self.assertWarns(RuntimeWarning):
                self.assertEqual(rules.sync(self.root,force=True),current)
            self.assertEqual(read_json(self.root/'image-presets/verified.json'),current)

    def test_url_download_mismatch_no_second_post(self):
        api=sdk.SfImage2Client('fixture',retries=2)
        body=json.dumps({'data':[{'url':'https://example.invalid/file'}]}).encode()
        raw=image('1024x1024')
        with patch.object(api,'_request',return_value=(body,'application/json')) as wire,patch.object(
                sdk,'download_remote_image',return_value=(raw,'image/png')) as download:
            with self.assertRaisesRegex(sdk.ImageValidationFailure,'4096x2304.*1024x1024') as caught:
                api.generate('fixture','4096x2304',self.root)
        self.assertEqual((wire.call_count,download.call_count),(1,1))
        self.assertEqual(Path(caught.exception.original).read_bytes(),raw)

    def test_derived_cli_canvas_and_no_key(self):
        with patch('heideng_merchant.media_catalog.key_for',side_effect=AssertionError('no key access')):
            out=io.StringIO()
            with redirect_stdout(out):
                rc=cli.main(['--state',str(self.root),'media','image-size','--tier','4K','--ratio','Adaptive',
                             '--reference',str(self.ref)])
            self.assertEqual(rc,0)
            data=json.loads(out.getvalue())
            self.assertEqual((data['ratio'],data['size'],data['request_sent']),('16:9','4096x2304',False))

    def test_invalid_official_variants(self):
        base=self.presets
        for values in [{},{k:v for k,v in base.items() if k!='16:9'},dict(base,**{'99:1':'990x10'}),
                       dict(base,**{'1:1':'1024*1024'}),dict(base,**{'1:1':'0x1024'}),
                       dict(base,**{'16:9':'720x1280'}),dict(base,**{'1:1':'8192x8192'})]:
            zip_data,mirror=self.artifacts(values)
            with patch.object(rules,'_get',return_value=mirror),self.assertRaises(ValueError):
                rules.extract(zip_data,ratios=base)
