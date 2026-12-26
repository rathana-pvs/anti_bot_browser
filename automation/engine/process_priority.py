"""Run automation workers below the manager's own CPU priority.

Every job runs OCR on this PC. With many phones posting at once the workers asked for more CPU than
the machine has, and the manager's backend, which answers the app's pages and renews job leases, was
starved: the queue page stopped updating. A worker below the backend's priority still uses every idle
CPU, but yields it whenever the backend needs to run.
"""

import os

# Set by the backend (`automation_worker_env`): the niceness a worker takes when it starts.
NICE_ENV = "AUTOMATION_WORKER_NICE"


def lower_own_priority(environ=None) -> bool:
    """Lower this process to the niceness `AUTOMATION_WORKER_NICE` asks for; whether it changed.

    Call it before any thread starts: on Linux niceness belongs to each thread, and threads made
    later inherit it. Absolute, not relative, so a worker started by another worker (which inherits
    the variable) is not lowered twice. Never raises: a worker runs at normal priority rather than
    not at all."""
    raw = (os.environ if environ is None else environ).get(NICE_ENV, "")
    try:
        target = max(0, min(19, int(raw)))
    except ValueError:
        return False
    if not target:
        return False
    try:
        if hasattr(os, "setpriority"):
            if os.getpriority(os.PRIO_PROCESS, 0) >= target:
                return False
            os.setpriority(os.PRIO_PROCESS, 0, target)
            return True
        import psutil  # Windows: a priority class for the whole process
        process = psutil.Process()
        if process.nice() == psutil.BELOW_NORMAL_PRIORITY_CLASS:
            return False
        process.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        return True
    except (OSError, ImportError, Exception):
        return False
