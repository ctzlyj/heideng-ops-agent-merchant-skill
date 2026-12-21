"""Offline contract tests for bounded mature listing reuse (no live services)."""
from tests.fee_consent import isolated_fees, signed_fixture
from argparse import Namespace
import copy
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "mature" / "listing"
SCRIPTS = BUNDLE / "scripts"


def module(name):
    sys.path.insert(0, str(SCRIPTS))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(SCRIPTS))


def jpeg(size=(1024, 1024)):
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, "JPEG")
    return out.getvalue()


def manifest():
    return {"category": {"id": 1}, "product": {
        "productKey": "TEST", "title": "测试收纳架", "brandId": -1,
        "sevenDayReturnCode": "1", "freightTemplateId": "12",
        "includeSizeSaleAttribute": False,
        "saleAttributeComponents": {"style": {"componentCode": "sale-prop-2", "attrName": "规格"}},
    }, "skus": [
        {"skuKey": "one", "jdPrice": "10.50", "stock": 12, "vendorSku": "A-1",
         "styleAlias": "白色", "sizeAlias": "小", "styleMappingId": "color-a", "sizeMappingId": "size-a",
         "styleOrder": 1, "sizeOrder": 1, "enabled": True, "skuAttributes": []},
        {"skuKey": "two", "jdPrice": "20.75", "stock": 8, "vendorSku": "A-2",
         "styleAlias": "黑色", "sizeAlias": "大", "styleMappingId": "color-b", "sizeMappingId": "size-b",
         "styleOrder": 2, "sizeOrder": 2, "enabled": True, "skuAttributes": []}],
        "images": [
            {"role": "spu_main", "order": 1, "upload": {"imgUrl": "jfs/main.jpg"}},
            {"role": "sku_main", "skuKey": "one", "order": 1, "upload": {"imgUrl": "jfs/a.jpg"}},
            {"role": "sku_main", "skuKey": "two", "order": 1, "upload": {"imgUrl": "jfs/b.jpg"}},
            {"role": "detail", "order": 1, "upload": {"imgUrl": "jfs/detail.jpg"}}],
        "categoryAttributes": []}


def detail():
    return {"productInfo": {"productId": 123, "categoryDetail": {"lastCategoryId": 1}},
        "material": {"mainImages": [
            {"uuid": "color-a", "imageInfoList": [{"imgUrl": "jfs/a.jpg", "orderSort": 1}]},
            {"uuid": "color-b", "imageInfoList": [{"imgUrl": "jfs/b.jpg", "orderSort": 1}]}]},
        "skuList": [{"skuId": 1, "priceInfo": {"jdPrice": 10.50}},
                    {"skuId": 2, "priceInfo": {"jdPrice": 20.75}}]}


def sanitized_env(home):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT", "TEMP", "TMP"}}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    return env


from tests.fee_consent import offline_prices as setUpModule

class MatureListingTests(unittest.TestCase):
    def test_full_edit_requires_second_confirmation_for_missing_target_template_identity(self):
        cli = module('jdo_listing_mvp')
        module('matrix_listing')
        fields = [{'componentCode': 'SkuId', 'value': 7}, {'componentCode': 'SkuUUid', 'value': '7'},
                  {'componentCode': 'VenderCategoryValue', 'value': [{'componentCode': 'sale-prop-1',
                   'properties': [{'key': 'mappingId', 'value': 'existing-color'}]}]}]
        schema = [{'componentCode': 'SKUS', 'value': [{'componentCode': 'SKU', 'value': fields}]}]
        template_without_identity = [{'componentCode': 'SKUS', 'childrenComponents': [fields[-1]]}]

        def get(_skill, url, params):
            self.assertEqual(params['productId'], 123)
            if url.endswith('/product-schemas'):
                self.assertEqual(params['lastCategoryId'], target_category)
                return {'data': [json.dumps(template_without_identity)] if target_category == 1 else [
                    {'productId': 123, 'lastCategoryId': 2, 'componentList': template_without_identity}]}
            return {'data': detail()}

        marker = '旧链接将失效，需重新生成新 SKU ID'
        for target_category in (1, 2):
            with self.subTest(target_category=target_category), tempfile.TemporaryDirectory() as d, \
                    patch.object(cli, 'get', side_effect=get), \
                    patch.object(cli, 'active_jdo_profile', return_value='merchant-test'), \
                    patch.object(cli, 'recheck_verified_jdo_store'), \
                    patch.object(cli, 'require_verified_jdo_store', return_value={'profile': 'merchant-test'}), \
                    patch.object(cli, '_invoke_with_official_cli', return_value={'data': {'productId': 123}}) as submit:
                path = Path(d) / 'edit.json'
                body = {'productApplyDTO': {'productId': 123, 'categoryDTO': {'lastCategoryId': target_category}},
                        'schema': json.dumps(schema)}
                path.write_text(json.dumps(body), encoding='utf-8')
                if target_category == 1:
                    with self.assertRaisesRegex(cli.JdoError, marker):
                        cli.run_jdo_large(url='/rest/sp-product/v0/product-applies', method='POST', body_path=path,
                                          skill_id='jdo-product-publish', yes=True)
                args = Namespace(profile='merchant-test', product_id=123, body=path, output=path.with_name('result.json'),
                                 confirm='EDIT_EXISTING_PRODUCT', confirm_sku_rebuild='')
                with self.assertRaisesRegex(cli.JdoError, marker) as first:
                    cli.command_edit_product(args)
                self.assertFalse(path.with_name('edit.submit-state.json').exists())
                args.confirm_sku_rebuild = str(first.exception).rsplit(' ', 1)[1]
                path.write_text(json.dumps(body, indent=2), encoding='utf-8')
                with self.assertRaisesRegex(cli.JdoError, marker):
                    cli.command_edit_product(args)
                path.write_text(json.dumps(body), encoding='utf-8')
                submit.assert_not_called()
                self.assertFalse(path.with_name('edit.submit-state.json').exists())
                self.assertEqual(cli.command_edit_product(args), 0)
                self.assertEqual(json.loads(submit.call_args.kwargs['body']), body)

    def test_full_edit_dispatch_blocks_empty_sale_mapping_even_with_sku_identity(self):
        cli = module('jdo_listing_mvp')
        for mapping in ('', ' ', None):
            with self.subTest(mapping=mapping), patch.object(cli, 'active_jdo_profile', return_value='merchant-test'), \
                    patch.object(cli, 'recheck_verified_jdo_store'), patch.object(cli, 'get', return_value={'data': detail()}), \
                    patch.object(cli, '_invoke_with_official_cli') as submit:
                fields = [{'componentCode': 'SkuId', 'value': 7}, {'componentCode': 'SkuUUid', 'value': '7'},
                          {'componentCode': 'VenderCategoryValue', 'value': [{'componentCode': 'sale-prop-1',
                           'properties': [{'key': 'mappingId', 'value': mapping}]}]}]
                body = {'productApplyDTO': {'productId': 123, 'categoryDTO': {'lastCategoryId': 1}}, 'schema': json.dumps([
                    {'componentCode': 'SKUS', 'value': [{'componentCode': 'SKU', 'value': fields}]}])}
                with self.assertRaisesRegex(cli.JdoError, 'mappingId 必须非空'):
                    cli.run_jdo_large(url='/rest/sp-product/v0/product-applies', method='POST', body_text=json.dumps(body),
                                      skill_id='jdo-product-publish', yes=True)
                submit.assert_not_called()

    def test_real_source_aliases_and_optional_merchant_codes_survive_draft_creation(self):
        mover = module("jd_product_mover")
        for alias in ("10×20毫米", "10×20×30cm", "30×40cm 双只装", "30×40cm 单只装", "【A】*/："):
            self.assertEqual(mover.normalize_dimension_alias(alias), alias)
        self.assertEqual(mover.split_style_and_size("硬款10×20×30毫米", "原款"), ("硬款", "10×20×30毫米"))
        cli = module("jdo_listing_mvp")
        data = manifest()
        data["product"].pop("freightTemplateId")
        data["product"].pop("sevenDayReturnCode")
        data["skus"][0]["vendorSku"] = "000134"
        del data["skus"][1]["vendorSku"]
        top = {part["componentCode"]: part["value"] for part in cli.build_publish_schema(data)}
        rows = [{part["componentCode"]:part["value"] for part in row["value"]} for row in top["SKUS"]]
        self.assertEqual(rows[0]["SkuVendorSku"], "000134")
        self.assertNotIn("SkuVendorSku", rows[1])
        self.assertNotIn("WareTransport", top)
        self.assertNotIn("WareSevenDayReturn", top)
        data["skus"][1]["vendorSku"] = "000134"
        ref = {"category":{"id":1}, "componentCatalog":[]}
        errors,_ = cli.validate_manifest(Path("local/listing.json"), data, ref, planned=True)
        self.assertFalse(any("编码" in error or "运费" in error or "退货" in error for error in errors))
        del data["skus"][1]["vendorSku"]
        ref["componentCatalog"] = [{"path":"root/SKUS","componentCode":"SkuVendorSku","required":True},
                                   {"path":"root","componentCode":"WareTransport","required":True}]
        errors,_ = cli.validate_manifest(Path("local/listing.json"), data, ref, planned=True)
        self.assertTrue(any("商家编码" in error for error in errors))
        self.assertTrue(any("运费模板" in error for error in errors))

    def test_photo_verification_pairs_by_all_sale_axes_with_duplicate_or_swapped_codes(self):
        pl = module("photo_listing")
        sizes = ("10×20毫米 单只", "10×20毫米 双只")
        rows = [{"skuKey":str(i), "vendorSku":"001", "saleValues":[
            {"componentCode":"sale-prop-9","alias":size}]} for i,size in enumerate(sizes)]
        remote = [{"skuId":i+10, "outerId":"001", "saleAttrs":[{"attrId":9,"attrValueAlias":size}]}
                  for i,size in reversed(list(enumerate(sizes)))]
        pairs,issues = pl.match_published_variants({"product":{}, "skus":rows},remote)
        self.assertFalse(issues)
        self.assertEqual({key:item["skuId"] for key,item in pairs.items()}, {"0":10,"1":11})
        remote[0]["saleAttrs"] = remote[1]["saleAttrs"]
        pairs,issues = pl.match_published_variants({"product":{}, "skus":rows},remote)
        self.assertTrue(issues)
        self.assertEqual(pairs,{})

    def test_real_builder_preserves_optional_logistics_without_inventing(self):
        cli = module("jdo_listing_mvp")
        m = manifest(); before = copy.deepcopy(m)
        m["product"].update(packageLengthMm=240, packageWidthMm=180, packageHeightMm=60, weightKg="0.400")
        rows = {r["componentCode"]: r.get("value") for r in cli.build_publish_schema(m)}
        self.assertEqual([rows[c] for c in ("WareLength", "WareWide", "WareHeight", "WareWeight")],
                         ["240", "180", "60", "0.400"])
        m = before; m["product"].pop("freightTemplateId")
        codes = {r["componentCode"] for r in cli.build_publish_schema(m)}
        self.assertFalse(codes & {"WareLength", "WareWide", "WareHeight", "WareWeight", "WareTransport"})

    def test_real_multi_sku_builder_keeps_prices_stock_codes_and_color_bindings(self):
        cli = module("jdo_listing_mvp"); m = manifest(); original = copy.deepcopy(m)
        rows = {r["componentCode"]: r.get("value") for r in cli.build_publish_schema(m)}
        skus = [{r["componentCode"]: r.get("value") for r in sku["value"]} for sku in rows["SKUS"]]
        self.assertEqual([(s["SkuJdprice"], s["SkuStockNum"], s["SkuVendorSku"]) for s in skus],
                         [("10.50", 12, "A-1"), ("20.75", 8, "A-2")])
        props = [{p["key"]: p["value"] for p in s["SkuMainImage"][0]["properties"]} for s in skus]
        self.assertEqual([(p["imgUrl"], p["colorId"]) for p in props],
                         [("jfs/a.jpg", "color-a"), ("jfs/b.jpg", "color-b")])
        self.assertEqual(m, original)
        editor = [{p["key"]: p["value"] for p in r["properties"]} for r in rows["WareEditor"]]
        self.assertEqual([e["userAgent"] for e in editor], ["pc", "mobile"])
        self.assertTrue(all("detail.jpg" in e["desc"] for e in editor))

    def test_image_patch_preserves_other_groups_and_verifies_price_safety(self):
        p = module("image_patch_update"); before = detail(); original = copy.deepcopy(before)
        body, summary = p.build_image_patch_payload(before, {"jfs/a.jpg": "jfs/new-a.jpg"})
        self.assertEqual(body["opType"], 3); self.assertEqual(summary["replaced"], 1)
        self.assertEqual(before, original)
        groups = [json.loads(r["value"]) for r in body["patchOperationList"]]
        props = [{p["key"]: p["value"] for p in g["value"][0]["properties"]} for g in groups]
        self.assertEqual([(p["imgUrl"], p["colorId"]) for p in props],
                         [("jfs/new-a.jpg", "color-a"), ("jfs/b.jpg", "color-b")])
        after = copy.deepcopy(before); after["material"]["mainImages"][0]["imageInfoList"][0]["imgUrl"] = "jfs/new-a.jpg"
        self.assertEqual(p.verify_patch(before, after, {"jfs/a.jpg": "jfs/new-a.jpg"}), [])
        after["skuList"][1]["priceInfo"]["jdPrice"] = 99
        self.assertTrue(any("price changed" in e for e in p.verify_patch(before, after, {})))

    def test_default_missing_profile_and_cross_profile_are_rejected(self):
        cli = module("jdo_listing_mvp")
        for profile in ("", "default", "bad profile"):
            with self.subTest(profile=profile), self.assertRaises(cli.JdoError): cli.configure_jdo_profile(profile)
        cli.configure_jdo_profile("pop-test")
        self.assertEqual(cli.profile_bound_arguments(["invoke"]), ["invoke", "--profile", "pop-test"])
        with self.assertRaises(cli.JdoError): cli.profile_bound_arguments(["invoke", "--profile", "pop-other"])
        with self.assertRaises(cli.JdoError): cli.require_verified_jdo_store()
        cli.mark_jdo_store_verified("pop-test", 42, "测试")
        cli.configure_jdo_profile("pop-other")
        with self.assertRaises(cli.JdoError): cli.require_verified_jdo_store()

    def test_write_store_drift_is_detected_before_process_execution(self):
        cli = module("jdo_listing_mvp"); cli.configure_jdo_profile("pop-test")
        cli.mark_jdo_store_verified("pop-test", 42, "测试")
        with patch.object(cli, "get", return_value={"data": {"venderId": 43, "shopBaseInfo": {"shopName": "另一店"}}}), \
                patch.object(cli.subprocess, "run", side_effect=AssertionError("write must not run")):
            with self.assertRaises(cli.JdoError): cli.run_jdo(["invoke", "--method", "POST"])

    def test_store_and_package_contract_reject_default_escape_and_unknown_replay(self):
        pc = module("photo_contract")
        with self.assertRaises(ValueError): pc.check_store({"profile": "default", "venderId": 42, "shopName": "测试"})
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(ValueError): pc.package_path(Path(t), "../private")
        for status in ("SUBMITTING", "UNKNOWN", "SUCCEEDED"):
            with self.subTest(status=status), self.assertRaises(pc.ReconcileRequired): pc.can_submit({"status": status})

    def test_dependency_discovery_is_sibling_only_and_missing_linker_is_explicit(self):
        paths = module("skill_paths")
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); listing = root / "package" / "mature" / "listing"; listing.mkdir(parents=True)
            private = root / "home" / ".agents" / "skills" / "jingmai-cli-linker"; private.mkdir(parents=True)
            self.assertIsNone(paths.installed_skill_dir("jingmai-cli-linker", skill_root=listing, home=root / "home"))
            sibling = listing.parent / "jingmai-cli-linker"; sibling.mkdir()
            self.assertEqual(paths.installed_skill_dir("jingmai-cli-linker", skill_root=listing), sibling)
            for bad in ("../private", "/outside"):
                with self.assertRaises(ValueError): paths.installed_skill_dir(bad, skill_root=listing)
        pl = module("photo_listing")
        with patch.object(pl, "installed_skill_dir", return_value=None):
            with self.assertRaisesRegex(ValueError, "mature/connection/scripts/linker.py"): pl.ensure_shop("42")

    def test_existing_explicit_store_verification_does_not_require_linker(self):
        pl = module("photo_listing"); store = {"profile": "pop-test", "venderId": 42, "shopName": "测试"}
        with patch.object(pl, "ensure_shop", side_effect=AssertionError("no auth helper")), \
                patch.object(pl.cli, "get", return_value={"data": {"venderId": 42, "shopBaseInfo": {"shopName": "测试", "type": 0, "status": 1}}}):
            self.assertEqual(pl.verify_store(store), store)
            self.assertEqual(pl.cli.require_verified_jdo_store(), store)

    def test_merchant_adapter_uses_real_references_and_no_old_key_fallback(self):
        pg = module("photo_generation"); company = module("company_jpeg_edits")
        class Boundary:
            def __init__(self, key=None, model=None):
                self.key = key
                assert model == 'gpt-image-2.5'
            def edit(self, *, prompt, images, size="1024x1024"):
                if prompt != "merchant prompt" or (len(images) != 1 or not isinstance(images[0], Path) or images[0].read_bytes() != jpeg()) or size != "1024x1024":
                    raise AssertionError("wrong merchant boundary")
                return jpeg()
        boundary = types.ModuleType("heideng_merchant.mature_image")
        boundary.MerchantImageClient = Boundary
        boundary.merchant_key = lambda: os.environ.get("HEIDENG_MERCHANT_LTS4AI_API_KEY", "")
        with tempfile.TemporaryDirectory() as t, patch.dict(sys.modules, {boundary.__name__: boundary}), \
                patch.dict(os.environ, {"JD_LLM_API_KEY": "ignored", "GPT_IMAGE2_API_KEY": "ignored"}, clear=True):
            src = Path(t) / "photo.jpg"; src.write_bytes(jpeg())
            with self.assertRaises(ValueError): pg.key_from_environment()
            self.assertEqual(company.resolve_api_key(), "")
            with patch.dict(os.environ, {"HEIDENG_MERCHANT_LTS4AI_API_KEY": "offline-sentinel"}):
                self.assertEqual(pg.key_from_environment(), "offline-sentinel")
                self.assertEqual(pg.CompanyPhotoClient("offline-sentinel").edit(model="gpt-image-2.5", prompt="merchant prompt", photos=[src], size="1024x1024"), jpeg())
                raw, meta = company.CompanyClient("offline-sentinel").edit(model="gpt-image-2.5", prompt="merchant prompt", source=src)
                self.assertEqual(raw, jpeg()); self.assertEqual(meta["provider"], "lts4ai")
            with self.assertRaises(ValueError): pg.CompanyPhotoClient("offline-sentinel").edit(model="old-model", prompt="x", photos=[src], size="1024x1024")

    @isolated_fees
    def test_photo_receipt_caches_success_and_never_retries_unknown_or_redo(self):
        pg = module("photo_generation")
        class LocalClient:
            capacity = 1
            def __init__(self, fail=False): self.calls = 0; self.fail = fail
            def edit(self, **kw):
                self.calls += 1
                if self.fail: raise TimeoutError("private provider output must not enter receipt")
                if kw["model"] != "gpt-image-2.6": raise AssertionError("alternate provider")
                return jpeg()
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); src = root / "photo.jpg"; src.write_bytes(jpeg())
            tasks = [{"id": "main", "prompt": "x", "photos": [str(src)], "size": "1024x1024", "role": "main"}]
            scope = {"task": "fixture", "shop": "42","model":"gpt-image-2.6","imageSize":"1K"}
            approved = dict(approval=signed_fixture({"scope":scope,"units":["main"],"maxRequests":1,"approvalRef":"reply-1","billing":"requests"}),scope=scope)
            client = LocalClient()
            with self.assertRaises(ValueError):
                pg.generate_tasks(tasks, root / "ok", client=client)
            self.assertEqual(client.calls, 0)
            self.assertEqual(pg.generate_tasks(tasks, root / "ok"/".generation", client=client, **approved)["successCount"], 1)
            pg.generate_tasks(tasks, root / "ok"/".generation", client=client); self.assertEqual(client.calls, 1)
            with self.assertRaisesRegex(ValueError,"上限"):
                pg.generate_tasks(tasks, root / "ok"/".generation", client=client, redo=["main"], **approved)
            self.assertEqual(client.calls,1)
            revised=dict(approved,approval=signed_fixture(dict(approved["approval"],approvalRef="reply-2")))
            pg.generate_tasks(tasks, root / "ok"/".generation", client=client, redo=["main"], **revised)
            self.assertEqual(client.calls,2)
            failed = LocalClient(True)
            other = dict(approved, approval=signed_fixture(approved["approval"]))
            result = pg.generate_tasks(tasks, root / "unknown"/".generation", client=failed, **other)
            self.assertEqual(result["unknownCount"], 1)
            for redo in (None, ["main"]):
                with self.assertRaises(pg.GenerationUnknown): pg.generate_tasks(tasks, root / "unknown"/".generation", client=failed, redo=redo, **approved)
            self.assertEqual(failed.calls, 1)
            self.assertNotIn("private provider", (root / "unknown" / ".generation"/"generation.json").read_text())

    @isolated_fees
    def test_merchant_gallery_host_design_fee_and_reuse(self):
        pl = module("photo_listing"); pg = module("photo_generation")
        store = {"profile":"pop-test","venderId":42,"shopName":"测试店"}
        img = lambda url, order: {"imgUrl":url, "orderSort":order}
        data = {"productInfo":{"productId":"123"}, "material":{
            "mainImages":[{"uuid":"0000000000","imageInfoList":[img("jfs/b", 2),img("jfs/a", 1)]}],
            "whiteBackGroundImages":[{"imageUrl":"jfs/WrongSeo"}]}}
        class Client:
            def get_bytes(self, url, headers):
                return jpeg((12,14))
        with tempfile.TemporaryDirectory() as t, patch.object(pl,"verify_store") as verify, patch.object(pl.cli,"get",return_value={"data":data}):
            root=Path(t)
            m=pl.create_from_same_shop(root,store,123,"坐便椅",client=Client())
            verify.assert_called_once_with(store)
            ss=pg.load(root/".reference-cache/assets.json")
            self.assertEqual([x["sourceUrl"].split("/")[-1] for x in ss["entries"]],["a","b"])
            self.assertEqual(ss["mainCount"],2)
            first,second=m["sourcePhotos"]
            prompt="按实物的侧面轮廓突出可调结构，版式遵循原链接的短标签。"
            design={"styleObservations":"轮播强调轮廓与短标签","images":[{"id":"a","role":"main","photos":[first],"prompt":prompt},
                                                                   {"id":"b","role":"main","reusePhoto":second}]}
            with self.assertRaises(ValueError):
                pl.make_plan(root,preview=True)
            with self.assertRaisesRegex(ValueError,"风格"):
                pl.make_plan(root,preview=True,design={"images":design["images"]})
            planned=pl.make_plan(root,preview=True,design=design)
            quote=planned["quote"]
            self.assertEqual(quote["units"],["a"])
            self.assertEqual(quote["reusedImageCount"],1)
            self.assertEqual(planned["tasks"][0]["prompt"],prompt)
            provider=unittest.mock.Mock(capacity=1)
            provider.edit.return_value=jpeg((12,14))
            with patch.object(pg,"CompanyPhotoClient",return_value=provider),patch.object(pg,"key_from_environment",return_value="offline"):
                with self.assertRaises(ValueError): pl.generate_plan(root)
                provider.edit.assert_not_called()
                pl.generate_plan(root,approval=signed_fixture(dict(quote,billing="requests",approvalRef="merchant-approval")))
                pl.generate_plan(root)
                provider.edit.assert_called_once()
                self.assertEqual(provider.edit.call_args.kwargs["prompt"],prompt)
            self.assertEqual([x["source"] for x in pl.read_manifest(root)["mainImages"]],["generated","reuse"])

    def test_consumer_urls_come_from_latest_matching_sku_rows(self):
        pl=module("photo_listing")
        skus=[{"skuId":300, "outerId":"a","saleAttrs":[{"attrValueAlias":"软款"}],"priceInfo":{"jdPrice":"33"}},
              {"skuId":301, "outerId":"b","saleAttrs":[{"attrValueAlias":"硬款"}],"priceInfo":{"jdPrice":"36"}},
              {"skuId":302, "outerId":"other"}]
        links=pl.consumer_links(skus,{"a":{"id":"a"},"b":{"id":"b"}})
        self.assertEqual([(x["url"], x["spec"]) for x in links],
                         [("https://item.jd.com/300.html","软款"),("https://item.jd.com/301.html","硬款")])

    def test_photo_preflight_and_reviewer_identity(self):
        pl=module("photo_listing"); pc=module("photo_contract")
        fields=pc.missing_information({"categoryId":53207,"title":"图"*31,"weightKg":"0","packageWidthMm":0,
            "packageLengthMm":0,"packageHeightMm":0},{})
        self.assertIn("title-exceeds-60-units",fields)
        self.assertTrue({"weightKg","packageWidthMm","packageLengthMm","packageHeightMm"}.isdisjoint(fields))
        self.assertEqual(pc.missing_logistics({"categoryId":1}, {}), [])
        schema = {"schema":{"componentCode":"WareHeight","validateRule":[{"validateType":"required","validateRule":True},{"validateType":"minimum","validateRule":10}]}}
        self.assertEqual(pc.missing_logistics({"categoryId":2,"packageHeightMm":9}, schema), ["packageHeightMm"])
        self.assertEqual(pc.missing_logistics({"categoryId":2,"packageHeightMm":10}, schema), [])
        with tempfile.TemporaryDirectory() as t, patch.object(pl,"check_review",return_value={}), patch.object(pl.dp,"check_detail_set",return_value={"ok":True}):
            with self.assertRaisesRegex(ValueError,"明确答复"):
                pl.accept_images(t,"proof",confirm="PHOTOS_REVIEWED",reviewer="merchant")
            self.assertEqual(pl.accept_images(t,"proof",confirm="PHOTOS_REVIEWED")["by"],"HOST_REVIEWED")
            self.assertEqual(pl.accept_images(t,"proof",confirm="PHOTOS_REVIEWED",reviewer="merchant",
                evidence="merchant reply 3")["by"],"USER_CONFIRMED")

    @isolated_fees
    def test_company_receipt_never_replays_attempted_generation(self):
        c = module("company_jpeg_edits")
        class Broken:
            def edit(self, **kwargs): raise c.SafeGenerationError("TimeoutError")
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); src = root / "photo.jpg"; src.write_bytes(jpeg()); sha = hashlib.sha256(src.read_bytes()).hexdigest()
            plan = {"shop": {"profile": "test", "venderId": 42}, "sourceProduct": "fixture",
                    "sources": [{"prompt": "host creative", "source": str(src), "sha": sha, "model": "gpt-image-2.5"}]}
            with self.assertRaisesRegex(ValueError, "批准"):
                c.generate_plan(plan, root, client=Broken())
            quote = json.loads((root / "image-quote.json").read_text(encoding="utf-8"))
            (root / "fee-approval.json").write_text(json.dumps(signed_fixture({**quote, "approvalRef": "fixture-reply",
                                                               "maxRequests": 1, "billing": "requests"})))
            with self.assertRaises(RuntimeError): c.generate_plan(plan, root, client=Broken())
            with self.assertRaisesRegex(RuntimeError, "reconcile"): c.generate_plan(plan, root, client=Broken())
            self.assertEqual(json.loads((root / "generation.json").read_text())[sha]["attempts"], 1)

    @isolated_fees
    def test_host_replica_quote_and_provider_match_per_image_and_reuse(self):
        company = module("company_jpeg_edits")
        shop = {"profile": "pop-fixture", "venderId": 123}
        with tempfile.TemporaryDirectory() as t:
            run = Path(t)
            path = run / "reference.jpg"
            raw = jpeg()
            path.write_bytes(raw)
            source = {"sha": hashlib.sha256(raw).hexdigest(), "source": str(path), "model": company.MODELS[0]}
            plan = {"shop": shop, "sourceProduct": "source-1", "sources": [
                {**source, "imageKey": "main", "prompt": "focus on the fold hinge"},
                {**source, "imageKey": "detail", "prompt": "show the adjustment screw"},
                {**source, "imageKey": "spec", "reuse": True},
            ]}
            client = types.SimpleNamespace(edit=unittest.mock.Mock(return_value=(raw, {})))
            company.generate_plan(plan, run, client=client, quote_only=True)
            quote = json.loads((run / "image-quote.json").read_text(encoding="utf-8"))
            self.assertEqual(quote["newImageCount"], 2)
            self.assertEqual(quote["reusedSources"], {"spec": source["sha"]})
            self.assertEqual(client.edit.call_count, 0)
            approval = run / "fee-approval.json"
            approval.write_text(json.dumps(signed_fixture({**quote, "billing": "requests", "maxRequests": 2, "approvalRef": "message"})))
            company.generate_plan(plan, run, client=client)
            self.assertCountEqual([call.kwargs["prompt"] for call in client.edit.call_args_list],
                                  ["focus on the fold hinge", "show the adjustment screw"])
            approval.unlink()
            with patch.object(company, "resolve_api_key", side_effect=AssertionError("cached run requested a key")):
                company.generate_plan(plan, run)
            plan["sources"][0]["prompt"] = "changed design"
            with self.assertRaisesRegex(ValueError, "another prompt"):
                company.generate_plan(plan, run)

    def test_legacy_video_producer_is_blocked_not_searched_or_called(self):
        v = module("video_handoff")
        with patch.object(v.subprocess, "run", side_effect=AssertionError("no producer")):
            self.assertEqual(v.find_video_skill(env={v.ENV_OVERRIDE: "private"}), ROOT/'mature'/'video')
            with tempfile.TemporaryDirectory() as t:
                p = Path(t) / "manifest.json"; p.write_text(json.dumps({"video": {"localPath": "video.mp4"}}))
                with self.assertRaisesRegex(v.HandoffError, "视频交接字段缺失"): v.check_handoff(p)
        pipe = module("jd_product_pipeline")
        with self.assertRaisesRegex(pipe.PipelineError, "external.video.*protocol"):
            pipe.automate_main_video(state_path=Path("unused"), state={}, folder=Path("unused"), source={"video": {"localPath": "video.mp4"}}, product_id=1, transcode_attempts=1, review_attempts=1, interval=0)

    def test_video_upload_binding_builders_are_independently_reusable(self):
        p = module("jd_product_pipeline")
        self.assertEqual(p.video_upload_url_params(Path("video.mp4"), 123, 7),
                         {"fileName": "video.mp4", "fileSize": 123, "videoType": 1, "jdVideoId": 7, "breakPointFlag": True})
        body = p.build_video_binding_body(product_id=12, sku_id=34, video={"indexImage": "cover", "videoId": 56, "jdVideoId": 78, "videoName": "v", "duration": 10}, tag={"sort": 1, "tagId": 2, "tagName": "产品展示"})
        self.assertEqual(body["skuMaterials"][0]["skuId"], 34)
        self.assertTrue(p.video_relation_audit([{"skuId": 34, "videoId": 56, "relationStatus": 4}], [34], 56)["allApproved"])
        self.assertFalse(p.video_relation_audit([], [34], 56)["allApproved"])

    def test_runtime_defaults_imports_and_entrypoint_help_are_offline(self):
        provenance = json.loads((BUNDLE / "provenance.json").read_text())
        with tempfile.TemporaryDirectory() as t:
            env = sanitized_env(Path(t))
            code = """
import sys, pathlib, socket, importlib
sys.path[:0] = [sys.argv[1], sys.argv[2]]
socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(AssertionError('no network'))
for path in pathlib.Path(sys.argv[1]).glob('*.py'): importlib.import_module(path.stem)
import jdo_listing_mvp as cli, jd_product_pipeline as pipe
for path in (cli.REFERENCE, cli.STORE_CONFIG, cli.JDO_RUNTIME, pipe.OUTPUT_ROOT, pipe.RULES):
 assert str(path).startswith(str(pathlib.Path.home() / '.heideng-merchant')), path
assert not any('image_generation' in n for n in sys.modules)
print('offline imports and merchant defaults OK')
"""
            run = subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS), str(ROOT)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            for entry in provenance["entrypoints"]:
                with self.subTest(entry=entry):
                    run = subprocess.run([sys.executable, "-B", str(BUNDLE / entry), "--help"], cwd=t, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn("usage:", run.stdout)
            self.assertEqual(list(Path(t).iterdir()), [])

    def test_photo_builder_uses_verified_facts_and_all_skus_with_real_detail_gate(self):
        pl = module("photo_listing"); pc = module("photo_contract"); pg = module("photo_generation"); dp = module("detail_pages")
        reference = {"category": {"id": 1}, "brands": [{"brandId": -1}],
            "schema": {"componentList": [{"componentCode": "SKUS", "childrenComponents": [
                {"componentCode": "VenderCategoryValue", "childrenComponents": [
                    {"componentCode": "sale-prop-2", "componentTitle": "spec", "extra": {"dim": 1}}]}]}]},
            "componentCatalog": [], "media": {"defaultCategoryId": 1, "zoneId": "z", "categories": [{"categoryId": 1}]}}
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            for n in ("photo.jpg", "main.jpg", "sku-a.jpg", "sku-b.jpg"): (root / n).write_bytes(jpeg((800, 800)))
            m = pc.initial_manifest({"profile": "pop-test", "venderId": 42, "shopName": "test"}, ["photo.jpg"], "Test rack")
            m["facts"] = {"confirmed": True, "title": "Test rack", "categoryId": 1, "brandId": -1,
                "sellingPoints": ["verified real product"], "packageLengthMm": 100, "packageWidthMm": 80,
                "packageHeightMm": 30, "weightKg": "0.100", "freightTemplateId": 1, "sevenDayReturnCode": "1",
                "categoryAttributes": [], "skus": [{"key": "one", "spec": "white", "jdPrice": "10.50", "stock": 12, "skuAttributes": []},
                    {"key": "two", "spec": "black", "jdPrice": "20.75", "stock": 8, "skuAttributes": []}]}
            m["mainImages"] = [{"localPath": "main.jpg", "role": "white"}]
            m["variants"] = [{"key": "one", "skuImage": {"localPath": "sku-a.jpg"}}, {"key": "two", "skuImage": {"localPath": "sku-b.jpg"}}]
            kinds = ["hero","selling_points","sku_options","scene","structure","aftercare"]
            design = {"images":[{"id": "detail-" + kind, "role":"detail", "kind":kind, "skuKeys":["one","two"],
                                  "photos":["photo.jpg"], "prompt":"Fixture design for " + kind} for kind in kinds]}
            _, modules = pl.prepare_creative_plan(m,root,reference,design,only="detail")
            plan = {"schema":"host-detail-plan/v1", "modules":modules}
            pg.atomic_json(root / "detail-plan.json", plan)
            m["detailImages"] = []
            for i, mod in enumerate(plan["modules"]):
                rnd = random.Random(100 + i); small = Image.new("RGB", (9, 8))
                small.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(72)])
                p = root / mod["outputFile"]; p.parent.mkdir(parents=True, exist_ok=True)
                small.resize((790, 1185), Image.Resampling.NEAREST).save(p, "JPEG", quality=90)
                m["detailImages"].append({"id": mod["id"], "module": mod["kind"], "localPath": mod["outputFile"], "sha256": pg.sha(p), "skuKeys": mod["skuKeys"], "onlineUrl": ""})
            original = copy.deepcopy(m); listing = pl.build_listing(m, root, reference)
            self.assertEqual([(s["skuKey"], s["jdPrice"], s["stock"]) for s in listing["skus"]], [("one", "10.50", 12), ("two", "20.75", 8)])
            self.assertEqual([i["localPath"] for i in listing["images"] if i["role"] == "sku_main"], ["sku-a.jpg", "sku-b.jpg"])
            self.assertEqual(listing["product"]["weightKg"], "0.100"); self.assertEqual(m, original)
            m["facts"]["confirmed"] = False
            with self.assertRaisesRegex(ValueError, "Missing verified facts"): pl.build_listing(m, root, reference)

    @isolated_fees
    def test_matrix_unknown_request_cannot_replay_even_with_explicit_redo(self):
        mx = module("matrix_listing"); company = module("company_jpeg_edits")
        class Broken:
            calls = 0
            def __init__(self, key): pass
            def edit(self, **kwargs):
                Broken.calls += 1
                raise company.SafeGenerationError("TimeoutError")
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); (root / "source-main").mkdir(); (root / "source-main" / "photo.jpg").write_bytes(jpeg())
            (root / "source-apply.json").write_text(json.dumps({"productInfo": {"productName": "Test rack"}}))
            (root / "variants.json").write_text(json.dumps({"variants": {"a": {"prompts": {"photo": "host design"}}}}))
            (root / "snapshot-scope.json").write_text(json.dumps({"shop": {"venderId": 42, "profile": "p"}, "productId": "123"}))
            photo = {"stem": "photo", "file": "photo.jpg", "sha256": hashlib.sha256((root / "source-main/photo.jpg").read_bytes()).hexdigest(), "url": "jfs/original"}
            (root / "source-main-manifest.json").write_text(json.dumps([photo]))
            args = types.SimpleNamespace(run=str(root), variants=None, variant="a", only=None, redo=False, quote_only=True, fee_approval_file=None)
            with patch.object(mx, "resolve_api_key", return_value="offline-sentinel"), patch.object(company, "CompanyClient", Broken):
                self.assertEqual(mx.command_generate(args), 0)
                quote_dir = root / "generated/a"
                quote = json.loads((quote_dir / "image-quote.json").read_text(encoding="utf-8"))
                (quote_dir / "fee-approval.json").write_text(json.dumps(signed_fixture({**quote, "approvalRef": "test-matrix",
                                                                          "billing": "requests", "maxRequests": 1})))
                args.quote_only = False
                self.assertEqual(mx.command_generate(args), 2)
                with self.assertRaisesRegex(mx.MatrixError, "unknown.*reconcile"): mx.command_generate(args)
                args.only = ["photo"]; args.redo = True
                with self.assertRaisesRegex(mx.MatrixError, "unknown.*reconcile"): mx.command_generate(args)
            self.assertEqual(Broken.calls, 1)
            record = json.loads((root / "generated" / "a" / "ledger.json").read_text())["photo"]
            self.assertEqual(record["status"], "UNKNOWN")

    def test_real_parent_image_contract_is_compatible_without_live_generation(self):
        pg = module("photo_generation"); company = module("company_jpeg_edits")
        from heideng_merchant import mature_image
        class LocalCore:
            def __init__(self, key, **options):
                if options != {"base_url": "https://api.lts4ai.com/v1", "model": "gpt-image-2.5", "retries": 0}:
                    raise AssertionError("unexpected provider configuration")
            def edit(self, prompt, references, size, directory):
                if len(references) != 1 or not Path(references[0].path).is_file(): raise AssertionError("invalid real reference")
                p = Path(directory) / "result.jpg"; p.write_bytes(jpeg())
                return types.SimpleNamespace(path=p)
        with tempfile.TemporaryDirectory() as t, patch.object(mature_image.lts4ai_client, "SfImage2Client", LocalCore):
            src = Path(t) / "photo.jpg"; src.write_bytes(jpeg())
            raw = pg.CompanyPhotoClient("offline-sentinel").edit(model="gpt-image-2.5", prompt="x", photos=[src], size="1024x1024")
            with Image.open(io.BytesIO(raw)) as im: self.assertEqual(im.format, "JPEG")
            raw, _ = company.CompanyClient("offline-sentinel").edit(model="gpt-image-2.5", prompt="x", source=src)
            with Image.open(io.BytesIO(raw)) as im: self.assertEqual(im.size, (1024, 1024))

    def test_image_patch_cli_verifies_explicit_store_before_updates(self):
        p = module("image_patch_update"); cli = p.cli
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); config = root / "store.json"; urls = root / "urls.json"
            store = {"profile": "pop-test", "venderId": 42, "shopName": "test"}
            config.write_text(json.dumps({"store": store})); urls.write_text(json.dumps({"jfs/a.jpg": "jfs/new-a.jpg"}))
            args = ["image_patch_update.py", "--profile", "pop-test", "--store-config", str(config), "--url-map", str(urls), "--product-ids", "123", "--confirm", "PATCH_PRODUCT_IMAGES"]
            def offline_update(*args):
                self.assertEqual(cli.require_verified_jdo_store(), store)
                return {"ok": True, "productId": 123}
            data = {"data": {"venderId": 42, "shopBaseInfo": {"shopName": "test", "type": 0, "status": 1}}}
            with patch.object(sys, "argv", args), patch.object(cli, "get", return_value=data), patch.object(p, "patch_product", offline_update):
                self.assertEqual(p.main(), 0)
            store["profile"] = "pop-other"; config.write_text(json.dumps({"store": store}))
            with patch.object(sys, "argv", args), patch.object(cli, "get", return_value=data), patch.object(p, "patch_product", side_effect=AssertionError("no wrong-store update")):
                with self.assertRaises(cli.JdoError): p.main()

    def test_image_patch_default_body_uses_merchant_namespace(self):
        p = module("image_patch_update"); before = detail(); after = copy.deepcopy(before)
        for receipt in (before, after):
            for sku, group in zip(receipt["skuList"], ("color-a", "color-b")):
                sku["saleAttrs"] = [{"dim": 1, "attrValues": group}]
        after["material"]["mainImages"][0]["imageInfoList"][0]["imgUrl"] = "jfs/new-a.jpg"
        with tempfile.TemporaryDirectory() as t:
            state = Path(t) / "mature" / "listing"
            def offline_transfer(**kwargs):
                body_path = kwargs["body_path"]
                self.assertTrue(body_path.is_relative_to(state))
                body = json.loads(body_path.read_text())
                self.assertEqual(body["applyId"], "123"); self.assertEqual(body["opType"], 3)
                return {"data": {"applyId": 123}}
            store = {"venderId": 42, "shopName": "test", "profile": "pop-test"}
            with patch.dict(os.environ, {'HEIDENG_MERCHANT_HOME': t}), patch.object(p.cli, "require_verified_jdo_store", return_value=store), \
                    patch.object(p.cli, "STATE_ROOT", state), patch.object(p, "apply_detail", side_effect=[before, after]), \
                    patch.object(p.cli, "run_jdo_large", offline_transfer), patch.object(p.time, "sleep"):
                result = p.patch_product(123, {"jfs/a.jpg": "jfs/new-a.jpg"}, "PATCH_PRODUCT_IMAGES")
            self.assertTrue(result["ok"])
            self.assertEqual(len(list(state.rglob("patch_123.json"))), 1)

    def test_brand_submit_unknown_transport_outcome_is_not_retried(self):
        b = module("set_product_brand"); attempts = []
        def lost_response():
            attempts.append(1)
            raise b.cli.JdoError("SSL EOF")
        with patch.object(b.time, "sleep"):
            with self.assertRaises(b.cli.JdoError): b.with_retries(lost_response, 4, 10, "submit 123")
        self.assertEqual(len(attempts), 1)

    def test_existing_sku_full_edit_preserves_bindings_ids_and_omits_stock(self):
        b = module("set_product_brand"); source = detail()
        for i, sku in enumerate(source["skuList"]):
            sku.update(outerId="code-" + str(i), stockNum=10, skuEnableStatus=1, saleAttrs=[
                {"attrId": "1001", "attrName": "color", "attrValueAlias": "white" if i == 0 else "black",
                 "attrValues": "color-a" if i == 0 else "color-b", "mappingId": "", "attrValuesSeqNo": i + 1}])
        original = copy.deepcopy(source); body = b.build_edit_body(source, 17)
        rows = {r["componentCode"]: r.get("value") for r in json.loads(body["schema"])}
        skus = [{r["componentCode"]: r.get("value", r.get("properties")) for r in s["value"]} for s in rows["SKUS"]]
        self.assertEqual([(s["SkuUUid"], s["SkuId"], s["SkuJdprice"], s["SkuVendorSku"]) for s in skus],
                         [("1", 1, "10.5", "code-0"), ("2", 2, "20.75", "code-1")])
        self.assertTrue(all("SkuStockNum" not in s for s in skus))
        props = [{p["key"]: p["value"] for p in s["VenderCategoryValue"][0]["properties"]} for s in skus]
        self.assertEqual([p["mappingId"] for p in props], ["color-a", "color-b"])
        self.assertEqual(source, original)

    def test_photo_store_verification_rejects_inactive_or_non_pop_store(self):
        pl = module("photo_listing"); store = {"profile": "pop-test", "venderId": 42, "shopName": "test"}
        for shop_type, status in ((1, 1), (0, 2)):
            data = {"data": {"venderId": 42, "shopBaseInfo": {"shopName": "test", "type": shop_type, "status": status}}}
            with self.subTest(type=shop_type, status=status), patch.object(pl.cli, "get", return_value=data):
                with self.assertRaises(ValueError): pl.verify_store(store)
                with self.assertRaises(pl.cli.JdoError): pl.cli.require_verified_jdo_store()

    def test_legacy_company_boundary_retains_original_start_pacing(self):
        company = module("company_jpeg_edits")
        class LocalImage:
            def __init__(self, key, model):
                assert model == 'gpt-image-2.5'
            def edit(self, **kwargs): return jpeg()
        boundary = types.ModuleType("heideng_merchant.mature_image"); boundary.MerchantImageClient = LocalImage
        clock = [0.0]; delays = []
        def sleep(seconds): delays.append(seconds); clock[0] += seconds
        with tempfile.TemporaryDirectory() as t, patch.dict(sys.modules, {boundary.__name__: boundary}):
            src = Path(t) / "photo.jpg"; src.write_bytes(jpeg())
            client = company.CompanyClient("offline-sentinel", clock=lambda: clock[0], sleep=sleep)
            for _ in range(2): self.assertEqual(client.edit(model="gpt-image-2.5", prompt="x", source=src)[0], jpeg())
        self.assertEqual(delays, [1.0])

    def test_standard_provenance_covers_every_bundled_file_and_hash(self):
        p = json.loads((BUNDLE / "provenance.json").read_text())
        self.assertEqual(p["schemaVersion"], 1); self.assertEqual(p["license"], "MIT")
        self.assertEqual(p["repository"], "ctzlyj/jingmai-hot-product-mover-skill")
        self.assertEqual(p["upstreamCommit"], "3ee08af2f3970f88d39756f1906040efe75117dc")
        self.assertEqual(p["upstreamVersion"], "1.2.6")
        self.assertIn("LICENSE", p["files"])
        actual = {str(f.relative_to(BUNDLE)).replace("\\", "/") for f in BUNDLE.rglob("*") if f.is_file() and f.name != "provenance.json" and "__pycache__" not in f.parts}
        self.assertEqual(actual, set(p["files"]))
        for relative, info in p["files"].items():
            with self.subTest(path=relative):
                self.assertEqual(hashlib.sha256((BUNDLE / relative).read_bytes()).hexdigest(), info["sha256"])
                self.assertEqual(len(info["upstreamSha256"]), 64)
                self.assertEqual(info["adapted"], info["sha256"] != info["upstreamSha256"])
                self.assertFalse(relative.startswith(("config/", "outputs/", "tests/")))


if __name__ == "__main__":
    unittest.main()
