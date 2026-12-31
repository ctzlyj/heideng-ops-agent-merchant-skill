"""Synthetic TDD regression tests for daily feedback batch 1641-2322 (v0.5.32)."""
from __future__ import annotations

import importlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from heideng_merchant import cli, decoration, decoration_dom, runtime_dependencies
from heideng_merchant.safety import SafetyError

ROOT = Path(__file__).resolve().parents[1]


def _load_connection_module(name: str):
    app_dir = str(ROOT / "mature" / "connection" / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    if name in sys.modules:
        return importlib.reload(sys.modules[name])
    return importlib.import_module(name)


def _load_listing_module(name: str):
    scripts_dir = str(ROOT / "mature" / "listing" / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    if name in sys.modules:
        return importlib.reload(sys.modules[name])
    return importlib.import_module(name)


class DailyFeedback0532Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "run-0532"
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_cli_auto_reexec_browser_runtime_for_decoration_and_digital_live(self):
        self.assertTrue(
            hasattr(runtime_dependencies, "reexec_browser_runtime"),
            "runtime_dependencies must expose reexec_browser_runtime",
        )
        state_dir = self.run_dir / "state"
        with patch("heideng_merchant.runtime_dependencies.reexec_browser_runtime", return_value=0) as reexec, \
             patch("heideng_merchant.feedback.delegated") as delegated:
            rc_dec = cli.main([
                "--state", str(state_dir),
                "decoration", "probe",
                "--run-dir", str(self.run_dir / "dec"),
            ])
            self.assertEqual(rc_dec, 0)
            self.assertEqual(reexec.call_count, 1)
            self.assertEqual(delegated.call_count, 1)

            rc_live = cli.main([
                "--state", str(state_dir),
                "digital-live", "check",
                "--run-dir", str(self.run_dir / "live"),
                "--profile-dir", str(self.run_dir / "prof"),
            ])
            self.assertEqual(rc_live, 0)
            self.assertEqual(reexec.call_count, 2)
            self.assertEqual(delegated.call_count, 2)

        # Direct reexec_browser_runtime switches to runtime_python when playwright import fails
        fake_venv_py = state_dir / "runtime-venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        fake_venv_py.parent.mkdir(parents=True, exist_ok=True)
        fake_venv_py.write_bytes(b"")
        (state_dir / "runtime-venv" / "pyvenv.cfg").write_text("include-system-site-packages = false\n", encoding="utf-8")

        real_import = __import__

        def _missing_playwright(name, *args, **kwargs):
            if name == "playwright.sync_api" or name.startswith("playwright"):
                raise ImportError("No module named 'playwright'")
            return real_import(name, *args, **kwargs)

        with patch.dict(os.environ, {}, clear=False), \
             patch("builtins.__import__", side_effect=_missing_playwright), \
             patch.object(runtime_dependencies.subprocess, "call", return_value=0) as sp_call:
            os.environ.pop("HEIDENG_MERCHANT_BROWSER_RUNTIME", None)
            rc = runtime_dependencies.reexec_browser_runtime(state_dir, ["decoration", "probe"])
            self.assertEqual(rc, 0)
            sp_call.assert_called_once()
            cmd = sp_call.call_args.args[0]
            self.assertEqual(Path(cmd[0]).resolve(), fake_venv_py.resolve())
            self.assertEqual(sp_call.call_args.kwargs["env"]["HEIDENG_MERCHANT_BROWSER_RUNTIME"], "1")

    def test_decoration_sanitize_draft_title_and_stale_png_cleanup(self):
        # ShopProjectService.createProject rejects special symbols like ｜ / ： and >20 chars
        cleaned = decoration.sanitize_draft_title("春季上新｜旗舰店/主推：全场满减超长草稿名称测试999")
        self.assertLessEqual(len(cleaned), 20)
        for bad in ("｜", "|", "/", "：", ":", "\\", "*", "?", '"', "<", ">"):
            self.assertNotIn(bad, cleaned)
        self.assertTrue(cleaned.startswith("春季上新"))
        self.assertEqual(decoration.sanitize_draft_title("   ｜/：  "), "黑灯智铺草稿")

        # Force fallback to JPEG by making PNG bytes exceed limit while JPEG fits
        import random
        rng = random.Random(532)
        img = Image.new("RGB", (1125, 420))
        img.frombytes(bytes(rng.getrandbits(8) for _ in range(1125 * 420 * 3)))
        buf_big = io.BytesIO()
        img.save(buf_big, format="PNG")
        big_png = buf_big.getvalue()
        jpg_probe = io.BytesIO()
        img.save(jpg_probe, format="JPEG", quality=70, optimize=True)
        limit_between = (len(big_png) + len(jpg_probe.getvalue())) // 2
        self.assertGreater(len(big_png), limit_between)
        self.assertLess(len(jpg_probe.getvalue()), limit_between)

        target_png = self.run_dir / "F02_grid.png"
        target_png.write_bytes(b"stale-png-placeholder")
        with patch.object(decoration, "MAX_SLICE_BYTES", limit_between):
            meta = decoration.encode_slice_under_limit(big_png, target_png, platform_kind="mobile")
        self.assertEqual(Path(meta["path"]).suffix.lower(), ".jpg")
        self.assertTrue(Path(meta["path"]).is_file())
        self.assertFalse(target_png.exists(), "Stale sibling .png must be removed after .jpg fallback")

    def test_decoration_login_wall_fast_fail_and_msite_queue_detection(self):
        self.assertTrue(decoration.is_smartshop_login_url("https://passport.jd.com/new/login.aspx?ReturnUrl=foo"))
        self.assertTrue(decoration.is_smartshop_login_url("https://passport.shop.jd.com/login/index.action"))
        self.assertFalse(decoration.is_smartshop_login_url("https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home"))

        login_block = decoration.evaluate_smartshop_access("https://passport.shop.jd.com/login/index.action")
        self.assertFalse(login_block["ok"])
        self.assertEqual(login_block["status"], "blocked-login-expired")
        self.assertEqual(login_block["error"], "smartshop-login-expired-relogin-required")

        fake_login_page = SimpleNamespace(url="https://passport.jd.com/new/login.aspx")
        with self.assertRaisesRegex(SafetyError, "smartshop-login-expired-relogin-required"):
            decoration_dom.wait_smartshop_list_ready(fake_login_page, timeout_ms=5000)

    def test_jd_product_mover_rewrites_n0_watermark_urls_to_imgzone(self):
        mover = _load_listing_module("jd_product_mover")
        self.assertEqual(
            mover.jd_image_url("https://img14.360buyimg.com/n0/jfs/t1/1234/5/6789/abc.jpg", square=True),
            "https://img14.360buyimg.com/imgzone/jfs/t1/1234/5/6789/abc.jpg",
        )
        self.assertEqual(
            mover.jd_image_url("//img10.360buyimg.com/n0/s800x800_jfs/t1/11/22/33.jpg.avif", square=False),
            "https://img10.360buyimg.com/imgzone/jfs/t1/11/22/33.jpg",
        )
        self.assertEqual(
            mover.jd_image_url("https://img30.360buyimg.com/popWaterMark/jfs/t1/9/8/7.png", square=True),
            "https://img30.360buyimg.com/imgzone/jfs/t1/9/8/7.png",
        )
        # Relative paths preserve existing clean behavior
        self.assertEqual(
            mover.jd_image_url("jfs/t1/clean.jpg", square=True),
            "https://img10.360buyimg.com/n1/s800x800_jfs/t1/clean.jpg",
        )
        self.assertEqual(
            mover.jd_image_url("jfs/t1/detail.jpg", square=False),
            "https://img10.360buyimg.com/img/jfs/t1/detail.jpg",
        )

    def test_connection_write_json_retries_winerror_and_restore_default_safe(self):
        shoplib = _load_connection_module("shoplib")
        server = _load_connection_module("server")

        target = self.run_dir / "config.json"
        attempts = {"n": 0}
        real_replace = os.replace

        def flaky_replace(src, dst):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                err = PermissionError("Access is denied")
                err.winerror = 5
                raise err
            return real_replace(src, dst)

        with patch.object(shoplib.os, "replace", side_effect=flaky_replace), \
             patch.object(shoplib.time, "sleep"):
            shoplib.write_json(target, {"default_profile": "shop-a"})
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"default_profile": "shop-a"})

        # _restore_default must never raise unhandled PermissionError inside background monitor thread
        job = server.LoginJob("shop-a", "合成店铺")
        job._config_path = target
        job._default_before = "shop-orig"
        job._default_existed = True
        with patch.object(server.sl, "read_json", return_value={"default_profile": "shop-a"}), \
             patch.object(server.sl, "write_json", side_effect=PermissionError("locked")):
            job._restore_default()  # must not raise

    def test_browser_auth_resume_wakes_parked_waiting_login_worker(self):
        browser_auth = _load_connection_module("browser_auth")
        calls = {"observe": 0}
        ready_gate = threading.Event()

        class FakeBrowser:
            def open_login(self, target):
                pass

            def observe(self):
                calls["observe"] += 1
                if ready_gate.is_set():
                    return {"loggedIn": True, "identity": {"shopName": "合成测试店", "venderId": "9001", "shopId": "9001"}, "challenge": ""}
                return {"loggedIn": False, "identity": {}, "challenge": ""}

            def open_oauth(self, url):
                pass

            def confirm(self):
                return {}

            def close(self):
                pass

        fake_login = Mock()
        fake_login.status = "success"
        fake_login.error_kind = ""
        fake_login.url = ""
        fake_login._done = threading.Event()
        fake_login._done.set()

        with patch.object(browser_auth.sl, "mark_auth_pending", return_value=True):
            job = browser_auth.BrowserAuthJob(
                "synth-prof",
                "合成测试店",
                "9001",
                browser=FakeBrowser(),
                login_factory=Mock(return_value=fake_login),
                login_timeout=0.02,
                oauth_timeout=1.0,
                poll_interval=0.005,
            )
            with patch.object(job, "_verify_and_commit", side_effect=lambda: job._finish("success", "ready", "ok")):
                job.start()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and "resume" not in job.message:
                    time.sleep(0.01)
                self.assertEqual(job.status, "waiting")
                self.assertEqual(job.stage, "waiting_login")

                # Now merchant finishes login and host calls resume()
                ready_gate.set()
                job.resume()
                self.assertTrue(job._done.wait(2.0), "resume() must wake parked waiting_login worker")
                self.assertEqual(job.status, "success")
                job.shutdown(timeout=2)

    def test_decoration_dom_v0532_live_shop_calibrations(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")

        sample_img = self.run_dir / "F03_banner.jpg"
        Image.new("RGB", (1125, 420), "steelblue").save(sample_img, "JPEG")

        with sync_playwright() as pw:
            try:
                browser = decoration_dom._launch_anonymous_headless_browser(pw, "pc-1920")
            except Exception as exc:
                self.skipTest(f"No headless browser binary available: {exc}")
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 960})
                page = context.new_page()

                # 1. create_new_unpublished_draft fails fast on modal format error & NEVER returns list URL
                context.route(
                    "https://shop.jd.com/jdm/smartshop/list*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <button id="btnNew" onclick="document.getElementById('newModal').style.display='block'">新建页面</button>
                        <div id="newModal" class="jd-modal" style="display:none;width:360px;height:180px">
                          <input placeholder="请输入页面名称" type="text" id="draftInp" />
                          <div id="errBox" class="jd-message-error" style="display:none"></div>
                          <button onclick="
                            const v = document.getElementById('draftInp').value;
                            window.__submittedDraftName = v;
                            if (v.includes('｜') || v.length > 20) {
                              document.getElementById('errBox').textContent = '名字格式不正确';
                              document.getElementById('errBox').style.display = 'block';
                              return;
                            }
                            if (window.__forceStuck) {
                              document.getElementById('newModal').style.display = 'none';
                              return;
                            }
                            document.getElementById('newModal').style.display = 'none';
                            const tr = document.createElement('tr');
                            tr.innerHTML = '<td>' + v + '</td><td>未发布</td><td><a target=\\'_blank\\' href=\\'https://shop.jd.com/jdm/smartshop/editor/draft-532\\'>装修</a></td>';
                            document.querySelector('#t tbody').appendChild(tr);
                          ">确认</button>
                        </div>
                        <table id="t" class="jd-table"><tbody>
                          <tr><td>旧草稿</td><td>未发布</td><td><a href="#old">装修</a></td></tr>
                        </tbody></table>
                        </body></html>""",
                    ),
                )
                context.route(
                    "https://shop.jd.com/jdm/smartshop/editor/draft-532*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="<!doctype html><html><body><div>editor-532</div></body></html>",
                    ),
                )
                page.goto("https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home", wait_until="load")
                # Title with forbidden ｜ gets sanitized and succeeds
                editor_url = decoration_dom.create_new_unpublished_draft(page, "春季焕新｜店铺首页/超长草稿名称0532测试")
                self.assertIn("/editor/draft-532", editor_url)
                submitted = page.evaluate("() => window.__submittedDraftName")
                self.assertNotIn("｜", submitted)
                self.assertLessEqual(len(submitted), 20)

                # If creation silently fails and stays on list page, MUST raise SafetyError (never return list URL)
                page.goto("https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home", wait_until="load")
                page.evaluate("() => { window.__forceStuck = true; }")
                with patch.object(decoration_dom.time, "sleep"), \
                     self.assertRaisesRegex(SafetyError, "smartshop-create-draft-failed"):
                    decoration_dom.create_new_unpublished_draft(page, "卡住草稿测试", wait_row_timeout_s=0.2)

                # 2. Live DOM suite: active_config_panel overlay isolation, clear_default_placeholder_floors modal scope,
                #    real-click J_picCheckbox gallery select, cd-link-tool .cd-sure-btn.J_searchBtn + .cd-footer .cd-ok.J_ok,
                #    visible hotspot canvas ignoring hidden prior-floor canvas, smart-products J_addGoodsGroup + span.J_edit-item,
                #    publish hover-only a.J_atOnce without collapsing dropdown, and list readback verification.
                page.set_content(
                    """<!doctype html><html><body style="margin:0">
                    <!-- Open config panel with outer .J_moduleConfigContainer + inner .cd-module-form-overlay -->
                    <div class="J_moduleConfigContainer" style="display:block;padding:8px">
                      <button class="cd-btn-ok J_btnOK" onclick="window.__wrongPanelOkClicked=true">误点面板保存</button>
                      <div class="cd-module-form-overlay" style="display:block;padding:8px">
                        <input placeholder="模块名称" value="旧模块名" />
                        <input placeholder="最多20个字符" value="" />
                        <button class="J_openImgCenter" onclick="document.getElementById('gal532').style.display='block'">图库</button>
                        <button class="J_openHotedit" onclick="document.getElementById('hot532').style.display='block'">热区</button>
                        <span class="cd-btn-gray J_addGoodsGroup" onclick="document.getElementById('grp532').style.display='block'">手动录入商品</span>
                        <button class="cd-btn-ok J_btnOK" onclick="window.__innerOverlaySaved=(window.__innerOverlaySaved||0)+1">保存本层</button>
                      </div>
                    </div>

                    <!-- Floor drawer with removable placeholder (no modal confirm should hit outer panel J_btnOK) -->
                    <dl class="J_layoutModule" style="position:fixed;top:0;left:1100px;width:280px;height:400px">
                      <dd data-module-floorid="p-1">默认占位<i data-type="remove" onclick="this.parentElement.remove()">x</i></dd>
                    </dl>

                    <!-- Gallery modal requiring real click on input.J_picCheckbox -->
                    <div id="gal532" class="J_modalOverlay" style="display:none;width:500px;height:300px">
                      <input class="J_fileUpload" type="file" />
                      <ul class="J_sourceList">
                        <li>
                          <div class="cd-pic-show">
                            <input type="checkbox" class="J_picCheckbox" onchange="window.__cbChecked=this.checked" />
                            <div class="J_sourceInfo" data-name="F03_banner.jpg">F03_banner.jpg</div>
                          </div>
                        </li>
                      </ul>
                      <a class="cd-btn-ok J_sourceEnsureBtn" onclick="if(!document.querySelector('.J_picCheckbox').checked){return;}window.__gal532Ok=true;document.getElementById('gal532').style.display='none'">确定</a>
                    </div>

                    <!-- Hidden prior-floor hotspot canvas (must be ignored!) + visible current hotspot modal -->
                    <div class="J_hotContainer" style="display:none">
                      <img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" style="width:10px;height:10px" />
                    </div>
                    <div id="hot532" class="J_modalOverlay" style="display:none;position:fixed;left:40px;top:40px;width:500px;height:400px;background:#fff">
                      <div class="J_hotContainer" style="width:338px;height:160px;position:relative;border:1px solid #ccc">
                        <img id="hotImg" draggable="false" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" style="display:block;width:338px;height:126px" />
                      </div>
                      <div id="urlHolder"></div>
                      <button class="J_btnOK" onclick="window.__hot532Saved=true;document.getElementById('hot532').style.display='none'">确定</button>
                    </div>
                    <script>
                      (function(){
                        let dragging = false, sx = 0, sy = 0;
                        const hc = document.querySelector('#hot532 .J_hotContainer');
                        hc.addEventListener('mousedown', e => { e.preventDefault(); dragging = true; sx = e.clientX; sy = e.clientY; });
                        window.addEventListener('mouseup', e => {
                          if (!dragging) return;
                          dragging = false;
                          if (Math.abs(e.clientX - sx) >= 40 && Math.abs(e.clientY - sy) >= 40) {
                            const btn = document.createElement('button');
                            btn.className = 'J_openUrlCenter';
                            btn.textContent = '链接';
                            btn.onclick = () => { document.getElementById('link532').style.display = 'block'; };
                            document.getElementById('urlHolder').appendChild(btn);
                          }
                        });
                      })();
                    </script>

                    <!-- .cd-link-tool with hidden select + .cd-sure-btn.J_searchBtn + .cd-footer .cd-ok.J_ok -->
                    <div id="link532" class="cd-link-tool" style="display:none;position:fixed;left:80px;top:60px;width:440px;height:240px;background:#eee">
                      <span class="cd-select-el" style="display:none"><select class="J_searchBtn"><option>hidden</option></select></span>
                      <label onclick="document.getElementById('skuSearchWrap').style.display='block'">商品详情</label>
                      <div id="skuSearchWrap" style="display:none">
                        <input class="J_searchInput" type="text" />
                        <span class="cd-sure-btn J_searchBtn" onclick="
                          const sku = document.querySelector('#link532 .J_searchInput').value;
                          const tr = document.createElement('tr');
                          tr.innerHTML = '<td><input type=\\'radio\\' class=\\'cd-simulink-radio\\' onclick=\\'window.__link532Sku=&quot;'+sku+'&quot;\\'/></td><td>'+sku+'</td>';
                          document.querySelector('#link532 tbody').appendChild(tr);
                        ">搜索</span>
                        <table><tbody></tbody></table>
                      </div>
                      <div class="cd-footer">
                        <a class="cd-ok J_ok" onclick="window.__link532Ok=true;document.getElementById('link532').style.display='none'">确定</a>
                      </div>
                    </div>

                    <!-- Smart products modal with span.J_edit-item -->
                    <div id="grp532" class="J_modalOverlay" style="display:none;position:fixed;left:60px;top:60px;width:460px;height:260px;background:#fff">
                      <span class="J_edit-item" onclick="document.getElementById('skuBox532').style.display='block'">添加商品</span>
                      <div id="skuBox532" style="display:none">
                        <span>SKU ID录入</span>
                        <textarea class="J_sku-textarea"></textarea>
                        <button class="J_add-sku" onclick="window.__grp532Skus=document.querySelector('#grp532 .J_sku-textarea').value">添加</button>
                        <button class="J_submit" onclick="document.getElementById('skuBox532').style.display='none'">提交</button>
                      </div>
                      <button class="J_my-confirm-ok" onclick="window.__grp532Done=true;document.getElementById('grp532').style.display='none'">保存</button>
                    </div>

                    <!-- Hover-only div.J_publishShop where clicking toggles dropdown closed! -->
                    <div class="J_publishShop" style="position:fixed;right:20px;top:10px;width:120px;height:34px"
                         onmouseenter="document.getElementById('pubMenu').style.display='block'"
                         onclick="const m=document.getElementById('pubMenu'); m.style.display = (m.style.display==='block'?'none':'block');">
                      发布店铺
                      <div id="pubMenu" class="cd-publish-select" style="display:none">
                        <a class="J_atOnce" onclick="document.getElementById('pubConfirm532').style.display='block'">立即发布</a>
                      </div>
                    </div>
                    <div id="pubConfirm532" class="J_modalOverlay" style="display:none;width:260px;height:120px">
                      <button class="J_btnOK" onclick="window.__pub532Confirmed=true;this.parentElement.style.display='none'">确定</button>
                    </div>
                    </body></html>"""
                )

                # active_config_panel isolates inner .cd-module-form-overlay
                panel = decoration_dom.active_config_panel(page)
                self.assertEqual(panel.locator("input[placeholder*='20个字符']").count(), 1)

                # clear_default_placeholder_floors removes p-1 WITHOUT clicking panel's .J_btnOK!
                removed = decoration_dom.clear_default_placeholder_floors(page)
                self.assertEqual(removed, 1)
                self.assertFalse(page.evaluate("() => Boolean(window.__wrongPanelOkClicked)"))
                self.assertEqual(page.evaluate("() => window.__innerOverlaySaved || 0"), 0)

                # Real click activates J_picCheckbox
                decoration_dom.upload_file_to_gallery_and_select(page, panel, sample_img)
                self.assertTrue(page.evaluate("() => Boolean(window.__cbChecked && window.__gal532Ok)"))

                # Hotspot draws on visible modal canvas (not hidden prior canvas!) & binds SKU via .cd-sure-btn.J_searchBtn + .cd-footer .cd-ok.J_ok
                drawn = decoration_dom.open_hotspot_editor_and_draw_zones(
                    page,
                    panel,
                    [{"label": "主推A", "skuId": "77001122", "pixelRect": {"x": 20, "y": 20, "width": 500, "height": 360}}],
                    source_width=1125,
                    source_height=420,
                )
                self.assertEqual(drawn, 1)
                self.assertEqual(page.evaluate("() => window.__link532Sku"), "77001122")
                self.assertTrue(page.evaluate("() => Boolean(window.__link532Ok && window.__hot532Saved)"))

                # Smart products supports span.J_addGoodsGroup & span.J_edit-item
                decoration_dom.configure_smart_products_manual_skus(page, panel, "热销单品", ["77001122", "77003344"])
                self.assertEqual(page.evaluate("() => window.__grp532Skus"), "77001122,77003344")
                self.assertTrue(page.evaluate("() => Boolean(window.__grp532Done && window.__innerOverlaySaved >= 1)"))

                # Publish hovers J_publishShop WITHOUT re-clicking to collapse dropdown, then clicks a.J_atOnce -> .J_btnOK
                decoration_dom.trigger_editor_three_step_publish(page)
                self.assertTrue(page.evaluate("() => Boolean(window.__pub532Confirmed)"))

                # 3. assemble_mobile_floors fails fast when editor rejects drop (jshopx incompatible)
                page.set_content(
                    """<!doctype html><html><body style="margin:0">
                    <div class="left-lib" style="height:840px;width:220px">
                      <div class="J_dragItem" data-tpl-id="349378" style="margin-top:200px;height:56px">图片热区</div>
                    </div>
                    <div class="J_canvas" style="position:fixed;left:450px;top:80px;width:390px;height:780px">
                      <div class="J_moduleTag" style="height:120px">锁1</div>
                      <div class="J_moduleTag" style="height:120px">锁2</div>
                      <div class="J_moduleTag" style="height:120px">锁3</div>
                      <div class="J_moduleTag" style="height:120px">锁4</div>
                    </div>
                    </body></html>"""
                )
                with self.assertRaisesRegex(SafetyError, "smartshop-editor-drop-not-accepted"):
                    decoration_dom.assemble_mobile_floors(
                        page,
                        [{"moduleType": "hotspot", "sliceId": "S1"}],
                        {"S1": {"path": str(sample_img), "width": 1125, "height": 420}},
                        clear_default_placeholders=False,
                    )

                # 4. verify_draft_published_on_list rejects still-unpublished draft and accepts published draft
                context.route(
                    "https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home&case=unpub",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <button>新建页面</button>
                        <table class="jd-table"><tbody>
                          <tr><td>春季草稿A</td><td>未发布</td><td><span class="jd-switch"></span></td></tr>
                        </tbody></table></body></html>""",
                    ),
                )
                context.route(
                    "https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home&case=pub",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <button>新建页面</button>
                        <table class="jd-table"><tbody>
                          <tr><td>春季草稿A</td><td>已发布</td><td><span class="jd-switch jd-switch-checked"></span></td></tr>
                        </tbody></table></body></html>""",
                    ),
                )
                with self.assertRaisesRegex(SafetyError, "smartshop-publish-status-not-confirmed"):
                    decoration_dom.verify_draft_published_on_list(
                        page,
                        "春季草稿A",
                        list_url="https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home&case=unpub",
                    )
                verified = decoration_dom.verify_draft_published_on_list(
                    page,
                    "春季草稿A",
                    list_url="https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home&case=pub",
                )
                self.assertTrue(verified["verified"])

                # 5. verify_buyer_dual_end_anonymous non_fatal=True records pcCaptureError instead of aborting receipt
                with patch.object(decoration_dom, "capture_benchmark_msite", return_value={"ok": True, "screenshot": "m.png", "floorImageCount": 4}), \
                     patch.object(decoration_dom, "capture_benchmark_pc", side_effect=TimeoutError("pc slow")):
                    ev = decoration_dom.verify_buyer_dual_end_anonymous(
                        pw, "900100", self.run_dir / "buyer-ev", check_mobile=True, check_pc=True, non_fatal=True
                    )
                self.assertEqual(ev["mobileBuyerScreenshot"], "m.png")
                self.assertIn("pc slow", ev["pcCaptureError"])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
