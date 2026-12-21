"""Opt-in sampler that shows what keeps the backend's event loop and threads busy.

Create ``data/debug_loop_profile`` and restart the app; while it runs, the busiest
event-loop stacks, and the stacks of other threads weighted by the CPU they used,
are written to ``data/loop_profile.txt`` every 15 seconds. Delete the flag file
and restart to turn it off. Only code locations are recorded.
"""
from collections import Counter
import os
from pathlib import Path
import sys
import threading
import time

INTERVAL_S = 0.01
# Other threads are sampled every this many loop samples (reading each thread's CPU time costs a file read).
THREAD_EVERY = 5
CLOCK_TICKS = os.sysconf('SC_CLK_TCK') if hasattr(os, 'sysconf') else 100
WRITE_EVERY_S = 15
DEPTH = 12
# The loop waiting for I/O: idle, not work. With uvloop the wait happens in C, so the
# innermost Python frame while idle is asyncio's runner itself.
IDLE_FRAMES = {('selectors.py', 'select'), ('base_events.py', '_run_once_select'), ('runners.py', 'run')}


def _stack(frame):
    entries = []
    while frame is not None and len(entries) < 60:
        code = frame.f_code
        entries.append((Path(code.co_filename).name, code.co_name, frame.f_lineno, code.co_filename))
        frame = frame.f_back
    return entries


def _label(entries):
    if entries and (entries[0][0], entries[0][1]) in IDLE_FRAMES:
        return None
    # Innermost frames first; prefer the project's own frames so the cause is readable.
    own = [entry for entry in entries if '/backend/' in entry[3] or '/automation/' in entry[3]]
    chosen = (entries[:4] + [entry for entry in own if entry not in entries[:4]])[:DEPTH]
    return ' <- '.join(f'{name}:{line} {func}' for name, func, line, _ in chosen)


def _cpu_ticks(native_id) -> int | None:
    """User plus system CPU ticks a thread of this process has used (Linux only)."""
    try:
        fields = Path(f'/proc/self/task/{native_id}/stat').read_text().rsplit(')', 1)[1].split()
        return int(fields[11]) + int(fields[12])
    except (OSError, IndexError, ValueError):
        return None


def start(flag: Path, output: Path) -> bool:
    if not flag.exists():
        return False
    loop_thread = threading.get_ident()
    counts: Counter = Counter()
    thread_ticks: Counter = Counter()
    last_ticks: dict = {}
    totals = {'samples': 0, 'busy': 0}
    started = time.monotonic()

    def write():
        samples = max(totals['samples'], 1)
        lines = [f'{time.strftime("%H:%M:%S")}  {time.monotonic() - started:.0f}s sampled, '
                 f'event loop busy {totals["busy"] * 100 / samples:.0f}% of the time', '']
        for label, count in counts.most_common(30):
            lines.append(f'{count * 100 / samples:5.1f}%  {label}')
        elapsed = max(time.monotonic() - started, 1e-9)
        used = sum(thread_ticks.values()) * 100 / CLOCK_TICKS / elapsed
        lines += ['', f'Other threads: {used:.0f}% of one CPU core, by stack (thread name in brackets)', '']
        for label, ticks in thread_ticks.most_common(30):
            lines.append(f'{ticks * 100 / CLOCK_TICKS / elapsed:5.1f}%  {label}')
        output.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    profiler_thread = []

    def sample_threads():
        """Charge each thread's CPU since its last sample to the stack it is in now."""
        frames = sys._current_frames()
        for thread in threading.enumerate():
            if thread.ident in (loop_thread, *profiler_thread) or thread.native_id is None:
                continue
            ticks = _cpu_ticks(thread.native_id)
            previous = last_ticks.get(thread.native_id)
            last_ticks[thread.native_id] = ticks
            frame = frames.get(thread.ident)
            if ticks is None or previous is None or ticks <= previous or frame is None:
                continue
            entries = _stack(frame)
            own = [entry for entry in entries if '/backend/' in entry[3] or '/automation/' in entry[3]]
            chosen = (entries[:3] + [entry for entry in own if entry not in entries[:3]])[:DEPTH]
            name = thread.name.split(' (')[0]
            thread_ticks[f'[{name}] ' + ' <- '.join(f'{n}:{line} {func}' for n, func, line, _ in chosen)] += ticks - previous

    def run():
        profiler_thread.append(threading.get_ident())
        last_write = time.monotonic()
        while True:
            time.sleep(INTERVAL_S)
            frame = sys._current_frames().get(loop_thread)
            if frame is None:
                return
            totals['samples'] += 1
            label = _label(_stack(frame))
            if label:
                totals['busy'] += 1
                counts[label] += 1
            if totals['samples'] % THREAD_EVERY == 0:
                sample_threads()
            if time.monotonic() - last_write >= WRITE_EVERY_S:
                last_write = time.monotonic()
                try:
                    write()
                except OSError:
                    pass

    threading.Thread(target=run, name='loop-profiler', daemon=True).start()
    return True
