"""E2E test configuration.

These tests run against a real Fastmail account and are opt-in. Set
COURIER_LIVE_TESTS=1 to run them. The configured account is loaded from
~/.config/courier/config.json — the same one the CLI and MCP server use.

Every write is contained in a sandbox:
  - mailbox: "Courier/Tests"    (created by `courier test-setup`)
  - calendar: "Courier Tests"   (created by `courier test-setup`)

Tests self-clean: fixtures create their own ephemera and tear them down.
"""
from __future__ import annotations

import os

import pytest
import pytest_asyncio

from courier.config import CourierConfig
from courier.jmap import JMAPClient

LIVE = os.environ.get("COURIER_LIVE_TESTS") == "1"
SANDBOX_MAILBOX_NAME = "Courier/Tests"
SANDBOX_CALENDAR_NAME = "Courier Tests"


def pytest_collection_modifyitems(config, items):
    if LIVE:
        return
    skip_live = pytest.mark.skip(reason="Set COURIER_LIVE_TESTS=1 to run")
    for item in items:
        item.add_marker(skip_live)


@pytest_asyncio.fixture(scope="session")
async def live_config() -> CourierConfig:
    cfg = CourierConfig.load()
    if not cfg.accounts:
        pytest.skip("No Courier account configured (run `courier setup`)")
    return cfg


@pytest_asyncio.fixture(scope="session")
async def live_jmap(live_config):
    account = live_config.get_account()
    client = JMAPClient(account)
    try:
        await client.connect()
        yield client
    finally:
        await client.close()


@pytest_asyncio.fixture(scope="session")
async def sandbox_mailbox_id(live_jmap) -> str:
    """Return the ID of the Courier/Tests mailbox. Fails loudly if missing."""
    mailboxes = await live_jmap.get_mailboxes()
    by_id = {mb["id"]: mb for mb in mailboxes}
    for mb in mailboxes:
        if mb.get("name") == "Tests":
            # Walk up to verify parent is named "Courier"
            parent = by_id.get(mb.get("parentId", ""))
            if parent and parent.get("name") == "Courier":
                return mb["id"]
    pytest.fail(
        f"Sandbox mailbox {SANDBOX_MAILBOX_NAME!r} not found. "
        "Run `courier test-setup` first."
    )
