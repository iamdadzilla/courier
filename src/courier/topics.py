"""Meridian phase 1 — topic registry + timeline index.

A topic × time index over email, calendar and meetings, stored in the
same ``courier.db`` as ``state.StateStore`` (it shares that connection
and creates its own tables). Courier holds no LLM key: the connected
agent judges which topics an item belongs to and how salient it is;
this module stores, validates and serves. See
``docs/design/topical-timeline-brief.md``.

Conventions (load-bearing — see CLAUDE.md):

- **Every table has ``account_id`` in its primary key.**
- **``topic_id`` is permanent.** A slug derived from the name at creation
  (or supplied by the caller). A derived slug that already exists is an
  error asking for an explicit ``topic_id`` — never auto-suffixed.
- **Resolution never creates and never guesses.** ``resolve()`` accepts an
  exact ``topic_id``, a name or alias, or a ``/``-path of names from the
  root, follows ``merged_into`` chains, and raises on ambiguity (listing
  candidate paths) or no match (naming the closest candidates).
- **Re-tagging replaces.** ``tag_item`` deletes everything stored for
  ``(source, item_id)`` — item row, events, participants — before writing,
  in one transaction, so re-running ingest is idempotent.

Stored datetimes are ISO 8601 UTC at seconds precision
(``2026-04-13T12:00:00+00:00``) so lexical order is chronological.
"""

from __future__ import annotations

import difflib
import math
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

from .normalize import collapse_whitespace, name_key, to_utc_input

SOURCES: tuple[str, ...] = ("email", "calendar", "meeting")
EVENT_TYPES: tuple[str, ...] = (
    "email", "meeting", "decision", "initiation", "milestone", "commitment",
)
ROLES: tuple[str, ...] = ("from", "to", "cc", "attendee", "organizer")
STATUSES: tuple[str, ...] = ("active", "merged", "archived")
# Statuses topic_update may set; ``merged`` is reachable only via merge().
SETTABLE_STATUSES: tuple[str, ...] = ("active", "archived")
DEFAULT_EVENT_TYPE: dict[str, str] = {
    "email": "email", "calendar": "meeting", "meeting": "meeting",
}

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TAG_KEYS = frozenset({"topic", "salience", "event_type", "summary", "occurred_at"})
_PARTICIPANT_KEYS = frozenset({"address", "role", "name"})


class TopicError(ValueError):
    """Raised for any invalid topic/timeline request. Always loud."""


def slugify(name: str) -> str:
    """Derive a ``topic_id`` from a name: lowercase, non-alphanumerics → ``-``.

    Accents are folded to ASCII first (``Café`` → ``cafe``) so a slug is
    not needlessly chopped; a name with no ASCII-representable letters or
    digits yields ``""`` and the caller must pass an explicit ``topic_id``.
    """
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")


def _utc_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _local_str(value: str | None, local_tz: tzinfo) -> str | None:
    """Render a stored UTC ISO string in ``local_tz`` (calendar convention)."""
    if not value:
        return value
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(local_tz).isoformat(timespec="seconds")


def _clean_name(name: Any, what: str = "Topic name") -> str:
    if not isinstance(name, str):
        raise TopicError(f"{what} must be a string, got {type(name).__name__}")
    cleaned = collapse_whitespace(name)
    if not cleaned:
        raise TopicError(f"{what} must not be empty")
    if "/" in cleaned:
        raise TopicError(
            f"{what} {name!r} contains '/', which is the topic path separator. "
            "Use `parent` for hierarchy."
        )
    return cleaned


def _parse_dt(value: Any, local_tz: tzinfo, field: str) -> datetime:
    """Parse a caller-supplied datetime; naive → ``local_tz`` (``to_utc_input``)."""
    if isinstance(value, datetime):
        return to_utc_input(value, local_tz)
    if not isinstance(value, str) or not value.strip():
        raise TopicError(f"{field} must be an ISO 8601 string, got {value!r}")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        raise TopicError(f"{field}: unparseable ISO 8601 datetime {value!r}") from None
    return to_utc_input(parsed, local_tz)


class TopicIndex:
    """Topic registry + timeline event index over a shared SQLite connection."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        # A per-connection SQL function (not a setting): Unicode-aware
        # case-insensitive participant matching. SQLite's lower() is ASCII-only.
        conn.create_function(
            "courier_casefold", 1,
            lambda s: s.casefold() if isinstance(s, str) else s,
            deterministic=True,
        )
        self._init_schema()

    # ── Schema ───────────────────────────────────────────────────────

    def _init_schema(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS topics (
                account_id TEXT NOT NULL,
                topic_id TEXT NOT NULL,
                name TEXT NOT NULL,
                parent_id TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                merged_into TEXT,
                description TEXT NOT NULL DEFAULT '',
                wiki_path TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (account_id, topic_id)
            );
            CREATE INDEX IF NOT EXISTS idx_topics_parent
                ON topics (account_id, parent_id);

            CREATE TABLE IF NOT EXISTS topic_aliases (
                account_id TEXT NOT NULL,
                alias_norm TEXT NOT NULL,
                alias TEXT NOT NULL,
                topic_id TEXT NOT NULL,
                PRIMARY KEY (account_id, alias_norm)
            );
            CREATE INDEX IF NOT EXISTS idx_topic_aliases_topic
                ON topic_aliases (account_id, topic_id);

            CREATE TABLE IF NOT EXISTS timeline_items (
                account_id TEXT NOT NULL,
                source TEXT NOT NULL,
                item_id TEXT NOT NULL,
                thread_id TEXT NOT NULL DEFAULT '',
                item_date TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                indexed_at TEXT NOT NULL,
                PRIMARY KEY (account_id, source, item_id)
            );

            CREATE TABLE IF NOT EXISTS timeline_events (
                account_id TEXT NOT NULL,
                source TEXT NOT NULL,
                item_id TEXT NOT NULL,
                topic_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                salience REAL NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (account_id, source, item_id, topic_id, event_type, occurred_at)
            );
            CREATE INDEX IF NOT EXISTS idx_timeline_events_topic_time
                ON timeline_events (account_id, topic_id, occurred_at);
            CREATE INDEX IF NOT EXISTS idx_timeline_events_time
                ON timeline_events (account_id, occurred_at);

            CREATE TABLE IF NOT EXISTS timeline_participants (
                account_id TEXT NOT NULL,
                source TEXT NOT NULL,
                item_id TEXT NOT NULL,
                address TEXT NOT NULL,
                role TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (account_id, source, item_id, address, role)
            );
            CREATE INDEX IF NOT EXISTS idx_timeline_participants_address
                ON timeline_participants (account_id, address);
        """)

    # ── Low-level helpers ────────────────────────────────────────────

    @staticmethod
    def _now() -> str:
        return _utc_str(datetime.now(timezone.utc))

    def _rows(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        # Row factory per cursor: the connection is shared with StateStore.
        cur = self._conn.cursor()
        cur.row_factory = sqlite3.Row
        return cur.execute(sql, params).fetchall()

    def _topics(self, account_id: str) -> dict[str, sqlite3.Row]:
        """Every topic row for the account (the registry is small)."""
        return {
            r["topic_id"]: r
            for r in self._rows("SELECT * FROM topics WHERE account_id = ?", (account_id,))
        }

    def _aliases(self, account_id: str) -> list[sqlite3.Row]:
        return self._rows(
            "SELECT * FROM topic_aliases WHERE account_id = ? ORDER BY alias_norm",
            (account_id,),
        )

    @staticmethod
    def _path(topic_id: str, by_id: dict[str, sqlite3.Row]) -> str:
        names: list[str] = []
        seen: set[str] = set()
        cur: str | None = topic_id
        while cur and cur in by_id and cur not in seen:
            seen.add(cur)
            names.append(by_id[cur]["name"])
            cur = by_id[cur]["parent_id"]
        return "/".join(reversed(names))

    @staticmethod
    def _ancestors(topic_id: str | None, by_id: dict[str, sqlite3.Row]) -> list[str]:
        out: list[str] = []
        cur = by_id[topic_id]["parent_id"] if topic_id in by_id else None
        while cur and cur in by_id and cur not in out:
            out.append(cur)
            cur = by_id[cur]["parent_id"]
        return out

    @staticmethod
    def _descendants(topic_id: str, by_id: dict[str, sqlite3.Row]) -> list[str]:
        children: dict[str, list[str]] = {}
        for tid, row in by_id.items():
            if row["status"] != "merged" and row["parent_id"]:
                children.setdefault(row["parent_id"], []).append(tid)
        out: list[str] = []
        stack = list(children.get(topic_id, []))
        while stack:
            tid = stack.pop()
            if tid in out or tid == topic_id:
                continue
            out.append(tid)
            stack.extend(children.get(tid, []))
        return out

    @staticmethod
    def _live_children(
        parent_id: str | None, by_id: dict[str, sqlite3.Row]
    ) -> list[sqlite3.Row]:
        return [
            r for r in by_id.values()
            if r["status"] != "merged" and (r["parent_id"] or None) == (parent_id or None)
        ]

    def _sibling_clash(
        self, key: str, parent_id: str | None, by_id: dict[str, sqlite3.Row],
        exclude: str | None = None,
    ) -> sqlite3.Row | None:
        for r in self._live_children(parent_id, by_id):
            if r["topic_id"] != exclude and name_key(r["name"]) == key:
                return r
        return None

    @staticmethod
    def _follow(topic_id: str, by_id: dict[str, sqlite3.Row]) -> str:
        seen: set[str] = set()
        cur = topic_id
        while by_id[cur]["status"] == "merged":
            if cur in seen:
                raise TopicError(f"Merge chain cycle at topic {cur!r} — the registry is corrupt")
            seen.add(cur)
            nxt = by_id[cur]["merged_into"]
            if not nxt or nxt not in by_id:
                raise TopicError(
                    f"Topic {cur!r} is marked merged but its target {nxt!r} does not exist"
                )
            cur = nxt
        return cur

    def _view(
        self, account_id: str, topic_id: str, by_id: dict[str, sqlite3.Row] | None = None,
    ) -> dict[str, Any]:
        """One topic's registry record. ``created_at``/``updated_at`` are
        bookkeeping timestamps and stay UTC; event times are localized."""
        by_id = by_id if by_id is not None else self._topics(account_id)
        row = by_id[topic_id]
        aliases = [
            r["alias"] for r in self._rows(
                "SELECT alias FROM topic_aliases WHERE account_id = ? AND topic_id = ?"
                " ORDER BY alias_norm",
                (account_id, topic_id),
            )
        ]
        return {
            "id": row["topic_id"],
            "name": row["name"],
            "path": self._path(topic_id, by_id),
            "parent_id": row["parent_id"],
            "aliases": aliases,
            "status": row["status"],
            "merged_into": row["merged_into"],
            "description": row["description"],
            "wiki_path": row["wiki_path"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _check_alias_free(
        self, account_id: str, key: str, display: str, topic_id: str | None,
        by_id: dict[str, sqlite3.Row],
    ) -> bool:
        """True if ``key`` is free; False if it already belongs to ``topic_id``.

        Raises if another topic holds it.
        """
        rows = self._rows(
            "SELECT topic_id FROM topic_aliases WHERE account_id = ? AND alias_norm = ?",
            (account_id, key),
        )
        if not rows:
            return True
        owner = rows[0]["topic_id"]
        if topic_id is not None and owner == topic_id:
            return False
        owner_path = self._path(owner, by_id) if owner in by_id else owner
        raise TopicError(
            f"Alias {display!r} already belongs to topic {owner_path!r} (id {owner!r}). "
            "Aliases are unique across the account."
        )

    # ── Resolution ───────────────────────────────────────────────────

    def resolve(self, account_id: str, ref: Any) -> str:
        """Resolve a topic reference to a live (non-merged) ``topic_id``.

        Order: exact ``topic_id`` → ``/``-path of names from the root →
        name or alias. Merged topics resolve to their survivor. Never
        creates, never guesses.
        """
        if not isinstance(ref, str) or not ref.strip():
            raise TopicError(f"Topic reference must be a non-empty string, got {ref!r}")
        ref = ref.strip()
        by_id = self._topics(account_id)

        # 1. Exact id (follows merge chains).
        if ref in by_id:
            return self._follow(ref, by_id)

        # 2. Path from the root, segment names compared normalized.
        if "/" in ref:
            parts = [name_key(p) for p in ref.strip("/").split("/")]
            if not all(parts):
                raise TopicError(f"Topic path {ref!r} has an empty segment")
            level: list[str | None] = [None]
            for part in parts:
                level = [
                    r["topic_id"]
                    for parent in level
                    for r in self._live_children(parent, by_id)
                    if name_key(r["name"]) == part
                ]
                if not level:
                    break
            if len(level) == 1:
                return level[0]  # type: ignore[return-value]
            if len(level) > 1:  # only reachable if the registry has sibling dupes
                paths = sorted(self._path(t, by_id) for t in level if t)
                raise TopicError(f"Topic path {ref!r} is ambiguous — matches: {paths}")
            raise self._no_match(ref, by_id, account_id, kind="path")

        # 3. Name or alias.
        key = name_key(ref)
        matches: set[str] = {
            tid for tid, r in by_id.items()
            if r["status"] != "merged" and name_key(r["name"]) == key
        }
        for a in self._rows(
            "SELECT topic_id FROM topic_aliases WHERE account_id = ? AND alias_norm = ?",
            (account_id, key),
        ):
            if a["topic_id"] in by_id:
                matches.add(self._follow(a["topic_id"], by_id))
        if len(matches) == 1:
            return next(iter(matches))
        if len(matches) > 1:
            paths = sorted(self._path(t, by_id) for t in matches)
            raise TopicError(
                f"Topic {ref!r} is ambiguous — matches: {paths}. "
                "Pass the full path (e.g. 'Parent/Child') or the topic_id."
            )
        raise self._no_match(ref, by_id, account_id, kind="topic")

    def _no_match(
        self, ref: str, by_id: dict[str, sqlite3.Row], account_id: str, kind: str,
    ) -> TopicError:
        vocab: dict[str, str] = {}
        for tid, r in by_id.items():
            if r["status"] == "merged":
                continue
            vocab.setdefault(tid, tid)
            vocab.setdefault(name_key(r["name"]), r["name"])
            path = self._path(tid, by_id)
            vocab.setdefault(name_key(path), path)
        for a in self._aliases(account_id):
            vocab.setdefault(a["alias_norm"], a["alias"])
        close = difflib.get_close_matches(name_key(ref), list(vocab), n=5, cutoff=0.6)
        hint = (
            f" Closest: {[vocab[c] for c in close]}." if close
            else " No similar topics exist."
        )
        return TopicError(
            f"No {kind} matches {ref!r}.{hint} Topics are never created implicitly — "
            "use topic_create first, or topic_list to see the registry."
        )

    # ── Registry writes ──────────────────────────────────────────────

    def create_topic(
        self,
        account_id: str,
        name: str,
        parent: str | None = None,
        aliases: list[str] | None = None,
        description: str = "",
        wiki_path: str = "",
        topic_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a topic, idempotently (``mailbox_create`` style).

        A live sibling whose normalized name matches is returned as-is with
        ``created: False`` — its other fields are NOT changed (use
        ``update_topic``). Passing a ``topic_id`` that differs from that
        sibling's id is an error.
        """
        clean = _clean_name(name)
        by_id = self._topics(account_id)
        parent_id = self.resolve(account_id, parent) if parent else None

        existing = self._sibling_clash(name_key(clean), parent_id, by_id)
        if existing is not None:
            if topic_id is not None and topic_id != existing["topic_id"]:
                raise TopicError(
                    f"A topic named {existing['name']!r} already exists here with id "
                    f"{existing['topic_id']!r}, not {topic_id!r}."
                )
            return {**self._view(account_id, existing["topic_id"], by_id), "created": False}

        if topic_id is not None:
            if not isinstance(topic_id, str) or not _SLUG_RE.match(topic_id):
                raise TopicError(
                    f"topic_id {topic_id!r} must be a lowercase slug: "
                    "letters a-z, digits, single hyphens (e.g. 'northwind-contract')."
                )
            tid = topic_id
            if tid in by_id:
                raise TopicError(
                    f"topic_id {tid!r} already exists (topic "
                    f"{self._path(tid, by_id)!r}, status {by_id[tid]['status']})."
                )
        else:
            tid = slugify(clean)
            if not tid:
                raise TopicError(
                    f"Cannot derive a topic_id from {clean!r}; pass an explicit topic_id."
                )
            if tid in by_id:
                raise TopicError(
                    f"Derived topic_id {tid!r} is already taken by topic "
                    f"{self._path(tid, by_id)!r} (status {by_id[tid]['status']}). "
                    "Pass an explicit topic_id for the new topic — ids are permanent "
                    "and never auto-suffixed."
                )

        alias_rows = self._validate_new_aliases(account_id, aliases or [], None, by_id)
        if not isinstance(description, str) or not isinstance(wiki_path, str):
            raise TopicError("description and wiki_path must be strings")

        now = self._now()
        with self._conn:
            self._conn.execute(
                "INSERT INTO topics (account_id, topic_id, name, parent_id, status,"
                " merged_into, description, wiki_path, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'active', NULL, ?, ?, ?, ?)",
                (account_id, tid, clean, parent_id, description, wiki_path, now, now),
            )
            self._conn.executemany(
                "INSERT INTO topic_aliases (account_id, alias_norm, alias, topic_id)"
                " VALUES (?, ?, ?, ?)",
                [(account_id, k, a, tid) for k, a in alias_rows],
            )
        return {**self._view(account_id, tid), "created": True}

    def _validate_new_aliases(
        self, account_id: str, aliases: list[Any], topic_id: str | None,
        by_id: dict[str, sqlite3.Row],
    ) -> list[tuple[str, str]]:
        """Clean + check aliases. Returns ``[(alias_norm, alias)]`` still to insert."""
        out: dict[str, str] = {}
        for raw in aliases:
            clean = _clean_name(raw, what="Alias")
            key = name_key(clean)
            if key in out:
                continue
            if self._check_alias_free(account_id, key, clean, topic_id, by_id):
                out[key] = clean
        return list(out.items())

    def update_topic(
        self,
        account_id: str,
        topic: str,
        name: str | None = None,
        parent: str | None = None,
        add_aliases: list[str] | None = None,
        remove_aliases: list[str] | None = None,
        description: str | None = None,
        wiki_path: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Update a topic. ``topic_id`` never changes.

        ``parent=None`` leaves the parent unchanged; ``parent=""`` moves the
        topic to the root (``mailbox_update`` semantics).
        """
        if all(v is None for v in (
            name, parent, add_aliases, remove_aliases, description, wiki_path, status,
        )):
            raise TopicError(
                "topic_update needs at least one of name, parent, add_aliases, "
                "remove_aliases, description, wiki_path, status"
            )
        tid = self.resolve(account_id, topic)
        by_id = self._topics(account_id)
        row = by_id[tid]
        fields: dict[str, Any] = {}

        new_name = row["name"]
        new_parent = row["parent_id"]
        if name is not None:
            new_name = _clean_name(name)
            if new_name != row["name"]:
                fields["name"] = new_name
        if parent is not None:
            new_parent = self.resolve(account_id, parent) if parent else None
            if new_parent == tid:
                raise TopicError("A topic cannot be its own parent")
            if new_parent and tid in self._ancestors(new_parent, by_id):
                raise TopicError(
                    f"Cannot move {self._path(tid, by_id)!r} under "
                    f"{self._path(new_parent, by_id)!r}: that is one of its own "
                    "descendants (cycle)."
                )
            if new_parent != row["parent_id"]:
                fields["parent_id"] = new_parent
        if "name" in fields or "parent_id" in fields:
            clash = self._sibling_clash(name_key(new_name), new_parent, by_id, exclude=tid)
            if clash is not None:
                raise TopicError(
                    f"Refusing: {new_name!r} already exists under that parent "
                    f"({self._path(clash['topic_id'], by_id)!r}, id {clash['topic_id']!r})."
                )
        if description is not None:
            if not isinstance(description, str):
                raise TopicError("description must be a string")
            fields["description"] = description
        if wiki_path is not None:
            if not isinstance(wiki_path, str):
                raise TopicError("wiki_path must be a string")
            fields["wiki_path"] = wiki_path
        if status is not None:
            if status not in SETTABLE_STATUSES:
                raise TopicError(
                    f"status must be one of {list(SETTABLE_STATUSES)} (got {status!r}); "
                    "'merged' is reachable only through topic_merge."
                )
            if status != row["status"]:
                fields["status"] = status

        to_add = self._validate_new_aliases(account_id, add_aliases or [], tid, by_id)
        to_remove: list[str] = []
        for raw in remove_aliases or []:
            clean = _clean_name(raw, what="Alias")
            key = name_key(clean)
            owner = self._rows(
                "SELECT topic_id FROM topic_aliases WHERE account_id = ? AND alias_norm = ?",
                (account_id, key),
            )
            if not owner or owner[0]["topic_id"] != tid:
                raise TopicError(
                    f"Alias {clean!r} is not an alias of {self._path(tid, by_id)!r}."
                )
            to_remove.append(key)
        if set(to_remove) & {k for k, _ in to_add}:
            raise TopicError("The same alias is in both add_aliases and remove_aliases")

        updated = list(fields)
        if to_add:
            updated.append("add_aliases")
        if to_remove:
            updated.append("remove_aliases")

        with self._conn:
            if fields:
                fields["updated_at"] = self._now()
                cols = ", ".join(f"{k} = ?" for k in fields)
                self._conn.execute(
                    f"UPDATE topics SET {cols} WHERE account_id = ? AND topic_id = ?",
                    (*fields.values(), account_id, tid),
                )
            elif to_add or to_remove:
                self._conn.execute(
                    "UPDATE topics SET updated_at = ? WHERE account_id = ? AND topic_id = ?",
                    (self._now(), account_id, tid),
                )
            self._conn.executemany(
                "INSERT INTO topic_aliases (account_id, alias_norm, alias, topic_id)"
                " VALUES (?, ?, ?, ?)",
                [(account_id, k, a, tid) for k, a in to_add],
            )
            self._conn.executemany(
                "DELETE FROM topic_aliases WHERE account_id = ? AND alias_norm = ?",
                [(account_id, k) for k in to_remove],
            )
        return {**self._view(account_id, tid), "updated_fields": updated}

    def merge(self, account_id: str, source: str, into: str) -> dict[str, Any]:
        """Merge ``source`` into ``into`` in one transaction.

        Events repoint to the target (on a key collision the higher salience
        wins; an empty summary on the kept row takes the other's). Source's
        name and aliases become target aliases; its children are reparented
        to the target; it becomes ``status='merged'``.
        """
        src = self.resolve(account_id, source)
        dst = self.resolve(account_id, into)
        by_id = self._topics(account_id)
        if src == dst:
            raise TopicError(
                f"Cannot merge {self._path(src, by_id)!r} into itself "
                f"({source!r} and {into!r} resolve to the same topic)."
            )
        if src in self._ancestors(dst, by_id):
            raise TopicError(
                f"Cannot merge {self._path(src, by_id)!r} into "
                f"{self._path(dst, by_id)!r}: the target is one of its own descendants."
            )
        dst_child_keys = {
            name_key(r["name"]): r["topic_id"] for r in self._live_children(dst, by_id)
        }
        clashes = [
            r["name"] for r in self._live_children(src, by_id)
            if name_key(r["name"]) in dst_child_keys
        ]
        if clashes:
            raise TopicError(
                f"Cannot merge: children {sorted(clashes)} of {self._path(src, by_id)!r} "
                f"have the same names as children of {self._path(dst, by_id)!r}. "
                "Merge or rename those children first."
            )

        src_name = by_id[src]["name"]
        now = self._now()
        moved = collapsed = 0
        aliases_added: list[str] = []
        aliases_skipped: list[dict[str, str]] = []
        with self._conn:
            for ev in self._rows(
                "SELECT * FROM timeline_events WHERE account_id = ? AND topic_id = ?",
                (account_id, src),
            ):
                key = (account_id, ev["source"], ev["item_id"], dst,
                       ev["event_type"], ev["occurred_at"])
                hit = self._rows(
                    "SELECT salience, summary FROM timeline_events WHERE account_id = ?"
                    " AND source = ? AND item_id = ? AND topic_id = ? AND event_type = ?"
                    " AND occurred_at = ?",
                    key,
                )
                if not hit:
                    self._conn.execute(
                        "UPDATE timeline_events SET topic_id = ? WHERE account_id = ?"
                        " AND source = ? AND item_id = ? AND topic_id = ? AND event_type = ?"
                        " AND occurred_at = ?",
                        (dst, account_id, ev["source"], ev["item_id"], src,
                         ev["event_type"], ev["occurred_at"]),
                    )
                    moved += 1
                    continue
                collapsed += 1
                kept_sal, kept_sum = hit[0]["salience"], hit[0]["summary"]
                if ev["salience"] > kept_sal:
                    kept_sal, kept_sum, other_sum = ev["salience"], ev["summary"], kept_sum
                else:
                    other_sum = ev["summary"]
                if not kept_sum:
                    kept_sum = other_sum
                self._conn.execute(
                    "UPDATE timeline_events SET salience = ?, summary = ? WHERE account_id = ?"
                    " AND source = ? AND item_id = ? AND topic_id = ? AND event_type = ?"
                    " AND occurred_at = ?",
                    (kept_sal, kept_sum, *key),
                )
                self._conn.execute(
                    "DELETE FROM timeline_events WHERE account_id = ? AND source = ?"
                    " AND item_id = ? AND topic_id = ? AND event_type = ? AND occurred_at = ?",
                    (account_id, ev["source"], ev["item_id"], src,
                     ev["event_type"], ev["occurred_at"]),
                )

            for a in self._rows(
                "SELECT alias FROM topic_aliases WHERE account_id = ? AND topic_id = ?",
                (account_id, src),
            ):
                aliases_added.append(a["alias"])
            self._conn.execute(
                "UPDATE topic_aliases SET topic_id = ? WHERE account_id = ? AND topic_id = ?",
                (dst, account_id, src),
            )
            name_norm = name_key(src_name)
            holder = self._rows(
                "SELECT topic_id FROM topic_aliases WHERE account_id = ? AND alias_norm = ?",
                (account_id, name_norm),
            )
            if not holder:
                self._conn.execute(
                    "INSERT INTO topic_aliases (account_id, alias_norm, alias, topic_id)"
                    " VALUES (?, ?, ?, ?)",
                    (account_id, name_norm, src_name, dst),
                )
                aliases_added.append(src_name)
            elif holder[0]["topic_id"] != dst:
                owner = holder[0]["topic_id"]
                aliases_skipped.append({
                    "alias": src_name,
                    "reason": (
                        f"already an alias of {self._path(owner, by_id)!r} (id {owner!r})"
                    ),
                })

            children = self._conn.execute(
                "UPDATE topics SET parent_id = ?, updated_at = ?"
                " WHERE account_id = ? AND parent_id = ?",
                (dst, now, account_id, src),
            ).rowcount
            # Flatten chains: anything previously merged into src now points at dst.
            self._conn.execute(
                "UPDATE topics SET merged_into = ?, updated_at = ?"
                " WHERE account_id = ? AND merged_into = ?",
                (dst, now, account_id, src),
            )
            self._conn.execute(
                "UPDATE topics SET status = 'merged', merged_into = ?, updated_at = ?"
                " WHERE account_id = ? AND topic_id = ?",
                (dst, now, account_id, src),
            )
            self._conn.execute(
                "UPDATE topics SET updated_at = ? WHERE account_id = ? AND topic_id = ?",
                (now, account_id, dst),
            )

        return {
            "merged": src,
            "into": self._view(account_id, dst),
            "events_moved": moved,
            "events_collapsed": collapsed,
            "aliases_added": len(aliases_added),
            "aliases_added_names": aliases_added,
            "aliases_skipped": aliases_skipped,
            "children_reparented": children,
        }

    # ── Registry reads ───────────────────────────────────────────────

    def get_topic(self, account_id: str, topic: str) -> dict[str, Any]:
        return self._view(account_id, self.resolve(account_id, topic))

    def list_topics(
        self, account_id: str, include_inactive: bool = False,
        local_tz: tzinfo = timezone.utc,
    ) -> list[dict[str, Any]]:
        """Registry listing with per-topic event count and first/last occurrence."""
        by_id = self._topics(account_id)
        stats = {
            r["topic_id"]: r for r in self._rows(
                "SELECT topic_id, COUNT(*) AS n, MIN(occurred_at) AS first,"
                " MAX(occurred_at) AS last FROM timeline_events WHERE account_id = ?"
                " GROUP BY topic_id",
                (account_id,),
            )
        }
        aliases: dict[str, list[str]] = {}
        for a in self._aliases(account_id):
            aliases.setdefault(a["topic_id"], []).append(a["alias"])
        out = []
        for tid, row in by_id.items():
            if not include_inactive and row["status"] != "active":
                continue
            s = stats.get(tid)
            out.append({
                "id": tid,
                "name": row["name"],
                "path": self._path(tid, by_id),
                "parent_id": row["parent_id"],
                "aliases": aliases.get(tid, []),
                "status": row["status"],
                "merged_into": row["merged_into"],
                "description": row["description"],
                "wiki_path": row["wiki_path"],
                "event_count": s["n"] if s else 0,
                "first_occurred_at": _local_str(s["first"], local_tz) if s else None,
                "last_occurred_at": _local_str(s["last"], local_tz) if s else None,
            })
        out.sort(key=lambda t: (name_key(t["path"]), t["id"]))
        return out

    # ── Tagging ──────────────────────────────────────────────────────

    def tag_item(
        self,
        account_id: str,
        source: str,
        item_id: str,
        tags: list[dict[str, Any]],
        item_date: str | datetime,
        title: str,
        thread_id: str = "",
        participants: list[dict[str, Any]] | None = None,
        local_tz: tzinfo = timezone.utc,
    ) -> dict[str, Any]:
        """Index one item, REPLACING everything stored for ``(source, item_id)``.

        Everything is validated before anything is written; the delete and
        inserts run in one transaction. ``tags=[]`` records the item as
        seen with no events.
        """
        if source not in SOURCES:
            raise TopicError(f"source must be one of {list(SOURCES)} (got {source!r})")
        if not isinstance(item_id, str) or not item_id.strip():
            raise TopicError(f"item_id must be a non-empty string (got {item_id!r})")
        if not isinstance(title, str):
            raise TopicError(f"title must be a string (got {type(title).__name__})")
        if not isinstance(thread_id, str):
            raise TopicError(f"thread_id must be a string (got {type(thread_id).__name__})")
        item_dt = _utc_str(_parse_dt(item_date, local_tz, "item_date"))
        if not isinstance(tags, list):
            raise TopicError("tags must be an array")

        events: dict[tuple[str, str, str], tuple[float, str]] = {}
        for i, tag in enumerate(tags):
            where = f"tags[{i}]"
            if not isinstance(tag, dict):
                raise TopicError(f"{where} must be an object, got {tag!r}")
            unknown = set(tag) - _TAG_KEYS
            if unknown:
                raise TopicError(
                    f"{where} has unknown keys {sorted(unknown)}; allowed: {sorted(_TAG_KEYS)}"
                )
            if "topic" not in tag:
                raise TopicError(f"{where} is missing 'topic'")
            try:
                tid = self.resolve(account_id, tag["topic"])
            except TopicError as exc:
                raise TopicError(f"{where}: {exc}") from None
            if "salience" not in tag:
                raise TopicError(f"{where} is missing 'salience' (0.0–1.0)")
            sal = tag["salience"]
            if isinstance(sal, bool) or not isinstance(sal, (int, float)) \
                    or not math.isfinite(sal) or not 0.0 <= sal <= 1.0:
                raise TopicError(f"{where}: salience must be a number in [0.0, 1.0], got {sal!r}")
            etype = tag.get("event_type") or DEFAULT_EVENT_TYPE[source]
            if etype not in EVENT_TYPES:
                raise TopicError(
                    f"{where}: event_type must be one of {list(EVENT_TYPES)} (got {etype!r})"
                )
            summary = tag.get("summary", "")
            if summary is None:
                summary = ""
            if not isinstance(summary, str):
                raise TopicError(f"{where}: summary must be a string")
            occurred = (
                _utc_str(_parse_dt(tag["occurred_at"], local_tz, f"{where}.occurred_at"))
                if tag.get("occurred_at") is not None else item_dt
            )
            k = (tid, etype, occurred)
            if k in events:
                raise TopicError(
                    f"{where} duplicates an earlier tag: same topic {tid!r}, event_type "
                    f"{etype!r} and occurred_at {occurred} in one item."
                )
            events[k] = (float(sal), summary)

        parts: dict[tuple[str, str], str] = {}
        for i, p in enumerate(participants or []):
            where = f"participants[{i}]"
            if not isinstance(p, dict):
                raise TopicError(f"{where} must be an object, got {p!r}")
            unknown = set(p) - _PARTICIPANT_KEYS
            if unknown:
                raise TopicError(
                    f"{where} has unknown keys {sorted(unknown)}; "
                    f"allowed: {sorted(_PARTICIPANT_KEYS)}"
                )
            addr = p.get("address")
            if not isinstance(addr, str) or not addr.strip():
                raise TopicError(f"{where}: address must be a non-empty string")
            role = p.get("role")
            if role not in ROLES:
                raise TopicError(f"{where}: role must be one of {list(ROLES)} (got {role!r})")
            pname = p.get("name") or ""
            if not isinstance(pname, str):
                raise TopicError(f"{where}: name must be a string")
            k2 = (addr.strip().lower(), role)
            if not parts.get(k2):
                parts[k2] = pname.strip()

        now = self._now()
        key = (account_id, source, item_id)
        with self._conn:
            for table in ("timeline_events", "timeline_participants", "timeline_items"):
                self._conn.execute(
                    f"DELETE FROM {table} WHERE account_id = ? AND source = ? AND item_id = ?",
                    key,
                )
            self._conn.execute(
                "INSERT INTO timeline_items (account_id, source, item_id, thread_id,"
                " item_date, title, indexed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*key, thread_id, item_dt, title, now),
            )
            self._conn.executemany(
                "INSERT INTO timeline_events (account_id, source, item_id, topic_id,"
                " event_type, occurred_at, salience, summary, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(*key, t, e, o, s, sm, now) for (t, e, o), (s, sm) in events.items()],
            )
            self._conn.executemany(
                "INSERT INTO timeline_participants (account_id, source, item_id, address,"
                " role, name) VALUES (?, ?, ?, ?, ?, ?)",
                [(*key, a, r, n) for (a, r), n in parts.items()],
            )
        return {
            "source": source,
            "item_id": item_id,
            "item_date": _local_str(item_dt, local_tz),
            "events": len(events),
            "topics": sorted({t for t, _, _ in events}),
            "participants": len(parts),
        }

    # ── Timeline ─────────────────────────────────────────────────────

    def timeline(
        self,
        account_id: str,
        topic: str | None = None,
        start: str | datetime | None = None,
        end: str | datetime | None = None,
        min_salience: float = 0.0,
        event_types: list[str] | None = None,
        participant: str | None = None,
        include_descendants: bool = True,
        limit: int = 200,
        local_tz: tzinfo = timezone.utc,
    ) -> dict[str, Any]:
        """Events ordered by ``occurred_at`` ascending, with total + truncation.

        Without ``topic``: every active topic. With ``topic``: that topic
        (even if archived — it was asked for by name) plus, by default, its
        active descendants. Archived topics are otherwise excluded.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise TopicError(f"limit must be a positive integer (got {limit!r})")
        if isinstance(min_salience, bool) or not isinstance(min_salience, (int, float)) \
                or not 0.0 <= min_salience <= 1.0:
            raise TopicError(f"min_salience must be a number in [0.0, 1.0] (got {min_salience!r})")
        by_id = self._topics(account_id)
        requested: dict[str, Any] | None = None
        if topic is not None:
            tid = self.resolve(account_id, topic)
            ids = [tid]
            if include_descendants:
                ids += [d for d in self._descendants(tid, by_id)
                        if by_id[d]["status"] == "active"]
            requested = {"id": tid, "path": self._path(tid, by_id)}
        else:
            ids = [t for t, r in by_id.items() if r["status"] == "active"]

        where = [f"e.account_id = ? AND e.topic_id IN ({','.join('?' * len(ids))})"]
        params: list[Any] = [account_id, *ids]
        if start is not None:
            where.append("e.occurred_at >= ?")
            params.append(_utc_str(_parse_dt(start, local_tz, "start")))
        if end is not None:
            if isinstance(end, str) and _DATE_ONLY_RE.match(end.strip()):
                # A bare date means the whole of that local day, so the bound
                # is the next local midnight, exclusive. Without this,
                # end="2026-01-31" would silently drop that day's events.
                next_day = _parse_dt(end, local_tz, "end").astimezone(local_tz)
                next_day = (next_day + timedelta(days=1)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                where.append("e.occurred_at < ?")
                params.append(_utc_str(next_day))
            else:
                where.append("e.occurred_at <= ?")
                params.append(_utc_str(_parse_dt(end, local_tz, "end")))
        if min_salience:
            where.append("e.salience >= ?")
            params.append(float(min_salience))
        if event_types is not None:
            bad = [t for t in event_types if t not in EVENT_TYPES]
            if bad or not event_types:
                raise TopicError(
                    f"event_types must be a non-empty subset of {list(EVENT_TYPES)} "
                    f"(got {event_types!r})"
                )
            where.append(f"e.event_type IN ({','.join('?' * len(event_types))})")
            params.extend(event_types)
        if participant is not None:
            if not isinstance(participant, str) or not participant.strip():
                raise TopicError("participant must be a non-empty string")
            where.append(
                "EXISTS (SELECT 1 FROM timeline_participants p WHERE p.account_id = e.account_id"
                " AND p.source = e.source AND p.item_id = e.item_id AND"
                " (instr(courier_casefold(p.address), ?) > 0"
                " OR instr(courier_casefold(p.name), ?) > 0))"
            )
            needle = participant.strip().casefold()
            params.extend([needle, needle])

        result: dict[str, Any] = {"topic": requested}
        if not ids:
            return {**result, "events": [], "total": 0, "returned": 0,
                    "limit": limit, "truncated": False}
        clause = " AND ".join(where)
        total = self._rows(f"SELECT COUNT(*) AS n FROM timeline_events e WHERE {clause}",
                           params)[0]["n"]
        rows = self._rows(
            "SELECT e.*, i.thread_id AS thread_id, i.title AS title"
            " FROM timeline_events e LEFT JOIN timeline_items i"
            " ON i.account_id = e.account_id AND i.source = e.source"
            " AND i.item_id = e.item_id"
            f" WHERE {clause}"
            " ORDER BY e.occurred_at, e.source, e.item_id, e.topic_id, e.event_type"
            " LIMIT ?",
            [*params, limit],
        )
        events = [
            {
                "occurred_at": _local_str(r["occurred_at"], local_tz),
                "topic": {"id": r["topic_id"], "path": self._path(r["topic_id"], by_id)},
                "event_type": r["event_type"],
                "salience": r["salience"],
                "summary": r["summary"],
                "source": r["source"],
                "item_id": r["item_id"],
                "thread_id": r["thread_id"] or "",
                "title": r["title"] or "",
            }
            for r in rows
        ]
        return {**result, "events": events, "total": total, "returned": len(events),
                "limit": limit, "truncated": total > len(events)}
