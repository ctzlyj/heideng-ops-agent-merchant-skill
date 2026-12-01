"""Effective whole-batch generation limit for hosts sharing the selected image plan."""


def worker_limit(job, *, default_request_limit=None):
    workers = int(job.get("concurrency") or 8)
    default = workers if default_request_limit is None else default_request_limit
    request_limit = int(job.get("concurrentImageRequests") or default)
    return max(1, min(workers, request_limit))
