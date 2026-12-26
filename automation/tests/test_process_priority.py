import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.process_priority import NICE_ENV, lower_own_priority

AUTOMATION = Path(__file__).resolve().parents[1]
posix_only = pytest.mark.skipif(not hasattr(os, "setpriority"), reason="niceness is POSIX")


def niceness_in_child(env: dict, code: str = "") -> int:
    # In a child process: lowering priority cannot be undone, so the test process stays as it is.
    script = (f"import os, sys; sys.path.insert(0, {str(AUTOMATION)!r})\n"
              "from engine.process_priority import lower_own_priority\n"
              f"{code or 'lower_own_priority()'}\n"
              "print(os.getpriority(os.PRIO_PROCESS, 0))")
    return int(subprocess.run([sys.executable, "-c", script], env={**os.environ, **env},
                              capture_output=True, text=True, check=True).stdout.strip())


@posix_only
def test_a_worker_takes_the_niceness_the_backend_asks_for():
    start = os.getpriority(os.PRIO_PROCESS, 0)
    assert niceness_in_child({NICE_ENV: "10"}) == max(start, 10)


@posix_only
def test_a_worker_started_by_a_worker_is_not_lowered_twice():
    start = os.getpriority(os.PRIO_PROCESS, 0)
    assert niceness_in_child({NICE_ENV: "10"}, "lower_own_priority(); lower_own_priority()") == max(start, 10)


@pytest.mark.parametrize("value", ["", "0", "soon"])
def test_no_or_bad_value_leaves_the_priority_alone(value):
    assert lower_own_priority({NICE_ENV: value}) is False
    assert lower_own_priority({}) is False
