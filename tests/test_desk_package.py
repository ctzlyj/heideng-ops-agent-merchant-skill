"""Test the actual distributable, not a source-tree import with extra modules available."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from heideng_merchant.distribution import source_payload

ROOT = Path(__file__).resolve().parents[1]


class InstalledDeskTests(unittest.TestCase):
    def test_audited_payload_alone_loads_every_desk_component(self):
        version = (ROOT / "VERSION").read_text(encoding="utf8").strip()
        _, payload = source_payload(ROOT, version)
        with TemporaryDirectory() as space:
            root = Path(space)
            for name, raw in payload.items():
                target = root / name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(raw)
            code = """
import json, pathlib, sys
sys.path.insert(0,str(pathlib.Path.cwd()))
from heideng_merchant import (desk, desk_client, desk_changes, desk_exports, desk_math,
    desk_routes, desk_web, shop_catalog, shop_content, shop_reports, image_workbench, image_evidence, sku_window)
from heideng_merchant import VERSION, spec_preservation, buyer_browser
from heideng_merchant.cli import build_parser
for action in desk.ACTIONS:
    assert build_parser().parse_args(['desk',action]).action==action
assert all(pathlib.Path(v.__file__).resolve().is_relative_to(pathlib.Path.cwd().resolve())
    for k,v in sys.modules.items() if k.startswith('heideng_merchant.'))
print(json.dumps({'version':VERSION,'actions':len(desk.ACTIONS)}))
"""
            result = subprocess.run([sys.executable, "-I", "-B", "-c", code],
                cwd=space, capture_output=True, encoding="utf8", timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["version"], version)
