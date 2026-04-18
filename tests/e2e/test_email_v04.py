"""v0.4 new tools E2E."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest


@pytest.mark.asyncio
async def test_email_sent_since_roundtrip(live_jmap, self_sent_email):
    """list_sent finds a freshly self-sent message in the Sent mailbox."""
    after = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    # The inbox copy arrives first via the self_sent_email fixture's poll;
    # the Sent copy follows shortly. Poll briefly.
    found = None
    for _ in range(15):
        results = await live_jmap.list_sent(after=after, limit=20)
        for e in results:
            if e.subject == self_sent_email.subject:
                found = e
                break
        if found:
            break
        await asyncio.sleep(1)

    assert found is not None, (
        f"list_sent did not surface {self_sent_email.subject!r} within 15s"
    )
    # Sanity: the sent copy is a distinct JMAP Email from the inbox copy.
    assert found.id != self_sent_email.id
