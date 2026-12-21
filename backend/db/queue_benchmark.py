"""Measure SQLite queue writes against concurrent snapshot readers on a synthetic data root."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from statistics import quantiles
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic, sleep

from backend.db.account_import import historical_account
from backend.db.core import Database
from backend.db.migrate import application_migrations, migrate
from backend.services.queue_scheduler import DEFAULT_SCHEDULER_CONFIG
from backend.stores import sql_queue


def run(database, duration=60, queue_size=8843, *, changing_values=False):
    migrate(database, application_migrations())
    with database.transaction() as db:
        historical_account(db, set(), "benchmark", "pc", Counter())
        db.execute("INSERT INTO queue_batches VALUES ('batch',0,'','{}',0)")
        db.executemany("INSERT INTO queue_posts VALUES (?,?,'batch','photo',?,'{}',0,0)",
                       [(f"p{i}", f"p{i}", i) for i in range(queue_size)])
        db.executemany("""INSERT INTO queue_executions(execution_id,post_id,profile_id,position,status,
                      lease_owner,lease_token,scheduler_lease,updated_at)
                      VALUES (?,?,'benchmark',0,?,'owner',1,'{"lease_id":"lease"}',0)""",
                       [(f"e{i}", f"p{i}", "running" if i < 20 else "published") for i in range(queue_size)])
    start = Barrier(22, timeout=10)
    stop = monotonic() + duration

    def writer(index):
        start.wait()
        sleep(index * .008)
        execution = f"e{index}"
        timings = []
        cycle = 0
        while monotonic() < stop:
            now = datetime.now(timezone.utc) if changing_values else None
            stage = "verifying" if changing_values and cycle % 2 else "publishing"
            timestamp = now.isoformat() if now else "2026-01-01T00:00:00+00:00"
            directory = f"/fixture/{execution}/{cycle}" if changing_values else f"/fixture/{execution}"
            heartbeat_ms = now.timestamp() * 1000 if now else 1_800_000_000_000
            writes = (
                (sql_queue.persist_stage, execution, stage, timestamp, "lease"),
                (sql_queue.record_evidence, execution, "lease", "benchmark", directory),
                (sql_queue.heartbeat, execution, "lease", DEFAULT_SCHEDULER_CONFIG, heartbeat_ms),
            )
            for write, *args in writes:
                begin = monotonic()
                if not write(database, *args):
                    raise RuntimeError("A benchmark write lost its lease")
                timings.append((monotonic() - begin) * 1000)
                sleep(.085)
            cycle += 1
        return timings

    def reader():
        start.wait()
        timings = []
        while monotonic() < stop:
            begin = monotonic()
            snapshot = sql_queue.load(database)
            if len(snapshot["daily_batches"][0]["posts"]) != queue_size:
                raise RuntimeError("A queue snapshot returned incomplete data")
            timings.append((monotonic() - begin) * 1000)
            sleep(.30)
        return timings

    with database.keep_writer(), ThreadPoolExecutor(22) as pool:
        writers = [pool.submit(writer, index) for index in range(20)]
        readers = [pool.submit(reader) for _ in range(2)]
        writes = [ms for future in writers for ms in future.result()]
        reads = [ms for future in readers for ms in future.result()]
    return len(writes), len(reads), quantiles(writes, n=100)[-1], quantiles(reads, n=100)[-1]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--changing-values", action="store_true",
                        help="Require new stage history, evidence and heartbeat values on each cycle")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="queue-concurrency-") as scratch:
        writes, reads, write_p99, read_p99 = run(Database(Path(scratch) / "app.sqlite3"),
                                               changing_values=args.changing_values)
    print(f"20 writers, 2 readers, {writes} writes, {reads} full queue reads, "
          f"write p99 {write_p99:.2f} ms, read p99 {read_p99:.2f} ms, no database lock errors.")
    if write_p99 >= 50:
        raise SystemExit("Queue write p99 did not meet the 50 ms target")
