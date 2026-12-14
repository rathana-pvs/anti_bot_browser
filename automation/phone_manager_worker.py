"""Phone Manager maintenance worker: runs one operation in its own process.

Started by the backend (backend/modules/phone_manager/jobs.py) with the automation Python, like
phone_runner.py. It holds no state of its own: the backend records the job and the phone's
reservation, and this process reports progress on stdout and its outcome in result.json.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.modules.phone_manager.operations import capture, read_identity, restore  # noqa: E402

OPERATIONS = {"capture": capture.run_worker, "restore": restore.run_worker, "read": read_identity.run_worker}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in OPERATIONS:
        print(f"usage: {Path(sys.argv[0]).name} {{{','.join(OPERATIONS)}}} ...", file=sys.stderr)
        sys.exit(2)
    sys.exit(OPERATIONS[sys.argv[1]](sys.argv[2:]))
