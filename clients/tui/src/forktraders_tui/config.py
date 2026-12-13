"""Profile configuration and persistence for ForkTraders TUI."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "http://localhost:8080"
DEFAULT_PROFILE_PATH = Path.home() / ".config" / "forktraders-tui" / "profile.json"


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/")


@dataclass(slots=True)
class TuiProfile:
    """Connection and authentication profile for the TUI."""

    base_url: str = DEFAULT_BASE_URL
    token: str = ""
    agent_symbol: str = ""

    @property
    def is_configured(self) -> bool:
        """Return True when both base_url and token are populated."""
        return bool(self.base_url.strip() and self.token.strip())

    def to_dict(self) -> dict[str, str]:
        """Serialize profile to a JSON-compatible dictionary."""
        return {
            "base_url": _normalize_url(self.base_url) or DEFAULT_BASE_URL,
            "token": self.token.strip(),
            "agent_symbol": self.agent_symbol.strip(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TuiProfile:
        """Deserialize profile from a mapping, falling back to safe defaults."""
        raw_url = data.get("base_url")
        raw_token = data.get("token")
        raw_agent = data.get("agent_symbol")

        base_url = _normalize_url(raw_url) if isinstance(raw_url, str) and raw_url.strip() else DEFAULT_BASE_URL
        token = raw_token.strip() if isinstance(raw_token, str) else ""
        agent_symbol = raw_agent.strip() if isinstance(raw_agent, str) else ""
        return cls(base_url=base_url, token=token, agent_symbol=agent_symbol)


class ProfileStore:
    """Loads and saves `TuiProfile` from disk with `FT_URL` / `FT_TOKEN` env overrides."""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else DEFAULT_PROFILE_PATH
        self._env = env

    def load(self) -> TuiProfile:
        """Load profile from disk and overlay `FT_URL` and `FT_TOKEN` environment variables."""
        profile = TuiProfile()
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping):
                    profile = TuiProfile.from_dict(raw)
            except (OSError, json.JSONDecodeError):
                profile = TuiProfile()

        env = self._env if self._env is not None else os.environ
        env_url = env.get("FT_URL", "").strip()
        env_token = env.get("FT_TOKEN", "").strip()

        if env_url:
            profile.base_url = _normalize_url(env_url)
        if env_token:
            profile.token = env_token

        return profile

    def save(self, profile: TuiProfile) -> Path:
        """Persist profile to disk (creating parent directories as needed)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(profile.to_dict(), indent=2) + "\n"
        self.path.write_text(payload, encoding="utf-8")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        return self.path

    def clear(self) -> None:
        """Remove the persisted profile file if it exists."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
