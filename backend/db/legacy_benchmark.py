"""Benchmark legacy persistence in the importer-owned scratch runtime."""

import json
import sys
from statistics import median
from time import perf_counter
from unittest.mock import patch


def elapsed_ms(call):
    samples = []
    for _ in range(5):
        start = perf_counter()
        call()
        samples.append((perf_counter() - start) * 1000)
    return median(samples)


def measure():
    from backend.routers import profiles
    from backend.services import queue_service

    queue = queue_service.load_posting_queue()

    def save():
        if not queue_service.save_posting_queue(queue):
            raise RuntimeError("Could not save the scratch queue")

    with patch.multiple(profiles, get_container_statuses=lambda: {}, get_container_stats=lambda _: None,
                        get_profile_disk_usage=lambda _: None):
        return {"queue_ms": elapsed_ms(save), "profiles_ms": elapsed_ms(profiles._profile_list)}


if __name__ == "__main__":
    # The importer creates this process with a clean scratch root and passes an explicit acknowledgement.
    if sys.argv[1:] != ["--scratch-runtime"]:
        sys.exit("Use backend.db.importer --dry-run to run this benchmark safely.")
    print(json.dumps(measure()))
