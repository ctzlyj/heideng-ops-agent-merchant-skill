import unittest
from heideng_merchant.merchant_experience import task_summary

class CheckReceipts(unittest.TestCase):
    def test_local_materials_check_is_independent_of_shop_login_and_generation(self):
        import tempfile, json, io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from heideng_merchant import cli
        with tempfile.TemporaryDirectory() as d, patch('heideng_merchant.runtime_dependencies.ensure_core',
                return_value={'status':'ready','prepared':False}) as core, \
                patch('heideng_merchant.mature_runtime.preflight',return_value={'status':'ready','paidCalls':False}) as probe, \
                patch.object(cli,'run',side_effect=AssertionError('business side effect')),redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['--state',d,'prepare-core','--materials']),0)
            self.assertTrue(json.loads(out.getvalue())['largeRequestBridgeReady'])
            self.assertEqual(probe.call_args.args,('materials',['--check-material-bridge-only']))
            core.assert_called_once()

    def test_one_text_receipt_is_not_image_delivery(self):
        r=task_summary({'reconciledUploads':[], 'reconciledBindings':[{'status':'approved','materialType':1002}]})
        self.assertEqual(r['receiptCounts']['textGroupsApproved'],1)
        self.assertEqual(r['receiptCounts']['imageGroupsApproved'],0)
        self.assertFalse(r['wholeShopVerified'])
        self.assertIn('仅',r['message'])
        self.assertEqual(r['phase'],'receipts-checked')
        self.assertFalse(r['completed'])
        self.assertTrue(r['reconciliationComplete'])

    def test_unverified_coverage_needs_follow_up(self):
        result=task_summary({'status':'completed','coverage':{'status':'verification-unavailable',
                             'allApproved':False},'completedCount':2,'spuCount':2})
        self.assertFalse(result['completed'])
        self.assertTrue(result['needsAgentAction'])

    def test_pending_is_counted_even_in_completed_summary(self):
        result=task_summary({'status':'completed','coverage':{'status':'verified-snapshot',
                             'allApproved':False,'pendingSlots':6,'missingSlots':0,'rejectedSlots':0}})
        self.assertEqual(result['phase'],'waiting-review')
        self.assertFalse(result['completed'])

    def test_rejection_is_not_complete(self):
        r=task_summary({'reconciledBindings':[{'status':'rejected','materialType':36}]})
        self.assertFalse(r['completed'])
        self.assertTrue(r['needsAgentAction'])
        self.assertEqual(r['receiptCounts']['bindingGroupsRejected'],1)

    def test_missing_images_keep_job_open(self):
        r=task_summary({'status':'completed','spuCount':2,'completedCount':2,
             'coverage':{'imageReviewTargets':[{'slot':'white','skuIds':['1','2']}],
                         'preGenerationSlotCounts':{'needs-image-review':2}}})
        self.assertFalse(r['completed'])
        self.assertEqual(r['heldImageSlots'],2)
        self.assertTrue(r['needsAgentAction'])
