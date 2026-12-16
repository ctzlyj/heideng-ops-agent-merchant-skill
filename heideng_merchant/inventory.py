def coverage(available, requested, confirmed):
    def parse(items):
        out, seen = [], set()
        for item in items:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("invalid id")
            if item in seen:
                raise ValueError("duplicate id")
            seen.add(item)
            out.append(item)
        return out, seen

    avail, avail_set = parse(available)
    _, req_set = parse(requested)
    _, conf_set = parse(confirmed)
    if not avail or not req_set:
        raise ValueError("empty input")
    if not req_set <= avail_set or not conf_set <= req_set:
        raise ValueError("out of range")
    missing = [x for x in avail if x not in req_set]
    pending = [x for x in avail if x in req_set and x not in conf_set]
    return {"missing": missing, "pending": pending, "complete": not missing and not pending}