"""Read the index (--staged) or every commit in BASE..HEAD (--base BASE).

Run before sharing a branch. Optional --markers-file points outside the checkout
and contains one private literal per line. Only aggregate counts leave this tool.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ENV = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
           GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
RAW = ["--raw", "-z", "--no-abbrev", "--no-renames", "--no-textconv", "--no-ext-diff",
       "--diff-filter=ACMRTUXB"]
PRIVATE = re.compile(
    r"(?:^|/)(?:\.agents|\.claude|\.agent-work|\.codex|\.playwright|\.ssh|\.runtime|\.env[^/]*|"
    r"local-only|inbox|quarantine|evidence|user data|browser-profile|raw|raw[-_]?(?:traces?|chats?))"
    r"(?:/|$)|(?:^|/)(?:\.git-credentials|\.netrc|\.npmrc|id_(?:rsa|ed25519)|login data|"
    r"cookies?|(?:auth|cookies?|credentials?|secrets?|storage[-_]?state|session|traces?|chat|transcript)\.(?:json|md|txt))$|"
    r"\.(?:local\.json|har|jsonl|log|sqlite\d*(?:-wal|-shm)?|db|p12|pfx|pem|key)$", re.I)
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_|sk-|AIza)[\w-]{20,}|"
    rb"\bBearer[ \t]+[\w./+=-]{16,}|https?://[^/\s:@]+:[^/\s@]+@|"
    rb"""(?:set-)?cookie["']?\s*:\s*["']?[\w.%_-]+=[^\s;"']{6,}|"""
    rb"""(?<![\w-])(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|"""
    rb"""token|cookie)["']?\s*[:=]\s*["']?[\w.+/=-]{16,}(?=["'\s,;}]|$)""", re.I)
RAW_DATA = re.compile(
    rb"(?:^|[^\w.-])(?:[\w-]+\.)?workbuddy\.link/[\w?%=-]+|"
    rb"""["'](?:sessionId|runId)["']\s*:\s*["'][\w-]{16,}["']|"""
    rb"""["'](?:userPin|pin|orderId|phone|mobile)["']\s*:\s*["']?[\w-]{10,}|"""
    rb"""["']cookies["']\s*:\s*\[\s*\{\s*["'](?:name|value|domain)["']""", re.I)
HOST = re.compile(rb"(?<![\w.-])(?:[a-z0-9-]+\.)+jd\.com\b", re.I)
HOME = re.compile(rb"(?:[a-z]:[/\\]+users[/\\]+|/(?:home|users)/)[a-z0-9_.-]+[/\\]+", re.I)
PUBLIC_HOSTS = {s + b".jd.com" for s in (
    b"api.m aq item item.m jingmai jshop jzt mcp-open mtt.m open-oauth order passport "
    b"passport.shop search seller-v10.shop sff shop ware.shop wares-jdm www").split()}
# Public storefront redirects and merchant portal hostnames reviewed for these
# source files only. Credentials, private markers and raw captures still fail.
BUYER_HOSTS = {s + b".jd.com" for s in b"cfe.m pc-frequent-pro.pf plogin.m safe verify".split()}
PORTAL_HOSTS = {s + b".jd.com" for s in b"jdsz szgateway".split()}
DECORATION_HOSTS = {s + b".jd.com" for s in b"m mall shop.m smartshop".split()}
DIGITAL_LIVE_HOSTS = {s + b".jd.com" for s in b"fw jlive jmtrade joyavatar yanxi-aigc".split()}
REVIEWED_HOSTS = {
    "heideng_merchant/buyer_browser.py": BUYER_HOSTS,
    "tests/test_buyer_browser.py": BUYER_HOSTS,
    "references/image-check.md": {b"cfe.m" + b".jd.com"},
    "heideng_merchant/desk_web.py": PORTAL_HOSTS,
    "tests/test_desk_web.py": PORTAL_HOSTS,
    "heideng_merchant/decoration.py": DECORATION_HOSTS,
    "heideng_merchant/decoration_dom.py": DECORATION_HOSTS,
    "references/experience-decoration.md": DECORATION_HOSTS,
    "heideng_merchant/digital_live.py": DIGITAL_LIVE_HOSTS,
    "heideng_merchant/digital_live_dom.py": DIGITAL_LIVE_HOSTS | BUYER_HOSTS,
    "references/experience-digital-live.md": DIGITAL_LIVE_HOSTS,
    "README.md": DECORATION_HOSTS | DIGITAL_LIVE_HOSTS,
    "tests/test_smartshop_decoration_0524.py": DECORATION_HOSTS,
    "tests/test_digital_live_0528.py": DIGITAL_LIVE_HOSTS,
    "tests/test_digital_live_0529.py": DIGITAL_LIVE_HOSTS,
    "tests/test_digital_live_0531.py": DIGITAL_LIVE_HOSTS,
}
# Two existing revisions of the public avatar. New binary blobs require review.
AVATAR = "workbuddy-expert/avatars/heideng.png"
AVATAR_BLOBS = {b"a37b94fb938985b7866d1f9997120076284d3347", b"5a775b941211148342dcfe14c5d567ad65f223d5"}
# One fixed, synthetic JS response served by the local HTTP fixture.
MOCK_TOKEN = "d149c0f95823deceb755b185d8d33976ff16fd045349e29b890a494f66cc4cf0"


def git(*args, data=b""):
    return subprocess.run(["git", "-c", "core.fsmonitor=false", *args], env=ENV,
                          input=data, capture_output=True, check=True, timeout=120).stdout


def blobs(oids):
    """Bound memory even if a large capture was accidentally staged."""
    pending = list(oids)
    if not pending:
        return
    query = b"\n".join(pending) + b"\n"
    sizes = [int(x) for x in git("cat-file", "--batch-check=%(objectsize)", data=query).splitlines()]
    if len(sizes) != len(pending) or any(n > 4 * 1024 * 1024 for n in sizes):
        raise ValueError
    while pending:
        count = total = 0
        while count < len(sizes) and total < 8 * 1024 * 1024:
            total += sizes[count]
            count += 1
        batch, pending = pending[:count], pending[count:]
        query = b"\n".join(batch) + b"\n"
        data = git("cat-file", "--batch", data=query)
        offset = 0
        for oid, size in zip(batch, sizes):
            line = data.index(b"\n", offset)
            if data[offset:line].split() != [oid, b"blob", str(size).encode()]:
                raise ValueError
            yield oid, data[line + 1:line + 1 + size]
            offset = line + 2 + size
        sizes = sizes[count:]


def check(args):
    markers = []
    if args.markers_file:
        path = args.markers_file.resolve(strict=True)
        root = Path(os.fsdecode(git("rev-parse", "--show-toplevel").strip())).resolve()
        if path.is_relative_to(root):
            raise ValueError
        markers = [s.strip().casefold() for s in path.read_text(encoding="utf-8-sig").splitlines() if s.strip()]
        if not markers:
            raise ValueError
    blocked = Counter()

    def scan(data, mock=False, content=False):
        for match in SECRET.finditer(data):
            if not mock or hashlib.sha256(match.group()).hexdigest() != MOCK_TOKEN:
                blocked["credential"] += 1
                break
        if RAW_DATA.search(data) or (not content and HOME.search(data)):
            blocked["raw-data"] += 1
        if markers:
            text = data.decode("utf-8").casefold()
            if any(marker in text for marker in markers):
                blocked["private-marker"] += 1
        return Counter(host for host in HOST.findall(data.lower()) if host not in PUBLIC_HOSTS)

    commits, revisions = 0, {}
    if args.staged:
        diff = git("diff", "--cached", *RAW)
    else:
        if not args.base.strip() or git("rev-parse", "--is-shallow-repository").strip() != b"false":
            raise ValueError
        base = git("rev-parse", "--verify", "--end-of-options", args.base + "^{commit}").strip().decode("ascii")
        head = git("rev-parse", "--verify", "HEAD").strip().decode("ascii")
        revisions = {"base": base, "head": head}
        revs = git("rev-list", base + ".." + head)
        commits = len(revs.splitlines())
        for message in git("log", "--format=%B", "-z", base + ".." + head).split(b"\0"):
            if scan(message):
                blocked["unreviewed-host"] += 1
        diff = git("diff-tree", "--stdin", "-m", "-r", "--root", "--no-commit-id", *RAW, data=revs)

    entries = diff[:-1].split(b"\0") if diff else []
    if len(entries) % 2 or diff and diff[-1:] != b"\0":
        raise ValueError
    changes, approved, paths = [], set(), {}
    for header, raw_name in zip(entries[::2], entries[1::2]):
        _, mode, old, oid, _ = header.split()
        name = raw_name.decode("utf-8").replace("\\", "/")
        if mode not in (b"100644", b"100755") or PRIVATE.search(name):
            blocked["private-path"] += 1
        elif scan(raw_name):
            blocked["unreviewed-host"] += 1
        elif name == AVATAR and oid in AVATAR_BLOBS:
            approved.add(oid)
        else:
            changes.append((old, oid))
            paths.setdefault(oid, set()).add(name)

    hosts, homes = {}, {}
    for oid, data in blobs(paths):
        if b"\0" in data:
            blocked["binary"] += 1
            continue
        data.decode("utf-8")
        candidates = scan(data, mock=paths[oid] == {"tests/connection_contract.py"}, content=True)
        for host in list(candidates):
            if all(host in REVIEWED_HOSTS.get(path, ()) for path in paths[oid]):
                del candidates[host]
        if candidates:
            hosts[oid] = candidates
        if HOME.search(data):
            homes[oid] = Counter(HOME.findall(data))
    # Existing public source may mention other services. Block any new occurrence.
    previous = {old for old, oid in changes if (oid in hosts or oid in homes) and old.strip(b"0")}
    prior, prior_homes = {}, {}
    for oid, data in blobs(previous):
        prior[oid] = Counter(HOST.findall(data.lower()))
        prior_homes[oid] = Counter(HOME.findall(data))
    for old, oid in changes:
        if oid in hosts and hosts[oid] - prior.get(old, Counter()):
            blocked["unreviewed-host"] += 1
        if oid in homes and homes[oid] - prior_homes.get(old, Counter()):
            blocked["raw-data"] += 1

    if args.staged and git("diff", "--cached", *RAW) != diff:
        raise ValueError
    if not args.staged and git("rev-parse", "--verify", "HEAD").strip().decode("ascii") != head:
        raise ValueError
    return {"status": "blocked" if blocked else "passed", "commits": commits, **revisions,
            "changes": len(entries) // 2, "knownAssets": len(approved), "blocked": blocked}


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError


def main():
    parser = SafeParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--base")
    parser.add_argument("--markers-file", type=Path)
    try:
        result = check(parser.parse_args())
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"status": "incomplete", "error": "check-inputs-and-full-local-history"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["blocked"]))


if __name__ == "__main__":
    sys.exit(main())
