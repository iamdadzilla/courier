"""Tests for courier.jmap — date normalization, email parsing, summary."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from courier.jmap import Attachment, Contact, Draft, JMAPClient, JMAPSession
from tests.conftest import make_email

# ── _normalize_utcdate ──────────────────────────────────────────────────────


class TestNormalizeUtcdate:
    """The bug that broke sent-mail search: bare dates silently fail on Fastmail."""

    def test_bare_date_gets_time_suffix(self):
        assert JMAPClient._normalize_utcdate("2026-04-11") == "2026-04-11T00:00:00Z"

    def test_already_full_utc_unchanged(self):
        assert JMAPClient._normalize_utcdate("2026-04-11T00:00:00Z") == "2026-04-11T00:00:00Z"

    def test_datetime_without_z_gets_z(self):
        assert JMAPClient._normalize_utcdate("2026-04-11T14:30:00") == "2026-04-11T14:30:00Z"

    def test_datetime_with_positive_offset_rejected(self):
        """Non-UTC offsets are rejected — the caller must convert to UTC
        explicitly. Silently shifting the instant would be a fallback."""
        with pytest.raises(ValueError, match="must be UTC"):
            JMAPClient._normalize_utcdate("2026-04-11T14:30:00+05:00")

    def test_datetime_with_negative_offset_rejected(self):
        """Same rule for negative offsets."""
        with pytest.raises(ValueError, match="must be UTC"):
            JMAPClient._normalize_utcdate("2026-04-11T14:30:00-07:00")

    def test_datetime_with_z_unchanged(self):
        val = "2026-04-11T23:59:59Z"
        assert JMAPClient._normalize_utcdate(val) == val


# ── _parse_email ────────────────────────────────────────────────────────────


class TestParseEmail:
    """Verify JMAP raw dict → Email dataclass conversion."""

    SAMPLE_RAW = {
        "id": "msg-123",
        "threadId": "thread-456",
        "mailboxIds": {"inbox-id": True, "label-id": True},
        "from": [{"name": "Jim Perry", "email": "you@example.com"}],
        "to": [{"name": "Bob", "email": "bob@example.com"}],
        "cc": [{"email": "cc@example.com"}],
        "subject": "Test subject",
        "receivedAt": "2026-04-13T18:42:22Z",
        "preview": "Hey Bob...",
        "textBody": [{"partId": "1"}],
        "bodyValues": {"1": {"value": "Hey Bob, full body here."}},
        "keywords": {"$seen": True, "$flagged": True},
        "hasAttachment": True,
        "inReplyTo": "<prev-msg@example.com>",
        "references": ["<orig@example.com>", "<prev-msg@example.com>"],
        "size": 4500,
    }

    def _parse(self, raw=None):
        """Helper — instantiate a throwaway client just for _parse_email."""
        from courier.config import AccountConfig

        acct = AccountConfig(account_id="x", provider="fastmail", api_token="x")
        client = JMAPClient(acct)
        return client._parse_email(raw or self.SAMPLE_RAW)

    def test_basic_fields(self):
        e = self._parse()
        assert e.id == "msg-123"
        assert e.thread_id == "thread-456"
        assert e.from_address == "you@example.com"
        assert e.from_name == "Jim Perry"
        assert e.subject == "Test subject"

    def test_mailbox_ids_extracted(self):
        e = self._parse()
        assert set(e.mailbox_ids) == {"inbox-id", "label-id"}

    def test_to_and_cc(self):
        e = self._parse()
        assert e.to == ["bob@example.com"]
        assert e.cc == ["cc@example.com"]

    def test_body_text_assembled(self):
        e = self._parse()
        assert e.body_text == "Hey Bob, full body here."

    def test_keywords_parsed(self):
        e = self._parse()
        assert e.is_unread is False  # $seen = True → not unread
        assert e.is_flagged is True

    def test_unread_when_not_seen(self):
        raw = {**self.SAMPLE_RAW, "keywords": {}}
        e = self._parse(raw)
        assert e.is_unread is True

    def test_in_reply_to_and_references(self):
        e = self._parse()
        assert e.in_reply_to == "<prev-msg@example.com>"
        assert len(e.references) == 2

    def test_empty_from(self):
        raw = {**self.SAMPLE_RAW, "from": []}
        e = self._parse(raw)
        assert e.from_address == ""
        assert e.from_name == ""

    def test_none_to_and_cc(self):
        """JMAP can return null for to/cc fields."""
        raw = {**self.SAMPLE_RAW, "to": None, "cc": None}
        e = self._parse(raw)
        assert e.to == []
        assert e.cc == []


# ── Email.summary() ────────────────────────────────────────────────────────


class TestEmailSummary:
    def test_summary_truncates_body(self):
        e = make_email(body_text="x" * 1000)
        s = e.summary(max_body=100)
        assert len(s["body"]) == 103  # 100 chars + "..."
        assert s["body"].endswith("...")

    def test_summary_no_ellipsis_when_short(self):
        e = make_email(body_text="short")
        s = e.summary()
        assert s["body"] == "short"

    def test_summary_from_format(self):
        e = make_email(from_name="Alice", from_address="alice@example.com")
        s = e.summary()
        assert s["from"] == "Alice <alice@example.com>"

    def test_summary_from_no_name(self):
        e = make_email(from_name="", from_address="alice@example.com")
        s = e.summary()
        assert s["from"] == "alice@example.com"

    def test_summary_keys(self):
        s = make_email().summary()
        expected = {
            "id", "thread_id", "from", "to", "subject", "date", "body",
            "unread", "flagged", "has_attachment", "attachments",
        }
        assert set(s.keys()) == expected

    # v0.5.1: body omission + default-snippet size ────────────────────────

    def test_summary_include_body_false_omits_body_key(self):
        """body_mode=none on the MCP tool passes include_body=False here."""
        e = make_email(body_text="x" * 500)
        s = e.summary(include_body=False)
        assert "body" not in s
        # Other fields still present
        assert "subject" in s
        assert "from" in s

    def test_summary_default_max_body_is_snippet_size(self):
        """Default max_body should be a snippet (~200 chars), not 500.

        Incident 2026-04-22: 50 emails × 500-char bodies overflowed the
        inline-read budget. Shorter default keeps email_inbox a triage
        surface, not a full-read surface.
        """
        e = make_email(body_text="x" * 1000)
        s = e.summary()
        # Ellipsis adds 3; assert body length ≤ ~220 to catch the default
        assert len(s["body"]) <= 220, (
            f"summary default body too large: {len(s['body'])} chars. "
            "Default max_body should be ≤200 for snippet semantics."
        )

    def test_summary_include_body_false_ignores_max_body(self):
        """When body is omitted, max_body is irrelevant — no key emitted."""
        e = make_email(body_text="x" * 5000)
        s = e.summary(include_body=False, max_body=9999)
        assert "body" not in s


# ── Calendar invite MIME detection ─────────────────────────────────────────


class TestCalendarInviteDetection:
    """Test _has_calendar_part and has_calendar_invite field on parsed emails."""

    def test_has_calendar_part_simple(self):
        structure = {"type": "text/calendar"}
        assert JMAPClient._has_calendar_part(structure) is True

    def test_has_calendar_part_nested(self):
        """Calendar part nested inside multipart/mixed."""
        structure = {
            "type": "multipart/mixed",
            "subParts": [
                {"type": "text/plain"},
                {"type": "text/calendar"},
            ],
        }
        assert JMAPClient._has_calendar_part(structure) is True

    def test_has_calendar_part_deeply_nested(self):
        """Calendar part inside multipart/alternative inside multipart/mixed."""
        structure = {
            "type": "multipart/mixed",
            "subParts": [
                {
                    "type": "multipart/alternative",
                    "subParts": [
                        {"type": "text/plain"},
                        {"type": "text/html"},
                        {"type": "text/calendar"},
                    ],
                },
            ],
        }
        assert JMAPClient._has_calendar_part(structure) is True

    def test_no_calendar_part(self):
        structure = {
            "type": "multipart/mixed",
            "subParts": [
                {"type": "text/plain"},
                {"type": "text/html"},
            ],
        }
        assert JMAPClient._has_calendar_part(structure) is False

    def test_none_structure(self):
        assert JMAPClient._has_calendar_part(None) is False

    def test_empty_structure(self):
        assert JMAPClient._has_calendar_part({}) is False

    def test_parse_email_sets_calendar_flag(self):
        """Full _parse_email pipeline sets has_calendar_invite from bodyStructure."""
        from courier.config import AccountConfig
        acct = AccountConfig(account_id="x", provider="fastmail", api_token="x")
        client = JMAPClient(acct)

        raw = {
            "id": "cal-msg",
            "threadId": "t1",
            "mailboxIds": {"inbox": True},
            "from": [{"name": "Jeannie", "email": "jeannie@example.com"}],
            "to": [{"email": "you@example.com"}],
            "cc": [],
            "subject": "Catch up",
            "receivedAt": "2026-04-14T12:00:00Z",
            "preview": "Looking forward to chatting.",
            "textBody": [{"partId": "1"}],
            "bodyStructure": {
                "type": "multipart/mixed",
                "subParts": [
                    {"type": "text/plain", "partId": "1"},
                    {"type": "text/calendar", "partId": "2"},
                ],
            },
            "bodyValues": {"1": {"value": "Looking forward to chatting."}},
            "keywords": {},
            "hasAttachment": True,
            "inReplyTo": None,
            "references": [],
            "size": 3000,
        }
        email = client._parse_email(raw)
        assert email.has_calendar_invite is True

    def test_parse_email_no_calendar(self):
        """Normal email without calendar part has False flag."""
        from courier.config import AccountConfig
        acct = AccountConfig(account_id="x", provider="fastmail", api_token="x")
        client = JMAPClient(acct)

        raw = {
            "id": "normal-msg",
            "threadId": "t1",
            "mailboxIds": {"inbox": True},
            "from": [{"name": "Alice", "email": "alice@example.com"}],
            "to": [{"email": "you@example.com"}],
            "cc": [],
            "subject": "Hello",
            "receivedAt": "2026-04-14T12:00:00Z",
            "preview": "Just checking in.",
            "textBody": [{"partId": "1"}],
            "bodyStructure": {"type": "text/plain", "partId": "1"},
            "bodyValues": {"1": {"value": "Just checking in."}},
            "keywords": {},
            "hasAttachment": False,
            "inReplyTo": None,
            "references": [],
            "size": 1500,
        }
        email = client._parse_email(raw)
        assert email.has_calendar_invite is False


# ── Attachment extraction ────────────────────────────────────────────────────


class TestExtractAttachments:
    """Walk bodyStructure and collect Attachment objects."""

    def test_empty_structure_returns_empty(self):
        assert JMAPClient._extract_attachments(None) == []
        assert JMAPClient._extract_attachments({}) == []

    def test_plain_text_no_attachments(self):
        structure = {"type": "text", "subtype": "plain", "partId": "1", "blobId": "B1"}
        result = JMAPClient._extract_attachments(structure, {"1"})
        assert result == []

    def test_pdf_attachment_detected(self):
        structure = {
            "type": "multipart",
            "subtype": "mixed",
            "subParts": [
                {"type": "text", "subtype": "plain", "partId": "1", "blobId": "B1"},
                {
                    "type": "application", "subtype": "pdf",
                    "partId": "2", "blobId": "B2",
                    "name": "doc.pdf", "size": 12345,
                    "disposition": "attachment",
                },
            ],
        }
        result = JMAPClient._extract_attachments(structure, {"1"})
        assert len(result) == 1
        assert result[0].name == "doc.pdf"
        assert result[0].type == "application/pdf"
        assert result[0].blob_id == "B2"
        assert result[0].size == 12345
        assert result[0].disposition == "attachment"

    def test_inline_image_with_name_is_attachment(self):
        structure = {
            "type": "multipart", "subtype": "related",
            "subParts": [
                {"type": "text", "subtype": "html", "partId": "1", "blobId": "BH"},
                {
                    "type": "image", "subtype": "png",
                    "partId": "2", "blobId": "BI",
                    "name": "logo.png", "size": 500,
                    "disposition": "inline", "cid": "logo@example.com",
                },
            ],
        }
        result = JMAPClient._extract_attachments(structure, {"1"})
        assert len(result) == 1
        assert result[0].cid == "logo@example.com"
        assert result[0].disposition == "inline"

    def test_body_parts_excluded(self):
        """textBody / htmlBody parts must NOT appear as attachments."""
        structure = {
            "type": "multipart", "subtype": "alternative",
            "subParts": [
                {"type": "text", "subtype": "plain", "partId": "1", "blobId": "B1"},
                {"type": "text", "subtype": "html", "partId": "2", "blobId": "B2"},
            ],
        }
        result = JMAPClient._extract_attachments(structure, {"1", "2"})
        assert result == []

    def test_multiple_attachments(self):
        structure = {
            "type": "multipart", "subtype": "mixed",
            "subParts": [
                {"type": "text", "subtype": "plain", "partId": "1", "blobId": "B1"},
                {"type": "application", "subtype": "pdf",
                 "partId": "2", "blobId": "B2", "name": "a.pdf",
                 "disposition": "attachment", "size": 100},
                {"type": "image", "subtype": "jpeg",
                 "partId": "3", "blobId": "B3", "name": "b.jpg",
                 "disposition": "attachment", "size": 200},
            ],
        }
        result = JMAPClient._extract_attachments(structure, {"1"})
        assert len(result) == 2
        assert {a.name for a in result} == {"a.pdf", "b.jpg"}

    def test_calendar_invite_without_name_detected(self):
        """text/calendar parts in meeting invites often lack filename/disposition."""
        structure = {
            "type": "multipart", "subtype": "alternative",
            "subParts": [
                {"type": "text", "subtype": "plain", "partId": "1", "blobId": "BT"},
                {"type": "text", "subtype": "html", "partId": "2", "blobId": "BH"},
                {"type": "text", "subtype": "calendar", "partId": "3",
                 "blobId": "BC", "size": 2048},
            ],
        }
        result = JMAPClient._extract_attachments(structure, {"1", "2"})
        assert len(result) == 1
        assert result[0].type == "text/calendar"

    def test_leaf_without_blobid_skipped(self):
        structure = {
            "type": "multipart", "subtype": "mixed",
            "subParts": [
                {"type": "application", "subtype": "pdf", "name": "ghost.pdf"},
            ],
        }
        result = JMAPClient._extract_attachments(structure, set())
        assert result == []


class TestAttachmentSummary:
    def test_summary_dict_fields(self):
        a = Attachment(
            blob_id="B1", name="report.pdf",
            type="application/pdf", size=2048,
            part_id="2", disposition="attachment",
        )
        d = a.summary_dict()
        assert d == {
            "blob_id": "B1", "name": "report.pdf",
            "type": "application/pdf", "size": 2048,
            "disposition": "attachment",
        }


# ── Draft (closes #39) ──────────────────────────────────────────────────────


class TestDraftDataclass:
    """``Draft`` extends ``Email`` with three fields for stale-draft alerting."""

    def test_from_email_preserves_all_email_fields(self):
        e = make_email(
            id="msg-123",
            subject="Half-written",
            body_text="Hi Jim, just wanted to —",
            date="2026-05-20T14:00:00Z",
            from_address="you@example.com",
        )
        d = Draft.from_email(e)
        # Every Email field round-trips identically
        assert d.id == e.id
        assert d.subject == e.subject
        assert d.body_text == e.body_text
        assert d.from_address == e.from_address
        assert d.date == e.date
        assert d.mailbox_ids == e.mailbox_ids

    def test_from_email_seeds_created_at_from_received_at(self):
        """``date`` is JMAP ``receivedAt``; for drafts that's first-saved time."""
        e = make_email(date="2026-05-20T14:00:00Z")
        d = Draft.from_email(e)
        assert d.created_at == "2026-05-20T14:00:00Z"

    def test_from_email_seeds_last_modified_at_equal_to_created_at(self):
        """JMAP doesn't expose a per-Email modification timestamp;
        ``last_modified_at`` mirrors ``created_at`` until it does."""
        e = make_email(date="2026-05-20T14:00:00Z")
        d = Draft.from_email(e)
        assert d.last_modified_at == d.created_at

    def test_from_email_has_been_sent_always_false(self):
        """Drafts haven't been sent — that's tautological."""
        e = make_email()
        d = Draft.from_email(e)
        assert d.has_been_sent is False

    def test_summary_includes_draft_specific_fields(self):
        e = make_email(date="2026-05-20T14:00:00Z")
        d = Draft.from_email(e)
        s = d.summary()
        assert s["created_at"] == "2026-05-20T14:00:00Z"
        assert s["last_modified_at"] == "2026-05-20T14:00:00Z"
        assert s["has_been_sent"] is False

    def test_summary_still_includes_all_email_fields(self):
        """Draft.summary() must be a superset of Email.summary() keys —
        downstream tooling expecting Email shape shouldn't break."""
        d = Draft.from_email(make_email())
        email_keys = set(make_email().summary().keys())
        draft_keys = set(d.summary().keys())
        assert email_keys <= draft_keys  # subset
        # And exactly three new keys, nothing more
        assert draft_keys - email_keys == {"created_at", "last_modified_at", "has_been_sent"}

    def test_summary_body_mode_none_works(self):
        """body_mode=none on the MCP tool passes include_body=False — must
        propagate through the override."""
        d = Draft.from_email(make_email(body_text="x" * 500))
        s = d.summary(include_body=False)
        assert "body" not in s
        # Draft-specific fields still present
        assert "created_at" in s
        assert "has_been_sent" in s


# ── Contact (closes #40, Phase 1) ───────────────────────────────────────────


# A representative JMAP ContactCard response shaped per RFC 9610 + RFC 9553.
# Indexed objects (not arrays) for emails/phones/etc. — the RFC 9553 quirk
# our parser must handle.
_RFC9553_CARD = {
    "id": "card-001",
    "uid": "joe-bloggs-uid",
    "addressBookIds": {"ab-default": True},
    "kind": "individual",
    "created": "2026-01-15T10:00:00Z",
    "updated": "2026-05-20T09:00:00Z",
    "name": {
        "components": [
            {"kind": "given", "value": "Joe"},
            {"kind": "surname", "value": "Bloggs"},
        ],
        "isOrdered": True,
    },
    "emails": {
        "0": {"contexts": {"work": True}, "address": "joe@bloggs.co"},
        "1": {"contexts": {"private": True}, "address": "joe.bloggs@home.example"},
    },
    "phones": {
        "0": {"contexts": {"work": True}, "number": "+1-555-0100"},
    },
    "organizations": {
        "0": {"name": "Bloggs Industries"},
    },
    "titles": {
        "0": {"name": "VP of Sprockets"},
    },
    "addresses": {
        "0": {"full": "123 Main St, Springfield, IL 62701, USA"},
    },
    "onlineServices": {
        "0": {"service": "linkedin", "uri": "https://linkedin.com/in/joebloggs"},
    },
    "notes": {
        "0": {"note": "Met at the 2026 conference."},
    },
}


class TestContactFromJmap:
    """Parser must be tolerant — JSContact (RFC 9553) is mostly optional fields."""

    def test_parses_full_card(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        assert c.id == "card-001"
        assert c.uid == "joe-bloggs-uid"
        assert c.full_name == "Joe Bloggs"
        assert c.given == "Joe"
        assert c.surname == "Bloggs"
        assert c.kind == "individual"
        assert c.created == "2026-01-15T10:00:00Z"
        assert c.updated == "2026-05-20T09:00:00Z"

    def test_emails_extracted_with_context_labels(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        addrs = {e["address"] for e in c.emails}
        assert addrs == {"joe@bloggs.co", "joe.bloggs@home.example"}
        # Context becomes the label when no explicit label set
        labels = {e["address"]: e["label"] for e in c.emails}
        assert labels["joe@bloggs.co"] == "work"
        assert labels["joe.bloggs@home.example"] == "private"

    def test_phones_extracted_with_context_labels(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        assert c.phones == [{"number": "+1-555-0100", "label": "work"}]

    def test_organizations_flattened_to_names(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        assert c.organizations == ["Bloggs Industries"]

    def test_titles_extracted(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        assert c.titles == ["VP of Sprockets"]

    def test_addresses_use_full_when_present(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        assert c.addresses == ["123 Main St, Springfield, IL 62701, USA"]

    def test_online_services_preserved(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        assert c.online_services == [
            {"service": "linkedin", "uri": "https://linkedin.com/in/joebloggs"}
        ]

    def test_notes_concatenated(self):
        c = Contact.from_jmap(_RFC9553_CARD)
        assert c.notes == "Met at the 2026 conference."

    # ── Tolerance tests — partial cards must not crash ───────────────────

    def test_minimal_card_only_id(self):
        c = Contact.from_jmap({"id": "x"})
        assert c.id == "x"
        assert c.full_name == ""
        assert c.emails == []
        assert c.phones == []
        assert c.organizations == []

    def test_handles_missing_optional_subfields(self):
        """An email entry with no `address` is skipped, not raised."""
        c = Contact.from_jmap({
            "id": "y",
            "emails": {"0": {"contexts": {"work": True}}},  # no address
        })
        assert c.emails == []

    def test_address_with_components_fallback(self):
        """When no `full`, compose from components."""
        c = Contact.from_jmap({
            "id": "z",
            "addresses": {
                "0": {"components": [
                    {"kind": "street", "value": "123 Main"},
                    {"kind": "locality", "value": "Springfield"},
                ]},
            },
        })
        assert c.addresses == ["123 Main, Springfield"]

    def test_full_name_uses_explicit_full_field_when_provided(self):
        """JSContact name.full overrides component composition."""
        c = Contact.from_jmap({
            "id": "n",
            "name": {
                "full": "Dr. Joe Q. Bloggs Jr.",
                "components": [{"kind": "given", "value": "Joe"}],
            },
        })
        assert c.full_name == "Dr. Joe Q. Bloggs Jr."


class TestContactSummaryDict:
    """summary_dict() drops empty fields — context-window-efficient."""

    def test_drops_empty_fields(self):
        c = Contact(id="x", full_name="Joe")
        s = c.summary_dict()
        assert "emails" not in s
        assert "phones" not in s
        assert "organization" not in s
        assert s == {"id": "x", "name": "Joe"}

    def test_promotes_first_organization_and_title(self):
        c = Contact(
            id="x", full_name="Joe",
            organizations=["Bloggs Industries"],
            titles=["VP"],
        )
        s = c.summary_dict()
        assert s["organization"] == "Bloggs Industries"
        assert s["title"] == "VP"
        # No plural when only one
        assert "organizations" not in s
        assert "titles" not in s

    def test_keeps_plural_when_multiple(self):
        c = Contact(
            id="x", full_name="Joe",
            organizations=["Acme", "Globex"],
        )
        s = c.summary_dict()
        assert s["organization"] == "Acme"
        assert s["organizations"] == ["Acme", "Globex"]

    def test_falls_back_to_id_when_no_name(self):
        c = Contact(id="nameless-uid")
        s = c.summary_dict()
        assert s["name"] == "nameless-uid"


# ── lookup_contact / search_contacts ────────────────────────────────────────


def _client_with_contacts(account_id: str = "contacts-acct") -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client.session = JMAPSession(
        api_url="https://api.example/jmap",
        download_url="",
        upload_url="",
        account_id="mail-acct",
        contacts_account_id=account_id,
    )
    client.CONTACTS_CAPABILITY = JMAPClient.CONTACTS_CAPABILITY
    # Bind the unbound methods so they execute against our mock
    client._require_contacts_account = lambda: JMAPClient._require_contacts_account(client)
    return client


class TestLookupContact:
    async def test_returns_contact_when_found(self):
        client = _client_with_contacts()
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": ["card-001"]}, "0"],
            ["ContactCard/get", {"list": [_RFC9553_CARD]}, "1"],
        ])
        result = await JMAPClient.lookup_contact(client, "joe@bloggs.co")
        assert result is not None
        assert result.full_name == "Joe Bloggs"

    async def test_returns_none_when_unknown(self):
        """Unknown senders are NORMAL — must return None, not raise."""
        client = _client_with_contacts()
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": []}, "0"],
            ["ContactCard/get", {"list": []}, "1"],
        ])
        result = await JMAPClient.lookup_contact(client, "stranger@example.com")
        assert result is None

    async def test_query_uses_email_filter(self):
        """Filter must be {email: address}, not {text: address} — the email
        filter is exact-address matching per RFC 9610."""
        client = _client_with_contacts()
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": []}, "0"],
            ["ContactCard/get", {"list": []}, "1"],
        ])
        await JMAPClient.lookup_contact(client, "joe@bloggs.co")
        call_args = client._call.await_args
        method_calls = call_args.args[0]
        query_call = method_calls[0]
        assert query_call[0] == "ContactCard/query"
        assert query_call[1]["filter"] == {"email": "joe@bloggs.co"}
        # Capability must be requested
        assert call_args.kwargs.get("extra_using") == [JMAPClient.CONTACTS_CAPABILITY]

    async def test_uses_contacts_account_id(self):
        """The accountId on JMAP calls must be the contacts one, not mail."""
        client = _client_with_contacts(account_id="my-contacts-account-id")
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": []}, "0"],
            ["ContactCard/get", {"list": []}, "1"],
        ])
        await JMAPClient.lookup_contact(client, "x@y.com")
        method_calls = client._call.await_args.args[0]
        assert method_calls[0][1]["accountId"] == "my-contacts-account-id"
        assert method_calls[1][1]["accountId"] == "my-contacts-account-id"

    async def test_raises_when_contacts_not_advertised(self):
        """Fail fast and loud per project policy — no silent fallbacks."""
        client = _client_with_contacts(account_id=None)
        client._call = AsyncMock()
        with pytest.raises(RuntimeError, match="does not advertise"):
            await JMAPClient.lookup_contact(client, "x@y.com")
        client._call.assert_not_awaited()


class TestSearchContacts:
    async def test_returns_list_of_contacts(self):
        client = _client_with_contacts()
        other_card = {**_RFC9553_CARD, "id": "card-002", "uid": "u2"}
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": ["card-001", "card-002"]}, "0"],
            ["ContactCard/get", {"list": [_RFC9553_CARD, other_card]}, "1"],
        ])
        results = await JMAPClient.search_contacts(client, "bloggs")
        assert len(results) == 2
        assert all(isinstance(c, Contact) for c in results)

    async def test_empty_returns_empty_list(self):
        client = _client_with_contacts()
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": []}, "0"],
            ["ContactCard/get", {"list": []}, "1"],
        ])
        assert await JMAPClient.search_contacts(client, "nobody") == []

    async def test_uses_text_filter(self):
        """search uses text filter (matches across all fields), unlike
        lookup which uses email exact-match."""
        client = _client_with_contacts()
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": []}, "0"],
            ["ContactCard/get", {"list": []}, "1"],
        ])
        await JMAPClient.search_contacts(client, "acme")
        query_call = client._call.await_args.args[0][0]
        assert query_call[1]["filter"] == {"text": "acme"}

    async def test_limit_is_passed(self):
        client = _client_with_contacts()
        client._call = AsyncMock(return_value=[
            ["ContactCard/query", {"ids": []}, "0"],
            ["ContactCard/get", {"list": []}, "1"],
        ])
        await JMAPClient.search_contacts(client, "x", limit=5)
        assert client._call.await_args.args[0][0][1]["limit"] == 5


# ── connect() — capability discovery ────────────────────────────────────────


class TestConnectDiscoversContactsAccount:
    async def test_populates_contacts_account_id_from_primary_accounts(self):
        """Fastmail's primaryAccounts maps capability URIs → account IDs.
        connect() must pluck the contacts one out so lookup_contact works."""
        import httpx

        fake_session_doc = {
            "apiUrl": "https://api.example/jmap",
            "downloadUrl": "https://api.example/download",
            "uploadUrl": "https://api.example/upload",
            "primaryAccounts": {
                "urn:ietf:params:jmap:mail": "mail-acct",
                "urn:ietf:params:jmap:contacts": "contacts-acct",
            },
            "accounts": {"mail-acct": {}, "contacts-acct": {}},
            "capabilities": {},
        }
        mock_resp = MagicMock()
        mock_resp.json.return_value = fake_session_doc
        mock_resp.raise_for_status.return_value = None

        client = JMAPClient.__new__(JMAPClient)
        client.account = MagicMock(jmap_url="https://api.example/jmap-session")
        client._client = MagicMock(spec=httpx.AsyncClient)
        client._client.get = AsyncMock(return_value=mock_resp)
        client.session = None

        session = await client.connect()
        assert session.account_id == "mail-acct"
        assert session.contacts_account_id == "contacts-acct"

    async def test_contacts_account_id_is_none_when_capability_missing(self):
        """If the account doesn't advertise contacts, the field is None and
        _require_contacts_account will raise at call time."""
        import httpx

        fake_session_doc = {
            "apiUrl": "https://api.example/jmap",
            "downloadUrl": "https://api.example/download",
            "uploadUrl": "https://api.example/upload",
            "primaryAccounts": {"urn:ietf:params:jmap:mail": "mail-acct"},
            "accounts": {"mail-acct": {}},
            "capabilities": {},
        }
        mock_resp = MagicMock()
        mock_resp.json.return_value = fake_session_doc
        mock_resp.raise_for_status.return_value = None

        client = JMAPClient.__new__(JMAPClient)
        client.account = MagicMock(jmap_url="https://api.example/jmap-session")
        client._client = MagicMock(spec=httpx.AsyncClient)
        client._client.get = AsyncMock(return_value=mock_resp)
        client.session = None

        session = await client.connect()
        assert session.contacts_account_id is None


class TestSessionFromResource:
    """JMAPSession.from_session_resource parses the JMAP session document."""

    def _resource(self, **overrides):
        data = {
            "apiUrl": "https://api.example.com/jmap/api/",
            "downloadUrl": "https://api.example.com/jmap/download/",
            "uploadUrl": "https://api.example.com/jmap/upload/",
            "eventSourceUrl": (
                "https://api.example.com/jmap/event/"
                "?types={types}&closeafter={closeafter}&ping={ping}"
            ),
            "primaryAccounts": {
                "urn:ietf:params:jmap:mail": "acct-1",
                "urn:ietf:params:jmap:contacts": "acct-1",
            },
            "accounts": {"acct-1": {}},
            "capabilities": {},
        }
        data.update(overrides)
        return data

    def test_parses_event_source_url(self):
        s = JMAPSession.from_session_resource(self._resource())
        assert s.event_source_url == (
            "https://api.example.com/jmap/event/"
            "?types={types}&closeafter={closeafter}&ping={ping}"
        )
        assert s.account_id == "acct-1"
        assert s.contacts_account_id == "acct-1"

    def test_event_source_url_absent_is_none(self):
        res = self._resource()
        del res["eventSourceUrl"]
        s = JMAPSession.from_session_resource(res)
        assert s.event_source_url is None


# ── get_emails (Meridian topic_tag batch fetch) ─────────────────────────────


class TestGetEmails:
    def _client(self, account, response):
        client = JMAPClient(account)
        client.session = MagicMock(account_id="acct")
        client.calls = []

        async def _call(method_calls, extra_using=None):
            client.calls.append(method_calls)
            return [response]

        client._call = _call
        return client

    async def test_one_email_get_for_all_ids_and_reports_missing(self, account):
        client = self._client(account, ["Email/get", {"list": [
            {"id": "m1", "threadId": "t1", "subject": "Hi", "receivedAt": "2026-03-01T00:00:00Z",
             "from": [{"email": "a@x.com", "name": "A"}], "to": [{"email": "b@y.com"}]},
        ], "notFound": ["m2"]}, "0"])
        emails, missing = await client.get_emails(["m1", "m2"])
        assert len(client.calls) == 1 and len(client.calls[0]) == 1
        method, args, _ = client.calls[0][0]
        assert method == "Email/get" and args["ids"] == ["m1", "m2"]
        assert "bodyValues" not in args["properties"]
        assert [e.id for e in emails] == ["m1"] and emails[0].thread_id == "t1"
        assert emails[0].from_name == "A" and emails[0].to == ["b@y.com"]
        assert missing == ["m2"]

    async def test_method_error_raises(self, account):
        client = self._client(account, ["error", {"type": "requestTooLarge"}, "0"])
        with pytest.raises(RuntimeError, match="requestTooLarge"):
            await client.get_emails(["m1"])

    async def test_empty_ids_makes_no_call(self, account):
        client = self._client(account, ["Email/get", {"list": []}, "0"])
        assert await client.get_emails([]) == ([], [])
        assert client.calls == []
