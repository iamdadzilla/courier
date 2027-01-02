"""Offline checks for JSContact email labels and MCP contact input."""

import json
from copy import deepcopy
from unittest.mock import AsyncMock, Mock, patch

import pytest
from jsonschema import ValidationError, validate

from courier.jmap import Contact, JMAPClient
from courier.server import TOOLS, call_tool


def contacts_client():
    client = Mock(spec=JMAPClient)
    client.CONTACTS_CAPABILITY = JMAPClient.CONTACTS_CAPABILITY
    client._require_contacts_account.return_value = "contacts-acct"
    client._split_name = JMAPClient._split_name
    client._default_addressbook_id = AsyncMock(return_value="ab-default")
    client._get_card_raw = AsyncMock()
    return client


async def test_created_email_labels_round_trip_in_lookup_and_search():
    client = contacts_client()
    stored = {}

    async def respond(calls, *, extra_using):
        assert extra_using == [JMAPClient.CONTACTS_CAPABILITY]
        if calls[0][0] == "ContactCard/set":
            stored.update(deepcopy(calls[0][1]["create"]["new"]))
            stored["id"] = "card-1"
            return [["ContactCard/set", {"created": {"new": {"id": "card-1"}}}, "0"]]
        assert calls[0][0] == "ContactCard/query"
        return [
            ["ContactCard/query", {"ids": ["card-1"]}, "0"],
            ["ContactCard/get", {"list": [deepcopy(stored)]}, "1"],
        ]

    client._call = AsyncMock(side_effect=respond)
    client._get_card_raw.side_effect = lambda _: deepcopy(stored)
    created = await JMAPClient.create_contact(
        client,
        "Pat Lee",
        emails=[
            "plain@example.com",
            {"address": "work@example.com", "label": "work"},
            {"address": "other@example.com", "label": "Other"},
            {"address": "simple@example.com", "label": ""},
        ],
    )
    assert stored["emails"] == {
        "e0": {"address": "plain@example.com"},
        "e1": {"address": "work@example.com", "contexts": {"work": True}},
        "e2": {"address": "other@example.com", "label": "Other"},
        "e3": {"address": "simple@example.com"},
    }
    expected = [
        {"address": "plain@example.com", "label": ""},
        {"address": "work@example.com", "label": "work"},
        {"address": "other@example.com", "label": "Other"},
        {"address": "simple@example.com", "label": ""},
    ]
    assert created.emails == expected
    found = await JMAPClient.lookup_contact(client, "work@example.com")
    assert found is not None and found.emails == expected
    assert [contact.emails for contact in await JMAPClient.search_contacts(client, "Pat")] == [
        expected
    ]


@pytest.mark.parametrize(
    ("label", "updated_fields"),
    [("work", {"contexts": {"work": True}}), ("Other", {"label": "Other"})],
)
async def test_update_relabels_same_id_and_preserves_address_and_preference(label, updated_fields):
    client = contacts_client()
    old = {
        "id": "card-1",
        "emails": {
            "existing": {
                "address": "Pat@example.com",
                "contexts": {"private": True},
                "label": "Old custom label",
                "pref": 1,
            },
            "e_new0": {"address": "spare@example.com", "label": "Spare"},
        },
    }
    original = deepcopy(old)
    stored = deepcopy(old)

    async def update(calls, *, extra_using):
        method, args, _ = calls[0]
        assert method == "ContactCard/set"
        stored.update(deepcopy(args["update"]["card-1"]))
        return [["ContactCard/set", {"updated": {"card-1": None}}, "0"]]

    client._get_card_raw.side_effect = [old, stored]
    client._call = AsyncMock(side_effect=update)
    result = await JMAPClient.update_contact(
        client, "card-1", add_emails=[
            {"address": "pat@EXAMPLE.com", "label": label},
            {"address": "new@example.com", "label": "private"},
            "new@EXAMPLE.com",
        ],
    )
    assert old == original
    assert stored["emails"] == {
        "existing": {"address": "Pat@example.com", "pref": 1, **updated_fields},
        "e_new0": original["emails"]["e_new0"],
        "e_new1": {"address": "new@example.com", "contexts": {"private": True}},
    }
    assert result.emails[0] == {"address": "Pat@example.com", "label": label}


async def test_repeated_email_without_label_or_with_same_label_is_noop():
    client = contacts_client()
    client._get_card_raw.return_value = {
        "id": "card-1",
        "emails": {"e0": {"address": "pat@example.com", "contexts": {"work": True}}},
    }
    result = await JMAPClient.update_contact(
        client, "card-1", add_emails=[
            "PAT@example.com",
            {"address": "pat@example.com"},
            {"address": "pat@example.com", "label": ""},
            {"address": "pat@example.com", "label": "work"},
        ],
    )
    client._call.assert_not_called()
    assert result.emails == [{"address": "pat@example.com", "label": "work"}]


@pytest.mark.parametrize("entry", [{"label": "work"}, {"address": "a@b.example", "label": None}])
async def test_invalid_structured_address_fails_before_contactcard_calls(entry):
    client = contacts_client()
    with pytest.raises(ValueError, match="must be a .*string"):
        await JMAPClient.create_contact(client, "Pat", emails=[entry])
    with pytest.raises(ValueError, match="must be a .*string"):
        await JMAPClient.update_contact(client, "card-1", add_emails=[entry])
    client._call.assert_not_called()
    client._get_card_raw.assert_not_called()
    client._default_addressbook_id.assert_not_called()


@pytest.mark.parametrize(
    ("name", "field", "required", "method"),
    [
        ("contact_create", "emails", {"name": "Pat"}, "create_contact"),
        ("contact_update", "add_emails", {"contact_id": "card-1"}, "update_contact"),
    ],
)
async def test_mcp_schema_and_dispatch_accept_legacy_and_labeled_entries(
    name, field, required, method,
):
    schema = next(tool.inputSchema for tool in TOOLS if tool.name == name)
    entries = [
        "plain@example.com", {"address": "pat@example.com", "label": "work"},
        {"address": "empty@example.com", "label": ""},
    ]
    arguments = {**required, field: entries}
    validate(arguments, schema)
    with pytest.raises(ValidationError):
        validate({**required, field: [{"label": "work"}]}, schema)

    client = Mock()
    mocked_method = AsyncMock(return_value=Contact(
        id="card-1", emails=[{"address": "pat@example.com", "label": "work"}],
    ))
    setattr(client, method, mocked_method)
    with patch("courier.server._get_jmap", new=AsyncMock(return_value=client)):
        response = await call_tool(name, arguments)
    assert mocked_method.await_args.kwargs[field] == entries
    assert json.loads(response[0].text)["emails"] == [
        {"address": "pat@example.com", "label": "work"}
    ]


async def test_round_trip_combined_contexts_is_noop():
    client = contacts_client()
    raw = {
        "id": "card-1",
        "emails": {
            "e0": {"address": "pat@example.com", "contexts": {"private": True, "work": True}},
            "e1": {"address": "unlabeled@example.com"},
        },
    }
    client._get_card_raw.return_value = raw
    emails = Contact.from_jmap(raw).emails
    result = await JMAPClient.update_contact(client, "card-1", add_emails=emails)
    client._call.assert_not_called()
    assert result.emails == emails
    assert raw["emails"]["e0"]["contexts"] == {"private": True, "work": True}


async def test_relabel_not_updated_raises_server_error():
    client = contacts_client()
    client._get_card_raw.return_value = {
        "id": "card-1",
        "emails": {"e0": {"address": "pat@example.com"}},
    }
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"notUpdated": {"card-1": {"type": "forbidden"}}}, "0"]
    ])
    with pytest.raises(ValueError, match="Contact update failed: forbidden"):
        await JMAPClient.update_contact(
            client, "card-1", add_emails=[{"address": "pat@example.com", "label": "work"}],
        )
