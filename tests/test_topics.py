"""TopicIndex (Meridian phase 1) — registry, resolution, merge, tagging, timeline.

Pure unit tests on a temp SQLite db shared with StateStore. No network.
"""
from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest

from courier.state import StateStore
from courier.topics import TopicError, TopicIndex, slugify

A = "acct-a"
B = "acct-b"
CHI = ZoneInfo("America/Chicago")


@pytest.fixture
def store(tmp_path):
    s = StateStore(tmp_path / "courier.db")
    yield s
    s.close()


@pytest.fixture
def idx(store) -> TopicIndex:
    return TopicIndex(store.connection)


def _tag(idx, item_id, tags, source="calendar", date="2026-03-01T15:00:00Z",
         title="Item", participants=None, account=A, **kw):
    return idx.tag_item(account, source, item_id, tags, item_date=date, title=title,
                        participants=participants, **kw)


def _ids(result):
    return [(e["item_id"], e["topic"]["id"]) for e in result["events"]]


# ── Schema / sharing ────────────────────────────────────────────────


def test_tables_live_in_state_db_and_are_multi_account_keyed(store, idx):
    conn = store.connection
    for table in ("topics", "topic_aliases", "timeline_items",
                  "timeline_events", "timeline_participants"):
        pk = [r[1] for r in conn.execute(f"PRAGMA table_info({table})") if r[5]]
        assert pk[0] == "account_id", table
    # StateStore still works on the shared connection.
    store.set_watermark(A, "inbox", "2026-01-01T00:00:00Z")
    assert store.get_watermark(A, "inbox").last_seen_date == "2026-01-01T00:00:00Z"


def test_schema_init_is_idempotent(store, idx):
    idx.create_topic(A, "Northwind")
    again = TopicIndex(store.connection)
    assert [t["id"] for t in again.list_topics(A)] == ["northwind"]


# ── Creation ────────────────────────────────────────────────────────


def test_slugify():
    assert slugify("Northwind  Contract!") == "northwind-contract"
    assert slugify("Café Société") == "cafe-societe"
    assert slugify("日本") == ""


def test_create_derives_slug_and_stores_trimmed_name(idx):
    t = idx.create_topic(A, "  Northwind   Contract ")
    assert t["created"] is True
    assert t["id"] == "northwind-contract"
    assert t["name"] == "Northwind Contract"
    assert t["path"] == "Northwind Contract"
    assert t["status"] == "active"


def test_create_is_idempotent_on_normalized_sibling_name(idx):
    first = idx.create_topic(A, "Northwind", description="orig")
    again = idx.create_topic(A, "  NORTHWIND ", description="ignored", aliases=["G"])
    assert again["created"] is False
    assert again["id"] == first["id"]
    assert again["description"] == "orig"
    assert again["aliases"] == []


def test_create_idempotent_hit_with_conflicting_topic_id_errors(idx):
    idx.create_topic(A, "Northwind")
    with pytest.raises(TopicError, match="already exists here with id 'northwind'"):
        idx.create_topic(A, "northwind", topic_id="other")


def test_derived_slug_collision_asks_for_explicit_id(idx):
    idx.create_topic(A, "Contract", parent=idx.create_topic(A, "Northwind")["id"])
    idx.create_topic(A, "Acme")
    with pytest.raises(TopicError, match="Pass an explicit topic_id"):
        idx.create_topic(A, "Contract", parent="Acme")
    t = idx.create_topic(A, "Contract", parent="Acme", topic_id="acme-contract")
    assert t["id"] == "acme-contract" and t["path"] == "Acme/Contract"


def test_explicit_topic_id_validated_and_unique(idx):
    with pytest.raises(TopicError, match="lowercase slug"):
        idx.create_topic(A, "X", topic_id="Bad Id")
    idx.create_topic(A, "X", topic_id="x-1")
    with pytest.raises(TopicError, match="already exists"):
        idx.create_topic(A, "Y", topic_id="x-1")


def test_unsluggable_name_needs_explicit_id(idx):
    with pytest.raises(TopicError, match="explicit topic_id"):
        idx.create_topic(A, "日本")
    assert idx.create_topic(A, "日本", topic_id="japan")["name"] == "日本"


def test_name_validation(idx):
    with pytest.raises(TopicError, match="empty"):
        idx.create_topic(A, "   ")
    with pytest.raises(TopicError, match="path separator"):
        idx.create_topic(A, "A/B")


def test_same_name_allowed_under_different_parents(idx):
    idx.create_topic(A, "Northwind")
    idx.create_topic(A, "Acme")
    idx.create_topic(A, "Contract", parent="Northwind")
    t = idx.create_topic(A, "contract", parent="Acme", topic_id="acme-contract")
    assert t["created"] is True


def test_parent_must_resolve(idx):
    with pytest.raises(TopicError, match="No topic matches 'Nope'"):
        idx.create_topic(A, "Child", parent="Nope")


# ── Aliases ─────────────────────────────────────────────────────────


def test_aliases_unique_across_account(idx):
    idx.create_topic(A, "Northwind", aliases=["NWND", "northwind corp"])
    with pytest.raises(TopicError, match="already belongs to topic 'Northwind'"):
        idx.create_topic(A, "Other", aliases=["  nwnd "])
    # No partial write from the refused create.
    assert [t["id"] for t in idx.list_topics(A)] == ["northwind"]


def test_aliases_are_per_account(idx):
    idx.create_topic(A, "Northwind", aliases=["NWND"])
    idx.create_topic(B, "Other", aliases=["NWND"])
    assert idx.resolve(B, "nwnd") == "other"


def test_update_add_and_remove_aliases(idx):
    idx.create_topic(A, "Northwind", aliases=["NWND"])
    t = idx.update_topic(A, "Northwind", add_aliases=["G Corp"], remove_aliases=["nwnd"])
    assert t["aliases"] == ["G Corp"]
    assert set(t["updated_fields"]) == {"add_aliases", "remove_aliases"}
    with pytest.raises(TopicError, match="is not an alias of"):
        idx.update_topic(A, "Northwind", remove_aliases=["nope"])


def test_alias_with_slash_refused(idx):
    with pytest.raises(TopicError, match="path separator"):
        idx.create_topic(A, "X", aliases=["a/b"])


# ── Resolution ──────────────────────────────────────────────────────


@pytest.fixture
def tree(idx):
    idx.create_topic(A, "Northwind", aliases=["NWND"])
    idx.create_topic(A, "Contract", parent="Northwind", topic_id="northwind-contract")
    idx.create_topic(A, "Acme")
    idx.create_topic(A, "Contract", parent="Acme", topic_id="acme-contract")
    idx.create_topic(A, "Rollout", parent="Northwind")
    return idx


def test_resolve_by_id_name_alias_path(tree):
    assert tree.resolve(A, "northwind") == "northwind"
    assert tree.resolve(A, "  NORTHWIND ") == "northwind"
    assert tree.resolve(A, "nwnd") == "northwind"
    assert tree.resolve(A, "Northwind/Contract") == "northwind-contract"
    assert tree.resolve(A, "northwind /  contract") == "northwind-contract"
    assert tree.resolve(A, "Rollout") == "rollout"


def test_resolve_ambiguous_name_lists_paths(tree):
    with pytest.raises(TopicError) as exc:
        tree.resolve(A, "contract ")
    msg = str(exc.value)
    assert "ambiguous" in msg
    assert "Acme/Contract" in msg and "Northwind/Contract" in msg


def test_resolve_no_match_names_closest_and_never_creates(tree):
    with pytest.raises(TopicError) as exc:
        tree.resolve(A, "Northwinds")
    assert "Closest" in str(exc.value) and "Northwind" in str(exc.value)
    assert "never created implicitly" in str(exc.value)
    with pytest.raises(TopicError, match="No path matches"):
        tree.resolve(A, "Northwind/Nope")
    assert len(tree.list_topics(A)) == 5


def test_resolve_path_must_start_at_root(tree):
    tree.create_topic(A, "Clause 7", parent="Northwind/Contract")
    assert tree.resolve(A, "Northwind/Contract/Clause 7") == "clause-7"
    with pytest.raises(TopicError, match="No path matches"):
        tree.resolve(A, "Contract/Clause 7")


def test_resolve_follows_merge_chain(tree):
    tree.create_topic(A, "Northwind Old", aliases=["gold"])
    tree.create_topic(A, "Northwind Older")
    tree.merge(A, "Northwind Older", into="Northwind Old")
    tree.merge(A, "Northwind Old", into="Northwind")
    assert tree.resolve(A, "northwind-older") == "northwind"   # stale id, 2 hops
    assert tree.resolve(A, "northwind-old") == "northwind"
    assert tree.resolve(A, "Northwind Old") == "northwind"     # name → alias of survivor
    assert tree.resolve(A, "gold") == "northwind"            # source alias carried


def test_resolve_rejects_non_string(tree):
    with pytest.raises(TopicError, match="non-empty string"):
        tree.resolve(A, "")
    with pytest.raises(TopicError, match="non-empty string"):
        tree.resolve(A, None)


# ── Update ──────────────────────────────────────────────────────────


def test_update_rename_keeps_id(tree):
    t = tree.update_topic(A, "Rollout", name="Rollout 2026")
    assert t["id"] == "rollout" and t["path"] == "Northwind/Rollout 2026"


def test_update_sibling_name_clash_refused(tree):
    with pytest.raises(TopicError, match="already exists under that parent"):
        tree.update_topic(A, "Rollout", name="contract")


def test_update_move_and_move_to_root(tree):
    t = tree.update_topic(A, "Rollout", parent="Acme")
    assert t["path"] == "Acme/Rollout"
    t = tree.update_topic(A, "Rollout", parent="")
    assert t["path"] == "Rollout" and t["parent_id"] is None


def test_update_move_into_clash_refused(tree):
    with pytest.raises(TopicError, match="already exists under that parent"):
        tree.update_topic(A, "acme-contract", parent="Northwind")


def test_parent_cycles_rejected(tree):
    with pytest.raises(TopicError, match="own parent"):
        tree.update_topic(A, "Northwind", parent="northwind")
    tree.create_topic(A, "Clause", parent="Northwind/Contract")
    with pytest.raises(TopicError, match="cycle"):
        tree.update_topic(A, "Northwind", parent="clause")


def test_update_status_only_active_or_archived(tree):
    assert tree.update_topic(A, "Acme", status="archived")["status"] == "archived"
    assert tree.update_topic(A, "Acme", status="active")["status"] == "active"
    with pytest.raises(TopicError, match="only through topic_merge"):
        tree.update_topic(A, "Acme", status="merged")


def test_update_needs_a_field(tree):
    with pytest.raises(TopicError, match="at least one"):
        tree.update_topic(A, "Acme")


def test_update_description_and_wiki_path(tree):
    t = tree.update_topic(A, "Acme", description="Client", wiki_path="Clients/Acme.md")
    assert (t["description"], t["wiki_path"]) == ("Client", "Clients/Acme.md")


# ── Tagging ─────────────────────────────────────────────────────────


def test_tag_item_writes_item_events_participants(tree, store):
    out = _tag(tree, "ev1", [
        {"topic": "Northwind/Contract", "salience": 0.9, "summary": "Kickoff"},
        {"topic": "nwnd", "salience": 0.4, "event_type": "decision"},
    ], participants=[
        {"address": "Dana@Example.com", "role": "organizer", "name": "Dana Whitfield"},
        {"address": "me@example.com", "role": "attendee"},
    ], thread_id="t-1")
    assert out["events"] == 2 and out["participants"] == 2
    assert out["topics"] == ["northwind", "northwind-contract"]
    rows = store.connection.execute(
        "SELECT address FROM timeline_participants ORDER BY address").fetchall()
    assert [r[0] for r in rows] == ["dana@example.com", "me@example.com"]
    ev = {e["topic"]["id"]: e for e in tree.timeline(A)["events"]}
    assert ev["northwind-contract"]["event_type"] == "meeting"  # calendar default
    assert ev["northwind"]["event_type"] == "decision"
    assert ev["northwind-contract"]["thread_id"] == "t-1"
    assert ev["northwind-contract"]["summary"] == "Kickoff"


def test_retag_replaces_everything(tree, store):
    _tag(tree, "ev1", [{"topic": "Northwind", "salience": 0.9}],
         participants=[{"address": "a@x.com", "role": "attendee"}], title="Old")
    _tag(tree, "ev1", [{"topic": "Acme", "salience": 0.2}], title="New")
    tl = tree.timeline(A)
    assert _ids(tl) == [("ev1", "acme")]
    assert tl["events"][0]["title"] == "New"
    n = store.connection.execute("SELECT COUNT(*) FROM timeline_participants").fetchone()[0]
    assert n == 0


def test_empty_tags_records_item_without_events(tree, store):
    _tag(tree, "ev1", [{"topic": "Northwind", "salience": 0.9}])
    out = _tag(tree, "ev1", [])
    assert out["events"] == 0
    items = store.connection.execute("SELECT item_id FROM timeline_items").fetchall()
    assert [r[0] for r in items] == ["ev1"]
    assert tree.timeline(A)["total"] == 0


@pytest.mark.parametrize("sal", [-0.01, 1.01, "0.5", True, float("nan")])
def test_salience_bounds_and_type(tree, sal):
    with pytest.raises(TopicError, match="salience"):
        _tag(tree, "ev1", [{"topic": "Northwind", "salience": sal}])


@pytest.mark.parametrize("sal", [0, 0.0, 1, 1.0])
def test_salience_inclusive_bounds(tree, sal):
    assert _tag(tree, "ev1", [{"topic": "Northwind", "salience": sal}])["events"] == 1


@pytest.mark.parametrize("bad,match", [
    ({"source": "slack"}, "source must be one of"),
    ({"item_id": ""}, "item_id"),
    ({"date": "not a date"}, "unparseable"),
    ({"tags": [{"topic": "Nope", "salience": 0.5}]}, r"tags\[0\]: No topic matches"),
    ({"tags": [{"topic": "Northwind", "salience": 0.5, "event_type": "lunch"}]}, "event_type"),
    ({"tags": [{"topic": "Northwind"}]}, "missing 'salience'"),
    ({"tags": [{"salience": 0.5}]}, "missing 'topic'"),
    ({"tags": [{"topic": "Northwind", "salience": 0.5, "salence": 1}]}, "unknown keys"),
    ({"tags": [{"topic": "Northwind", "salience": 0.5, "occurred_at": "soon"}]}, "occurred_at"),
    ({"participants": [{"address": "a@x", "role": "bcc"}]}, "role must be one of"),
    ({"participants": [{"address": "", "role": "to"}]}, "address"),
])
def test_validation_errors_write_nothing(tree, store, bad, match):
    _tag(tree, "ev1", [{"topic": "Acme", "salience": 0.3}], title="Kept")
    kwargs = {"tags": [{"topic": "Northwind", "salience": 0.5}]}
    if "item_id" in bad:
        item_id = bad.pop("item_id")
    else:
        item_id = "ev1"
    kwargs.update(bad)
    with pytest.raises(TopicError, match=match):
        _tag(tree, item_id, **kwargs)
    # The previously stored version of ev1 is untouched.
    tl = tree.timeline(A)
    assert _ids(tl) == [("ev1", "acme")] and tl["events"][0]["title"] == "Kept"


def test_duplicate_tag_within_item_refused(tree):
    with pytest.raises(TopicError, match="duplicates an earlier tag"):
        _tag(tree, "ev1", [{"topic": "Northwind", "salience": 0.5},
                           {"topic": "nwnd", "salience": 0.7}])


def test_naive_dates_use_local_tz_offsets_honored(tree, store):
    _tag(tree, "ev1", [
        {"topic": "Northwind", "salience": 0.5},
        {"topic": "Northwind", "salience": 0.5, "event_type": "commitment",
         "occurred_at": "2026-04-01T09:00:00-04:00"},
    ], date="2026-03-01T10:00:00", local_tz=CHI)
    rows = store.connection.execute(
        "SELECT event_type, occurred_at FROM timeline_events ORDER BY occurred_at").fetchall()
    assert [tuple(r) for r in rows] == [
        ("meeting", "2026-03-01T16:00:00+00:00"),     # 10:00 CST → 16:00Z
        ("commitment", "2026-04-01T13:00:00+00:00"),  # offset honored
    ]
    item = store.connection.execute("SELECT item_date FROM timeline_items").fetchone()[0]
    assert item == "2026-03-01T16:00:00+00:00"


# ── Merge ───────────────────────────────────────────────────────────


def test_merge_moves_events_and_collapses_collisions(tree):
    tree.create_topic(A, "Northwind Legacy", aliases=["GL"])
    # ev1: both topics, same key → collision; legacy has higher salience + empty summary
    _tag(tree, "ev1", [
        {"topic": "Northwind", "salience": 0.3, "summary": "target summary"},
        {"topic": "Northwind Legacy", "salience": 0.8},
    ])
    # ev2: collision where target wins on salience but has empty summary
    _tag(tree, "ev2", [
        {"topic": "Northwind", "salience": 0.9},
        {"topic": "Northwind Legacy", "salience": 0.1, "summary": "legacy summary"},
    ])
    # ev3: only legacy → moved
    _tag(tree, "ev3", [{"topic": "Northwind Legacy", "salience": 0.5}])
    out = tree.merge(A, "Northwind Legacy", into="Northwind")
    assert out["events_moved"] == 1
    assert out["events_collapsed"] == 2
    assert out["aliases_added"] == 2
    assert sorted(out["aliases_added_names"]) == ["GL", "Northwind Legacy"]
    ev = {e["item_id"]: e for e in tree.timeline(A, topic="northwind",
                                                   include_descendants=False)["events"]}
    assert set(ev) == {"ev1", "ev2", "ev3"}
    assert (ev["ev1"]["salience"], ev["ev1"]["summary"]) == (0.8, "target summary")
    assert (ev["ev2"]["salience"], ev["ev2"]["summary"]) == (0.9, "legacy summary")
    legacy = [t for t in tree.list_topics(A, include_inactive=True)
              if t["id"] == "northwind-legacy"][0]
    assert legacy["status"] == "merged" and legacy["merged_into"] == "northwind"
    assert legacy["event_count"] == 0
    assert "northwind-legacy" not in [t["id"] for t in tree.list_topics(A)]


def test_merge_reparents_children(tree):
    tree.create_topic(A, "Northwind Legacy")
    tree.create_topic(A, "Pricing", parent="Northwind Legacy")
    out = tree.merge(A, "Northwind Legacy", into="Northwind")
    assert out["children_reparented"] == 1
    assert tree.resolve(A, "Northwind/Pricing") == "pricing"


def test_merge_child_name_clash_refused_atomically(tree):
    tree.create_topic(A, "Northwind Legacy")
    tree.create_topic(A, "Contract", parent="Northwind Legacy", topic_id="legacy-contract")
    with pytest.raises(TopicError, match="Merge or rename those children first"):
        tree.merge(A, "Northwind Legacy", into="Northwind")
    assert tree.get_topic(A, "northwind-legacy")["status"] == "active"


def test_merge_child_into_parent_allowed(tree):
    tree.create_topic(A, "Clause", parent="Northwind/Contract")
    _tag(tree, "ev1", [{"topic": "Northwind/Contract", "salience": 0.5}])
    out = tree.merge(A, "Northwind/Contract", into="Northwind")
    assert out["events_moved"] == 1
    assert tree.resolve(A, "Northwind/Clause") == "clause"


def test_merge_refusals(tree):
    with pytest.raises(TopicError, match="into itself"):
        tree.merge(A, "Northwind", into="nwnd")
    with pytest.raises(TopicError, match="own descendants"):
        tree.merge(A, "Northwind", into="Northwind/Contract")
    with pytest.raises(TopicError, match="No topic matches"):
        tree.merge(A, "Nope", into="Northwind")


def test_merge_source_name_already_alias_elsewhere_is_reported(tree):
    tree.create_topic(A, "Legacy")
    tree.update_topic(A, "Acme", add_aliases=["legacy"])  # alias held by Acme
    # 'legacy' now ambiguous by bare name; use ids.
    out = tree.merge(A, "legacy", into="northwind")
    assert out["aliases_skipped"] and out["aliases_skipped"][0]["alias"] == "Legacy"
    assert tree.resolve(A, "legacy") == "northwind"  # exact id wins, follows chain


def test_merge_is_one_transaction(tree, monkeypatch):
    tree.create_topic(A, "Northwind Legacy", aliases=["GL"])
    _tag(tree, "ev1", [{"topic": "Northwind Legacy", "salience": 0.5}])
    # Fail a write late in the merge (after events + aliases have moved).
    conn = tree._conn

    class FailLate:
        def __getattr__(self, n):
            return getattr(conn, n)

        def execute(self, sql, *a):
            if sql.startswith("UPDATE topics SET parent_id"):
                raise RuntimeError("disk full")
            return conn.execute(sql, *a)

        def __enter__(self):
            return conn.__enter__()

        def __exit__(self, *a):
            return conn.__exit__(*a)

    monkeypatch.setattr(tree, "_conn", FailLate())
    with pytest.raises(RuntimeError, match="disk full"):
        tree.merge(A, "Northwind Legacy", into="Northwind")
    monkeypatch.setattr(tree, "_conn", conn)
    # Rolled back: event still on legacy, alias still on legacy, still active.
    assert _ids(tree.timeline(A)) == [("ev1", "northwind-legacy")]
    assert tree.get_topic(A, "northwind-legacy")["aliases"] == ["GL"]
    assert tree.get_topic(A, "northwind-legacy")["status"] == "active"


# ── Timeline ────────────────────────────────────────────────────────


@pytest.fixture
def populated(tree):
    _tag(tree, "e1", [{"topic": "Northwind", "salience": 0.2}],
         date="2026-01-10T12:00:00Z", title="Jan",
         participants=[{"address": "dana@whitfield.com", "role": "organizer",
                        "name": "Dana Whitfield"}])
    _tag(tree, "e2", [{"topic": "Northwind/Contract", "salience": 0.8,
                       "event_type": "decision"}],
         date="2026-02-10T12:00:00Z", title="Feb",
         participants=[{"address": "bob@acme.com", "role": "attendee", "name": "Bob Ü"}])
    _tag(tree, "e3", [{"topic": "Rollout", "salience": 0.5, "event_type": "milestone"}],
         date="2026-03-10T12:00:00Z", title="Mar")
    _tag(tree, "e4", [{"topic": "Acme", "salience": 0.9}],
         date="2026-04-10T12:00:00Z", title="Apr", source="meeting")
    return tree


def test_timeline_all_ordered_ascending(populated):
    tl = populated.timeline(A)
    assert [e["item_id"] for e in tl["events"]] == ["e1", "e2", "e3", "e4"]
    assert tl["total"] == 4 and tl["truncated"] is False and tl["topic"] is None
    e2 = tl["events"][1]
    assert e2["topic"] == {"id": "northwind-contract", "path": "Northwind/Contract"}
    assert e2["title"] == "Feb" and e2["source"] == "calendar"


def test_timeline_local_time_output(populated):
    tl = populated.timeline(A, local_tz=CHI)
    assert tl["events"][0]["occurred_at"] == "2026-01-10T06:00:00-06:00"


def test_timeline_topic_with_and_without_descendants(populated):
    tl = populated.timeline(A, topic="Northwind")
    assert tl["topic"] == {"id": "northwind", "path": "Northwind"}
    assert [e["item_id"] for e in tl["events"]] == ["e1", "e2", "e3"]
    tl = populated.timeline(A, topic="Northwind", include_descendants=False)
    assert [e["item_id"] for e in tl["events"]] == ["e1"]


def test_timeline_range_inclusive_and_naive_is_local(populated):
    tl = populated.timeline(A, start="2026-02-10T12:00:00Z", end="2026-03-10T12:00:00Z")
    assert [e["item_id"] for e in tl["events"]] == ["e2", "e3"]
    # 06:00 Chicago == 12:00Z, so a naive local bound is inclusive of e1.
    tl = populated.timeline(A, end="2026-01-10T06:00:00", local_tz=CHI)
    assert [e["item_id"] for e in tl["events"]] == ["e1"]
    with pytest.raises(TopicError, match="start"):
        populated.timeline(A, start="whenever")


def test_timeline_date_only_end_covers_the_whole_local_day(populated):
    # e1 is 2026-01-10 06:00 Chicago. A bare end date must include that day
    # (a midnight-at-start reading would silently drop it).
    tl = populated.timeline(A, end="2026-01-10", local_tz=CHI)
    assert [e["item_id"] for e in tl["events"]] == ["e1"]
    tl = populated.timeline(A, end="2026-01-09", local_tz=CHI)
    assert tl["events"] == []
    # A bare start date still means that day's local midnight.
    tl = populated.timeline(A, start="2026-01-10", end="2026-01-10", local_tz=CHI)
    assert [e["item_id"] for e in tl["events"]] == ["e1"]


def test_timeline_min_salience_and_event_types(populated):
    assert [e["item_id"] for e in populated.timeline(A, min_salience=0.8)["events"]] \
        == ["e2", "e4"]
    tl = populated.timeline(A, event_types=["decision", "milestone"])
    assert [e["item_id"] for e in tl["events"]] == ["e2", "e3"]
    with pytest.raises(TopicError, match="event_types"):
        populated.timeline(A, event_types=["lunch"])
    with pytest.raises(TopicError, match="min_salience"):
        populated.timeline(A, min_salience=2)


def test_timeline_participant_matches_address_or_name(populated):
    assert [e["item_id"] for e in populated.timeline(A, participant="WHITFIELD")["events"]] \
        == ["e1"]
    assert [e["item_id"] for e in populated.timeline(A, participant="acme.com")["events"]] \
        == ["e2"]
    # Unicode casefold, not ASCII lower().
    assert [e["item_id"] for e in populated.timeline(A, participant="bob ü")["events"]] \
        == ["e2"]
    assert populated.timeline(A, participant="nobody")["total"] == 0


def test_timeline_archived_excluded_unless_requested(populated):
    populated.update_topic(A, "Rollout", status="archived")
    assert "e3" not in [e["item_id"] for e in populated.timeline(A)["events"]]
    assert "e3" not in [e["item_id"] for e in
                        populated.timeline(A, topic="Northwind")["events"]]
    assert [e["item_id"] for e in populated.timeline(A, topic="Rollout")["events"]] == ["e3"]


def test_timeline_limit_and_truncation(populated):
    tl = populated.timeline(A, limit=2)
    assert tl["total"] == 4 and tl["returned"] == 2 and tl["truncated"] is True
    assert [e["item_id"] for e in tl["events"]] == ["e1", "e2"]
    with pytest.raises(TopicError, match="limit"):
        populated.timeline(A, limit=0)


def test_timeline_unknown_topic_errors(populated):
    with pytest.raises(TopicError, match="No topic matches"):
        populated.timeline(A, topic="Nope")


# ── list_topics ─────────────────────────────────────────────────────


def test_list_topics_counts_and_bounds(populated):
    rows = {t["id"]: t for t in populated.list_topics(A, local_tz=CHI)}
    assert rows["northwind"]["event_count"] == 1
    assert rows["northwind"]["aliases"] == ["NWND"]
    assert rows["northwind"]["first_occurred_at"] == "2026-01-10T06:00:00-06:00"
    assert rows["northwind-contract"]["path"] == "Northwind/Contract"
    assert rows["acme-contract"]["event_count"] == 0
    assert rows["acme-contract"]["first_occurred_at"] is None


def test_list_topics_inactive_toggle(populated):
    populated.update_topic(A, "Acme", status="archived")
    assert "acme" not in {t["id"] for t in populated.list_topics(A)}
    assert "acme" in {t["id"] for t in populated.list_topics(A, include_inactive=True)}


# ── Multi-account isolation ─────────────────────────────────────────


def test_accounts_are_isolated(idx):
    idx.create_topic(A, "Northwind")
    idx.create_topic(B, "Northwind")  # same slug, other account: fine
    _tag(idx, "ev1", [{"topic": "Northwind", "salience": 0.5}], account=A)
    _tag(idx, "ev1", [], account=B)
    assert idx.timeline(A)["total"] == 1
    assert idx.timeline(B)["total"] == 0
    assert idx.list_topics(B)[0]["event_count"] == 0
    idx.create_topic(A, "Acme")
    with pytest.raises(TopicError, match="No topic matches"):
        idx.resolve(B, "Acme")
    idx.merge(A, "Acme", into="Northwind")
    assert idx.get_topic(B, "northwind")["aliases"] == []


# ── Shared normalization (one implementation for mailboxes and topics) ──


def test_mailbox_and_topic_names_share_one_normalizer():
    from courier import normalize
    from courier.jmap import JMAPClient

    for raw in ("  Acme   Corp ", "STRASSE", "Straße", "\tÉcole\n"):
        assert JMAPClient._mailbox_name_key(raw) == normalize.name_key(raw)
    assert normalize.name_key("Straße") == normalize.name_key("STRASSE")


def test_cal_to_utc_input_delegates_to_shared_rule(account):
    from datetime import datetime

    from courier import normalize
    from courier.cal import CalDAVClient

    cal = CalDAVClient(account)
    naive = datetime(2026, 3, 1, 10, 0)
    assert cal._to_utc_input(naive) == normalize.to_utc_input(naive, cal.local_tz)
    assert cal._to_utc_input(naive).hour == 16  # America/Chicago default, CST
