"""The Activity Log on disk: activity.log in the data folder, so a line from
an earlier run can still be read. Local only, like history.jsonl."""
import os
from datetime import datetime

from gamemode.core import logfmt, paths

MAX_BYTES = 512 * 1024      # then it becomes activity.old.log


def write(line) -> None:
    """Append one line with the local time. A log that can't be written never
    gets in the way of what it describes."""
    try:
        path = paths.activity_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= MAX_BYTES:
            os.replace(path, path.with_name("activity.old.log"))
        with open(path, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {logfmt.plain(str(line))}\n")
    except OSError:
        pass
