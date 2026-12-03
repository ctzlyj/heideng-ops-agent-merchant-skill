"""Exercise the merchant's reviewed image continuation through a clean offline install."""
from hashlib import sha256
import json
import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from pop_material_truth_contract import launcher


class ReviewedGroupEntryTests(unittest.TestCase):
    def test_only_one_reviewed_slot_can_reach_the_normal_merchant_quote(self):
        with tempfile.TemporaryDirectory(prefix='merchant-visual-') as directory:
            state = Path(directory)
            tools = state / 'tools'
            tools.mkdir()
            (state / 'calls').mkdir()
            cli = launcher(tools)
            (tools / 'official.json').write_text(json.dumps({'root': 'tools', 'executable': cli.name,
                'executableSha256': sha256(cli.read_bytes()).hexdigest()}), encoding='utf8')
            env = {**os.environ, 'HEIDENG_MERCHANT_HOME': str(state), 'JDO_CLI_PATH': str(cli), 'PYTHONUTF8': '1'}
            prefix = [sys.executable, str(TESTS / 'test_shared_pop_audit.py'), '--installed', str(state)]
            parent = state / 'parent'
            (state / 'case').write_text('multi-appearance', encoding='utf8')

            def run(*args, expected=True):
                result = subprocess.run([*prefix, *map(str, args)], env=env, capture_output=True, text=True,
                                        encoding='utf8', errors='replace', timeout=180)
                if not expected:
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    return
                self.assertIn(result.returncode, (0, 2), (result.stdout[-500:], result.stderr[-600:]))
                self.assertTrue(result.stdout.strip(), result.stderr[-600:])
                value = json.loads(result.stdout)
                return json.loads(Path(value['resultFile']).read_bytes()) if value.get('resultFile') else value

            shop = ['--profile', 'fixture', '--expected-shop-name', 'synthetic']
            run('plan-auto-maintain', '--output-dir', parent, '--target-spu-id', '510', *shop)
            plan_path = parent / '自动维护计划.json'
            original = plan_path.read_bytes()
            source = json.loads(original)
            targets = source['prepared']['coverage']['imageReviewTargets']
            slots = next(record for record in targets if record['slot'] == 'scene2')
            self.assertEqual(slots['nextAction'], 'prepare-reviewed-material-group')
            ref_path = state / 'lamp.png'
            Image.new('RGB', (64, 64), 'white').save(ref_path)
            digest = sha256(ref_path.read_bytes()).hexdigest()
            review = {'parentPlanHash': source['planHash'],
                      'group': {'groupId': 'arm', 'spuId': '510', 'skuIds': ['11002'], 'slots': ['scene2'],
                                'referencePath': str(ref_path), 'referenceSha256': digest,
                                'review': {'appearance': 'Aluminium finish', 'components': 'Articulated arm',
                                           'quantity': 'One lamp', 'slotApplicability': {'scene2': 'Desk lamp detail'},
                                           'skuReferences': {'11002': {'path': str(ref_path), 'sha256': digest,
                                                                       'sourceUrl': slots['references']['11002']}}}}}
            request = state / 'review.json'

            def prepare(data, expected=True):
                request.write_text(json.dumps(data), encoding='utf8')
                return run('prepare-reviewed-material-group', '--parent-dir', parent, '--review-file', request,
                           *shop, expected=expected)

            without_evidence = copy.deepcopy(review)
            without_evidence['group']['review']['slotApplicability'] = {}
            prepare(without_evidence, expected=False)
            outside = copy.deepcopy(review)
            outside['group']['slots'] = ['white']
            prepare(outside, expected=False)
            result = prepare(review)
            self.assertEqual(result['status'], 'reviewed-group-planned')
            self.assertEqual((result['platformWrites'], result['paidRequests']), (0, 0))
            self.assertEqual(prepare(review)['plan'], result['plan'])
            overlap = copy.deepcopy(review)
            overlap['group']['groupId'] = 'another'
            prepare(overlap, expected=False)
            self.assertEqual(plan_path.read_bytes(), original)
            child = Path(result['outputDir'])
            jobs = json.loads(Path(result['plan']).read_bytes())['prepared']['jobs']
            self.assertEqual([(j['spu_id'], j['target_slots'], j['scene_orders']) for j in jobs],
                             [('510', {'11002': ['scene2']}, [2])])
            quoted = run(*result['nextArguments'])
            self.assertEqual(quoted['status'], 'fee-approval-required', quoted)
            quote = json.loads((child / '.state/image-fee-quote.json').read_bytes())
            self.assertEqual(quote['units'], ['510/scene2'])
            self.assertEqual(quote['maxRequestsSuggested'], 1)
            self.assertFalse((child / '.state/paid-image-budget.json').exists())
            # Tampering with an already frozen reference cannot advance the original child.
            frozen_ref = child / '.state/reviewed-visual' / (digest + '.image')
            frozen_ref.write_bytes(b'changed')
            run(*result['nextArguments'], expected=False)
            self.assertFalse((child / '.state/paid-image-budget.json').exists())
            frozen_ref.write_bytes(ref_path.read_bytes())
            (state / 'case').write_text('complete', encoding='utf8')
            completed = run(*result['nextArguments'])
            self.assertEqual(completed['coverage']['preGenerationSlotCounts'], {'approved': 1}, completed)
            calls = [json.loads(path.read_text(encoding='utf8')) for path in (state / 'calls').glob('*.json')]
            self.assertTrue(calls and all(row[0] == 'GET' for row in calls))
            self.assertEqual(plan_path.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
