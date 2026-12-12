"""Helpers for driving the admin tool in tests: `from admin_util import settle, text_of`.

Annotated with Any so this module loads (and type-checks) without Textual installed.
"""

from typing import Any


async def settle(pilot: Any) -> None:
    """Wait until every worker has finished and the screen has caught up."""
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


def text_of(app: Any, selector: str) -> str:
    """Plain text of one widget on the current screen."""
    rendered = app.screen.query_one(selector).render()
    plain = getattr(rendered, "plain", None)
    return plain if isinstance(plain, str) else str(rendered)
