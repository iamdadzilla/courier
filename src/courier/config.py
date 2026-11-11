"""Configuration management for Courier."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from .trust import DEFAULT_EXISTING, parse_trust_level


def get_config_dir(override: str | Path | None = None) -> Path:
    """Return the Courier config directory.

    Precedence (highest first):
    1. Explicit override (from CLI --config-dir)
    2. COURIER_CONFIG_DIR environment variable
    3. Default: ~/.config/courier
    """
    if override:
        return Path(override).expanduser().resolve()
    if env := os.environ.get("COURIER_CONFIG_DIR"):
        return Path(env).expanduser().resolve()
    return Path.home() / ".config" / "courier"


# Import-time snapshots — preserved for backward compatibility with code that
# imports these constants. They reflect ``COURIER_CONFIG_DIR`` as it existed
# when ``config.py`` was first imported. For freshly-resolved values (after a
# late env-var set, the ``--config-dir`` CLI trampoline, or a programmatic
# override), call ``get_config_dir()`` directly — ``CourierConfig.load()`` and
# ``.save()`` both do so internally.
DEFAULT_CONFIG_DIR: Path = get_config_dir()
DEFAULT_DB_PATH: Path = DEFAULT_CONFIG_DIR / "courier.db"


@dataclass
class AccountConfig:
    """Configuration for a single email/calendar account."""

    account_id: str
    provider: str  # "fastmail" for now; extensible later
    api_token: str  # JMAP token (for email)
    app_password: str = ""  # App password (for CalDAV)
    jmap_url: str = "https://api.fastmail.com/jmap/session"
    caldav_url: str = ""  # Auto-built from username for Fastmail
    username: str = ""
    timezone: str = "America/Chicago"  # Local timezone for calendar output


def _account_to_dict(acct: AccountConfig) -> dict:
    return {
        "provider": acct.provider,
        "api_token": acct.api_token,
        "app_password": acct.app_password,
        "jmap_url": acct.jmap_url,
        "caldav_url": acct.caldav_url,
        "username": acct.username,
        "timezone": acct.timezone,
    }


@dataclass
class CourierConfig:
    """Top-level Courier configuration."""

    accounts: dict[str, AccountConfig] = field(default_factory=dict)
    db_path: Path = field(default_factory=lambda: get_config_dir() / "courier.db")
    default_account: str = ""
    # v0.4.1: read-only delegate calendar accounts (for cross-account free/busy).
    # Each delegate typically only has app_password + username populated (calendar-only).
    delegate_accounts: list[AccountConfig] = field(default_factory=list)
    # v0.9.0 / #66: graduated agent autonomy. Dataclass default is
    # ``manage`` — the same as a missing JSON field — so programmatic
    # construction and pre-0.9 configs keep full autonomy. New
    # ``courier setup`` writes ``file`` explicitly.
    trust_level: str = DEFAULT_EXISTING

    @classmethod
    def load(cls, path: Path | None = None) -> CourierConfig:
        """Load config from JSON file.

        Default path is resolved via ``get_config_dir()`` at call time, so a
        late-set ``COURIER_CONFIG_DIR`` env var (or the ``--config-dir`` CLI
        flag, which trampolines through the env var) takes effect.
        """
        path = path or (get_config_dir() / "config.json")
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        accounts = {}
        for aid, acct in data.get("accounts", {}).items():
            accounts[aid] = AccountConfig(account_id=aid, **acct)
        delegates = [
            AccountConfig(account_id=d.pop("account_id"), **d)
            for d in data.get("delegate_accounts", [])
        ]
        return cls(
            accounts=accounts,
            db_path=Path(data.get("db_path", get_config_dir() / "courier.db")),
            default_account=data.get("default_account", ""),
            delegate_accounts=delegates,
            trust_level=parse_trust_level(data.get("trust_level")),
        )

    def save(self, path: Path | None = None) -> None:
        """Save config to JSON file.

        Default path is resolved via ``get_config_dir()`` at call time — see
        ``load()`` for the precedence chain.
        """
        path = path or (get_config_dir() / "config.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "accounts": {
                aid: _account_to_dict(acct) for aid, acct in self.accounts.items()
            },
            "db_path": str(self.db_path),
            "default_account": self.default_account,
            "delegate_accounts": [
                {"account_id": d.account_id, **_account_to_dict(d)}
                for d in self.delegate_accounts
            ],
            "trust_level": parse_trust_level(self.trust_level),
        }
        # Create/truncate at 0o600 so tokens aren't world-readable even
        # briefly. chmod again covers a pre-existing looser file (O_CREAT
        # mode only applies on create, and is masked by umask).
        payload = json.dumps(data, indent=2)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(payload)
        os.chmod(path, 0o600)

    def get_account(self, account_id: str | None = None) -> AccountConfig:
        """Get account config by ID, or default."""
        aid = account_id or self.default_account
        if not aid or aid not in self.accounts:
            if len(self.accounts) == 1:
                return next(iter(self.accounts.values()))
            raise ValueError(f"No account found for '{aid}'. Configure one first.")
        return self.accounts[aid]
