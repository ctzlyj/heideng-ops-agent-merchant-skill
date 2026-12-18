"""No network or real shop data. Use disposable source installations."""
import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from heideng_merchant import update_client as client
from heideng_merchant.safety import SafetyError,atomic_json
from heideng_merchant.distribution import SKILL_NAME
from tests.test_update_loop import package
from heideng_merchant.distribution import install_archive
from heideng_merchant.update_catalog import digest

ROOT=Path(__file__).resolve().parents[1]

class PublicChannelTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.state=self.root/'state'
        self.target=self.root/'skills'/SKILL_NAME
        a=package(self.root,'1.0.0')
        install_archive(a,self.target,self.state,expected_sha=digest(a))
        self.legacy=json.loads((ROOT/'updates/trust.json').read_bytes())
        self.channel=client.initial_trust('workbuddy',self.legacy)

    def test_first_install_uses_pinned_channel(self):
        self.assertEqual(self.channel['ref'],'refs/heads/codex/merchant-stable')
        self.assertNotEqual(self.channel['keys'],self.legacy['keys'])
        self.assertEqual(client.initial_trust('codex',self.legacy),self.channel)
        self.assertEqual(client.initial_trust('joycode',self.legacy),self.legacy)
        client.configure(self.state,self.target,self.channel,host='workbuddy')
        self.assertTrue(client.status(self.state)['enabled'])
        self.assertEqual(client.status(self.state)['channel'],'workbuddy-signed')
        client.set_enabled(self.state,False)
        client.configure(self.state,self.target,self.channel,host='workbuddy')
        self.assertFalse(client.status(self.state)['enabled'])

    def test_opt_in_requires_verified_upgrade_and_resets_only_old_catalog(self):
        client.configure(self.state,self.target,self.legacy,host='workbuddy')
        client.set_enabled(self.state,False)
        current=client.settings(self.state)
        current.update(sequence=81,catalogSha256='last',candidate={'id':'old'},failures=4)
        client.save_settings(self.state,current)
        client.configure(self.state,self.target,self.channel,host='workbuddy')
        self.assertEqual(client.settings(self.state)['trust'],self.legacy)
        with self.assertRaises(SafetyError):client.enable_current_channel(self.state)
        self.assertFalse(client.settings(self.state)['enabled'])
        valid={'valid':True,'receipt':{'sourceCommit':'1'*40}}
        with patch.object(client,'verify_install',return_value=valid):
            client.enable_current_channel(self.state)
        s=client.settings(self.state)
        self.assertEqual(s['trust'],self.channel)
        self.assertTrue(s['enabled'])
        self.assertIsNone(s.get('candidate'))
        self.assertEqual(s.get('sequence',0),0)
        self.assertEqual(s['nextCheckAt'],0)
        self.assertEqual(s['target'],str(self.target.resolve()))
        s.update(sequence=42,catalogSha256='unchanged')
        client.save_settings(self.state,s)
        client.enable_current_channel(self.state)
        self.assertEqual(client.settings(self.state)['sequence'],42)

    def test_verified_workbuddy_install_can_migrate_an_explicit_legacy_target(self):
        client.configure(self.state,self.target,self.legacy,host='explicit-skills-dir')
        client.set_enabled(self.state,False)
        valid={'valid':True,'receipt':{'sourceCommit':'1'*40}}
        with patch.object(client,'verify_install',return_value=valid):
            client.enable_current_channel(self.state,workbuddy_install=True)
        self.assertEqual(client.settings(self.state)['host'],'workbuddy')
        self.assertEqual(client.settings(self.state)['trust'],self.channel)

    def test_foreign_pin_never_migrates(self):
        other=dict(self.legacy,keys={'other':'f'*64})
        client.configure(self.state,self.target,other,host='workbuddy')
        client.set_enabled(self.state,False)
        with self.assertRaises(SafetyError):client.enable_current_channel(self.state)
        self.assertEqual(client.settings(self.state)['trust'],other)
        self.assertFalse(client.settings(self.state)['enabled'])

    def test_only_identical_owned_idle_snapshot_may_stop_its_connector(self):
        from heideng_merchant.installation_guard import quiesce_mature_connector
        from heideng_merchant.distribution import RECEIPT
        from types import SimpleNamespace
        import hashlib
        rel='mature/connection/scripts/linker.py'
        script=self.target/rel
        script.parent.mkdir(parents=True)
        script.write_bytes(b'# fixture')
        receipt=json.loads((self.target/RECEIPT).read_bytes())
        receipt['files'][rel]=hashlib.sha256(script.read_bytes()).hexdigest()
        atomic_json(self.target/RECEIPT,receipt)
        client.configure(self.state,self.target,self.legacy,host='workbuddy')
        snap=Path(client.usage(self.state,'begin','fixture')['packageRoot'])
        foreign=SimpleNamespace(returncode=78)
        with patch('heideng_merchant.mature_runtime.child_environment',return_value={}), \
             patch('heideng_merchant.runtime_dependencies.runtime_python',return_value='python'), \
             patch('subprocess.run',return_value=foreign) as proc:
            with self.assertRaises(SafetyError):quiesce_mature_connector(self.target,self.state)
            self.assertEqual(proc.call_count,1)
            client.usage(self.state,'end','fixture')
            proc.reset_mock()
            proc.side_effect=[foreign,SimpleNamespace(returncode=0)]
            quiesce_mature_connector(self.target,self.state)
            self.assertEqual(Path(proc.call_args.args[0][-1]),snap/rel)
            proc.reset_mock()
            proc.side_effect=[foreign,foreign]
            with self.assertRaises(SafetyError):quiesce_mature_connector(self.target,self.state)
            (snap/rel).write_bytes(b'# changed')
            proc.reset_mock()
            proc.side_effect=[foreign]
            with self.assertRaises(SafetyError):quiesce_mature_connector(self.target,self.state)
            self.assertEqual(proc.call_count,1)

    def test_disabled_or_busy_never_launches_worker(self):
        client.configure(self.state,self.target,self.channel,host='workbuddy')
        with patch.object(client.subprocess,'Popen') as start:
            client.set_enabled(self.state,False)
            client.maybe_schedule(self.state)
            start.assert_not_called()
            client.set_enabled(self.state,True)
            with patch.object(client,'active_usage',return_value=[{'active':True}]):
                client.maybe_schedule(self.state)
            start.assert_not_called()

if __name__=='__main__':unittest.main()
