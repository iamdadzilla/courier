"""Unit tests for src/courier/server.py helpers."""

from __future__ import annotations

from courier.server import _ensure_list, _inbox_meta
from tests.conftest import make_email


class TestEnsureList:
    def test_list_passthrough(self):
        assert _ensure_list(["a", "b"]) == ["a", "b"]

    def test_json_string_parsed(self):
        assert _ensure_list('["id1", "id2", "id3"]') == ["id1", "id2", "id3"]

    def test_bare_string_wrapped(self):
        assert _ensure_list("single-id") == ["single-id"]

    def test_empty_list(self):
        assert _ensure_list([]) == []

    def test_empty_json_array(self):
        assert _ensure_list("[]") == []

    def test_non_json_string(self):
        assert _ensure_list("not json at all") == ["not json at all"]

    def test_tuple_coerced(self):
        assert _ensure_list(("a", "b")) == ["a", "b"]


def test_inbox_meta_empty():
    meta = _inbox_meta([], limit=100)
    assert meta == {
        "returned": 0,
        "limit": 100,
        "saturated": False,
        "oldest_date": None,
    }


def test_inbox_meta_unsaturated():
    emails = [
        make_email(id="m1", date="2026-04-28T10:00:00Z"),
        make_email(id="m2", date="2026-04-27T10:00:00Z"),
    ]
    meta = _inbox_meta(emails, limit=100)
    assert meta == {
        "returned": 2,
        "limit": 100,
        "saturated": False,
        "oldest_date": "2026-04-27T10:00:00Z",
    }


def test_inbox_meta_saturated_at_limit():
    # Newest-first ordering; oldest is at index -1.
    emails = [
        make_email(id=f"m{i}", date=f"2026-04-{28 - i:02d}T10:00:00Z")
        for i in range(3)
    ]
    meta = _inbox_meta(emails, limit=3)
    assert meta["saturated"] is True
    assert meta["returned"] == 3
    assert meta["oldest_date"] == "2026-04-26T10:00:00Z"


def test_inbox_meta_default_limit_is_100():
    """Sanity: the new default is 100 (was 50 in v0.5.2)."""
    from courier.server import TOOLS

    inbox_tool = next(t for t in TOOLS if t.name == "email_inbox")
    assert inbox_tool.inputSchema["properties"]["limit"]["default"] == 100
