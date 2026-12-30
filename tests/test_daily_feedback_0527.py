"""Synthetic TDD regression tests for daily feedback batch 1535-1641 (v0.5.27)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from heideng_merchant import cli, decoration, decoration_dom, feedback, feedback_protocol
from heideng_merchant.safety import SafetyError


class DailyFeedback0527Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "run-0527"
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_list_browser_processes_handles_none_stdout_and_bad_json(self):
        fake_none = SimpleNamespace(returncode=0, stdout=None)
        fake_bad = SimpleNamespace(returncode=0, stdout="not-json")
        with patch.object(decoration.os, "name", "nt"), \
             patch.object(decoration.subprocess, "run", return_value=fake_none):
            self.assertEqual(decoration._default_list_browser_processes(), [])
        with patch.object(decoration.os, "name", "nt"), \
             patch.object(decoration.subprocess, "run", return_value=fake_bad):
            self.assertEqual(decoration._default_list_browser_processes(), [])
        with patch.object(decoration.os, "name", "nt"), \
             patch.object(decoration.subprocess, "run", side_effect=subprocess.TimeoutExpired(["powershell.exe"], 10)):
            self.assertEqual(decoration._default_list_browser_processes(), [])

    def test_encode_slice_under_limit_writes_real_jpeg_when_target_is_jpg(self):
        buf = io.BytesIO()
        Image.new("RGBA", (1125, 420), (30, 80, 140, 255)).save(buf, format="PNG")
        png_bytes = buf.getvalue()
        self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

        out_jpg = self.run_dir / "F01_slice.jpg"
        meta = decoration.encode_slice_under_limit(png_bytes, out_jpg, platform_kind="mobile")
        self.assertEqual(Path(meta["path"]).suffix.lower(), ".jpg")
        raw = Path(meta["path"]).read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xd8\xff"), "JPEG target must contain real JPEG bytes, not PNG")
        with Image.open(io.BytesIO(raw)) as verified:
            self.assertEqual(verified.format, "JPEG")
            self.assertEqual(verified.size, (1125, 420))

    def test_cli_accepts_task_intent_decoration_and_keeps_valid_feedback_protocol(self):
        parser = cli.build_parser()
        args = parser.parse_args(["--task-intent", "decoration", "decoration", "pitfalls"])
        self.assertEqual(args.task_intent, "decoration")
        t = feedback.ticket(args, "0" * 32)
        # Emitted wire goal must remain in closed protocol GOALS accepted by remote receiver
        self.assertIn(t["goal"], feedback_protocol.GOALS)

    def test_prepare_assets_execute_flag_requires_approval_and_runs_capped_lts4ai(self):
        ref_img = self.run_dir / "ref.jpg"
        Image.new("RGB", (64, 64), "teal").save(ref_img, "JPEG")
        inp = self.run_dir / "assets.json"
        inp.write_text(json.dumps({
            "hostHasReferenceEdit": False,
            "intranetOverride": False,
            "concurrency": 10,
            "shop": {"shopId": "8801", "venderId": "8801", "shopName": "合成测试店"},
            "designs": {
                "hero": {"prompt": "首焦主视觉", "referenceImages": [str(ref_img)], "size": "1024x1536"},
            },
        }, ensure_ascii=False), encoding="utf-8")

        # Without fee approval, --execute must refuse
        parser = cli.build_parser()
        args_no_fee = parser.parse_args([
            "decoration", "prepare-assets",
            "--run-dir", str(self.run_dir),
            "--input", str(inp),
            "--execute",
        ])
        with self.assertRaises(SafetyError):
            decoration.handle(args_no_fee, state=self.run_dir / "state")

        # With valid mocked approval + mocked SfImage2Client, --execute generates & writes generated-assets.json
        approval_file = self.run_dir / "fee-approval.json"
        approval_file.write_text(json.dumps({"units": ["hero"], "maxRequests": 1}), encoding="utf-8")
        args_exec = parser.parse_args([
            "decoration", "prepare-assets",
            "--run-dir", str(self.run_dir),
            "--input", str(inp),
            "--fee-approval-file", str(approval_file),
            "--execute",
        ])
        gen_out_path = self.run_dir / "generated" / "hero.png"
        gen_out_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1024, 1536), "navy").save(gen_out_path, "PNG")
        fake_img = SimpleNamespace(path=gen_out_path, mime_type="image/png", size=gen_out_path.stat().st_size)

        fake_client = Mock()
        fake_client.edit.return_value = fake_img
        fake_order = Mock()
        fake_order.quote = {"estimatedAmount": "0.10", "maxAmount": "0.10"}
        fake_order.selected = ["hero"]
        fake_order.scope = {"model": "gpt-image-2.6", "imageSizes": {"hero": "1024x1536"}}
        fake_order.reserve.return_value = {"attemptId": "att-1"}

        buf = io.StringIO()
        with patch("heideng_merchant.creative_images.CreativeOrder", return_value=fake_order), \
             patch("heideng_merchant.merchant_key_store.read_key", return_value="synthetic-merchant-key"), \
             patch("heideng_merchant.lts4ai_client.SfImage2Client", return_value=fake_client), \
             contextlib.redirect_stdout(buf):
            rc = decoration.handle(args_exec, state=self.run_dir / "state")
        self.assertEqual(rc, 0)
        result = json.loads(buf.getvalue())
        self.assertEqual(result["execution"]["status"], "completed")
        self.assertEqual(result["execution"]["maxConcurrency"], 6)
        self.assertEqual(result["execution"]["outputs"]["hero"]["status"], "generated")
        fake_order.reserve.assert_called_once()
        fake_client.edit.assert_called_once()
        self.assertTrue((self.run_dir / "generated-assets.json").is_file())

    def test_anonymous_headless_browser_falls_back_to_system_chrome_or_edge(self):
        calls = []

        class FakeChromium:
            def launch(self, **kwargs):
                calls.append(kwargs.get("channel"))
                if kwargs.get("channel") == "chrome":
                    raise RuntimeError("chrome not installed")
                if kwargs.get("channel") == "msedge":
                    return "edge-browser"
                raise RuntimeError("Executable doesn't exist")

        fake_pw = SimpleNamespace(chromium=FakeChromium())
        br = decoration_dom._launch_anonymous_headless_browser(fake_pw, "mobile")
        self.assertEqual(br, "edge-browser")
        self.assertEqual(calls, ["chrome", "msedge"])

    def test_headless_dom_calibrations_0527(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")

        sample_img = self.run_dir / "F02_card.jpg"
        Image.new("RGB", (120, 80), "crimson").save(sample_img, "JPEG")

        with sync_playwright() as pw:
            try:
                browser = decoration_dom._launch_anonymous_headless_browser(pw, "pc-1920")
            except Exception as exc:
                self.skipTest(f"No headless browser binary available: {exc}")
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 960})
                page = context.new_page()

                # 1. wait_smartshop_list_ready MUST NOT false-positive on outer Jingmai shell nav ("店铺装修"/"编辑")
                page.set_content(
                    """<!doctype html><html><body>
                    <nav><a href="/decor">店铺装修</a><button>编辑菜单</button></nav>
                    <div id="micro-app"></div>
                    </body></html>"""
                )
                with self.assertRaisesRegex(SafetyError, "smartshop-list-skeleton-timeout"):
                    decoration_dom.wait_smartshop_list_ready(page, timeout_ms=700)

                # Once micro-frontend mounts "新建页面" button, it becomes ready AND creates draft via "确认" -> list row "装修" popup tab
                context.route(
                    "https://shop.jd.com/jdm/smartshop/list*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <nav><a href="/decor">店铺装修</a></nav>
                        <button id="btnNew" onclick="document.getElementById('newModal').style.display='block'">新建页面</button>
                        <div id="newModal" class="jd-modal" style="display:none;width:360px;height:180px">
                          <input placeholder="请输入页面名称" type="text" id="draftInp" />
                          <button onclick="
                            const name = document.getElementById('draftInp').value;
                            document.getElementById('newModal').style.display='none';
                            const tr = document.createElement('tr');
                            tr.innerHTML = '<td>' + name + '</td><td>未发布</td><td><a target=\\'_blank\\' href=\\'https://shop.jd.com/jdm/smartshop/editor/draft-99\\' onclick=\\'window.__enteredDraft=this.closest(&quot;tr&quot;).firstElementChild.textContent\\'>装修</a></td>';
                            document.querySelector('#draftTbl tbody').appendChild(tr);
                          ">确认</button>
                        </div>
                        <table id="draftTbl" class="jd-table"><tbody>
                          <tr><td>线上现役首页</td><td>已发布</td><td><a href="#live">装修</a></td></tr>
                        </tbody></table>
                        </body></html>""",
                    ),
                )
                context.route(
                    "https://shop.jd.com/jdm/smartshop/editor/draft-99*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="<!doctype html><html><body><div class='editor-ready'>ok</div></body></html>",
                    ),
                )
                page.goto("https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home", wait_until="load")
                st = decoration_dom.wait_smartshop_list_ready(page, timeout_ms=2000)
                self.assertTrue(st["ready"])
                editor_url = decoration_dom.create_new_unpublished_draft(page, "黑灯测试草稿0527")
                self.assertIn("/editor/draft-99", editor_url)
                self.assertEqual(page.evaluate("() => window.__enteredDraft"), "黑灯测试草稿0527")

                # 2. Sub-account editor permission text block detected by evaluate_smartshop_access & probe_editor_write_permission
                page.set_content(
                    """<!doctype html><html><body>
                    <div class="auth-denied">暂不具备店铺装修权限，请联系主账号开通</div>
                    </body></html>"""
                )
                perm = decoration_dom.probe_editor_write_permission(page)
                self.assertFalse(perm["ok"])
                self.assertEqual(perm["status"], "blocked-subaccount-no-operate-auth")

                # 3. Gallery J_sourceInfo[data-name] + J_sourceEnsureBtn, cd-link-tool label tab + target SKU row radio,
                #    brand-new smart products (手动录入商品 -> 新建商品组 -> 添加商品 -> SKU ID录入 comma-separated -> J_add-sku -> J_submit -> J_my-confirm-ok),
                #    smart products remove_sku_from_smart_products_group with non-button confirm popup,
                #    hide_floor_bottom_margin clicking ALL 隐藏 labels,
                #    clear_default_placeholder_floors removing 4 default placeholders,
                #    div.J_publishShop hover+click 3-step publish,
                #    and resolve_mobile_preview_frame ignoring main frame modular-preview!
                page.set_content(
                    """<!doctype html><html><body style="margin:0">
                    <button class="cd-icons-quiNav" onclick="document.querySelector('.J_layoutModule').style.left='1100px'">nav</button>
                    <dl class="J_layoutModule" style="position:fixed;top:0;left:1100px;width:300px;height:600px">
                      <dd data-module-floorid="def-1">优惠券<i data-type="remove" onclick="this.parentElement.remove()">x</i></dd>
                      <dd data-module-floorid="def-2">排行榜<i data-type="remove" onclick="this.parentElement.remove()">x</i></dd>
                      <dd data-module-floorid="def-3">轮播图<i data-type="remove" onclick="this.parentElement.remove()">x</i></dd>
                      <dd data-module-floorid="def-4">秒杀<i data-type="remove" onclick="this.parentElement.remove()">x</i></dd>
                    </dl>

                    <div class="J_moduleConfigContainer" style="display:block;padding:12px">
                      <input placeholder="标题" value="" />
                      <label><input id="hideB" type="checkbox"/>隐藏下边距</label>
                      <label><input id="hideLR" type="checkbox"/>隐藏左右边距</label>
                      <label><input id="hideR" type="checkbox"/>隐藏容器圆角</label>
                      <button class="J_openImgCenter" onclick="document.getElementById('gal0527').style.display='block'">图库</button>
                      <label onclick="document.getElementById('newGrpModal').style.display='block'">手动录入商品</label>
                      <button class="J_edit-item" onclick="document.getElementById('editGrpModal').style.display='block'">编辑组</button>
                      <button class="cd-btn-ok J_btnOK" onclick="window.__floorSaved=(window.__floorSaved||0)+1">保存</button>
                    </div>

                    <!-- Gallery with J_sourceInfo[data-name] & a.cd-btn-ok.J_sourceEnsureBtn -->
                    <div id="gal0527" class="J_modalOverlay" style="display:none;width:500px;height:300px">
                      <input class="J_fileUpload" type="file" />
                      <ul class="J_sourceList">
                        <li><div class="J_sourceInfo" data-name="other_old.jpg" onclick="window.__galPicked='old'">旧图</div></li>
                        <li><div class="J_sourceInfo" data-name="F02_card.jpg" onclick="window.__galPicked='F02_card'">新图</div></li>
                      </ul>
                      <a class="cd-btn-ok J_sourceEnsureBtn" onclick="window.__galEnsured=true;document.getElementById('gal0527').style.display='none'">确定</a>
                    </div>

                    <!-- .cd-link-tool with label tab & pre-existing default first row -->
                    <script>
                      window.__doLinkSearch = function() {
                        const sku = document.querySelector('.J_searchInput').value;
                        const tr = document.createElement('tr');
                        const td1 = document.createElement('td');
                        const inp = document.createElement('input');
                        inp.className = 'cd-simulink-radio';
                        inp.type = 'radio';
                        inp.onclick = () => { window.__boundSku = sku; };
                        td1.appendChild(inp);
                        const td2 = document.createElement('td');
                        td2.textContent = sku + ' 目标商品';
                        tr.appendChild(td1);
                        tr.appendChild(td2);
                        document.querySelector('#linkTbl tbody').appendChild(tr);
                      };
                    </script>
                    <div class="cd-link-tool" style="display:block;width:440px;height:240px">
                      <label onclick="window.__labelTabClicked=true"><input type="radio" name="lt"/>商品详情</label>
                      <input class="J_searchInput" type="text" />
                      <button class="J_searchBtn" onclick="window.__doLinkSearch()">搜索</button>
                      <table id="linkTbl"><tbody>
                        <tr><td><input class="cd-simulink-radio" type="radio" onclick="window.__boundSku='DEFAULT_WRONG'" /></td><td>999999 默认首行</td></tr>
                      </tbody></table>
                      <button class="J_btnOK" onclick="window.__linkOk=true">确定</button>
                    </div>

                    <!-- Brand-new smart products direct 新建商品组 modal -->
                    <div id="newGrpModal" class="J_modalOverlay" style="display:none;width:520px;height:320px">
                      <button onclick="document.getElementById('addSkuModal').style.display='block'">添加商品</button>
                      <div id="addSkuModal" style="display:none">
                        <span onclick="window.__skuIdTab=true">SKU ID录入</span>
                        <textarea class="J_sku-textarea" placeholder="以英文逗号隔开"></textarea>
                        <button class="J_add-sku" onclick="window.__addedSkuVal=document.querySelector('.J_sku-textarea').value">添加</button>
                        <button class="J_submit" onclick="window.__submittedInner=true;document.getElementById('addSkuModal').style.display='none'">提交</button>
                      </div>
                      <button class="J_my-confirm-ok" onclick="window.__grpSaved=true;document.getElementById('newGrpModal').style.display='none'">保存商品组</button>
                    </div>

                    <!-- Edit smart products group modal with inline delete + non-button confirm -->
                    <div id="editGrpModal" class="J_modalOverlay" style="display:none;width:520px;height:300px">
                      <table class="sku-group-table"><tbody>
                        <tr data-sku="10011"><td>10011</td><td><span class="J_del-sku" onclick="window.__pendingDel=this.closest('tr');document.getElementById('delConfirm').style.display='block'">删除</span></td></tr>
                        <tr data-sku="10022"><td>10022</td><td><span class="J_del-sku">删除</span></td></tr>
                      </tbody></table>
                      <div id="delConfirm" style="display:none">
                        <div>确定删除吗？</div>
                        <span class="confirm-ok" onclick="if(window.__pendingDel){window.__pendingDel.remove();}document.getElementById('delConfirm').style.display='none'">确定</span>
                      </div>
                      <button class="J_my-confirm-ok" onclick="window.__editGrpSaved=true;document.getElementById('editGrpModal').style.display='none'">保存</button>
                    </div>

                    <!-- div.J_publishShop requiring real hover before dropdown appears -->
                    <div class="J_publishShop" style="width:120px;height:36px"
                         onmouseenter="document.getElementById('pubNowDiv').style.display='block'">发布店铺</div>
                    <div id="pubNowDiv" class="J_publishNow" style="display:none"
                         onclick="document.getElementById('pubConfirmDiv').style.display='block'">立即发布</div>
                    <div id="pubConfirmDiv" class="J_modalOverlay" style="display:none;width:260px;height:120px">
                      <button class="J_btnOK" onclick="window.__pubHoverOk=true;this.parentElement.style.display='none'">确定</button>
                    </div>
                    </body></html>"""
                )

                # Clear 4 default blank placeholders
                removed = decoration_dom.clear_default_placeholder_floors(page)
                self.assertEqual(removed, 4)
                self.assertEqual(page.locator(".J_layoutModule dd[data-module-floorid]").count(), 0)

                # Hide ALL margin/radius labels (not just first)
                panel = decoration_dom.active_config_panel(page)
                self.assertTrue(decoration_dom.hide_floor_bottom_margin(panel))
                self.assertTrue(page.locator("#hideB").is_checked())
                self.assertTrue(page.locator("#hideLR").is_checked())
                self.assertTrue(page.locator("#hideR").is_checked())

                # Gallery J_sourceInfo[data-name] + J_sourceEnsureBtn
                decoration_dom.upload_file_to_gallery_and_select(page, panel, sample_img)
                self.assertEqual(page.evaluate("() => window.__galPicked"), "F02_card")
                self.assertTrue(page.evaluate("() => Boolean(window.__galEnsured)"))

                # .cd-link-tool label tab + strict target SKU row radio (must NOT bind DEFAULT_WRONG)
                decoration_dom.bind_sku_in_cd_link_tool(page, "88005566")
                self.assertTrue(page.evaluate("() => Boolean(window.__labelTabClicked)"))
                self.assertEqual(page.evaluate("() => window.__boundSku"), "88005566")

                # Brand-new smart products direct 新建商品组 modal (comma-separated + J_add-sku + J_submit + J_my-confirm-ok)
                decoration_dom.configure_smart_products_manual_skus(page, panel, "镇店爆款", ["10011", "10022"])
                self.assertTrue(page.evaluate("() => Boolean(window.__skuIdTab)"))
                self.assertEqual(page.evaluate("() => window.__addedSkuVal"), "10011,10022")
                self.assertTrue(page.evaluate("() => Boolean(window.__submittedInner && window.__grpSaved)"))

                # Edit existing smart products group: inline delete + non-button confirm + count assertion
                del_res = decoration_dom.remove_sku_from_smart_products_group(page, panel, "10011")
                self.assertEqual(del_res["beforeCount"], 2)
                self.assertEqual(del_res["afterCount"], 1)
                self.assertTrue(page.evaluate("() => Boolean(window.__editGrpSaved)"))

                # div.J_publishShop hover + click 3-step publish
                decoration_dom.trigger_editor_three_step_publish(page)
                self.assertTrue(page.evaluate("() => Boolean(window.__pubHoverOk)"))

                # resolve_mobile_preview_frame MUST ignore main frame URL containing preview/modular-preview
                page.route(
                    "https://shop.jd.com/jdm/smartshop/preview/modular-preview*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=(
                            '<!doctype html><html><body><div>outer shell</div>'
                            '<iframe src="https://shop.jd.com/jdm/smartshop/preview/m?pageId=77"></iframe>'
                            '</body></html>'
                        ),
                    ),
                )
                page.route(
                    "https://shop.jd.com/jdm/smartshop/preview/m?*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body='<!doctype html><html><body><div id="real-mobile-frame">mobile</div></body></html>',
                    ),
                )
                page.goto("https://shop.jd.com/jdm/smartshop/preview/modular-preview?pageId=77", wait_until="load")
                chosen_frame = decoration_dom.resolve_mobile_preview_frame(page)
                self.assertNotEqual(chosen_frame, page.main_frame)
                self.assertIn("/preview/m?", chosen_frame.url)
                self.assertEqual(chosen_frame.locator("#real-mobile-frame").text_content(), "mobile")
                context.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
