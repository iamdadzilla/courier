"""Trust levels — graduated agent autonomy (v0.9.0 / #66).

One config value, four cumulative tiers::

    read → file → correspond → manage

This module is the single choke point. MCP ``list_tools`` / ``call_tool``,
CLI write verbs, and library write methods all call through ``require()``
and ``tools_visible_at()``. There is no MCP tool that mutates
``trust_level`` — config is CLI / file only.

See ``docs/superpowers/specs/2026-06-10-courier-v0.9-trust-levels.md``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

# Cumulative, lowest → highest.
TRUST_LEVELS: tuple[str, ...] = ("read", "file", "correspond", "manage")

# Existing configs that omit the field stay at full autonomy so a 0.9.0
# upgrade does not break production offices.
DEFAULT_EXISTING = "manage"
# New ``courier setup`` (no accounts yet) writes this.
DEFAULT_SETUP = "file"

# Dual-mode tools are visible at ``file`` (they default to draft) but
# ``send=true`` requires ``correspond``.
_SEND_FLAG_TOOLS = frozenset({"email_reply", "email_forward"})

# Minimum tier per MCP tool name. Unclassified names fail closed (manage).
TOOL_MIN_TIER: dict[str, str] = {
    # read
    "email_inbox": "read",
    "email_new": "read",
    "email_search": "read",
    "email_sent_since": "read",
    "email_read": "read",
    "email_thread": "read",
    "email_thread_digest": "read",
    "email_drafts": "read",
    "email_attachments": "read",
    "email_attachment_save": "read",
    "email_mailboxes": "read",
    "list_identities": "read",
    "contact_lookup": "read",
    "contact_search": "read",
    "calendar_today": "read",
    "calendar_week": "read",
    "calendar_events": "read",
    "calendar_search": "read",
    "calendar_free": "read",
    "calendar_free_both": "read",
    "courier_status": "read",
    "topic_list": "read",
    "topic_timeline": "read",
    # file — archive / move / label / drafts / similar filing
    "email_archive": "file",
    "email_move": "file",
    "email_label": "file",
    "email_mark_read": "file",
    "mailbox_create": "file",
    "mailbox_update": "file",
    "email_draft": "file",
    "draft_update": "file",
    "draft_discard": "file",
    "email_reply": "file",
    "email_forward": "file",
    "calendar_move": "file",
    # Meridian topic index — local courier.db writes only, nothing outbound
    "topic_create": "file",
    "topic_update": "file",
    "topic_merge": "file",
    "topic_tag": "file",
    # correspond — sends, scheduling / invites, contact write
    "email_send": "correspond",
    "draft_send": "correspond",
    "calendar_create": "correspond",
    "calendar_update": "correspond",
    "calendar_rsvp": "correspond",
    "contact_create": "correspond",
    "contact_update": "correspond",
    # manage — permanent deletes
    "email_trash": "manage",
    "calendar_delete": "manage",
    "contact_delete": "manage",
}


class TrustDeniedError(PermissionError):
    """Raised when the configured trust_level cannot run a tool."""

    def __init__(self, tool: str, current: str, required: str) -> None:
        self.tool = tool
        self.current = current
        self.required = required
        super().__init__(
            f"Trust denied: {tool!r} requires trust_level={required!r} "
            f"(current: {current!r}). "
            f"Tiers are cumulative: {' < '.join(TRUST_LEVELS)}. "
            f"Set trust_level in ~/.config/courier/config.json "
            f"(or a human-edited config) — an agent cannot raise its own "
            f"trust level."
        )


def parse_trust_level(raw: object | None) -> str:
    """Normalize a config value.

    ``None`` (field missing) → ``manage``, so pre-0.9 configs keep full
    autonomy. Any other value must be one of ``TRUST_LEVELS`` or a
    ``ValueError`` is raised — no silent fallback.
    """
    if raw is None:
        return DEFAULT_EXISTING
    if not isinstance(raw, str):
        raise ValueError(
            f"Invalid trust_level {raw!r}. Must be one of: {', '.join(TRUST_LEVELS)}."
        )
    value = raw.strip().lower()
    if value not in TRUST_LEVELS:
        raise ValueError(
            f"Invalid trust_level {raw!r}. Must be one of: {', '.join(TRUST_LEVELS)}."
        )
    return value


def rank(level: str) -> int:
    """Return the numeric rank of a (already-parsed) trust level."""
    try:
        return TRUST_LEVELS.index(level)
    except ValueError:
        raise ValueError(
            f"Invalid trust_level {level!r}. Must be one of: {', '.join(TRUST_LEVELS)}."
        ) from None


def allows(current: str, required: str) -> bool:
    """True if ``current`` is at least ``required`` (cumulative)."""
    return rank(current) >= rank(required)


def required_tier(tool: str, arguments: dict[str, Any] | None = None) -> str:
    """Minimum tier needed to run ``tool`` with ``arguments``.

    Unclassified names fail closed at ``manage``. ``email_reply`` /
    ``email_forward`` with a truthy ``send`` bump from ``file`` to
    ``correspond``.
    """
    base = TOOL_MIN_TIER.get(tool, "manage")
    if tool in _SEND_FLAG_TOOLS and arguments and arguments.get("send"):
        return "correspond"
    return base


def require(
    current: str,
    tool: str,
    arguments: dict[str, Any] | None = None,
) -> None:
    """Raise ``TrustDeniedError`` if ``current`` cannot run ``tool``."""
    needed = required_tier(tool, arguments)
    if not allows(current, needed):
        raise TrustDeniedError(tool, current, needed)


def tools_visible_at(tools: Sequence[Any], level: str) -> list[Any]:
    """Filter an iterable of MCP ``Tool`` objects to those allowed at ``level``.

    Visibility uses the tool's *base* tier (no arguments), so
    ``email_reply`` remains listed at ``file``. Runtime ``send=true`` is
    still denied by ``require()``.
    """
    return [t for t in tools if allows(level, required_tier(t.name))]


def classified_tool_names() -> frozenset[str]:
    """Tool names that have an explicit tier (for drift tests)."""
    return frozenset(TOOL_MIN_TIER)


def assert_no_trust_mutation_tools(names: Iterable[str]) -> None:
    """Guard: no public tool may read or write trust_level."""
    banned = ("trust_level", "set_trust", "raise_trust", "configure_trust")
    hits = [n for n in names if any(b in n for b in banned)]
    if hits:
        raise AssertionError(
            f"MCP tools must not mutate trust_level; offending names: {hits}"
        )
