"""TDD regressions for v0.5.18 host built-in media self-judgment & zero-key adoption."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from heideng_merchant.cli import build_parser
from heideng_merchant.image_design import handle as handle_image_design
from tests.test_daily_feedback_0512 import load_refresh

ROOT = Path(__file__).resolve().parents[1]


class HostBuiltinMedia0518Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def _make_refresh_run(self, name="run-host"):
        run = self.tmp / name
        (run / "sources").mkdir(parents=True)
        (run / "generated").mkdir(parents=True)
        job = {
            "profile": "pop-synth",
            "venderId": 88,
            "shopId": 66,
            "shopName": "合成测试店",
            "productIds": [3001],
            "scope": "main",
        }
        (run / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        Image.new("RGB", (800, 800), (210, 110, 70)).save(run / "sources/src-3001.img", format="PNG")
        plan = {
            "tasks": {
                "slot-3001": {
                    "key": "slot-3001",
                    "sourceKey": "src-3001",
                    "productId": 3001,
                    "scope": "main",
                    "currentUrl": "https://img10.360buyimg.com/n1/jfs/t1/synth.jpg",
                }
            },
            "products": [
                {
                    "productId": 3001,
                    "title": "合成款保温杯",
                    "positions": [{"key": "slot-3001", "sourceKey": "src-3001", "group": "0000000000", "position": 1}],
                }
            ],
        }
        (run / "plan-batch.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        return run

    def test_adopt_host_images_works_without_lts4ai_key_and_connects_to_qa_and_upload(self):
        gen = load_refresh("generate")
        compare = load_refresh("compare")
        upload = load_refresh("upload")
        common = load_refresh("_common")
        from heideng_merchant import publication

        run = self._make_refresh_run("run-adopt-ok")
        job = common.load_json(run / "job.json")
        publication.configure(job, "planned")
        common.save_json(run / "job.json", job)

        # Host built-in tool outputs a JPEG outside the run dir; NO LTS4AI key in env
        host_out = self.tmp / "host-out.jpg"
        Image.new("RGB", (1024, 1024), (60, 130, 200)).save(host_out, format="JPEG")
        mapping = self.tmp / "adopt.json"
        mapping.write_text(json.dumps({"slot-3001": str(host_out)}), encoding="utf-8")

        buf = io.StringIO()
        with patch.dict(os.environ, {}, clear=False), redirect_stdout(buf):
            os.environ.pop("HEIDENG_MERCHANT_LTS4AI_API_KEY", None)
            gen.main(["generate.py", str(run), "--adopt-host-images", str(mapping)])

        lines = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip().startswith("{")]
        adopted_receipt = next(item for item in lines if item.get("status") == "adopted")
        self.assertEqual(adopted_receipt["adoptedCount"], 1)
        self.assertFalse(adopted_receipt["paidCalls"])
        self.assertEqual(adopted_receipt["fee"], "free")

        # Ledger and converted PNG exist and match upload.py + compare.py --qa-checklist expectations
        png_path = run / "generated/slot-3001.png"
        self.assertTrue(png_path.is_file())
        ledger = common.load_json(run / "internal-generation.json")
        row = ledger["slot-3001"]
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["disposition"], "host-generated")
        self.assertEqual(row["provider"], "host-builtin")
        self.assertEqual(row["attempts"], 0)

        # Pre-upload QA checklist runs cleanly on the adopted host image
        compare.main(["compare.py", str(run), "--qa-checklist"])
        qa = json.loads((run / "comparisons/preupload-qa.json").read_text(encoding="utf-8"))
        self.assertEqual(qa["comparedSlots"], 1)
        self.assertEqual(qa["slots"][0]["afterSize"], [1024, 1024])

        # upload.py picks up the adopted key without needing any paid receipt
        api = Mock()
        api.get.side_effect = lambda skill, url, *a: (
            {"data": [{"zoneType": 1, "zoneId": 15}]} if url.endswith("media-zones") else {"data": [{"status": 1, "categoryId": 2}]}
        )
        api.upload.return_value = {"success": True, "data": {"success": True, "imgUrl": "jfs/t1/adopted.png", "imgId": "9"}}
        with patch.object(upload.common, "connect", return_value=api), patch.object(upload.common, "verify_identity"):
            upload.main(["upload.py", str(run)])
        uploads = common.load_json(run / "uploads.json")
        self.assertEqual(uploads["slot-3001"]["status"], "succeeded")

    def test_adopt_host_images_directory_mode_and_safety_guards(self):
        gen = load_refresh("generate")
        common = load_refresh("_common")

        # 1) Directory mode: host saved <key>.png directly in a folder
        run_dir_mode = self._make_refresh_run("run-dir-mode")
        drop = self.tmp / "drop"
        drop.mkdir()
        Image.new("RGB", (800, 800), (90, 160, 120)).save(drop / "slot-3001.png", format="PNG")
        gen.main(["generate.py", str(run_dir_mode), "--adopt-host-images", str(drop)])
        self.assertEqual(common.load_json(run_dir_mode / "internal-generation.json")["slot-3001"]["disposition"], "host-generated")

        # 2) Refuses if original product source image was never downloaded
        run_no_src = self._make_refresh_run("run-no-src")
        (run_no_src / "sources/src-3001.img").unlink()
        with self.assertRaises((SystemExit, ValueError)):
            gen.main(["generate.py", str(run_no_src), "--adopt-host-images", str(drop)])

        # 3) Never overwrites an existing paid / unknown request in internal-generation.json
        run_paid = self._make_refresh_run("run-paid-guard")
        common.save_json(
            run_paid / "internal-generation.json",
            {"slot-3001": {"status": "unknown", "attempts": 1, "reservationId": "res-1"}},
        )
        with self.assertRaisesRegex(ValueError, "原请求|回执"):
            gen.main(["generate.py", str(run_paid), "--adopt-host-images", str(drop)])

        # 4) Rejects out-of-plan key
        bad_map = self.tmp / "bad-map.json"
        bad_map.write_text(json.dumps({"not-in-plan": str(drop / "slot-3001.png")}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "原计划"):
            gen.main(["generate.py", str(run_dir_mode), "--adopt-host-images", str(bad_map)])

    def test_image_design_remembers_channel_preference_per_shop_without_fee_grant(self):
        state = self.tmp / "state"
        (state / "linker").mkdir(parents=True)
        (state / "linker/shops.json").write_text(
            json.dumps({"profiles": {"s1": {"shopId": "66", "venderId": "88", "shopName": "甲店"}}}),
            encoding="utf-8",
        )
        parsed = build_parser().parse_args([
            "image-design", "remember", "--shop-id", "66", "--vender-id", "88",
            "--channel-preference", "host-first", "--source-ref", "商家确认优先用宿主内置生图",
        ])
        saved = handle_image_design(state, parsed)
        self.assertFalse(saved["feeAuthorized"])
        self.assertEqual(saved["channelPreference"]["mode"], "host-first")

        shown = handle_image_design(
            state,
            build_parser().parse_args(["image-design", "show", "--shop-id", "66", "--vender-id", "88"]),
        )
        self.assertEqual(shown["channelPreference"]["mode"], "host-first")

    def test_docs_delegate_media_capability_judgment_to_host_agent(self):
        skill_doc = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        img_doc = (ROOT / "references/experience-images.md").read_text(encoding="utf-8")
        vid_doc = (ROOT / "references/experience-video.md").read_text(encoding="utf-8")
        self.assertIn("内置", skill_doc)
        self.assertIn("--adopt-host-images", img_doc)
        self.assertIn("内置", vid_doc)


if __name__ == "__main__":
    unittest.main()
