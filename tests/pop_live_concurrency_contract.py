"""Synthetic host reads real progress and adjusts one running generation without resubmission."""
import time


def exercise_live(progress, set_limit, release, wait_finished, *, initial=2, raised=4):
    def until(predicate):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            last = progress()
            if predicate(last):
                return last
            time.sleep(.05)
        raise AssertionError(("live generation did not reach expected state", last))

    first = until(lambda p: p.get("phase") == "generation" and p["inFlight"] == initial)
    generation = first["generationId"]
    delivered = first["deliveredUnits"]
    assert first["pendingUnits"] >= raised and first["targetConcurrency"] == initial
    set_limit(raised, generation_id=generation)
    until(lambda p: p["inFlight"] == raised and p["deliveredUnits"] == delivered)
    # The synthetic provider withholds its first wave. This target and threshold
    # belong to the test host, never to the production dispatcher.
    time.sleep(.8)
    release(1)
    observed = until(lambda p: p["inFlight"] == raised and p["deliveredUnits"] > delivered)
    window = observed["recent"]
    if window["successes"] and window["imagesPerMinute"] > 0 and window["p95Seconds"] >= .30:
        set_limit(1, generation_id=generation)
    assert progress()["targetConcurrency"] == 1
    for remaining in range(raised - 1, 0, -1):
        release(1)
        until(lambda p: p["inFlight"] == remaining and p["targetConcurrency"] == 1)
    release(16)
    wait_finished()
    final = progress()
    assert (final["generationId"], final["state"], final["inFlight"]) == (generation, "completed", 0), final
    assert final["deliveredUnits"] == final["totalUnits"] == 8, final


def check_limits_and_feedback(module, lock, run):
    """One generation, one synthetic 429 and no replay; tighten a documented ceiling mid-run."""
    def refused(fn):
        try:
            fn()
        except ValueError:
            return
        raise AssertionError("invalid request was accepted")

    calls = []
    receipts = {"limited": {"status": "unknown", "httpStatus": 429, "retryAfter": "9"},
                "quota": {"status": "unknown", "httpStatus": 429, "category": "quota"},
                "ok": {"status": "succeeded"}, "unstarted": {}}

    def work(key):
        calls.append(key)
        return receipts[key]

    progress = lambda: module.live_progress(run, lock=lock)
    assert progress()["state"] == "inactive"
    with module.LiveBatch(run, initial=1, total=4, lock=lock, hard_limit=3) as batch:
        original = progress()["generationId"]
        results = batch.map(receipts, work)
        assert next(results)[0] == "limited"
        signal = progress()["recent"]
        assert signal["rateLimited"] == 1 and signal["retryAfterSeconds"] > 0
        if signal["rateLimited"]:
            module.set_concurrency(run, 1, generation_id=original, hard_limit=2, lock=lock)
        refused(lambda: module.set_concurrency(run, 3, generation_id=original, lock=lock))
        refused(lambda: module.set_concurrency(run, 1, generation_id="obsolete", lock=lock))
        assert [k for k, _ in results] == ["quota", "ok", "unstarted"]
    final = progress()
    assert final["state"] == "paused" and final["pendingUnits"] == 1 and final["inFlight"] == 0
    assert (final["deliveredUnits"], final["unknownUnits"], final["attemptsFinished"]) == (1, 2, 3)
    assert final["recent"]["rateLimited"] == 1 and calls.count("limited") == 1
    refused(lambda: module.set_concurrency(run, 1, lock=lock))
    with module.LiveBatch(run, initial=8, total=0, lock=lock):
        assert progress()["targetConcurrency"] == 2
        refused(lambda: module.set_concurrency(run, 1, generation_id=original, lock=lock))
