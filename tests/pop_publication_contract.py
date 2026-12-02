"""Actual CLI regressions for the separation between a first-image plan and its publication scope."""
import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


def invoke(entry, *args):
    return subprocess.run([*entry, *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


def assert_success(proc):
    assert proc.returncode == 0, (proc.returncode, proc.stdout[-600:], proc.stderr[-600:])


def blocked(entry, run_dir, *flags):
    proc = invoke(entry, run_dir, *flags)
    assert proc.returncode != 0 and "publication-scope-required" in (proc.stdout + proc.stderr), (
        run_dir.name, flags, proc.returncode, proc.stdout[-700:], proc.stderr[-700:])
    assert not any((run_dir / path).exists() for path in
                   ("runall-generate.log", "runall-upload.log", "uploads.json", "patch-results.json",
                    "internal-generation.json"))


def run(root, entries):
    with tempfile.TemporaryDirectory(prefix="publication-intent-") as temp:
        base = Path(temp).resolve()
        package, scripts = root, root / "scripts"
        if (root / "scripts/merchant.py").is_file():
            state, skills = base / "state", base / "skills"
            assert_success(invoke([sys.executable, root / "install.py"], "--offline", "--no-auto-update",
                                  "--state", state, "--skills-dir", skills))
            package = skills / "heideng-ops-agent-merchant"
            scripts = package / "mature/refresh/scripts"
            merchant = [sys.executable, str(package / "scripts/merchant.py"), "--state", str(state), "run"]
            entries = {"job": [*merchant, "image-refresh", "--"], **{
                key: [*merchant, "--entry", "scripts/" + name + ".py", "image-refresh", "--"]
                for key, name in (("run", "run_all"), ("report", "report"), ("upload", "upload"), ("patch", "patch"))}}
        else:
            for key, name in (("job", "new_job"), ("run", "run_all"), ("report", "report"),
                              ("upload", "upload"), ("patch", "patch")):
                entries.setdefault(key, [sys.executable, str(scripts / (name + ".py"))])
        sys.path[:0] = [str(scripts), str(package), str(root / "tests")]
        import _common as common
        from pop_refresh_cli_contract import product
        import run_all as pipeline
        from refresh_runtime import publication, refresh_selection

        # The originally linked SKU is not the first row. Its independent group currently shares
        # an image with the public group; changing one physical slot would leave the other untouched.
        pid, sku = 911, "48"
        before = product(pid, 4, 1)
        before["skuList"] = [{"skuId": sid, "saleAttrs": [{"dim": 1, "attrValues": group}],
                              "priceInfo": {"jdPrice": 9}} for sid, group in ((27, "red"), (48, "blue"))]
        before["material"]["mainImages"] = [
            {"uuid": group, "imageInfoList": [{"orderSort": 1, "imgUrl": image}]}
            for group, image in (("0000000000","jfs/shared"), ("red","jfs/red"), ("blue","jfs/shared"))]
        def frozen(label, mode, *extra):
            run_dir = base / label
            assert_success(invoke(entries["job"], run_dir, "--products", pid, "--profile", "fixture",
                                  "--vender-id", 1, "--shop-name", "fixture", "--main-selection", mode, *extra))
            job = common.load_json(run_dir / "job.json")
            plan = common.build_plan({pid: before}, order=[pid], scopes=["main"], positions=[1])
            refresh_selection.derive(plan, job["mainSelection"], {pid: before}, {pid: 103}, common.clean_url)
            common.save_json(run_dir / "products" / str(pid) / "before-apply.json", before)
            common.save_json(run_dir / "plan-batch.json", plan)
            return run_dir, job, plan

        for mode in ("per-link", "all-groups"):
            run_dir, _, _ = frozen(mode, mode)
            report = invoke(entries["report"], run_dir, "--sku-handoff", "--sku-id", sku)
            assert_success(report)
            selected = json.loads(report.stdout)["products"][0]["requestedSku"]
            assert selected == {"skuId": sku, "buyerUrl": "https://item.jd.com/48.html",
                                "firstGroupSelected": mode == "all-groups"}, selected

            # An ordinary report, a frozen pre-selection, or a quote doesn't authorize the writes.
            # Check the precise refusal to rule out unrelated failures (missing CLI, credentials, etc).
            for entry, args in (("run", ("--steps","upload,patch,verify,report")),
                                ("upload", ()), ("patch", ())):
                blocked(entries[entry], run_dir, *args)
        # Older shops can have full galleries without mainSelection. An empty position filter includes
        # every position; a mixed filter can include the first image alongside other positions.
        for label, positions in (("legacy-all", []), ("legacy-mixed", [1, 2])):
            run_dir = base / label
            assert_success(invoke(entries["job"], run_dir, "--products", pid, "--profile", "fixture",
                                  "--vender-id", 1, "--shop-name", "fixture", "--scope", "main"))
            job = common.load_json(run_dir / "job.json")
            job.pop("publicationRequest", None)
            job["mainPositions"] = positions
            common.save_json(run_dir / "job.json", job)
            # A pipeline must detect the missing publication scope before starting any generation.
            blocked(entries["run"], run_dir, "--retries", 0)
            plan = common.build_plan({pid: before}, order=[pid], scopes=["main"], positions=positions)
            common.save_json(run_dir / "products" / str(pid) / "before-apply.json", before)
            common.save_json(run_dir / "plan-batch.json", plan)
            for key in ("upload", "patch"):
                blocked(entries[key], run_dir)

        def simulate_platform_steps(run_dir, job, plan, *decision):
            # Only substitute the actual image-space and product writes. Each queued step reopens
            # the production publication check from disk with no command-line expectation/approval.
            allowed_steps = []
            def dispatch(path, stage, product_ids, wait):
                assert path == run_dir and not product_ids, (path, product_ids)
                with publication.writing(path, job, plan, product_ids, common.clean_url):
                    allowed_steps.append(stage)
                return 0, 0, ""
            with redirect_stdout(StringIO()), patch.object(pipeline, "run_step", side_effect=dispatch):
                assert pipeline.main(["run_all", str(run_dir), "--steps", "upload,patch", *decision]) == 0
            assert allowed_steps == ["upload", "patch"], allowed_steps
            assert common.load_json(run_dir / ".state/gallery-publication.json") == {
                "kind":"planned", "planHash":plan["selectionSha256"]}
        planned = frozen("planned-at-creation", "all-groups", "--publication-scope", "planned")
        simulate_platform_steps(*planned)
        simulate_platform_steps(*planned)
        later = frozen("explicit-later", "all-groups")
        result = invoke(entries["patch"], later[0], "--publish-plan", "0"*64)
        assert result.returncode != 0 and "publication-plan-mismatch" in (result.stdout+result.stderr), result
        simulate_platform_steps(*later, "--publish-plan", later[2]["selectionSha256"])
        simulate_platform_steps(*later)
        # Even an internally consistent newly frozen plan can't consume the old publication decision.
        directory, job, changed = later
        task = next(iter(changed["tasks"].values()))
        task["prompt"] = task.get("prompt", "") + " synthetic revised creative"
        old_hash = changed.pop("selectionSha256")
        changed["selectionSha256"] = refresh_selection.digest(changed)
        common.save_json(directory / "plan-batch.json", changed)
        for flags in ((), ("--publish-plan", old_hash)):
            rejected = invoke(entries["patch"], directory, *flags)
            assert rejected.returncode != 0 and "publication-plan-mismatch" in (rejected.stdout+rejected.stderr), rejected
    print(json.dumps({"unscopedPlans": ["per-link", "all-groups", "legacy-all", "legacy-mixed"],
                      "blockedEntryCalls": 12, "requestedSkuLinkKept": True,
                      "authorizedBatchTransitions": ["at-creation", "later-exact-hash"], "stalePlanRejected": True,
                      "realPlatformWrites": 0, "paidCalls": 0}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    for stage in ("job", "run", "report", "upload", "patch"):
        parser.add_argument("--" + stage + "-entry-json", type=json.loads)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="publication-fixture-transport-") as tools:
        transport = Path(tools)
        cli = transport / ("fixture.cmd" if os.name == "nt" else "fixture")
        marker = transport / "unexpected-cli"
        if os.name == "nt":
            cli.write_text('@echo off\r\necho unexpected > "%~dp0unexpected-cli"\r\nexit /b 7\r\n', encoding="ascii")
        else:
            cli.write_text('#!/bin/sh\necho unexpected > "$(dirname "$0")/unexpected-cli"\nexit 7\n', encoding="ascii")
            cli.chmod(0o755)
        os.environ.update(JDO_CLI_PATH=str(cli), JDO_HOME=str(transport / "cli-home"),
                          JD_LLM_API_KEY="fixture-not-a-key", HEIDENG_MERCHANT_LTS4AI_API_KEY="fixture-not-a-key",
                          HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                          NO_PROXY="127.0.0.1,localhost")
        run(options.root.resolve(), {key: getattr(options, key + "_entry_json")
            for key in ("job", "run", "report", "upload", "patch") if getattr(options, key + "_entry_json")})
        assert not marker.exists(), "A refused publication or link lookup unexpectedly invoked a store tool"
