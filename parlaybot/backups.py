"""Consistent SQLite backups; rotate only backups created by this module."""
from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from datetime import date, timedelta
from pathlib import Path


def backup_database(db_path: Path, day: date, keep_days: int = 30) -> Path:
    db_path = Path(db_path)
    directory = db_path.parent / "backups"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / f"parlaybot-{day.isoformat()}.sqlite3"
    if not target.exists():
        fd, temp = tempfile.mkstemp(prefix=".parlaybot-backup-", dir=directory)
        os.close(fd)
        try:
            source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
            try:
                dest = sqlite3.connect(temp)
                try:
                    source.backup(dest)
                finally:
                    dest.close()
            finally:
                source.close()
            os.chmod(temp, 0o600)
            os.replace(temp, target)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
    cutoff = day - timedelta(days=keep_days - 1)
    for path in directory.iterdir():
        m = re.fullmatch(r"parlaybot-(\d{4}-\d{2}-\d{2})\.sqlite3", path.name)
        if m:
            try:
                old_day = date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if old_day < cutoff and path.is_file() and not path.is_symlink():
                path.unlink()
    return target
