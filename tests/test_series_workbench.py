"""Use synthetic pages and a disposable registered shop. No browser or merchant account is opened."""
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from heideng_merchant import series_workbench as workbench
from heideng_merchant.safety import atomic_json
from heideng_merchant.shop_workspace import MARKER, verification


class MerchantWorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'HEIDENG_MERCHANT_HOME': str(self.root)}))
        self.shop = {'profile':'fixture-store', 'shopName':'Fixture shop', 'shopId':'71', 'venderId':'91'}
        self.directory = self.root/'browser-profiles'/'fixture'
        self.directory.mkdir(parents=True)
        self.entry = {**self.shop, 'browserProfileDir':str(self.directory), 'browserChannel':'chrome'}
        record = verification(self.shop['profile'], self.shop, self.directory, 'chrome', 'workspace-page')
        self.entry['browserVerification'] = record
        self.registry = self.root/'linker/shops.json'
        atomic_json(self.registry, {'profiles':{self.shop['profile']:self.entry}})
        atomic_json(self.directory/MARKER, record)
        self.page = MagicMock()
        self.page.goto.side_effect = lambda url, **opts: setattr(self.page, 'url', url)
        self.context = MagicMock()
        self.context.new_page.return_value = self.page
        self.opened = self.enterContext(patch.object(workbench, '_owned_context'))
        self.opened.return_value.__enter__.return_value = self.context
        self.live = self.enterContext(patch.object(workbench, 'page_identity', return_value=self.shop))

    def test_verified_profile_gets_one_task_tab(self):
        with workbench.authorized_workbench_page(SimpleNamespace(), self.shop, 'series-management') as page:
            self.assertIs(page, self.page)
            self.assertEqual(page.url, workbench.TOOLBOX)
        self.assertEqual([c.args[0] for c in self.page.goto.call_args_list], [workbench.WORKSPACE_URL,workbench.TOOLBOX])
        self.opened.assert_called_once_with(self.directory, 'chrome')
        self.page.close.assert_called_once()
        self.context.close.assert_not_called()

    def test_wrong_active_store_stops_before_toolbox(self):
        self.live.return_value = {**self.shop,'shopId':'99'}
        with self.assertRaises(workbench.WorkbenchUnavailable):
            with workbench.authorized_workbench_page(SimpleNamespace(), self.shop, 'series-management'):
                self.fail('wrong shop was exposed')
        self.assertEqual([c.args[0] for c in self.page.goto.call_args_list], [workbench.WORKSPACE_URL])

    def test_external_endpoint_shared_profile_and_unbound_draft_are_rejected(self):
        bad = SimpleNamespace(endpoint='http://127.0.0.1:9222')
        draft = SimpleNamespace(apply_id='57', category_id='21',
                                expected_editor_url='https://wares-jdm.jd.com/popPublish/?productId=999')
        for args, purpose in ((bad,'series-management'),(draft,'product-edit')):
            with self.assertRaises(workbench.WorkbenchUnavailable):
                with workbench.authorized_workbench_page(args, self.shop, purpose):
                    self.fail('unbound page was exposed')
        atomic_json(self.registry, {'profiles':{self.shop['profile']:self.entry,'other':{**self.entry,'shopId':'88'}}})
        with self.assertRaises(workbench.WorkbenchUnavailable):
            with workbench.authorized_workbench_page(SimpleNamespace(), self.shop, 'series-management'):
                self.fail('shared profile was exposed')
        self.opened.assert_not_called()

    def test_draft_editor_address_is_bound_to_the_verified_application_and_category(self):
        expected = 'https://wares-jdm.jd.com/popPublish/?categoryId=21&productId=57&isPopApply=1&publishPageType=4'
        args = SimpleNamespace(apply_id='57', category_id='21', expected_editor_url=expected)
        with workbench.authorized_workbench_page(args, self.shop, 'product-edit') as page:
            self.assertEqual(page.url, expected)
