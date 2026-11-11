"""Pure normalization helpers shared across modules.

A leaf with no Courier imports, so ``jmap.py``, ``cal.py`` and
``topics.py`` can share one implementation of each rule instead of
keeping copies in step by hand.
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo


def collapse_whitespace(name: str) -> str:
    """Trim and collapse internal whitespace runs to one space.

    The form a user-supplied name is *stored* in (mailbox names since
    v0.9.6 / #89; topic names since Meridian phase 1).
    """
    return " ".join(name.split())


def name_key(name: str) -> str:
    """Duplicate-comparison key: trimmed, whitespace-collapsed, casefolded."""
    return collapse_whitespace(name).casefold()


def to_utc_input(value: datetime, local_tz: tzinfo) -> datetime:
    """Normalize a USER-SUPPLIED datetime to aware UTC (closes #53).

    - Offset-bearing (``10:30-05:00``) → honored: converted to the same
      instant in UTC.
    - Naive (``10:30``) → interpreted in ``local_tz`` (the account's
      timezone), then converted. Callers who mean UTC say so with ``Z``
      or ``+00:00``.

    Not for SERVER data, where naive/floating times conventionally mean
    UTC (see ``CalDAVClient._normalize_dt``).
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=local_tz)
    return value.astimezone(timezone.utc)
