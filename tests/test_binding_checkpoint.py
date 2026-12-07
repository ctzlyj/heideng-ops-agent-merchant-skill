"""Test exact per-chunk evidence and bounded whole-task writes through the binding executor."""
from contextlib import contextmanager
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts' if (ROOT/'scripts/jd_material_agent.py').is_file() else ROOT/'mature/materials/scripts'
sys.path.insert(0, str(SCRIPTS))
# Other release tests load the same script under a separate module named jd_material_agent.
# Keep the dataclass and the injected business module paired throughout test discovery.
spec = importlib.util.spec_from_file_location('checkpoint_fixture_agent', SCRIPTS/'jd_material_agent.py')
agent = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = agent
spec.loader.exec_module(agent)

NORMAL_ENTRY = None


@contextmanager
def prepared_shop(products, skus):
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        jobs = []
        for p in range(products):
            ids = tuple(str(100000 + p * skus + i) for i in range(skus))
            jobs.append(agent.SpuJob(str(100+p), ids[0], 'sample', ids,
                                     tuple((sku, 'synthetic title') for sku in ids), short_title_sku_ids=ids))
        jobs = tuple(jobs)
        prepared = agent.PreparedSource('jdo-pop', 'JDO', (), (), jobs, products * skus, 0, 0)
        state_path = root/'.state/task.json'
        def item():
            urls = {kind:'https://img14.360buyimg.com/imgzone/jfs/'+kind+'.png'
                    for kind in ('white','transparent','scene1','scene2','selling')}
            return {'uploaded_urls':urls, 'selling_points':['point 1','point 2','point 3']}
        if __package__:
            from .visual_review_fixture import original_approved_sources
        else:
            from visual_review_fixture import original_approved_sources
        state = {'jobs': {j.spu_id: original_approved_sources(item(), j.spu_id, j.sku_ids) for j in jobs}}
        agent._bind_state(state, prepared, state_path)
        client = Mock()
        remote = {}
        def read(ids, kinds, _):
            return [{'skuId': sku, 'materials': [r for r in remote.get(str(sku), []) if r['materialType'] in kinds]}
                    for sku in ids]
        def write(body):
            for item in body['skuMaterials']:
                remote.setdefault(str(item['skuId']), []).extend(dict(row, status=3) for row in item['materials'])
            return {'accepted': len(body['skuMaterials'])}
        client.sku_materials.side_effect = read
        client.bind_sku_materials.side_effect = write
        plan = agent.prepare_material_binding_plan(client, prepared, root)
        yield root, state_path, plan, client


class CheckpointTests(unittest.TestCase):
    def test_whole_task_writes_do_not_scale_with_number_of_bindings_or_chunks(self):
        with prepared_shop(3, 125) as (root, state_path, plan, client):
            with patch.object(agent, '_save_state', wraps=agent._save_state) as save:
                result = agent.execute_material_binding_plan(client, plan)
            self.assertEqual((result.submitted_types, result.pending_spus), (15, 3))
            self.assertEqual(client.bind_sku_materials.call_count, 45)
            self.assertLessEqual(save.call_count, 4)
            raw = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertNotIn('bindingCheckpoint', raw)
            for item in raw['jobs'].values():
                for row in item['material_bindings'].values():
                    self.assertEqual([chunk['receipt']['accepted'] for chunk in row['chunks']], [50, 50, 25])

    def test_crashed_second_chunk_is_unknown_and_third_is_never_inferred(self):
        with prepared_shop(1, 125) as (root, state_path, plan, client):
            client.bind_sku_materials.side_effect = [{'accepted': 50}, KeyboardInterrupt()]
            with self.assertRaises(KeyboardInterrupt):
                agent.execute_material_binding_plan(client, plan)
            snapshot = state_path.read_bytes()
            self.assertEqual(json.loads(snapshot)['bindingCheckpoint']['status'], 'intent')
            for _ in range(2):
                state = agent._load_state(state_path)
                row = state['jobs'][plan.prepared.jobs[0].spu_id]['material_bindings']['31']
                self.assertEqual([chunk['status'] for chunk in row['chunks']], ['accepted', 'intent'])
                self.assertEqual([len(chunk['body']['skuMaterials']) for chunk in row['chunks']], [50, 50])
                self.assertEqual(row['chunks'][0]['receipt'], {'accepted': 50})
            import pop_scope
            scope = pop_scope.make_scope(plan.prepared, agent=agent)
            coverage = pop_scope.legacy_report(scope, [root], agent=agent)
            self.assertEqual((coverage['counts']['accepted'], coverage['counts']['unknown']), (50, 50))
            if NORMAL_ENTRY:
                source = root/'synthetic-source.xlsx'
                source.write_bytes(b'synthetic frozen source fingerprint')
                parent = {'formatVersion':1, 'businessMode':'pop', 'prepared':agent._prepared_payload(plan.prepared),
                          'taskSignature':agent._task_signature(plan.prepared), 'coverageScope':scope,
                          'sourceWorkbook':{'path':str(source), 'sha256':agent._file_sha256(source)}}
                parent['planHash'] = agent._auto_maintain_plan_hash(parent)
                parent_file = root/'parent-plan.json'
                parent_file.write_text(json.dumps(parent), encoding='utf-8')
                entry = [value.replace('{state}', str(root)) for value in NORMAL_ENTRY]
                result = subprocess.run([*entry,'coverage-summary','--parent-plan',str(parent_file),
                                         '--child-dir',str(root),'--report',str(root/'coverage.json')],
                                        env={**os.environ, 'PYTHONUTF8':'1'},capture_output=True,timeout=120)
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8',errors='replace')[-2000:])
                self.assertEqual(json.loads((root/'coverage.json').read_bytes())['counts'], coverage['counts'])
            self.assertEqual(state_path.read_bytes(), snapshot)
            checkpoint = next(state_path.parent.glob('binding-*.sqlite3'))
            # Kill an actual writer with dirty pages already spilled to disk. Its uncommitted
            # update must be rolled back and the last accepted chunk must still be readable.
            interrupted = subprocess.run([sys.executable, '-c',
                "import os,sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('PRAGMA cache_size=8'); "
                "c.execute('BEGIN IMMEDIATE'); c.execute('UPDATE bindings SET request=zeroblob(3000000)'); "
                "os._exit(21)", str(checkpoint)], timeout=15)
            self.assertEqual(interrupted.returncode, 21)
            recovered = agent._load_state(state_path)['jobs'][plan.prepared.jobs[0].spu_id]['material_bindings']['31']
            self.assertEqual([chunk['status'] for chunk in recovered['chunks']], ['accepted', 'intent'])
            checkpoint.write_bytes(b'invalid')
            with self.assertRaises(ValueError):
                agent._load_state(state_path)
            checkpoint.unlink()
            with self.assertRaises(ValueError):
                agent._load_state(state_path)
            self.assertEqual(client.bind_sku_materials.call_count, 2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--entry-json', help='Normal consumer command prefix; {state} is a disposable task root')
    args = parser.parse_args()
    NORMAL_ENTRY = json.loads(args.entry_json) if args.entry_json else None
    unittest.main(argv=[__file__])
