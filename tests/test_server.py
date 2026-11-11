"""Unit tests for src/courier/server.py helpers."""

from __future__ import annotations

from importlib.metadata import version

from courier.server import TOOLS, _ensure_list, _inbox_meta
from tests.conftest import make_email


def test_mcp_sdk_is_1x():
    """Unpinned mcp>=1.0 resolved to 2.x and crashed courier-mcp on import."""
    ver = version("mcp")
    major = int(ver.split(".")[0])
    assert major == 1, f"courier-mcp requires mcp 1.x (got {ver})"


def test_courier_server_registers_list_tools():
    """mcp 2.x dropped Server.list_tools — import is the canary."""
    import courier.server as server

    assert hasattr(server.app, "list_tools")
    assert any(t.name == "email_send" for t in TOOLS)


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


def test_inbox_meta_uses_raw_emails_not_filtered():
    """Saturation must reflect JMAP-level truncation, not post-filter count.

    `_inbox_meta` is called against the *raw* JMAP-returned list, not the
    post-unread_only-filter list. So a full page where most are read still
    correctly reports saturated=True.
    """
    raw = [
        make_email(id=f"m{i}", date=f"2026-04-{28 - i:02d}T10:00:00Z")
        for i in range(5)
    ]
    meta = _inbox_meta(raw, limit=5)
    # If we'd filtered (say to 1 unread) and passed the filtered list,
    # saturated would be False. The contract is: pass raw, not filtered.
    assert meta["saturated"] is True
    assert meta["returned"] == 5


def test_email_archive_tool_accepts_labels():
    """v0.5.5: email_archive must expose a `labels` array parameter."""
    from courier.server import TOOLS

    archive_tool = next(t for t in TOOLS if t.name == "email_archive")
    props = archive_tool.inputSchema["properties"]
    assert "labels" in props
    assert props["labels"]["type"] == "array"
    assert props["labels"]["items"] == {"type": "string"}
    # email_ids stays required, labels stays optional.
    assert archive_tool.inputSchema["required"] == ["email_ids"]
