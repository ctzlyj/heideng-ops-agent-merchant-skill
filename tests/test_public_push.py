"""Exercise the public tree guard with local, disposable Git objects only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PublicPushTest(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = scratch / "checkout"
        self.repo.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
                        GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
                        GIT_AUTHOR_EMAIL="fixture@example.org", GIT_COMMITTER_EMAIL="fixture@example.org")
        self.git("init", "--quiet")
        self.git("commit", "--quiet", "--allow-empty", "-m", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def stage(self, name, data):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.git("add", "-f", "--", name)

    def guard(self, expected, *args):
        p = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/check_public_push.py"), *args],
                           cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, expected, p.stdout)
        self.assertEqual(p.stderr, "")
        self.assertNotIn("private-sentinel", p.stdout)
        self.assertNotIn(str(self.repo), p.stdout)
        return json.loads(p.stdout)

    def test_scans_index_instead_of_worktree(self):
        name = "private-sentinel.txt"
        self.stage(name, b"Authorization: " + b"Bearer " + b"x" * 32)
        (self.repo / name).write_bytes(b"safe")
        self.guard(1, "--staged")
        self.stage(name, b"safe")
        (self.repo / name).write_bytes(b"not staged")
        self.guard(0, "--staged")

    def test_hidden_paths_and_browser_state(self):
        (self.repo / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
        for folder in (".agents", ".claude", ".agent-work"):
            name = "nested/" + folder + "/private-sentinel.md"
            self.assertEqual(self.git("check-ignore", "--", name).strip(), name)
            self.stage(name, b"placeholder")
        for name in ("auth.json", "trace.har", "session.sqlite", "quarantine/notes.md"):
            self.stage(name, b"placeholder")
        self.assertEqual(self.guard(1, "--staged")["blocked"]["private-path"], 7)

    def test_removed_in_later_commit_still_blocks(self):
        self.stage("private-sentinel.md", b"https://workbuddy" + b".link/private-sentinel")
        self.git("commit", "-qm", "add")
        self.git("rm", "-q", "private-sentinel.md")
        self.git("commit", "-qm", "remove")
        self.assertEqual(self.guard(1, "--base", self.base)["commits"], 2)

    def test_private_terms_and_commit_messages(self):
        terms = self.repo.parent / "patterns.txt"
        terms.write_text("private-sentinel\n", encoding="utf-8")
        self.git("commit", "--allow-empty", "-qm", "PRIVATE-SENTINEL")
        self.guard(1, "--base", self.base, "--markers-file", str(terms))
        self.guard(2, "--base", "does-not-exist")
        self.guard(2, "--staged", "--markers-file", "missing")
        self.guard(2, "--private-sentinel")

    def test_synthetic_fixture_does_not_exempt_other_credentials(self):
        name = "tests/connection_contract.py"
        original = (ROOT / name).read_bytes()
        self.stage(name, original + b'\n')
        self.guard(0, "--staged")
        self.stage(name, original + b'\nTOKEN = "' + b'private-sentinel' * 2 + b'"\n')
        self.assertEqual(self.guard(1, "--staged")["blocked"]["credential"], 1)

    def test_pasted_record_in_ordinary_sources(self):
        self.stage("notes.md", b'{"mobile":"' + b"1" * 11 + b'"}')
        self.stage("sample.py", b'{"Cookie": "session=' + b'private-sentinel"}')
        self.stage("report.txt", b"C:/" + b"Users/private-sentinel/report.md")
        result = self.guard(1, "--staged")
        self.assertEqual(result["blocked"], {"credential": 1, "raw-data": 2})

    def test_unknown_platform_hosts_and_binary_payloads_require_review(self):
        self.stage("note.md", b"https://private-sentinel" + b".jd.com/")
        self.stage("asset.bin", b"\0private-sentinel")
        result = self.guard(1, "--staged")
        self.assertEqual(result["blocked"]["unreviewed-host"], 1)
        self.assertEqual(result["blocked"]["binary"], 1)

    def test_reviewed_redirect_is_scoped_to_its_source(self):
        redirect = b"https://cfe.m" + b".jd.com/"
        self.stage("heideng_merchant/buyer_browser.py",redirect)
        self.guard(0,"--staged")
        self.stage("unrelated.py",redirect)
        self.assertTrue(self.guard(1,"--staged")["blocked"]["unreviewed-host"])
        self.stage("heideng_merchant/buyer_browser.py",redirect+b"\nAuthorization: "+b"Bearer "+b"x"*32)
        self.assertEqual(self.guard(1,"--staged")["blocked"]["credential"],1)


if __name__ == "__main__":
    unittest.main()
