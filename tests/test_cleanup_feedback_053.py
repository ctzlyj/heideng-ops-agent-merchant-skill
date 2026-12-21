"""Protocol, legacy migration, outcome evidence and bounded retention, offline."""
import io,json,tempfile,time,unittest,shutil
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace as Args
from unittest.mock import patch
from heideng_merchant import SKILL_NAME,VERSION,cli,feedback as f,media,update_cleanup as gc,update_client as u
from heideng_merchant.distribution import install_archive,RECEIPT,verify_install
from heideng_merchant.safety import atomic_json,read_json,file_sha
from heideng_merchant.feedback_protocol import validate
from tests.test_update_loop import package


class Tests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state=self.root/'state'
        self.target=self.root/'skills'/SKILL_NAME
        self.area=self.state/'updates'
        self.spawn=self.enterContext(patch.object(f,'launch',return_value=True))
        atomic_json(self.area/'settings.json',dict(host='workbuddy',target=str(f.ROOT)))
        self.args=Args(command='run',capability='images',arguments=['generate','--task-id','private-case'])

    def test_existing_choice_and_fresh_upgrade(self):
        atomic_json(self.area/'settings.json',dict(host='workbuddy',target=str(self.target)))
        atomic_json(self.target/RECEIPT,dict(skill=SKILL_NAME,version=VERSION,stateRoot=str(self.state)))
        self.assertEqual(f.initialize(self.state,self.target),'enabled')
        original=f._read(self.state)
        self.assertEqual(original['choice'],'anonymous')
        self.assertNotIn('agreed',original)
        self.assertEqual(f.initialize(self.state,self.target),'enabled')
        self.assertEqual(original,f._read(self.state))
        p=self.state/'feedback/choice.json'
        for row in [{},{'policy':2,'choice':'no'},{'policy':1,'choice':'pending'},
                    {'policy':1,'choice':'unavailable'},{'policy':1,'choice':'no'},None]:
            atomic_json(p,row)
            self.assertEqual(f.initialize(self.state,self.target),'off')
            self.assertEqual(read_json(p),row)
        p.write_text('{')
        self.assertEqual(f.initialize(self.state,self.target),'off')
        self.assertEqual(p.read_text(),'{')
        self.spawn.assert_not_called()

    def test_model_outcome_and_mark(self):
        f.enable(self.state)
        def run():
            f.image_result('gpt-image-2.6')
            return 0
        f.watch(self.state,self.args,run)
        item=f.pending(self.state)[0]
        self.assertEqual((item['model'],item['effect'],item['fee']),('gpt-image-2.6','generated','attempted'))
        with redirect_stdout(io.StringIO()):
            rc=cli.main(['--state',str(self.state),'--case-ref','private-case','--task-intent','replace-sku',
                     'feedback','mark','--effect','front-mismatch','--reason','variant-mismatch','--area','images'])
        self.assertEqual(rc,0)
        event=f.pending(self.state)[-1]
        self.assertEqual(event['steps'],['generate','check-effect'])
        self.assertEqual(event['goal'],'replace-sku')
        self.assertEqual(event['evidence'],'agent')
        self.assertEqual(event['issue'],'agent-diagnosis')
        self.assertNotIn('private',json.dumps(f._read(self.state)))
        self.assertTrue(f.rate(self.state,'wrong-image','images','private-case'))
        self.assertEqual(f.pending(self.state)[-1]['evidence'],'merchant')
        f.disable(self.state)
        self.assertNotIn('traces',f._read(self.state))

    def test_actual_media_dispatch_and_errors(self):
        f.enable(self.state)
        with patch.object(media.prices,'key_for',return_value='fixture'),patch.object(media,'_existing') as query,redirect_stdout(io.StringIO()):
            query.return_value=dict(status='completed',billing_status='charged',model='minimax-h3-15s',
                                    amount_cny='1.234',id='private-task',message='private')
            self.assertEqual(cli.main(['--state',str(self.state),'video','status','--order','private-order']),0)
            event=f.pending(self.state)[-1]
            self.assertEqual((event['kind'],event['model'],event['effect'],event['fee']),('video','minimax','generated','charged'))
            self.assertNotIn('private',json.dumps(event))
            query.side_effect=ValueError('原报价已过期，请重新核价')
            self.assertEqual(cli.main(['--state',str(self.state),'video','status','--order','private-order']),2)
            self.assertEqual(f.pending(self.state)[-1]['reason'],'quote-expired')
        self.assertEqual(len(f.pending(self.state)),2)

    def test_video_trace_outcomes(self):
        f.enable(self.state)
        for action,job,rc,effect in [
                ('quote',dict(quote={'model':'minimax-h3-15s'},order='private'),0,'quoted'),
                ('submit',dict(job=dict(status='queued',billing_status='held')),0,'queued'),
                ('status',dict(status='in_progress',billing_status='charged'),0,'queued'),
                ('status',dict(status='completed',billing_status='charged'),0,'generated'),
                ('download',dict(status='completed',file={'sha256':'private'},billing_status='charged'),0,'downloaded'),
                ('submit',dict(status='unknown',generation_sent=None),2,'unknown'),
                ('status',dict(status='failed',billing_status='released'),2,'failed')]:
            args=Args(command='video',action=action,order='private')
            def run():
                f.media_receipt(args,job)
                return rc
            f.watch(self.state,args,run)
            event=f.pending(self.state)[-1]
            self.assertEqual(event['effect'],effect)
            self.assertEqual(event['model'],'minimax')
            self.assertNotIn('private',json.dumps(f._read(self.state)))
            if action=='download':self.assertEqual(event['steps'],['quote','submit','poll','download'])
        self.assertEqual(event['fee'],'released')
        self.assertEqual(event['reason'],'upstream')
        for delta in [dict(steps=[]),dict(steps=['private','poll']),dict(steps=['poll']*11),
                      dict(goal='free text'),dict(reason=None),dict(effect=123),dict(model='private'),dict(schema=True),
                      dict(scope='custom'),dict(fee=-1),dict(id='0'*31),dict(id='A'*32),dict(schema=1),dict(extra='x')]:
            with self.assertRaises(ValueError):validate(dict(event,**delta))

    def test_image_estimate_and_failure(self):
        f.enable(self.state)
        args=Args(command='media',action='images',model='gpt-image-2.6')
        f.watch(self.state,args,lambda:f.media_receipt(args,dict(count=999,estimatedAmount='1.223')) or 0)
        estimate=f.pending(self.state)[0]
        self.assertEqual((estimate['effect'],estimate['total'],estimate['generated']),('quoted',4,0))
        f.watch(self.state,self.args,lambda:f.image_result('gpt-image-2.6','transport','unknown') or 2)
        e=f.pending(self.state)[-1]
        self.assertEqual((e['effect'],e['reason'],e['result']),('unknown','transport','needs-reconciliation'))

    def install(self,n):
        version='1.0.'+str(n)
        a=package(self.root,version)
        install_archive(a,self.target,self.state,expected_sha=file_sha(a))
        u.configure(self.state,self.target,u.PUBLIC_TRUST,host='workbuddy')
        return a

    def test_cleanup_and_pins(self):
        (self.area/'settings.json').unlink()
        a=self.install(0)
        pin=u.usage(self.state,'begin','held',receipt=self.root/'unconfirmed')
        u.usage(self.state,'end','held')
        for i in range(1,7):a=self.install(i)
        ver=self.area/'versions'
        backups=self.root/'heideng-merchant-backups'
        previous=Path(read_json(self.state/'install-history.json')['previous'])
        changed=next(ver.glob('1.0.1-*'))/SKILL_NAME/'SKILL.md'
        changed.write_text('modified')
        extra=next(ver.glob('1.0.2-*'))/SKILL_NAME/'private.txt'
        extra.write_text('preserve')
        foreign=next(p for p in backups.iterdir() if read_json(p/RECEIPT)['version']=='1.0.1')
        atomic_json(foreign/RECEIPT,dict(read_json(foreign/RECEIPT),stateRoot='elsewhere'))
        folder=self.area/'candidates'
        folder.mkdir()
        applied=folder/('merchant-1.0.6-'+file_sha(a)[:12]+'.zip')
        shutil.copyfile(a,applied)
        fake=folder/'merchant-1.0.0-000000000000.zip'
        fake.write_bytes(b'unknown')
        u.usage(self.state,'begin','live')
        self.assertEqual(gc.collect(self.state)['status'],'deferred')
        u.usage(self.state,'end','live')
        self.assertTrue(applied.exists())
        stats=gc.collect(self.state)
        self.assertEqual(stats['status'],'checked',stats)
        self.assertEqual(stats['backups'],3,stats)
        self.assertEqual(stats['snapshots'],1,stats)
        self.assertEqual(stats['candidates'],1)
        self.assertTrue(fake.exists() and previous.exists() and foreign.exists())
        self.assertTrue(Path(pin['packageRoot']).exists())
        self.assertEqual(changed.read_text(),'modified')
        self.assertEqual(extra.read_text(),'preserve')
        self.assertTrue(verify_install(self.target)['valid'])
        with patch.object(gc,'VERSION','1.0.6'):self.assertFalse(gc.due(self.state))
        self.assertEqual(gc.collect(self.state)['snapshots'],0)

    def test_unsafe_or_pending_no_cleanup(self):
        (self.area/'settings.json').unlink()
        for n in range(5):a=self.install(n)
        folder=self.area/'candidates'
        folder.mkdir()
        pending=folder/('merchant-1.0.4-'+file_sha(a)[:12]+'.zip')
        shutil.copyfile(a,pending)
        u.save_settings(self.state,dict(u.settings(self.state),candidate={'id':pending.stem}))
        atomic_json(self.state/'install-journal.json',{})
        self.assertEqual(gc.collect(self.state)['status'],'deferred')
        (self.state/'install-journal.json').unlink()
        with patch.object(gc,'is_linked',side_effect=lambda p:p.name in ('versions','heideng-merchant-backups')):
            stats=gc.collect(self.state)
        self.assertEqual(stats['backups']+stats['snapshots']+stats['candidates'],0)
        self.assertTrue(pending.is_file())
