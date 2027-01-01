"""Interactive timezone prompt for ``courier setup``.

Invalid IANA input re-prompts instead of aborting and discarding
credentials already entered. Ctrl-C / EOF still cancel.
"""

from __future__ import annotations

from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from courier import cli
from courier.config import CourierConfig


class TestValidateTimezone:
    def test_accepts_iana_name(self):
        assert cli.validate_timezone("America/Chicago") == "America/Chicago"
        assert cli.validate_timezone("  UTC  ") == "UTC"

    def test_rejects_empty(self):
        with pytest.raises(ValueError, match="required"):
            cli.validate_timezone("")
        with pytest.raises(ValueError, match="America/Chicago"):
            cli.validate_timezone("   ")

    def test_rejects_abbreviations(self):
        with pytest.raises(ValueError, match="Unknown timezone 'CST'"):
            cli.validate_timezone("CST")
        with pytest.raises(ValueError, match="Unknown timezone 'CT'"):
            cli.validate_timezone("CT")
        with pytest.raises(ValueError, match="IANA"):
            cli.validate_timezone("CT")


class TestPromptTimezone:
    def test_accepts_valid_input(self, monkeypatch):
        monkeypatch.setattr(cli, "suggested_timezone", lambda existing=None: "")
        monkeypatch.setattr("builtins.input", lambda *_, **__: "Europe/London")
        assert cli.prompt_timezone() == "Europe/London"

    def test_empty_with_suggestion_keeps_suggestion(self, monkeypatch):
        monkeypatch.setattr(
            cli, "suggested_timezone", lambda existing=None: "America/Chicago",
        )
        monkeypatch.setattr("builtins.input", lambda *_, **__: "")
        assert cli.prompt_timezone() == "America/Chicago"

    def test_reprompts_after_abbreviation(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "suggested_timezone", lambda existing=None: "")
        inputs = iter(["CST", "CT", "America/Chicago"])
        monkeypatch.setattr("builtins.input", lambda *_, **__: next(inputs))
        assert cli.prompt_timezone() == "America/Chicago"
        out = capsys.readouterr().out
        assert "Unknown timezone 'CST'" in out
        assert "Unknown timezone 'CT'" in out
        assert "America/Chicago" in out
        assert "Abbreviations like CST or CT are not valid." in out

    def test_reprompts_after_blank(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "suggested_timezone", lambda existing=None: "")
        inputs = iter(["", "UTC"])
        monkeypatch.setattr("builtins.input", lambda *_, **__: next(inputs))
        assert cli.prompt_timezone() == "UTC"
        assert "required" in capsys.readouterr().out

    def test_eof_cancels(self, monkeypatch):
        monkeypatch.setattr(cli, "suggested_timezone", lambda existing=None: "")

        def boom(*_, **__):
            raise EOFError

        monkeypatch.setattr("builtins.input", boom)
        with pytest.raises(EOFError):
            cli.prompt_timezone()

    def test_keyboard_interrupt_cancels(self, monkeypatch):
        monkeypatch.setattr(cli, "suggested_timezone", lambda existing=None: "")

        def boom(*_, **__):
            raise KeyboardInterrupt

        monkeypatch.setattr("builtins.input", boom)
        with pytest.raises(KeyboardInterrupt):
            cli.prompt_timezone()


class TestSetupKeepsCredentialsAcrossBadTimezone:
    async def test_invalid_then_valid_timezone_saves_account(
        self, tmp_path, monkeypatch,
    ):
        monkeypatch.setenv("COURIER_CONFIG_DIR", str(tmp_path))
        inputs = iter(["user@example.com", "CST", "America/Chicago"])
        monkeypatch.setattr("builtins.input", lambda *_, **__: next(inputs))
        monkeypatch.setattr("getpass.getpass", lambda *_, **__: "secret")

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
        account = loaded.accounts["fastmail"]
        assert account.username == "user@example.com"
        assert account.api_token == "secret"
        assert account.app_password == "secret"
        assert account.timezone == "America/Chicago"
