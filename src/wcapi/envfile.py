"""Read and edit a KEY=value settings file safely.

Shared by the token tool and the admin tool. Edits touch only the lines for one key and
leave comments and every other line as they were.
"""

import os
import shutil
import tempfile
from pathlib import Path


def read_lines(path: Path) -> list[str]:
    return path.read_text().splitlines()


def get_value(lines: list[str], key: str) -> str | None:
    """Value of the last `KEY=` line with surrounding quotes removed, or None."""
    prefix = f"{key}="
    found = [line.removeprefix(prefix) for line in lines if line.startswith(prefix)]
    if not found:
        return None
    value = found[-1].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def set_value(lines: list[str], key: str, value: str) -> list[str]:
    """Return a new list with one `KEY=value` line, at the first `KEY=` line or the end."""
    if "\n" in value or "\r" in value:
        raise ValueError("a settings value can't contain a line break")
    prefix = f"{key}="
    new_line = prefix + value
    result: list[str] = []
    placed = False
    for line in lines:
        if not line.startswith(prefix):
            result.append(line)
        elif not placed:
            result.append(new_line)
            placed = True
    if not placed:
        result.append(new_line)
    return result


def write_lines(path: Path, lines: list[str]) -> None:
    """Replace the file atomically, keeping its mode (and owner when running as root)."""
    # Write a temporary file beside the original and rename it over, so a crash never leaves
    # a half-written settings file.
    st = path.stat()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(tmp, st.st_mode & 0o777)
        if os.geteuid() == 0:
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def _copy(src: Path, dst: Path) -> None:
    shutil.copyfile(src, dst)
    dst.chmod(src.stat().st_mode & 0o777)


def ensure_backup(path: Path) -> None:
    """Make the backup copy if there is none yet."""
    if not backup_path(path).exists():
        _copy(path, backup_path(path))


def refresh_backup(path: Path) -> None:
    _copy(path, backup_path(path))


def restore_backup(path: Path) -> None:
    backup = backup_path(path)
    if not backup.exists():
        raise FileNotFoundError(backup)
    _copy(backup, path)
