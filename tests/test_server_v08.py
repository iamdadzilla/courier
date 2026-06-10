"""v0.8.2 regression suite — contact_delete (closes #59).

Completes contact CRUD. Delete is the one destructive contact operation:
ContactCard/set ``destroy`` is permanent (no trash can for contacts), so
the implementation fetches the card first — a bad id fails with a clean
"not found" before anything is destroyed — and the tool description tells
the agent to confirm before deleting anything it didn't just create.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from courier.jmap import JMAPClient
from courier.server import TOOLS

RAW_CARD = {
    "id": "card-1", "uid": "u1",
    "name": {"components": [{"kind": "given", "value": "Peg"},
                            {"kind": "surname", "value": "Ruppert"}],
             "isOrdered": True},
    "emails": {"e0": {"address": "pruppert@advantageperformance.com"}},
}


def _contacts_client() -> MagicMock:
    client = MagicMock(spec=JMAPClient)
    client.CONTACTS_CAPABILITY = JMAPClient.CONTACTS_CAPABILITY
    client._require_contacts_account = lambda: "contacts-acct"
    client._get_card_raw = AsyncMock(return_value=RAW_CARD)
    return client


# ---------------------------------------------------------------------------
# JMAPClient.delete_contact
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_contact_destroy_shape():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"destroyed": ["card-1"]}, "0"],
    ])
    result = await JMAPClient.delete_contact(client, "card-1")

    method, args, _tag = client._call.await_args.args[0][0]
    assert method == "ContactCard/set"
    assert args == {"accountId": "contacts-acct", "destroy": ["card-1"]}
    assert client._call.await_args.kwargs["extra_using"] == [JMAPClient.CONTACTS_CAPABILITY]
    assert result == {"deleted": True, "contact_id": "card-1", "name": "Peg Ruppert"}


@pytest.mark.asyncio
async def test_delete_contact_not_found_fails_before_destroy():
    """A bad id raises from the pre-fetch — nothing is ever destroyed."""
    client = _contacts_client()
    client._get_card_raw = AsyncMock(side_effect=ValueError("Contact 'ghost' not found"))
    client._call = AsyncMock()
    with pytest.raises(ValueError, match="not found"):
        await JMAPClient.delete_contact(client, "ghost")
    client._call.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_contact_server_rejection_raises_with_reason():
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"notDestroyed": {"card-1": {
            "type": "forbidden", "description": "read-only address book"}}}, "0"],
    ])
    with pytest.raises(ValueError, match="forbidden"):
        await JMAPClient.delete_contact(client, "card-1")


@pytest.mark.asyncio
async def test_delete_contact_unconfirmed_destroy_raises():
    """No notDestroyed error but no destroy confirmation either → loud."""
    client = _contacts_client()
    client._call = AsyncMock(return_value=[
        ["ContactCard/set", {"destroyed": []}, "0"],
    ])
    with pytest.raises(ValueError, match="did not confirm"):
        await JMAPClient.delete_contact(client, "card-1")


# ---------------------------------------------------------------------------
# MCP surface
# ---------------------------------------------------------------------------


def test_contact_delete_tool_registered_and_marked_permanent():
    tool = next(t for t in TOOLS if t.name == "contact_delete")
    assert tool.inputSchema["required"] == ["contact_id"]
    assert "PERMANENT" in tool.description


@pytest.mark.asyncio
async def test_call_tool_contact_delete_passes_through():
    from courier.server import call_tool

    mock_jmap = MagicMock()
    mock_jmap.delete_contact = AsyncMock(return_value={
        "deleted": True, "contact_id": "card-1", "name": "Peg Ruppert",
    })

    async def fake_get_jmap():
        return mock_jmap

    with patch("courier.server._get_jmap", side_effect=fake_get_jmap):
        result = await call_tool("contact_delete", {"contact_id": "card-1"})

    assert mock_jmap.delete_contact.await_args.args == ("card-1",)
    payload = json.loads(result[0].text)
    assert payload["deleted"] is True
    assert payload["name"] == "Peg Ruppert"
