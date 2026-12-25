"""Run the whole refresh pipeline for one run directory, resumable.

usage: python run_all.py <run_dir> [--steps a,b,c] [--from STEP] [--retries N]
                          [--wait-quota MINUTES] [productId ...]

Preserve original paid and write receipts. Retry transient read failures only,
never a verification blocked on a missing local upload receipt.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import no_window  # noqa: F401
import _common as common
from heideng_merchant import refresh_selection

DEFAULT_STEPS = ["build_plan", "download_sources", "generate", "upload", "patch", "verify", "report"]
QUOTA_BLOCKED = 3


def parse_args(argv):
    steps, start_from = list(DEFAULT_STEPS), ""
    retries, wait_minutes, pids = 3, 0.0, []
    operation = None
    explicit_steps = False
    index = 2
    while index < len(argv):
        item = argv[index]
        if item == "--steps":
            explicit_steps = True
            steps = [part.strip() for part in argv[index + 1].split(",") if part.strip()]
            index += 2
            continue
        if item == "--from":
            start_from = argv[index + 1]
            index += 2
            continue
        if item == "--retries":
            retries = int(argv[index + 1])
            index += 2
            continue
        if item == "--wait-quota":
            wait_minutes = float(argv[index + 1])
            index += 2
            continue
        if item in ("--progress", "--sample", "--preupload-qa", "--reconcile-uploads", "--publish-existing"):
            if operation:
                raise ValueError("请为本次续办选择一个动作")
            operation = item
            if item not in ("--publish-existing", "--preupload-qa"):
                pids.append(item)
            if item == "--preupload-qa":
                pids.append("--qa-checklist")
            if item == "--sample":
                pids.append(argv[index + 1])
                index += 1
            index += 1
            continue
        pids.append(item)
        index += 1
    if operation:
        allowed = {"--progress": ["report"], "--sample": ["compare"], "--preupload-qa": ["compare"],
                   "--reconcile-uploads": ["upload"],
                   "--publish-existing": ["upload", "patch", "verify", "report"]}[operation]
        if start_from or (explicit_steps and steps != allowed):
            raise ValueError("所选续办动作与步骤不一致")
        steps = allowed
    if start_from:
        steps = steps[steps.index(start_from):]
    return steps, retries, wait_minutes, pids


def run_step(run, step, pids, wait_minutes):
    script = Path(__file__).resolve().parent / (step + ".py")
    if not script.exists():
        raise SystemExit("missing step script: %s" % script)
    command = [sys.executable, "-I", "-B", str(common.skill_root().parents[1]/"scripts/mature_entry.py"), str(script), str(run)] + list(pids)
    if step == "generate" and wait_minutes:
        command += ["--wait-quota", str(wait_minutes)]
    started = time.time()
    process = subprocess.run(command, cwd=str(run), capture_output=True)
    text_out = process.stdout.decode("utf-8", "replace")
    text_err = process.stderr.decode("utf-8", "replace")
    log = run / ("runall-%s.log" % step)
    log.write_text(text_out + ("\n[stderr]\n" + text_err if text_err.strip() else ""),
                   encoding="utf-8")
    tail = [line for line in text_out.strip().splitlines() if line.strip()][-3:]
    for line in tail:
        print("   %s" % line, flush=True)
    return process.returncode, round(time.time() - started, 1), text_err[-400:]


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: run_all.py <run_dir> [--steps ...] [--from STEP] [--retries N]"
                         " [--wait-quota MINUTES] [productId ...]")
    run = Path(argv[1]).resolve()
    from refresh_runtime import publication
    publish_plan, pilot_sku, sample_key, rest = publication.options(argv[2:])
    if pilot_sku is not None:
        if rest:
            raise ValueError('绑定一张原样时仅指定目标 SKU 和可选的原样张标识')
        receipt = publication.bind_sample(common, run, pilot_sku, sample_key, run_step)
        print(json.dumps(receipt, ensure_ascii=False), flush=True)
        return 0 if receipt['status'] == 'verified-in-edit-detail' else 2
    expected_sku, arguments = refresh_selection.expected_sku_argument(rest)
    steps, retries, wait_minutes, pids = parse_args([*argv[:2], *arguments])
    if expected_sku is not None:
        if not steps or set(steps) - {"upload", "patch", "verify", "report"}:
            raise ValueError("单 SKU 已有样张试发只处理原成图的上传、绑定和回读，请选择发布已有成图")
        job, plan = common.load_job(run), common.load_json(run / "plan-batch.json") or {}
        refresh_selection.sku_handoff(job, plan, run, [p for p in pids if p.isdecimal()], common.clean_url,
                                      expect_sku_id=expected_sku)
    writing_steps = set(steps) & {'upload','patch','patch_detail'} and '--reconcile-uploads' not in pids
    if publish_plan is not None and not writing_steps:
        raise ValueError('只读步骤和生成不登记上线范围')
    if writing_steps and (run/'job.json').exists():
        job = common.load_job(run)
        plan = common.load_json(run/'plan-batch.json') or {}
        if plan:
            with publication.writing(run, job, plan, [p for p in pids if p.isdecimal()], common.clean_url,
                                     expected=expected_sku, publish_plan=publish_plan):
                pass
        elif publish_plan is not None or (publication.requires_scope(job,{}) and not job.get('publicationRequest')):
            raise ValueError('publication-scope-required: 先冻结计划，单 SKU 试发使用原样张；明确批量上线可在创建时登记')
    state_path = run / "run-state.json"
    state = common.load_json(state_path) or {}
    print("run: %s" % run)
    print("steps: %s" % ",".join(steps))

    for step in steps:
        attempts = 0
        while True:
            attempts += 1
            print("[%s] attempt %d" % (step, attempts), flush=True)
            scoped_ids = pids
            if expected_sku is not None and step in ("upload", "patch"):
                scoped_ids = [*pids, "--expect-sku-id", expected_sku]
            code, elapsed, err = run_step(run, step, scoped_ids, wait_minutes)
            state[step] = {"returncode": code, "attempts": attempts, "seconds": elapsed}
            common.save_json(state_path, state)
            if code == 0:
                print("[%s] ok in %.0fs" % (step, elapsed), flush=True)
                break
            if step == "verify" and code == 4:
                print("[verify] 缺少上传成功回执，已停止轮询。请先核对原上传记录和未完成图位。", flush=True)
                return code
            if code == QUOTA_BLOCKED:
                print("[%s] 停在额度门槛：%s" % (step, err.strip()[:200] or "见日志"), flush=True)
                print("额度恢复后执行：python scripts/run_all.py <run> --from %s" % step, flush=True)
                return QUOTA_BLOCKED
            if step in {"generate","upload","patch","patch_detail"}:
                print("Preserve original receipts; no automatic replay of paid/write step",flush=True)
                return code or 1
            if attempts > retries:
                print("[%s] failed after %d attempts (see runall-%s.log)" % (step, attempts, step),
                      flush=True)
                print("继续可用：python scripts/run_all.py <run> --from %s" % step, flush=True)
                return code or 1
            print("[%s] non-zero (%d), restarting in 20s" % (step, code), flush=True)
            time.sleep(20)

    print("pipeline complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

