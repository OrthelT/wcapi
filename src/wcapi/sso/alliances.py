"""Read the list of alliances whose characters may sign in (`authorized-users.json`)."""

import json
from pathlib import Path


def load_alliances(path: Path) -> dict[int, str]:
    """Return alliance ID -> name. Raises ValueError with the file name when it can't be used:
    starting with an empty or half-read list would lock everyone out or let nobody notice."""

    def bad(reason: str) -> ValueError:
        return ValueError(f"{path} is not a usable authorized-users.json: {reason}")

    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise bad("the file does not exist") from None
    except (OSError, ValueError) as exc:
        raise bad(str(exc)) from None

    entries = data.get("authorized-alliances") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise bad('expected {"authorized-alliances": [{"<alliance id>": "<name>"}, ...]}')
    alliances: dict[int, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise bad(f"{entry!r} is not an object")
        for alliance_id, name in entry.items():
            if not alliance_id.isascii() or not alliance_id.isdigit():
                raise bad(f"{alliance_id!r} is not an alliance ID")
            alliances[int(alliance_id)] = str(name)
    return alliances
