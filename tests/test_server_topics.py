"""Server surface for the Meridian topic tools (topic_list / _create / _update /
_merge / _tag / _timeline). Drives the real ``call_tool`` dispatcher against a
temp courier.db; JMAP is mocked. No network.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

import courier.server as server
from courier.config import AccountConfig, CourierConfig
from courier.trust import TOOL_MIN_TIER, tools_visible_at
from tests.conftest import make_email

TOPIC_TOOLS = (
    "topic_list", "topic_create", "topic_update",
    "topic_merge", "topic_tag", "topic_timeline",
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Fresh config/db singletons + a mocked JMAP client."""
    cfg = CourierConfig(
        accounts={"acct": AccountConfig(
            account_id="acct", provider="fastmail", api_token="t",
            timezone="America/Chicago",
        )},
        db_path=tmp_path / "courier.db",
        default_account="acct",
        trust_level="file",
    )
    monkeypatch.setattr(server, "_config", cfg)
    monkeypatch.setattr(server, "_state", None)
    monkeypatch.setattr(server, "_topics", None)
    jmap = MagicMock()
    jmap.get_emails = AsyncMock(return_value=([], []))

    async def fake_get_jmap():
        return jmap

    monkeypatch.setattr(server, "_get_jmap", fake_get_jmap)
    yield cfg, jmap
    if server._state is not None:
        server._state.close()


async def call(name, args=None):
    out = await server.call_tool(name, args or {})
    return json.loads(out[0].text)


# ── Registration / trust ────────────────────────────────────────────


def test_topic_tools_registered_and_tiered():
    names = {t.name for t in server.TOOLS}
    assert set(TOPIC_TOOLS) <= names
    assert TOOL_MIN_TIER["topic_list"] == "read"
    assert TOOL_MIN_TIER["topic_timeline"] == "read"
    for t in ("topic_create", "topic_update", "topic_merge", "topic_tag"):
        assert TOOL_MIN_TIER[t] == "file"
    read = {t.name for t in tools_visible_at(server.TOOLS, "read")}
    assert {"topic_list", "topic_timeline"} <= read
    assert not {"topic_create", "topic_update", "topic_merge", "topic_tag"} & read
    file_ = {t.name for t in tools_visible_at(server.TOOLS, "file")}
    assert set(TOPIC_TOOLS) <= file_


def test_instructions_mention_topic_tools():
    for n in ("topic_tag", "topic_timeline", "topic_create"):
        assert n in server.app.instructions


@pytest.mark.parametrize("tool,args", [
    ("topic_create", {"name": "X"}),
    ("topic_update", {"topic": "X", "name": "Y"}),
    ("topic_merge", {"source": "X", "into": "Y"}),
    ("topic_tag", {"items": []}),
])
async def test_write_tools_denied_at_read(env, monkeypatch, tool, args):
    cfg, jmap = env
    cfg.trust_level = "read"
    payload = await call(tool, args)
    assert payload["trust_denied"] is True and "file" in payload["error"]
    assert not jmap.mock_calls
    # Nothing was created.
    assert await call("topic_list") == []


# ── Dispatch ────────────────────────────────────────────────────────


async def test_create_list_update_merge_dispatch(env):
    out = await call("topic_create", {
        "name": "Northwind", "aliases": '["NWND"]', "description": "Client",
        "wiki_path": "Clients/Northwind.md",
    })
    assert out["created"] is True and out["aliases"] == ["NWND"]
    out = await call("topic_create", {"name": " northwind "})
    assert out["created"] is False and out["id"] == "northwind"
    await call("topic_create", {"name": "Contract", "parent": "nwnd"})
    await call("topic_create", {"name": "Legacy"})

    listed = await call("topic_list")
    assert [t["path"] for t in listed] == ["Legacy", "Northwind", "Northwind/Contract"]
    assert listed[1]["wiki_path"] == "Clients/Northwind.md"

    out = await call("topic_update", {"topic": "Northwind/Contract", "parent": ""})
    assert out["path"] == "Contract" and out["updated_fields"] == ["parent_id"]
    out = await call("topic_update", {"topic": "Contract", "parent": "Northwind",
                                      "add_aliases": ["MSA"], "status": "archived"})
    assert out["path"] == "Northwind/Contract" and out["status"] == "archived"

    out = await call("topic_merge", {"source": "Legacy", "into": "northwind"})
    assert out["merged"] == "legacy" and out["aliases_added"] == 1
    assert [t["id"] for t in await call("topic_list")] == ["northwind"]
    inactive = await call("topic_list", {"include_inactive": True})
    assert {t["id"]: t["status"] for t in inactive} == {
        "northwind": "active", "contract": "archived", "legacy": "merged",
    }


async def test_errors_come_back_loud(env):
    out = await call("topic_update", {"topic": "Nope", "name": "x"})
    assert "No topic matches 'Nope'" in out["error"] and out["tool"] == "topic_update"
    out = await call("topic_timeline", {"topic": "Nope"})
    assert "No topic matches" in out["error"]


# ── topic_tag ───────────────────────────────────────────────────────


async def test_tag_email_autofetch_single_batch_call(env):
    _, jmap = env
    await call("topic_create", {"name": "Northwind"})
    jmap.get_emails.return_value = ([
        make_email(id="m1", thread_id="th1", subject="Kickoff", date="2026-03-02T15:00:00Z",
                   from_address="dana@x.com", from_name="Dana", to=["me@y.com"],
                   cc=["c@z.com"]),
        make_email(id="m2", thread_id="th2", subject="Follow-up",
                   date="2026-03-03T15:00:00Z"),
    ], ["missing"])
    out = await call("topic_tag", {"items": [
        {"source": "email", "item_id": "m1",
         "tags": [{"topic": "Northwind", "salience": 0.9, "summary": "kickoff"}]},
        {"source": "email", "item_id": "m2", "tags": []},
        {"source": "email", "item_id": "missing",
         "tags": [{"topic": "Northwind", "salience": 0.5}]},
    ]})
    jmap.get_emails.assert_awaited_once_with(["m1", "m2", "missing"])
    assert (out["succeeded"], out["failed"]) == (2, 1)
    r = {x["item_id"]: x for x in out["results"]}
    assert r["m1"]["ok"] and r["m1"]["participants"] == 3
    assert r["m1"]["item_date"] == "2026-03-02T09:00:00-06:00"
    assert r["m2"]["ok"] and r["m2"]["events"] == 0
    assert not r["missing"]["ok"] and "not found" in r["missing"]["error"]

    tl = await call("topic_timeline", {"participant": "dana"})
    assert tl["total"] == 1
    ev = tl["events"][0]
    assert (ev["title"], ev["thread_id"], ev["event_type"]) == ("Kickoff", "th1", "email")
    assert ev["occurred_at"] == "2026-03-02T09:00:00-06:00"


async def test_tag_items_json_string_coerced(env):
    await call("topic_create", {"name": "Northwind"})
    items = json.dumps([{
        "source": "meeting", "item_id": "g1", "item_date": "2026-03-04T10:00:00",
        "title": "Sync", "tags": [{"topic": "Northwind", "salience": 0.6}],
        "participants": [{"address": "Dana@X.com", "role": "attendee", "name": "Dana"}],
    }])
    out = await call("topic_tag", {"items": items})
    assert out["succeeded"] == 1
    # Naive item_date → account timezone (Chicago, UTC-6 in March before DST).
    assert out["results"][0]["item_date"] == "2026-03-04T10:00:00-06:00"


async def test_tag_per_item_failures_reported_and_isolated(env):
    _, jmap = env
    await call("topic_create", {"name": "Northwind"})
    out = await call("topic_tag", {"items": [
        {"source": "calendar", "item_id": "ok1", "item_date": "2026-03-01T10:00:00Z",
         "title": "Good", "tags": [{"topic": "Northwind", "salience": 0.5}]},
        {"source": "calendar", "item_id": "bad-topic", "item_date": "2026-03-01T10:00:00Z",
         "title": "x", "tags": [{"topic": "Nope", "salience": 0.5}]},
        {"source": "calendar", "item_id": "bad-sal", "item_date": "2026-03-01T10:00:00Z",
         "title": "x", "tags": [{"topic": "Northwind", "salience": 3}]},
        {"source": "calendar", "item_id": "no-date", "title": "x", "tags": []},
        {"source": "slack", "item_id": "s1", "tags": []},
        {"source": "email", "item_id": "m1", "title": "nope", "tags": []},
        {"source": "meeting", "item_id": "dup", "item_date": "2026-03-01", "title": "a",
         "tags": []},
        {"source": "meeting", "item_id": "dup", "item_date": "2026-03-01", "title": "b",
         "tags": []},
        "not-an-object",
        {"source": "calendar", "item_id": "no-tags", "item_date": "2026-03-01",
         "title": "x"},
    ]})
    assert (out["succeeded"], out["failed"]) == (1, 9)
    by_index = {r["index"]: r for r in out["results"]}
    assert len(by_index) == 10
    assert by_index[0]["ok"]
    assert "No topic matches 'Nope'" in by_index[1]["error"]
    assert "salience" in by_index[2]["error"]
    assert "item_date" in by_index[3]["error"]
    assert "source must be one of" in by_index[4]["error"]
    assert "must not be passed for source='email'" in by_index[5]["error"]
    assert "appears 2 times" in by_index[6]["error"]
    assert "appears 2 times" in by_index[7]["error"]
    assert "must be an object" in by_index[8]["error"]
    assert "missing 'tags'" in by_index[9]["error"]
    # Only the good item was written; no email fetch was needed.
    jmap.get_emails.assert_not_awaited()
    tl = await call("topic_timeline")
    assert [e["item_id"] for e in tl["events"]] == ["ok1"]


async def test_tag_email_fetch_failure_fails_only_email_items(env):
    _, jmap = env
    await call("topic_create", {"name": "Northwind"})
    jmap.get_emails.side_effect = RuntimeError("503 from JMAP")
    out = await call("topic_tag", {"items": [
        {"source": "email", "item_id": "m1", "tags": []},
        {"source": "meeting", "item_id": "g1", "item_date": "2026-03-01T10:00:00Z",
         "title": "Sync", "tags": [{"topic": "Northwind", "salience": 0.5}]},
    ]})
    r = {x["item_id"]: x for x in out["results"]}
    assert not r["m1"]["ok"] and "503 from JMAP" in r["m1"]["error"]
    assert r["g1"]["ok"]


async def test_retag_via_tool_replaces(env):
    await call("topic_create", {"name": "Northwind"})
    await call("topic_create", {"name": "Acme"})
    base = {"source": "calendar", "item_id": "ev", "item_date": "2026-03-01T10:00:00Z",
            "title": "T"}
    await call("topic_tag", {"items": [{**base, "tags": [{"topic": "Northwind",
                                                           "salience": 0.5}]}]})
    await call("topic_tag", {"items": [{**base, "tags": [{"topic": "Acme",
                                                           "salience": 0.5}]}]})
    tl = await call("topic_timeline")
    assert [e["topic"]["id"] for e in tl["events"]] == ["acme"]


# ── topic_timeline ──────────────────────────────────────────────────


async def test_timeline_dispatch_filters_and_truncation(env):
    await call("topic_create", {"name": "Northwind"})
    await call("topic_create", {"name": "Contract", "parent": "Northwind"})
    items = [
        {"source": "calendar", "item_id": f"e{i}", "item_date": f"2026-03-0{i}T16:00:00Z",
         "title": f"E{i}", "tags": [{"topic": topic, "salience": sal, "event_type": et}]}
        for i, topic, sal, et in [
            (1, "Northwind", 0.2, "meeting"),
            (2, "Northwind/Contract", 0.9, "decision"),
            (3, "Northwind/Contract", 0.5, "commitment"),
        ]
    ]
    assert (await call("topic_tag", {"items": items}))["succeeded"] == 3

    tl = await call("topic_timeline", {"topic": "Northwind", "limit": 2})
    assert tl["total"] == 3 and tl["truncated"] is True
    assert [e["item_id"] for e in tl["events"]] == ["e1", "e2"]
    tl = await call("topic_timeline", {"topic": "Northwind", "include_descendants": False})
    assert [e["item_id"] for e in tl["events"]] == ["e1"]
    tl = await call("topic_timeline", {"event_types": '["decision", "commitment"]',
                                       "min_salience": 0.6})
    assert [e["item_id"] for e in tl["events"]] == ["e2"]
    # Naive bounds are local (Chicago): 2026-03-02 10:00 local == 16:00Z.
    tl = await call("topic_timeline", {"start": "2026-03-02T10:00:00",
                                       "end": "2026-03-02T10:00:00"})
    assert [e["item_id"] for e in tl["events"]] == ["e2"]
    assert tl["events"][0]["occurred_at"] == "2026-03-02T10:00:00-06:00"
