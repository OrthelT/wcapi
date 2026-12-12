"""The admin tool's screens, one module each."""

from typing import TYPE_CHECKING, cast

from textual.dom import DOMNode

if TYPE_CHECKING:
    from wcapi.admin.app import AdminApp


def admin_app(node: DOMNode) -> "AdminApp":
    """The running `AdminApp`, typed, for a screen or widget inside it."""
    return cast("AdminApp", node.app)
