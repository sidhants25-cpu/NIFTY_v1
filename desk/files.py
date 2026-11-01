"""Writing the desk's files so a crash or a reader never sees half of one."""
from __future__ import annotations

import os
import time
from pathlib import Path

REPLACE_TRIES = 5
REPLACE_WAIT_S = 0.05


def atomic_write(path: str | Path, text: str) -> None:
    """Write `text` to a temporary file next to `path`, then rename it over `path`.

    On Windows the rename fails with PermissionError while another process has `path` open
    (30 Oct: a reader polling status.json crashed the desk), so it is retried a few times with
    a short, growing wait (at most about half a second in all) before the error is raised."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(1, REPLACE_TRIES + 1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES:
                raise
            time.sleep(REPLACE_WAIT_S * attempt)
