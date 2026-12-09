"""Exercise the repair-rejected CLI and native submission through synthetic shop data."""

from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import unittest

ROOT = Path(__file__).resolve().parents[1]
MERCHANT = (ROOT/'mature').is_dir()
SCRIPTS = ROOT/('mature/materials/scripts' if MERCHANT else 'scripts')
sys.path.insert(0, str(SCRIPTS))
import jd_material_agent as agent
import pop_browser as browser
import pop_repair as repair


IDENTITY = {'shopName':'样例灯具店','shopId':'31','venderId':'91'}


def material(kind, sku, status):
    material_type, order = agent.JDO_MATERIAL_SLOTS[kind]
    return {'materialType':material_type, 'order':order, 'status':status,
            'imageMaterial':{'skuImages':[{'imgUrl':f'https://img14.360buyimg.com/imgzone/jfs/{sku}-{kind}.jpg','index':1}]}}


class JingmaiSubmitTests(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        # main() dispatches through sys.modules; earlier regression fixtures may reload these modules.
        self.stack.enter_context(patch.dict(sys.modules, {
            'jd_material_agent': agent, 'pop_browser': browser, 'pop_repair': repair,
        }))
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.ledger = self.root/'ledger.json'
        self.profile = self.root/'browser'
        self.profile.mkdir()
        self.rows = [{'skuId':'1','productId':'9','slots':{
            'transparent':{'state':'rejected','auditReasons':['您好，抠图损坏，有疑问']},
            'white':{'state':'approved'}}}]
        self.live = {'1':[material('white','1',4),material('transparent','1',5)],
                     '2':[material('transparent','2',3)]}
        self.client = self.stub(agent, 'JdoClient')
        self.client.return_value.seller_info.return_value = IDENTITY
        self.client.return_value.skus.return_value = [
            {'productId':'9','skuId':'1'}, {'productId':'9','skuId':'2'},
        ]
        self.stub(agent, 'audit_pop_coverage', return_value={'rows':self.rows})
        self.stub(agent, '_query_binding_materials', side_effect=lambda _client, ids, **_: {
            sku:self.live[sku] for sku in ids})
        self.stub(repair, 'jingmai_ledger_path', return_value=self.ledger)
        self.model = self.stub(agent, 'ModelClient', side_effect=AssertionError('free repair used a model'))
        self.submit = self.stub(browser, 'submit_jingmai_repair_batch', side_effect=self.accept)
        if MERCHANT:
            from heideng_merchant import mature_runtime, merchant_tasks
            self.resolver = self.stub(mature_runtime, 'registered_browser_profile', return_value=self.profile)
            self.stub(merchant_tasks, 'register_repair_task')
        else:
            import pop_workflow
            self.resolver = self.stub(pop_workflow, 'registered_browser_profile', return_value=self.profile)

    def stub(self, module, name, **options):
        return self.stack.enter_context(patch.object(module, name, **options))

    def accept(self, profile, chunk, mode, **options):
        self.assertEqual(Path(profile),self.profile)
        self.assertEqual(chunk, {'9':['1']})
        self.assertEqual(mode, 'transparent-sku-white')
        self.assertEqual(options['expected_shop_id'], IDENTITY['shopId'])
        self.assertEqual(options['expected_shop_name'], IDENTITY['shopName'])
        self.assertEqual(options['protected_skus'], ['2'])
        intent = json.loads(self.ledger.read_text(encoding='utf8'))
        self.assertEqual(intent['attempts']['1:transparent']['status'],'intent')
        receipt = {'status':'task-accepted','skuIds':['1','2'],'previewFailures':{},'shopId':IDENTITY['shopId']}
        options['receipt_path'].write_text(json.dumps(receipt),encoding='utf8')
        return receipt

    def invoke(self, out, *flags):
        args = ['repair-rejected','--profile','fixture','--expected-shop-name',IDENTITY['shopName'],
                '--output-dir',str(out),'--confirm','AUTO_MAINTAIN',*flags]
        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = agent.main(args)
        return exit_code,json.loads(stdout.getvalue())

    def test_cli_preview_then_explicit_submit_and_cross_directory_readback(self):
        out = self.root/'original-run'
        code,_ = self.invoke(out)
        preview = json.loads((out/'repair-result.json').read_text(encoding='utf8'))
        self.assertEqual(code, 2)
        self.assertEqual(preview['jingmaiFirst']['tasks'][0]['status'],'candidate-preview-required')
        self.assertEqual(preview['jingmaiFirst']['tasks'][0]['skuIds'], ['1'])
        self.submit.assert_not_called()
        first,receipt = self.invoke(out,'--jingmai-submit')
        self.assertEqual(first,0)
        self.assertEqual(receipt['status'],'jingmai-submitted-awaiting-review')
        self.assertEqual(receipt['jingmaiFirst']['submittedSlots'],1)
        self.assertTrue(receipt['noPaidGeneration'])
        ledger = json.loads(self.ledger.read_text(encoding='utf8'))
        self.assertEqual(list(ledger['attempts']), ['1:transparent'])
        self.assertEqual(ledger['tasks'][0]['acceptedSkuIds'],['1'])
        self.live['1'][1]['status'] = 3
        repeat,result = self.invoke(self.root/'new-run','--jingmai-submit')
        self.assertEqual(repeat,0)
        self.assertEqual(result['status'],'jingmai-submitted-awaiting-review')
        self.submit.assert_called_once()
        self.model.assert_not_called()

    def test_unknown_platform_write_does_not_replay_from_another_directory(self):
        def unknown(*_args, receipt_path, **_kwargs):
            receipt_path.write_text(json.dumps({'status':'unknown'}),encoding='utf8')
            raise OSError('response lost')
        self.submit.side_effect = unknown
        for run in ('first','second'):
            code,receipt = self.invoke(self.root/run,'--jingmai-submit')
            self.assertEqual(code,2)
            self.assertEqual(receipt['status'],'jingmai-reconciliation-required')
        self.submit.assert_called_once()
        self.model.assert_not_called()

    def test_unprotected_sibling_fails_before_browser(self):
        self.live['2'][0]['status'] = 5
        code, receipt = self.invoke(self.root/'outside','--jingmai-submit')
        self.assertEqual(code,2)
        self.assertEqual(receipt['status'],'jingmai-submit-blocked')
        self.submit.assert_not_called()
        self.model.assert_not_called()

    def test_flags_cannot_enable_paid_adapter_or_override_verified_profile(self):
        with self.assertRaisesRegex(ValueError,'仅用于免费'):
            self.invoke(self.root/'paid','--jingmai-submit','--joyagent-adapter','foreign.json')
        with self.assertRaisesRegex(ValueError,'已登记浏览器'):
            self.invoke(self.root/'profile','--jingmai-submit','--profile-dir',str(self.root/'other'))
        self.submit.assert_not_called()
        self.model.assert_not_called()

    def test_proven_pre_send_failure_remains_retryable(self):
        self.submit.side_effect = OSError('browser unavailable before creating a receipt')
        code,receipt = self.invoke(self.root/'blocked','--jingmai-submit')
        self.assertEqual(code,2)
        self.assertEqual(receipt['status'],'jingmai-submit-blocked')
        self.assertEqual(self.submit.call_count,2)
        self.assertEqual(json.loads(self.ledger.read_text(encoding='utf8'))['attempts'],{})
        self.submit.side_effect = self.accept
        code,_ = self.invoke(self.root/'recovered','--jingmai-submit')
        self.assertEqual(code,0)
