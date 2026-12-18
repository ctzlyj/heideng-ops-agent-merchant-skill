"""Cross-host contracts, static API and batched route parity, no network."""
import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from heideng_merchant import SKILL_NAME
from heideng_merchant import agent_api, hosts, update_client as updater
from heideng_merchant.desk_routes import lookup, lookup_many, _CATALOG
from heideng_merchant.mature_runtime import ROUTES

class Portable(unittest.TestCase):
    def test_host_directories_and_custom_dir(self):
        import install
        with tempfile.TemporaryDirectory()as tmp:
            root=Path(tmp)
            for host,base in [('workbuddy','.workbuddy'),('claude-code','.claude'),('claudecode','.claude'),
                              ('codex','.codex'),('pi','.pi/agent'),('antigravity','.gemini/config'),('universal','.agents')]:
                self.assertEqual(install.target_directory(host,tmp),root/base/'skills'/SKILL_NAME)
                self.assertEqual(updater.initial_trust(host,{}),updater.PUBLIC_TRUST)
            self.assertEqual(install.target_directory('universal',tmp,root/'other'),root/'other'/SKILL_NAME)
            self.assertEqual(updater.initial_trust('joycode',{'original':True}),{'original':True})
            with self.assertRaises(ValueError):hosts.normalize('../outside')
            legacy=root/'.gemini/antigravity/skills'/SKILL_NAME
            legacy.mkdir(parents=True)
            self.assertEqual(install.target_directory('agy',tmp),legacy)
    def test_catalog_does_not_authorize_calls(self):
        z=agent_api.query({'op':'catalog'})
        self.assertEqual(set(z['capabilities']),set(ROUTES))
        self.assertEqual(len(ROUTES),17)
        self.assertFalse(z['executed'])
        self.assertFalse(z['writeAllowed'])
        self.assertTrue(z['extensible'])
        for name in ROUTES:
            v=agent_api.query({'op':'describe','name':name})
            self.assertFalse(v['executed'])
            self.assertEqual(v['entry'],ROUTES[name][1])
            self.assertTrue((Path(__file__).resolve().parents[1]/v['guide']).is_file())
    def test_discovery_never_runs_commands(self):
        cases=[{}, {'op':'write'}, {'op':123}, {'op':None}, {'op':'catalog','extra':True},
               {'op':'describe'},{'op':'describe','name':123},{'op':'describe','name':'stock','extra':1},
               {'op':'summary'},{'op':'summary','receipt':[]},{'op':'summary','receipt':'invalid'},
               {'op':'summary','receipt':{},'extra':'x'},{'op':'describe','name':'../../file'},
               {'op':'run','argv':['--help']},{'op':'routes','queries':['test',False]}]
        with patch('subprocess.run',side_effect=AssertionError('unexpected execution')):
            for case in cases:
                with self.subTest(case=case),self.assertRaises(ValueError):agent_api.query(case)
    def test_exact_route_parity_and_limits(self):
        names=list(_CATALOG)+['上架商品','查下架商品','unknown','上架商品']
        expected=[lookup(q)for q in names]
        self.assertEqual(lookup_many(names)['rows'],expected)
        self.assertEqual(agent_api.query({'op':'routes','queries':names})['rows'],expected)
        for v in [[],['a']*501,'raw',{},['good',1]]:
            with self.assertRaises(ValueError):lookup_many(v)
    def test_receipt_projection_no_raw_echo(self):
        r=agent_api.query({'op':'summary','receipt':{'reconciledBindings':[{'status':'approved','materialType':1002}],'resultFile':'secret-fixture','private':'secret-fixture'}})
        self.assertNotIn('secret-fixture',json.dumps(r))
        self.assertEqual(r['receiptCounts']['textGroupsApproved'],1)
        self.assertFalse(r['wholeShopVerified'])
    def test_existing_routes_unchanged(self):
        root=Path(__file__).resolve().parents[1]
        for folder,entry in ROUTES.values():
            src=root/'mature'/folder
            self.assertTrue((src/entry).is_file())
            self.assertIn(entry,json.loads((src/'provenance.json').read_bytes())['entrypoints'])
        self.assertLess(len((root/'SKILL.md').read_bytes()),9500)
        self.assertLess(len((root/'SKILL.md').read_text(encoding='utf-8').split('---')[1]),1024)
