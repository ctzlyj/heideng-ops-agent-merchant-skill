"""Common regression for a globally bounded batch of eight selected images."""


def check_capacity(run_case):
    for workers, request_limit in ((8, 3), (5, 1)):
        job = {"concurrency": workers, "concurrentImageRequests": request_limit}
        peak, calls = run_case(job, request_limit)
        assert peak == request_limit, (job, "observed peak", peak)
        assert calls == 8, (job, "requests for eight eligible images", calls)
