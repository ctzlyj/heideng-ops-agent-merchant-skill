"""Synthetic TDD regressions for daily feedback batch 1218-1333 (v0.5.20)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from heideng_merchant import desk, feedback as fb, host_connection_controller as hcc, mature_runtime, merchant_experience, runtime_dependencies as rt
from heideng_merchant.safety import SafetyError
from tests.test_mature_listing import detail as sample_detail, module as listing_module

ROOT = Path(__file__).resolve().parents[1]


class DailyFeedback0520Tests(unittest.TestCase):
    def test_prepare_runtime_falls_back_to_public_pypi_mirror_on_primary_network_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "runtime-venv").mkdir()
            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                joined = " ".join(cmd)
                if "connection_python_problem" in joined:
                    return NS(returncode=76, stdout="", stderr="")
                if "importlib.util.find_spec" in joined:
                    return NS(returncode=0, stdout="", stderr="")
                if "--index-url" in cmd:
                    url = cmd[cmd.index("--index-url") + 1]
                    if url == "https://pypi.org/simple":
                        return NS(
                            returncode=1,
                            stdout="",
                            stderr="WARNING: Retrying (Retry(total=1)) after connection broken by ConnectTimeoutError",
                        )
                    return NS(returncode=0, stdout="", stderr="")
                return NS(returncode=0, stdout="", stderr="")

            with patch.object(rt, "runtime_python", return_value=Path(sys.executable)), \
                 patch.object(rt, "requirements_for_sources", return_value=["playwright==1.50.0"]), \
                 patch.object(rt.subprocess, "run", side_effect=fake_run):
                res = rt.prepare_runtime(state, ROOT, optional="connection-browser")
            self.assertEqual(res["status"], "prepared")
            self.assertNotEqual(res["index"], "https://pypi.org/simple")
            indexes = [c[c.index("--index-url") + 1] for c in calls if "--index-url" in c]
            self.assertGreaterEqual(len(indexes), 2)
            self.assertEqual(indexes[0], "https://pypi.org/simple")

    def test_node_for_merchant_accepts_node22_for_mature_diagnosis_and_blocks_below_20(self):
        env = {"PATH": str(ROOT)}
        with patch.object(mature_runtime.shutil, "which", return_value="C:/node22/node.exe"), \
             patch.object(mature_runtime.subprocess, "run", return_value=NS(returncode=0, stdout="v22.23.4\n")):
            self.assertEqual(mature_runtime.node_for_merchant(env, minimum=20), "C:/node22/node.exe")
            with tempfile.TemporaryDirectory() as d:
                state = Path(d)
                with patch.object(mature_runtime, "child_environment", return_value=dict(env)), \
                     patch.object(mature_runtime, "ensure_core"), \
                     patch.object(mature_runtime, "checked_command"), \
                     patch.object(mature_runtime.subprocess, "run", return_value=NS(returncode=0, stdout="v22.23.4\n")) as sub:
                    # First subprocess.run is node --version, second is cli.cjs --dry-run
                    rc = mature_runtime._run_with_lease("diagnosis", ["--dry-run"], state=state, package_root=ROOT)
                    self.assertEqual(rc, 0)
                    self.assertEqual(sub.call_args_list[-1].args[0][0], "C:/node22/node.exe")

        with patch.object(mature_runtime.shutil, "which", return_value="C:/node18/node.exe"), \
             patch.object(mature_runtime.subprocess, "run", return_value=NS(returncode=0, stdout="v18.19.0\n")):
            with self.assertRaisesRegex(SafetyError, "node-20-or-newer-required-for-mature-diagnosis"):
                mature_runtime.node_for_merchant(env, minimum=20)

    def test_page_identity_js_extracts_shop_id_without_curr_prefix_or_when_name_from_text(self):
        # Extract the exact JS functions passed to page.evaluate in _identity and page_identity
        captured = []

        class FakePage:
            url = "https://shop.jd.com/jdm/home"

            @staticmethod
            def is_closed():
                return False

            @staticmethod
            def evaluate(script, *args):
                captured.append((script, args))
                if len(captured) == 1:
                    return ["合成家居专营店"]
                if len(captured) == 2:
                    return []
                return {}

        hcc.page_identity(FakePage())
        self.assertEqual(len(captured), 3)
        id_script = captured[2][0]

        # Run the actual page_identity JS against synthetic DOM cases in Node
        harness = r"""
const idFn = %s;
function runCase(c) {
  const mkNode = (opts) => ({
    _attrs: opts.attrs || {},
    innerText: opts.text || '',
    _rects: opts.visible === false ? [] : [{x:10,y:10,width:80,height:20,right:90,bottom:30}],
    _style: {visibility: opts.visible === false ? 'hidden' : 'visible', opacity: '1'},
    _matches: new Set(opts.matches || []),
    _children: opts.children || [],
    _parent: null,
    getClientRects() { return this._rects; },
    getBoundingClientRect() { return this._rects[0] || {x:0,y:0,width:0,height:0,right:0,bottom:0}; },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; },
    matches(sel) { return sel.split(',').some(s => this._matches.has(s.trim())); },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (sel.split(',').some(s => {
          s = s.trim();
          const m = s.match(/^\[([a-zA-Z0-9_-]+)\]$/);
          if (m && Object.prototype.hasOwnProperty.call(cur._attrs, m[1])) return true;
          return cur._matches.has(s);
        })) return cur;
        cur = cur._parent;
      }
      return null;
    },
    querySelectorAll(sel) {
      return (c.all || []).filter(n => sel.split(',').some(s => {
        s = s.trim();
        const m = s.match(/^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/);
        if (m) {
          const val = n._attrs[m[1]];
          return val !== undefined && (m[2] === undefined || val === m[2]);
        }
        return n._matches.has(s);
      }));
    }
  });
  const nodes = (c.nodes || []).map(mkNode);
  for (const n of nodes) {
    if (n._parentIdx !== undefined) n._parent = nodes[n._parentIdx];
  }
  c.all = nodes;
  global.getComputedStyle = (el) => el._style;
  global.innerWidth = 1280;
  global.innerHeight = 800;
  global.document = {
    body: { innerText: c.bodyText || '' },
    querySelectorAll(sel) { return mkNode({}).querySelectorAll(sel); }
  };
  return idFn(c.name);
}
const cases = JSON.parse(process.argv[1]);
console.log(JSON.stringify(cases.map(runCase)));
""" % id_script
        cases = [
            # Case 1: shopName matched from text fallback (no matching SELECTOR elem), body has "店铺ID：94484951" (no "当前" prefix)
            {"name": "合成家居专营店", "nodes": [], "bodyText": "店铺名称：合成家居专营店\n店铺ID：94484951\n商家ID：94484951"},
            # Case 2: shopName element visible in header, shopId in visible [data-shop-id] node nearby (not ancestor)
            {"name": "合成家居专营店", "nodes": [
                {"attrs": {"data-shop-name": "合成家居专营店"}, "text": "合成家居专营店", "matches": ["[data-shop-name]"]},
                {"attrs": {"data-shop-id": "94484951"}, "text": "", "matches": ["[data-shop-id]"]},
            ], "bodyText": "合成家居专营店"},
            # Case 3: Ambiguous conflicting shop IDs must still return {ambiguous: true}
            {"name": "合成家居专营店", "nodes": [
                {"attrs": {"data-shop-name": "合成家居专营店"}, "text": "合成家居专营店", "matches": ["[data-shop-name]"]},
            ], "bodyText": "店铺ID：111111\n店铺ID：222222"},
        ]
        proc = subprocess.run(
            ["node", "-e", harness, json.dumps(cases)],
            capture_output=True, text=True, encoding="utf-8", check=True, timeout=15,
        )
        out = json.loads(proc.stdout)
        self.assertEqual(out[0], {"shopId": "94484951", "venderId": "94484951"})
        self.assertEqual(out[1], {"shopId": "94484951"})
        self.assertEqual(out[2], {"ambiguous": True})

    def test_full_edit_validate_jd_and_submit_both_enforce_sku_image_order_sort(self):
        cli = listing_module("jdo_listing_mvp")
        listing_module("jdo_bridge_probe")
        for bad_props in (
            [{"key": "colorId", "value": "color-a"}, {"key": "imgRefId", "value": "color-a"}, {"key": "imgUrl", "value": "jfs/a.jpg"}],
            [{"key": "colorId", "value": "color-a"}, {"key": "imgRefId", "value": "color-a"}, {"key": "imgUrl", "value": "jfs/a.jpg"}, {"key": "orderSort", "value": "0"}],
            [{"key": "colorId", "value": "color-a"}, {"key": "imgRefId", "value": "color-a"}, {"key": "imgUrl", "value": "jfs/a.jpg"}, {"key": "orderSort", "value": ""}],
        ):
            fields = [
                {"componentCode": "SkuId", "value": 7},
                {"componentCode": "SkuUUid", "value": "7"},
                {"componentCode": "VenderCategoryValue", "value": [
                    {"componentCode": "sale-prop-1", "properties": [{"key": "mappingId", "value": "color-a"}]}
                ]},
                {"componentCode": "SkuMainImage", "value": [
                    {"componentCode": "img", "properties": bad_props}
                ]},
            ]
            body = {
                "productApplyDTO": {"productId": 123, "categoryDTO": {"lastCategoryId": 1}},
                "schema": json.dumps([{"componentCode": "SKUS", "value": [{"componentCode": "SKU", "value": fields}]}]),
            }
            with self.subTest(bad_props=bad_props), tempfile.TemporaryDirectory() as d:
                body_path = Path(d) / "edit.json"
                body_path.write_text(json.dumps(body), encoding="utf-8")
                with patch.object(cli, "active_jdo_profile", return_value="merchant-test"), \
                     patch.object(cli, "recheck_verified_jdo_store"), \
                     patch.object(cli, "get", return_value={"data": sample_detail()}), \
                     patch.object(cli, "_invoke_with_official_cli", return_value={"data": {"applyId": 1}}) as submit:
                    with patch.object(cli, "run_jdo_large", return_value={"data": {"wareKeeperDetectResultList": []}}) as run_large:
                        with self.assertRaisesRegex(cli.JdoError, "orderSort"):
                            cli.command_validate_jd(Namespace(profile="merchant-test", body=body_path, output=Path(d) / "val.json"))
                        run_large.assert_not_called()
                    with self.assertRaisesRegex(cli.JdoError, "orderSort"):
                        cli.run_jdo_large(
                            url="/rest/sp-product/v0/product-applies", method="POST",
                            body_text=json.dumps(body), skill_id="jdo-product-publish", yes=True,
                        )
                    submit.assert_not_called()

        # Positive case: valid orderSort="1" passes both validate-jd and validate_full_edit_schema
        good_fields = [
            {"componentCode": "SkuId", "value": 7},
            {"componentCode": "SkuUUid", "value": "7"},
            {"componentCode": "VenderCategoryValue", "value": [
                {"componentCode": "sale-prop-1", "properties": [{"key": "mappingId", "value": "color-a"}]}
            ]},
            {"componentCode": "SkuMainImage", "value": [
                {"componentCode": "img", "properties": [
                    {"key": "colorId", "value": "color-a"},
                    {"key": "imgRefId", "value": "color-a"},
                    {"key": "imgUrl", "value": "jfs/a.jpg"},
                    {"key": "orderSort", "value": "1"},
                ]}
            ]},
        ]
        good_body = {
            "productApplyDTO": {"productId": 123, "categoryDTO": {"lastCategoryId": 1}},
            "schema": json.dumps([{"componentCode": "SKUS", "value": [{"componentCode": "SKU", "value": good_fields}]}]),
        }
        with tempfile.TemporaryDirectory() as d:
            body_path = Path(d) / "good.json"
            body_path.write_text(json.dumps(good_body), encoding="utf-8")
            with patch.object(cli, "active_jdo_profile", return_value="merchant-test"), \
                 patch.object(cli, "run_jdo_large", return_value={"data": {"wareKeeperDetectResultList": []}}) as run_large:
                self.assertEqual(cli.command_validate_jd(Namespace(profile="merchant-test", body=body_path, output=Path(d) / "val.json")), 0)
                run_large.assert_called_once()

    def test_resource_busy_classification_and_desk_value_error_message_preservation(self):
        summary = merchant_experience.error_summary(SafetyError("resource-busy"))
        self.assertEqual(summary["kind"], "retryable-environment")
        self.assertEqual(fb.reason_for(SafetyError("resource-busy")), "timeout")

        with tempfile.TemporaryDirectory() as d:
            inp = Path(d) / "in.json"
            inp.write_text(json.dumps({"query": "x"}), encoding="utf-8")
            args = Namespace(command="desk", action="daily", input=inp, other_install=None,
                             record=False, export=False, run_id=None, buyer_browser=None)
            for msg in ("请指定北京时间自然日 YYYY-MM-DD", "请限定 1–10 个对象"):
                with self.subTest(msg=msg), patch.object(desk, "execute", side_effect=ValueError(msg)):
                    with self.assertRaisesRegex(SafetyError, msg):
                        desk.handle(args, Path(d))

    def test_diagnosis_and_collection_experience_docs_include_new_guardrails(self):
        diag_doc = (ROOT / "references/experience-diagnosis.md").read_text(encoding="utf-8")
        self.assertIn("评价合并", diag_doc)
        self.assertIn("前台评价数未核实", diag_doc)
        self.assertIn("price-stars", diag_doc)
        self.assertIn("int32", diag_doc)

        catalog_doc = (ROOT / "references/shop-catalog.md").read_text(encoding="utf-8")
        self.assertIn("int32", catalog_doc)

        coll_doc = (ROOT / "references/experience-collection.md").read_text(encoding="utf-8")
        self.assertIn("登录墙", coll_doc)
        self.assertIn("截图", coll_doc)

        full_edit_doc = (ROOT / "references/native-full-edit.md").read_text(encoding="utf-8")
        self.assertIn("orderSort", full_edit_doc)


if __name__ == "__main__":
    unittest.main()
