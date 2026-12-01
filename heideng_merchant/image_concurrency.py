"""Host-driven dispatch and live feedback for one original image task."""
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
from pathlib import Path
import statistics
import tempfile
import time
from uuid import uuid4


def worker_limit(job, *, default_request_limit=None):
    workers = int(job.get("concurrency") or 8)
    default = workers if default_request_limit is None else default_request_limit
    request_limit = int(job.get("concurrentImageRequests") or default)
    return max(1, min(workers, request_limit))


def _positive(value):
    if type(value) is not int or value < 1:
        raise ValueError("concurrency must be a positive integer")
    return value


def hard_limit_from(job):
    value = job.get("imageConcurrencyHardLimit")
    return None if value is None else _positive(value)


def _tighter(a, b):
    return b if a is None else a if b is None else min(a, b)


def _read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def _save(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, separators=(",", ":"), allow_nan=False)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _paths(run):
    return Path(run) / ".state" / "image-generation-live.json"


def _owner_active(path, lock):
    try:
        with lock(path.with_suffix(".owner.lock"), timeout=0):
            return False
    except RuntimeError as exc:
        if str(exc) not in ("resource-busy", "原任务正占用此写入锁"):
            raise
        return True


def _retry_until(value, now):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if len(value) > 128:
            return None
        if value.isascii() and value.isdecimal():
            value = int(value)
        else:
            try:
                date = parsedate_to_datetime(value)
                return date.replace(tzinfo=timezone.utc).timestamp() if date.tzinfo is None else date.timestamp()
            except (ValueError, TypeError, OverflowError, OSError):
                return None
    if type(value) is int and value >= 0 or type(value) is float and value.is_integer() and value >= 0:
        try:
            result = now + value
            return result if math.isfinite(result) else None
        except OverflowError:
            pass
    return None


def retry_after_seconds(value, *, now=None):
    now = time.time() if now is None else now
    until = _retry_until(value, now)
    return None if until is None else max(0, math.ceil(until - now))


def _public(data):
    if not data:
        return {"state": "inactive"}
    now = data.get("finishedAt", time.time())
    cutoff = now - 60
    window = [sample for sample in data["events"] if sample[0] >= cutoff]
    elapsed = max(0.001, min(60.0, now - data["startedAt"]))
    times = sorted(s[1] for s in window if s[1] is not None)
    successes = sum(s[2] for s in window)
    signals = [s for s in data.get("rateSignals", []) if s >= cutoff]
    return {**{k: v for k, v in data.items() if k not in ("events", "rateSignals")},
            "recent": {"windowSeconds": round(elapsed, 3), "samples": len(window), "successes": successes,
                       "imagesPerMinute": round(successes * 60 / elapsed, 2),
                       "p50Seconds": round(statistics.median(times), 2) if times else None,
                       "p95Seconds": round(times[math.ceil(len(times)*.95)-1], 2) if times else None,
                       "rateLimited": len(signals) + sum(s[3] for s in window), "unknown": sum(s[4] for s in window),
                       "retryAfterSeconds": max(0, math.ceil(data.get("retryAfterUntil", 0) - time.time()))}}


def live_progress(run, *, lock):
    path = _paths(run)
    if not path.is_file():
        return {"state": "inactive"}
    with lock(path.with_suffix(".lock")):
        data = _read(path)
        if data.get("state") == "running" and not _owner_active(path, lock):
            data.update(state="interrupted", inFlight=0)
        return _public(data)


def set_concurrency(run, n, *, lock, generation_id=None, hard_limit=None):
    _positive(n)
    path = _paths(run)
    if not path.is_file():
        raise ValueError("no live generation for this task")
    with lock(path.with_suffix(".lock")):
        data = _read(path)
        if data.get("state") != "running" or not _owner_active(path, lock):
            raise ValueError("no live generation for this task")
        if generation_id is not None and data["generationId"] != generation_id:
            raise ValueError("generation id no longer matches")
        cap = data["hardLimit"]
        if hard_limit is not None:
            _positive(hard_limit)
            if cap is not None and hard_limit > cap:
                raise ValueError("an existing hard limit can only be tightened")
            cap = hard_limit
        if cap is not None and n > cap:
            raise ValueError("requested concurrency exceeds the hard limit")
        if hard_limit is not None:
            data["tightenedHardLimit"] = hard_limit
        data.update(targetConcurrency=n, hardLimit=cap)
        _save(path, data)
        return _public(data)


class LiveBatch:
    """Submit only available work. Authorization and model selection belong to the caller."""

    def __init__(self, run, *, initial, total, lock, hard_limit=None, tighten_to=None):
        self.path = _paths(run)
        self.initial = _positive(initial)
        self.total = total
        self.lock = lock
        self.hard_limit = None if hard_limit is None else _positive(hard_limit)
        self.tighten_to = None if tighten_to is None else _positive(tighten_to)
        self.completed = {}
        self.outcomes = Counter()

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.owner = self.lock(self.path.with_suffix(".owner.lock"), timeout=0)
        self.owner.__enter__()
        try:
            with self.lock(self.path.with_suffix(".lock")):
                tightened = _read(self.path).get("tightenedHardLimit")
                cap = _tighter(self.hard_limit, tightened)
                if self.tighten_to is not None:
                    if cap is not None and self.tighten_to > cap:
                        raise ValueError("an existing hard limit can only be tightened")
                    tightened = cap = self.tighten_to
                start = _tighter(self.initial, cap)
                self.id = uuid4().hex
                _save(self.path, dict(generationId=self.id, state="running", startedAt=time.time(),
                      initialConcurrency=start, targetConcurrency=start, hardLimit=cap, tightenedHardLimit=tightened,
                      totalUnits=self.total, pendingUnits=self.total, completedUnits=0, inFlight=0,
                      deliveredUnits=0, rejectedUnits=0, unknownUnits=0, notSubmittedUnits=0,
                      attemptsFinished=0, phase="generation", events=[]))
        except BaseException:
            self.owner.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            with self.lock(self.path.with_suffix(".lock")):
                data = _read(self.path)
                state = "interrupted" if exc_type else "completed" if len(self.completed) >= self.total else "paused"
                data.update(state=state, inFlight=0, finishedAt=time.time(),
                            pendingUnits=max(0, self.total - len(self.completed)))
                _save(self.path, data)
        finally:
            self.owner.__exit__(exc_type, exc, tb)

    def signal_rate_limit(self, retry_after=None):
        now = time.time()
        with self.lock(self.path.with_suffix(".lock")):
            data = _read(self.path)
            data["rateSignals"] = [s for s in data.get("rateSignals", []) if s >= now-60] + [now]
            until = _retry_until(retry_after, now)
            if until is not None:
                data["retryAfterUntil"] = max(until, data.get("retryAfterUntil", 0))
            _save(self.path, data)

    def phase(self, name, in_flight=0):
        with self.lock(self.path.with_suffix(".lock")):
            data = _read(self.path)
            data.update(phase=name, inFlight=in_flight, pendingUnits=max(0, self.total-len(self.completed)-in_flight))
            _save(self.path, data)

    def record(self, key, record, *, started, in_flight):
        if not record:
            self.phase("generation", in_flight)
            return
        status = record.get("status")
        if key in self.completed:
            self.outcomes[self.completed[key]] -= 1
        self.completed[key] = status
        self.outcomes[status] += 1
        now = time.time()
        latency = record.get("elapsed")
        if type(latency) not in (int, float) or not math.isfinite(latency) or latency < 0:
            latency = time.monotonic() - started
        category = record.get("category")
        limited = (category in ("rate-limited", "rate-limit", "rate_limited") or
                   record.get("httpStatus") == 429 and category not in ("quota", "authentication"))
        # A local validation skip has no provider observation. A proven pre-submit
        # transport failure did make an attempt but delivered no image.
        attempted = (record.get("attempts") != 0 and status is not None)
        with self.lock(self.path.with_suffix(".lock")):
            data = _read(self.path)
            previous = data["events"]
            events = [s for s in previous if s[0] >= now-60]
            if attempted:
                events.append([now, round(latency, 3), int(status == "succeeded"), int(limited), int(status == "unknown")])
            until = _retry_until(record.get("retryAfter"), now)
            if until is not None:
                data["retryAfterUntil"] = max(until, data.get("retryAfterUntil", 0))
            data.update(events=events, attemptsFinished=data["attemptsFinished"]+int(attempted),
                        completedUnits=len(self.completed), inFlight=in_flight, deliveredUnits=self.outcomes["succeeded"],
                        rejectedUnits=self.outcomes["rejected"] + self.outcomes["provider-refused"],
                        unknownUnits=self.outcomes["unknown"], notSubmittedUnits=self.outcomes["not-submitted"],
                        pendingUnits=max(0, self.total-len(self.completed)-in_flight))
            _save(self.path, data)

    def map(self, keys, work, *, receipt=None, stop=None):
        pending = deque(keys)
        if not pending:
            return
        active = {}
        with ThreadPoolExecutor(max_workers=len(pending)) as pool:
            while active or pending:
                with self.lock(self.path.with_suffix(".lock")):
                    data = _read(self.path)
                    if stop is not None and stop():
                        pending.clear()
                    launched = False
                    while pending and len(active) < data["targetConcurrency"]:
                        key = pending.popleft()
                        active[pool.submit(work, key)] = (key, time.monotonic())
                        launched = True
                    if launched:
                        data.update(inFlight=len(active), pendingUnits=max(0, self.total-len(self.completed)-len(active)))
                        _save(self.path, data)
                if not active:
                    return
                done, _ = wait(active, timeout=.25, return_when=FIRST_COMPLETED)
                if not done:
                    continue
                results = []
                for future in done:
                    key, started = active.pop(future)
                    result = future.result()
                    record = (receipt(key, result) if receipt else result) or {}
                    self.record(key, record, started=started, in_flight=len(active))
                    results.append((key, result))
                yield from results
