"""Synthetic, bounded read workloads without any merchant access."""
import sys, threading, unittest, tempfile, time
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
root=Path(__file__).resolve().parents[1]
scripts=root/'scripts'
if not (scripts/'pop_material_truth.py').is_file():
    scripts=root/'mature'/'materials'/'scripts'
sys.path.insert(0,str(scripts))
import pop_audit_scope as audit
import pop_material_truth as truth
from pop_material_read_checkpoint import MaterialReadCheckpoint

class LargeShopTests(unittest.TestCase):
    def test_graph_memory_failure_is_not_repeated_for_each_sku(self):
        import pop_cutout as cut
        self.addCleanup(cut.reset_runtime)
        cut.reset_runtime()
        with patch.object(cut,'load_verified_session',side_effect=MemoryError()) as load:
            for _ in range(3):
                with self.assertRaisesRegex(cut.CutoutUnavailable,'memory'):
                    cut.infer_alpha(None,cut.CutoutConfig())
            self.assertEqual(load.call_count,1)
            cut.reset_runtime()
            with self.assertRaises(cut.CutoutUnavailable):
                cut.infer_alpha(None,cut.CutoutConfig())
            self.assertEqual(load.call_count,2)

    def test_same_alpha_cannot_be_reused_after_other_failure(self):
        import pop_cutout as cut
        self.addCleanup(cut.reset_runtime)
        cut.reset_runtime()
        cut._alpha_cache['example']=object()
        with patch.object(cut,'load_verified_session',return_value=object()), \
                patch.object(cut,'run_rembg',side_effect=MemoryError()):
            with self.assertRaises(cut.CutoutUnavailable):
                cut.infer_alpha(None,cut.CutoutConfig())
            self.assertEqual(cut._alpha_cache,{})

    def test_no_barrier_between_pages(self):
        advanced=threading.Event()
        first=[]
        seen=[]
        def query(ids,kinds,scope):
            seen.extend(ids)
            if ids[0]=='1':
                first.append(advanced.wait(1.8))
            elif ids[0]=='101':
                advanced.set()
            return [dict(skuId=i, materials=[]) for i in ids]
        requirements={str(i):{31} for i in range(1,161)}
        result=audit.read_materials(SimpleNamespace(sku_materials=query),requirements,RuntimeError,
                                    workers=2,requirements=requirements)
        self.assertEqual(first,[True])
        self.assertCountEqual(seen,requirements.keys())
        self.assertEqual(set(result),set(seen))

    def test_chunk_failure_is_held(self):
        calls=[]
        def query(ids,kinds,scope):
            calls.append(ids[0])
            if ids[0]=='51':raise RuntimeError('no receipt')
            return [dict(skuId=i,materials=[]) for i in ids]
        requirements={str(i):{31} for i in range(1,121)}
        gaps={}
        audit.read_materials(SimpleNamespace(sku_materials=query),requirements,RuntimeError,
                             workers=2,requirements=requirements,read_gaps=gaps)
        self.assertCountEqual(calls,['1','51','101'])
        self.assertEqual(gaps,{str(i):[31]for i in range(51,101)})

    def test_checkpoints_durable_without_recount_per_page(self):
        online=[dict(skuId=str(i),productId='10',status=103) for i in range(1,1251)]
        shop=dict(shopId='21',venderId='22',shopName='synthetic')
        ids=[r['skuId']for r in online]
        bits=[(ids[i:i+50],(31,),1)for i in range(0,len(ids),50)]
        with tempfile.TemporaryDirectory() as d:
            def create(resume):return MaterialReadCheckpoint(Path(d),shop,online,operation='audit',resume=resume,slots={'white':(31,1)},value_for=str)
            cp=create(False)
            with patch.object(cp,'summary',wraps=cp.summary) as summary:
                with self.assertRaisesRegex(RuntimeError,'stop'):
                    with cp.session(bits):
                        for page,kinds,scope in bits[:20]:
                            cp.record(page,kinds,scope,[dict(skuId=s,materials=[])for s in page],[])
                        raise RuntimeError('stop')
                self.assertLess(summary.call_count,12)
            self.assertEqual(cp.last_summary['completeSkuCount'],1000)
            fresh=create(True)
            with fresh.session(bits):
                self.assertEqual(len(fresh.cached_rows(*bits[10])),50)
                self.assertEqual(fresh.cached_rows(*bits[-1]),{})

    def test_parallel_scope_limits_owner_and_unknown(self):
        gate=threading.Event(); signal=[]
        class Client:
            def skus(self,group):
                if group[0]=='1':signal.append(gate.wait(2))
                else:gate.set()
                return [dict(skuId='1'+pid,productId='invalid' if pid=='2' else pid,status=103)
                        for pid in group]
        if not hasattr(truth,'_live_sku_groups'):self.fail('serial pre-generation scope')
        ids=[str(i)for i in range(1,22)]
        agent=SimpleNamespace(READ_CONCURRENCY=2,JdoError=RuntimeError)
        pairs=list(truth._live_sku_groups(Client(),ids,agent))
        self.assertEqual(signal,[True])
        self.assertEqual([pair[0]for pair in pairs],[ids[:10],ids[10:20],ids[20:]])
        self.assertTrue(all(len(pair[0])<=10 for pair in pairs))

    def test_failed_product_page_does_not_drop_other_results(self):
        class Client:
            def skus(self,group):
                if group[0]=='1':raise RuntimeError('missing')
                return [dict(skuId='51',productId='11',status=103)]
        groups=list(truth._live_sku_groups(Client(),[str(i)for i in range(1,12)],
                                           SimpleNamespace(READ_CONCURRENCY=2,JdoError=RuntimeError)))
        self.assertEqual(groups[0][1],[])
        self.assertEqual(groups[1][1][0]['skuId'],'51')

if __name__=='__main__':unittest.main()
