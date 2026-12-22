"""Offline merchant host handoff, identifying the exact SKU original and reviewed bytes."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from tests import test_mature_materials as materials


def stage_reviewed_upload(directory, agent, job, kind, sku_ids, url):
    import pop_visual_quality as quality
    original = directory / 'synthetic-original.png'
    image = directory / '全部图片' / agent.image_names(job.spu_id)[kind]
    image.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (40,40),'teal').save(original)
    Image.new('RGB', (40,40),'white').save(image)
    review = quality.ReviewPool(['fixture'],lambda _,req: {'checks':dict.fromkeys(quality.CHECKS, True),
                                      'reason':'Compared the locally generated synthetic pixels.'})
    receipt = quality.review(directory,job.spu_id,sku_ids,kind,original,image,review)
    assert receipt['status'] == 'accepted'
    agent._save_state(directory / '.state/upload-ledger.json', {'files':{image.name:{
        'status':'accepted', 'url':url, 'sha256':agent._file_sha256(image)}}})


class MerchantVisualHandoff(unittest.TestCase):
    def setUp(self):
        self.materials = materials.MatureMaterialsTests()
        self.materials.setUp()
        self.addCleanup(self.materials.tearDown)
        self.agent = self.materials.agent()

    def test_batch_review_preflights_the_current_task_and_individual_verdicts(self):
        import pop_visual_quality as q
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            rows = []
            for n in range(50):
                task = root / ('group%d' % (n // 5))
                task.mkdir(exist_ok=True)
                ref, candidate = task / 'ref.png', task / ('candidate%d.png' % n)
                for image in (ref, candidate):
                    Image.new('RGB', (16,16), 'red').save(image)
                item = q.review(task, str(100+n), ['7'], 'scene', ref, candidate, None, shop={'shopId':'1'})
                rows.append(dict(requestFile=item['requestFile'], requestFingerprint=item['requestFingerprint'],
                                 checks=dict.fromkeys(q.CHECKS, True), reviewedBy='fixture-host', reason='fixture'))
            file = root / 'batch.json'
            def apply(items):
                file.write_text(json.dumps(items), encoding='utf8')
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(self.agent.main(['visual-quality','--batch-review-file',str(file)]),0)
                return json.loads(out.getvalue())
            for bad in ([], rows + rows[:1], [rows[0],dict(rows[1],checks={})]):
                with self.assertRaises(ValueError):
                    apply(bad)
            self.assertFalse(list(root.rglob('decisions/*.json')))
            reply = apply(rows)
            self.assertEqual((reply['accepted'],reply['rejected'],reply['platformWrites']), (50,0,0))
            self.assertEqual(len(list(root.rglob('decisions/*.json'))), 50)
            self.assertEqual(apply(rows)['accepted'], 50)
            self.assertFalse(list(root.rglob('decision-history/*.json')))
            q.review(task, str(100+n), ['8'], 'scene', ref, candidate, None, shop={'shopId':'1'})
            with self.assertRaises(ValueError):
                apply(rows)
            file = task / 'wrong-scope.json'
            with self.assertRaises(ValueError):
                apply(rows[:1])

    def test_local_host_receives_both_files_and_uses_only_its_own_verdict(self):
        import pop_visual_quality as quality
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            batch = root / '批次001'
            batch.mkdir()
            original = batch / 'original.png'
            edited = batch / 'candidate.png'
            reference_input = batch / 'approved-white.png'
            for path, color in ((original, 'green'), (edited, 'blue'), (reference_input, 'white')):
                Image.new('RGB', (50, 50), color).save(path)
            quality.note_generation_input(batch, '510', 'scene2', reference_input, edited)
            with patch.dict('os.environ', {'HEIDENG_MERCHANT_LTS4AI_API_KEY':'synthetic-only'}), patch('pop_attrs.VisionAttrModel') as internal:
                check = quality.review(batch, '510', ['302'], 'scene2', original, edited,
                                       quality.open_pool(self.agent, allow_internal=False),
                                       shop={'shopId':'fixture-store'})
                internal.assert_not_called()
            self.assertEqual(check['status'], 'review-required')
            handoff = self.agent.merchant_result_summary({'status':'maintenance-incomplete'}, root, 'auto-maintain')
            queue = handoff['visualReview']
            self.assertEqual(queue['requestCount'], 1)
            pending = queue['examples'][0]
            self.assertEqual(pending['skuIds'], ['302'])
            self.assertEqual(pending['referenceFile'], str(original))
            self.assertEqual(pending['candidateFile'], str(edited))
            self.assertEqual(pending['generationInputFile'], str(reference_input))
            self.assertEqual(pending['inspectArguments'][:3], ['run','materials','--'])
            self.assertFalse(quality.accepted(batch, '510', ['302'], 'scene2', edited))
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.agent.main(pending['inspectArguments'][3:]), 0)
            self.assertEqual(json.loads(out.getvalue())['request']['referenceSha256'], pending['referenceSha256'])
            decision = root / 'synthetic-verdict.json'
            decision.write_text(json.dumps({'requestFingerprint':pending['requestFingerprint'],
                'checks':dict.fromkeys(quality.CHECKS, True), 'reason':'Synthetic review of two fixture files.',
                'reviewedBy':'fixture-authorized-workbench'}), encoding='utf-8')
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.agent.main(pending['inspectArguments'][3:]+['--review-file',str(decision)]), 0)
            self.assertEqual(json.loads(out.getvalue())['status'], 'accepted')
            self.assertTrue(quality.accepted(batch, '510', ['302'], 'scene2', edited))
            self.assertFalse(quality.accepted(batch, '510', ['303'], 'scene2', edited))
            self.assertFalse(self.agent.visual_review_handoff(root))
            Image.new('RGB', (50,50), 'black').save(reference_input)
            self.assertFalse(quality.accepted(batch, '510', ['302'], 'scene2', edited))

    def test_legacy_url_is_neither_a_review_nor_a_receipt_for_another_sku(self):
        import pop_visual_quality as quality
        a = self.agent
        url = 'https://img14.360buyimg.com/imgzone/fixture.jpg'
        job = a.SpuJob('44','12','fixture',('12','21'),(('12','first'),('21','second')))
        seed = {'uploaded_urls':{'white':url}}
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(quality.proven_url(directory, None, job, 'white', ['12'], seed, a))
            seed['approvedImageSources']={'white':{'source':'platform-approved','spuId':'44','kind':'white','skuIds':['21'],'url':url}}
            self.assertFalse(quality.proven_url(directory, None, job, 'white', ['12'], seed, a))
            self.assertTrue(quality.proven_url(directory, None, job, 'white', ['21'], seed, a))


if __name__ == '__main__':
    unittest.main()
