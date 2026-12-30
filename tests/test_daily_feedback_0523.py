"""TDD regressions for v0.5.23: GitSource shallow.lock self-healing & fetch serialization."""
from __future__ import annotations

import concurrent.futures
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from heideng_merchant import update_catalog as catalog
from heideng_merchant.safety import SafetyError


def _make_local_remote(root: Path) -> Path:
    work = root / "work"
    remote = root / "remote.git"
    work.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Fixture"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "fixture@localhost"], check=True, capture_output=True)
    (work / "updates").mkdir()
    (work / "updates" / "stable-index.json").write_text(
        json.dumps({"payload": {"sequence": 1, "releases": []}}),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(work), "add", "updates/stable-index.json"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "fixture index"], check=True, capture_output=True)
    subprocess.run(["git", "clone", "--bare", str(work), str(remote)], check=True, capture_output=True)
    return remote


class GitSourceLockSelfHealingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.remote = _make_local_remote(self.root)
        self.cache = self.root / "updates" / "source.git"

    def tearDown(self):
        self.tmp.cleanup()

    def _source(self):
        src = catalog.GitSource(self.cache, "owner/repo", ref="refs/heads/main")
        src.url = str(self.remote)
        return src

    def test_git_source_self_heals_stale_shallow_lock(self):
        src = self._source()
        first = src.read_index()
        self.assertEqual(first["payload"]["sequence"], 1)

        stale_lock = self.cache / "shallow.lock"
        stale_lock.write_text("", encoding="utf-8")
        self.assertTrue(stale_lock.is_file())

        healed = src.read_index()
        self.assertEqual(healed["payload"]["sequence"], 1)
        self.assertFalse(stale_lock.exists())

    def test_git_source_refuses_symlink_stale_lock_without_unlinking(self):
        src = self._source()
        src.read_index()

        stale_lock = self.cache / "shallow.lock"
        stale_lock.write_text("sentinel", encoding="utf-8")

        real_is_linked = catalog.is_linked

        def fake_is_linked(path):
            if Path(path).name == "shallow.lock":
                return True
            return real_is_linked(path)

        with patch.object(catalog, "is_linked", side_effect=fake_is_linked):
            with self.assertRaisesRegex(SafetyError, "linked-update-cache"):
                src.read_index()
        self.assertTrue(stale_lock.is_file())
        self.assertEqual(stale_lock.read_text(encoding="utf-8"), "sentinel")

    def test_git_source_concurrent_fetches_are_serialized(self):
        # Prime cache then hammer concurrent read_index calls across separate GitSource instances
        self._source().read_index()

        def worker(_index):
            return self._source().read_index()["payload"]["sequence"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(worker, range(8)))
        self.assertEqual(results, [1] * 8)

    def test_git_source_non_lock_failure_preserves_sanitized_error(self):
        src = self._source()
        src.url = str(self.root / "does-not-exist.git")
        with self.assertRaisesRegex(SafetyError, "update-private-source-unreachable-or-access-required"):
            src.fetch()


if __name__ == "__main__":
    unittest.main()
