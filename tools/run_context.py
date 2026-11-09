"""P1-3: explicit, time-ordered run identity.

Replaces ``md5(user_message)`` as the checkpoint key. A scheduled job emits
the same task text every round, so hashing the message made every round share
one checkpoint thread — a rejected run from the previous round could leak
into the next one. Each check now gets its own run_id / thread_id.
"""

from __future__ import annotations

import threading
import time
import uuid

_lock = threading.Lock()
_counter = 0


def new_run_id() -> str:
    """ULID-like ID: ms timestamp + monotonic counter + random suffix.

    Sortable by creation time, unique across threads and processes, and does
    not depend on the task text.
    """
    global _counter
    with _lock:
        _counter = (_counter + 1) % 0x10000
        seq = _counter
    return "run-" + f"{int(time.time() * 1000):013x}" + f"{seq:04x}" + uuid.uuid4().hex[:6]


def thread_id_for(run_id: str) -> str:
    """One LangGraph checkpoint thread per run (never derived from the task)."""
    return "thread-" + run_id
