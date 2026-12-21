"""Offline video contracts. Never contacts providers or reads real keys."""
import io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from email.message import Message
from heideng_merchant import media,video_wire as wire,media_assets
from heideng_merchant.cli import build_parser

class Video(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key='synthetic-merchant'
        self.file=self.root/'task.json'
        self.data={'prompt':'商品缓慢转动','seconds':15,'resolution':'768p','ratio':'9:16'}
        self.file.write_text(json.dumps(self.data))
        self.tier=dict(model='minimax-h3-15s',resolution='768p',billing='per_request',min_seconds=15,max_seconds=15,
                       currency='CNY',amount_cny='1.44')
        self.rates=self.enterContext(patch.object(media.prices,'video_rates',return_value=[self.tier]))
        self.receipt=dict(id='vid_'+'a'*32,status='queued',billing_status='held',currency='CNY',amount_cny=1.44,model=self.tier['model'])
        self.remote=self.enterContext(patch.object(media,'_remote',side_effect=self.respond))
        self.sent=[]
        self.price='1.44'
        self.order='test-order'
    def respond(self,key,path,body=None,order=None):
        self.assertEqual(key,self.key)
        if path.endswith('/quote'):
            self.assertIsNone(order)
            return dict(self.data,model=self.tier['model'],billing=self.tier['billing'],currency='CNY',amount_cny=self.price)
        if body:
            self.assertEqual(path,'/v1/videos')
            self.sent.append((order,body))
        return self.receipt
    def offer(self,*extra):
        args=build_parser().parse_args(['video','quote','--order',self.order,'--model',self.tier['model'],'--payload',str(self.file),*extra])
        out=media._offer(self.root,self.key,args)
        self.submit=SimpleNamespace(order=self.order,confirm_quote=out['quote_id'],max_cny='1.44',execute=True)
        return out
    def test_idempotency_and_hold_are_not_final_charge(self):
        q=self.offer()
        self.assertFalse(q['generation_sent'])
        self.assertFalse(self.sent)
        self.submit.execute=False
        self.assertFalse(media._submit(self.root,self.key,self.submit)['generation_sent'])
        self.submit.execute=True
        created=media._submit(self.root,self.key,self.submit)
        self.assertIsNone(created['job']['actualAmountCny'])
        self.assertEqual(self.sent,[(self.order,self.remote.call_args_list[0].args[2])])
        self.assertFalse(media._submit(self.root,self.key,self.submit)['generation_sent'])
        self.assertEqual(len(self.sent),1)
        self.receipt.update(status='completed',billing_status='charged')
        self.rates.side_effect=AssertionError('existing orders are independent of catalog')
        args=SimpleNamespace(action='status',wait=0,order=self.order,task=None)
        self.assertEqual(media._existing(self.root,self.key,args)['actualAmountCny'],'1.44')
        self.receipt.update(status='failed',billing_status='released')
        self.assertEqual(media._existing(self.root,self.key,args)['actualAmountCny'],'0')
    def test_amount_or_key_change_blocks_paid_post(self):
        self.offer()
        self.submit.max_cny='1.43'
        with self.assertRaises(ValueError):media._submit(self.root,self.key,self.submit)
        self.submit.max_cny='2'
        with self.assertRaises(ValueError):media._submit(self.root,'other',self.submit)
        self.price='1.50'
        with self.assertRaises(ValueError):media._submit(self.root,self.key,self.submit)
        self.assertFalse(self.sent)
    def test_never_guess_currency_or_convert(self):
        for bad in [dict(points=90),dict(amount_cny=1),dict(currency='USD',amount_cny=1),dict(currency='CNY',amount_cny=True)]:
            with self.assertRaises(ValueError):wire.cny(bad)
        self.assertEqual(wire.cny(dict(currency='CNY',amount_cny=1.44,points=1234))['amount_cny'],'1.44')
    def test_timeout_never_posts_twice(self):
        self.offer()
        normal=self.respond
        def timeout(*args):
            if args[1]==wire.ROOT:raise TimeoutError()
            return normal(*args)
        self.remote.side_effect=timeout
        self.assertEqual(media._submit(self.root,self.key,self.submit)['status'],'unknown')
        with self.assertRaises(ValueError):self.offer()
        self.assertFalse(media._submit(self.root,self.key,self.submit)['generation_sent'])
        self.assertEqual(sum(c.args[1]==wire.ROOT for c in self.remote.call_args_list),1)
    def test_reference_is_not_dropped_or_reuploaded(self):
        photo=self.root/'商品.jpg';photo.write_bytes(b'fixture')
        signed='https://image.ctzlyj.com/skill-media/fixture.jpg?signature=private-link'
        with patch.object(media_assets,'upload',return_value=signed)as upload:
            offer=self.offer('--image',str(photo))
            self.assertEqual(offer['quote']['materials']['images'],1)
            self.assertEqual(offer['quote']['materials']['first_frame'],0)
            self.assertNotIn('private-link',str(offer))
            self.assertNotIn(signed.encode(),media._record(self.root,self.order).read_bytes())
            media._submit(self.root,self.key,self.submit)
            upload.assert_called_once()
            self.assertIn(signed.encode(),self.sent[0][1])
    def test_invalid_tier_and_failed_upload_never_downgrade(self):
        photo=self.root/'a.jpg';photo.write_bytes(b'fixture')
        with patch.object(media_assets,'upload',side_effect=ValueError('unavailable'))as up:
            self.rates.return_value=[]
            with self.assertRaises(ValueError):self.offer('--image',str(photo))
            up.assert_not_called()
            self.rates.return_value=[self.tier]
            with self.assertRaises(ValueError):self.offer('--image',str(photo))
            self.remote.assert_not_called()
    def test_quote_role_mismatch_stops(self):
        self.remote.side_effect=lambda *a:dict(self.respond(*a),materials={'images':3})
        with self.assertRaises(ValueError):self.offer()
        self.assertFalse(self.sent)
    def test_no_redirect_and_mp4_download(self):
        self.assertIsNone(wire.NoRedirect().redirect_request(None,None,302,None,None,'https://invalid.example'))
        def block(kind,data):return (8+len(data)).to_bytes(4,'big')+kind+data
        body=block(b'ftyp',b'mp42')+block(b'moov',b'X')+block(b'mdat',b'0'*600)
        def source(b):
            f=io.BytesIO(b);f.status=200;f.headers=Message();f.headers['content-type']='video/mp4'
            return f
        dest=self.root/'ok.mp4'
        with self.assertRaises(ValueError):wire.save_mp4(source(body[:-3]),dest)
        self.assertFalse(dest.exists())
        wire.save_mp4(source(body),dest)
        self.assertEqual(dest.read_bytes(),body)
        with self.assertRaises(ValueError):wire.save_mp4(source(body),dest)
    def test_first_and_last_are_separate(self):
        f=self.root/'a.jpg';f.write_bytes(b'asset')
        self.tier.update(model='kling-4.5-1080p',resolution='1080p',billing='per_second')
        self.data['resolution']='1080p'
        self.file.write_text(json.dumps(self.data))
        with patch.object(media_assets,'upload',return_value='https://example.invalid/a'):
            q=self.offer('--first-frame',str(f),'--last-frame',str(f))
        self.assertEqual(q['quote']['materials'],{'images':2,'videos':0,'audios':0,'first_frame':1,'last_frame':1})
