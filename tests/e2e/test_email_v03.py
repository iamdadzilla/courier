"""v0.3 new tools E2E."""
from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_mailboxes_includes_inbox_and_sandbox(live_jmap):
    boxes = await live_jmap.list_mailboxes_enriched()
    by_role = {b["role"]: b for b in boxes if b["role"]}
    assert "inbox" in by_role, "Inbox role mailbox missing"
    assert "archive" in by_role
    assert "trash" in by_role

    # Sandbox parent + child present after `courier test-setup`
    paths = {b["path"] for b in boxes}
    assert "Courier" in paths, "Run `courier test-setup` first"
    assert "Courier/Tests" in paths
