"""v0.9.0 / #66 — trust levels: filtering, loud denials, missing=manage."""

from __future__ import annotations

import json
from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from courier.config import AccountConfig, CourierConfig
from courier.server import TOOLS, call_tool, list_tools
from courier.trust import (
    DEFAULT_EXISTING,
    DEFAULT_SETUP,
    TRUST_LEVELS,
    TrustDeniedError,
    assert_no_trust_mutation_tools,
    classified_tool_names,
    parse_trust_level,
    require,
    required_tier,
    tools_visible_at,
)


def _names(level: str) -> set[str]:
    return {t.name for t in tools_visible_at(TOOLS, level)}


class TestParseAndDefaults:
    def test_missing_field_is_manage(self):
        assert parse_trust_level(None) == "manage"
        assert parse_trust_level(None) == DEFAULT_EXISTING

    def test_setup_default_is_file(self):
        assert DEFAULT_SETUP == "file"

    def test_valid_levels(self):
        for level in TRUST_LEVELS:
            assert parse_trust_level(level) == level
            assert parse_trust_level(level.upper()) == level

    def test_invalid_is_loud(self):
        with pytest.raises(ValueError, match="Invalid trust_level"):
            parse_trust_level("god-mode")
        with pytest.raises(ValueError, match="Invalid trust_level"):
            parse_trust_level(3)
        with pytest.raises(ValueError, match="Invalid trust_level"):
            parse_trust_level("")


class TestConfigMissingField:
    def test_load_without_trust_level_is_manage(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text(json.dumps({
            "accounts": {
                "fastmail": {
                    "provider": "fastmail",
                    "api_token": "t",
                    "app_password": "",
                    "jmap_url": "https://api.fastmail.com/jmap/session",
                    "caldav_url": "",
                    "username": "a@example.com",
                    "timezone": "UTC",
                },
            },
            "db_path": str(tmp_path / "db"),
            "default_account": "fastmail",
        }))
        loaded = CourierConfig.load(path)
        assert loaded.trust_level == "manage"

    def test_round_trip_preserves_file(self, tmp_path):
        path = tmp_path / "config.json"
        cfg = CourierConfig(
            accounts={
                "fastmail": AccountConfig(
                    account_id="fastmail", provider="fastmail", api_token="t",
                ),
            },
            default_account="fastmail",
            trust_level="file",
        )
        cfg.save(path)
        raw = json.loads(path.read_text())
        assert raw["trust_level"] == "file"
        assert CourierConfig.load(path).trust_level == "file"


class TestTierFiltering:
    def test_file_never_sees_email_send(self):
        assert "email_send" not in _names("file")

    def test_file_sees_reads_and_filing(self):
        names = _names("file")
        assert "email_inbox" in names
        assert "email_archive" in names
        assert "email_draft" in names
        assert "email_reply" in names
        assert "email_forward" in names
        assert "email_label" in names
        assert "email_move" in names
        assert "calendar_move" in names

    def test_file_hides_correspond_and_manage(self):
        names = _names("file")
        assert "calendar_create" not in names
        assert "calendar_rsvp" not in names
        assert "contact_create" not in names
        assert "email_trash" not in names
        assert "contact_delete" not in names
        assert "calendar_delete" not in names

    def test_read_hides_filing(self):
        names = _names("read")
        assert "email_inbox" in names
        assert "courier_status" in names
        assert "email_archive" not in names
        assert "email_draft" not in names
        assert "email_reply" not in names

    def test_correspond_sees_send_hides_trash(self):
        names = _names("correspond")
        assert "email_send" in names
        assert "calendar_create" in names
        assert "contact_update" in names
        assert "email_trash" not in names
        assert "contact_delete" not in names
        assert "calendar_delete" not in names

    def test_manage_sees_every_registered_tool(self):
        assert _names("manage") == {t.name for t in TOOLS}

    def test_tiers_are_cumulative(self):
        prev: set[str] = set()
        for level in TRUST_LEVELS:
            names = _names(level)
            assert prev <= names
            prev = names

    def test_every_tool_is_classified(self):
        registered = {t.name for t in TOOLS}
        classified = classified_tool_names()
        missing = registered - classified
        extra = classified - registered
        assert not missing, f"TOOLS missing from TOOL_MIN_TIER: {missing}"
        assert not extra, f"TOOL_MIN_TIER names not in TOOLS: {extra}"

    def test_no_mcp_tool_mutates_trust_level(self):
        assert_no_trust_mutation_tools(t.name for t in TOOLS)


class TestLoudDenial:
    def test_require_names_tool_and_tiers(self):
        with pytest.raises(TrustDeniedError, match="email_send") as exc:
            require("file", "email_send")
        assert exc.value.required == "correspond"
        assert exc.value.current == "file"
        msg = str(exc.value)
        assert "cannot raise its own" in msg
        assert "config.json" in msg
        assert "correspond" in msg

    def test_reply_draft_ok_at_file(self):
        require("file", "email_reply", {"send": False})
        require("file", "email_forward", {})

    def test_reply_send_denied_at_file(self):
        with pytest.raises(TrustDeniedError, match="correspond"):
            require("file", "email_reply", {"send": True})
        with pytest.raises(TrustDeniedError, match="correspond"):
            require("file", "email_forward", {"send": True})

    def test_required_tier_send_flag(self):
        assert required_tier("email_reply") == "file"
        assert required_tier("email_reply", {"send": True}) == "correspond"

    def test_unclassified_name_fails_closed(self):
        assert required_tier("brand_new_write") == "manage"
        with pytest.raises(TrustDeniedError, match="manage"):
            require("file", "brand_new_write")


class TestMcpChokePoint:
    async def test_list_tools_filters_to_file(self, monkeypatch):
        import courier.server as server

        monkeypatch.setattr(
            server, "_config", CourierConfig(trust_level="file"),
        )
        tools = await list_tools()
        names = {t.name for t in tools}
        assert "email_send" not in names
        assert "email_archive" in names
        assert "email_inbox" in names

    async def test_call_tool_denies_send_at_file(self, monkeypatch):
        import courier.server as server

        monkeypatch.setattr(
            server, "_config", CourierConfig(trust_level="file"),
        )
        result = await call_tool(
            "email_send",
            {"to": [{"email": "a@example.com"}], "subject": "x", "body": "y"},
        )
        payload = json.loads(result[0].text)
        assert payload["trust_denied"] is True
        assert payload["tool"] == "email_send"
        assert "correspond" in payload["error"]
        assert "file" in payload["error"]

    async def test_call_tool_denies_trash_at_correspond(self, monkeypatch):
        import courier.server as server

        monkeypatch.setattr(
            server, "_config", CourierConfig(trust_level="correspond"),
        )
        result = await call_tool("email_trash", {"email_ids": ["m1"]})
        payload = json.loads(result[0].text)
        assert payload["trust_denied"] is True
        assert "manage" in payload["error"]


class TestLibraryDenial:
    def test_read_tier_denies_archive(self, tmp_path):
        from courier import Client
        from courier.trust import TrustDeniedError as Denied

        cfg = tmp_path / "config.json"
        CourierConfig(
            accounts={
                "fastmail": AccountConfig(
                    account_id="fastmail",
                    provider="fastmail",
                    api_token="t",
                    username="a@example.com",
                ),
            },
            default_account="fastmail",
            db_path=tmp_path / "db",
            trust_level="read",
        ).save(cfg)
        c = Client(config_path=cfg)
        try:
            with pytest.raises(Denied, match="email_archive"):
                c.email_archive(["m1"])
            with pytest.raises(Denied, match="email_label"):
                c.email_label(["m1"], ["x"])
            with pytest.raises(Denied, match="email_mark_read"):
                c.email_mark_read(["m1"])
        finally:
            c.close()


class TestSetup:
    async def test_new_setup_writes_file_and_timezone(self, tmp_path, monkeypatch):
        from courier import cli

        monkeypatch.setenv("COURIER_CONFIG_DIR", str(tmp_path))
        inputs = iter(["user@example.com", "Europe/London"])
        monkeypatch.setattr("builtins.input", lambda *_, **__: next(inputs))
        monkeypatch.setattr("getpass.getpass", lambda *_, **__: "secret")

        session = SimpleNamespace(account_id="acct")
        fake = MagicMock()
        fake.connect = AsyncMock(return_value=session)
        fake.get_mailboxes = AsyncMock(return_value=[{"name": "Inbox"}])
        fake.close = AsyncMock()
        monkeypatch.setattr(cli, "JMAPClient", lambda _acct: fake)

        class FakeCal:
            def connect(self):
                return None

            def list_calendars(self):
                return [{"name": "Calendar"}]

        monkeypatch.setattr("courier.cal.CalDAVClient", lambda _acct: FakeCal())

        await cli.cmd_setup(Namespace())

        loaded = CourierConfig.load(tmp_path / "config.json")
        assert loaded.trust_level == "file"
        assert loaded.accounts["fastmail"].timezone == "Europe/London"
        assert loaded.accounts["fastmail"].username == "user@example.com"
        assert loaded.default_account == "fastmail"

    async def test_rerun_preserves_delegates_and_manage(self, tmp_path, monkeypatch):
        from courier import cli

        monkeypatch.setenv("COURIER_CONFIG_DIR", str(tmp_path))
        existing = CourierConfig(
            accounts={
                "fastmail": AccountConfig(
                    account_id="fastmail",
                    provider="fastmail",
                    api_token="old",
                    username="old@example.com",
                    timezone="UTC",
                ),
                "other": AccountConfig(
                    account_id="other",
                    provider="fastmail",
                    api_token="keep-me",
                    username="other@example.com",
                ),
            },
            default_account="fastmail",
            delegate_accounts=[
                AccountConfig(
                    account_id="colleague",
                    provider="fastmail",
                    api_token="",
                    app_password="pw",
                    username="colleague@example.com",
                ),
            ],
            # omitted trust_level → manage
        )
        existing.save(tmp_path / "config.json")
        # Strip the field to simulate a pre-0.9 file that save() would have
        # written; rewrite without trust_level.
        raw = json.loads((tmp_path / "config.json").read_text())
        raw.pop("trust_level", None)
        (tmp_path / "config.json").write_text(json.dumps(raw))

        inputs = iter(["new@example.com", "Pacific/Auckland"])
        monkeypatch.setattr("builtins.input", lambda *_, **__: next(inputs))
        monkeypatch.setattr("getpass.getpass", lambda *_, **__: "new-secret")

        session = SimpleNamespace(account_id="acct")
        fake = MagicMock()
        fake.connect = AsyncMock(return_value=session)
        fake.get_mailboxes = AsyncMock(return_value=[{"name": "Inbox"}])
        fake.close = AsyncMock()
        monkeypatch.setattr(cli, "JMAPClient", lambda _acct: fake)
        monkeypatch.setattr(
            "courier.cal.CalDAVClient",
            lambda _acct: SimpleNamespace(
                connect=lambda: None, list_calendars=lambda: [],
            ),
        )

        await cli.cmd_setup(Namespace())

        loaded = CourierConfig.load(tmp_path / "config.json")
        assert loaded.trust_level == "manage"
        assert [d.account_id for d in loaded.delegate_accounts] == ["colleague"]
        assert "other" in loaded.accounts
        assert loaded.accounts["other"].api_token == "keep-me"
        assert loaded.accounts["fastmail"].username == "new@example.com"
        assert loaded.accounts["fastmail"].timezone == "Pacific/Auckland"

    def test_validate_timezone_requires_value(self):
        from courier import cli

        with pytest.raises(ValueError, match="required"):
            cli.validate_timezone("   ")

    def test_validate_timezone_rejects_unknown(self):
        from courier import cli

        with pytest.raises(ValueError, match="Unknown timezone"):
            cli.validate_timezone("Not/AZone")
        with pytest.raises(ValueError, match="America/Chicago"):
            cli.validate_timezone("CST")

    def test_prompt_timezone_reprompts_until_valid(self, monkeypatch, capsys):
        from courier import cli

        monkeypatch.setattr(cli, "suggested_timezone", lambda existing=None: "")
        inputs = iter(["CST", "   ", "America/Chicago"])
        monkeypatch.setattr("builtins.input", lambda *_, **__: next(inputs))
        assert cli.prompt_timezone() == "America/Chicago"
        out = capsys.readouterr().out
        assert "Unknown timezone" in out
        assert "America/Chicago" in out
        assert "required" in out

    def test_cli_write_denied_at_read(self, tmp_path, monkeypatch):
        from courier import cli

        monkeypatch.setenv("COURIER_CONFIG_DIR", str(tmp_path))
        CourierConfig(
            accounts={
                "fastmail": AccountConfig(
                    account_id="fastmail", provider="fastmail", api_token="t",
                ),
            },
            default_account="fastmail",
            trust_level="read",
        ).save(tmp_path / "config.json")

        with pytest.raises(SystemExit) as exc:
            cli._check_trust("email_move")
        assert exc.value.code == 1
