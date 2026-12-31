"""Standalone CLI entry for JD Official Digital Human (JoyAvatar) 0-yuan activation & 7x24 auto-live."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from heideng_merchant import digital_live
from heideng_merchant.safety import SafetyError
from heideng_merchant.state import installed_state


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="京东官方数字人（JoyAvatar）0 元开通与一键 7×24 自动开播引擎")
    parser.add_argument("--state", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    digital_live.register(sub)
    raw = list(sys.argv[1:] if argv is None else argv)
    idx = 0
    while idx < len(raw):
        token = raw[idx]
        if token == "--state" and idx + 1 < len(raw):
            idx += 2
        elif token.startswith("--state="):
            idx += 1
        else:
            break
    if idx >= len(raw) or raw[idx] != "digital-live":
        raw.insert(idx, "digital-live")
    args = parser.parse_args(raw)
    try:
        state = args.state or installed_state(ROOT)
        if args.digital_live_action in ("check", "activate", "prepare", "create", "verify"):
            from heideng_merchant.runtime_dependencies import reexec_browser_runtime
            switched = reexec_browser_runtime(state, argv=raw, script_rel="scripts/digital_live.py")
            if switched is not None:
                return switched
        return digital_live.handle(args, state)
    except SafetyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
