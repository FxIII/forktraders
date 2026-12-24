"""Profile configuration and persistence for ForkTraders TUI."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "http://localhost:8080"
DEFAULT_PROFILE_PATH = Path.home() / ".config" / "forktraders-tui" / "profiles.json"
DEFAULT_PROFILE_NAME = "default"


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/")


@dataclass(slots=True)
class TuiProfile:
    """Connection and authentication profile for the TUI."""

    base_url: str = DEFAULT_BASE_URL
    token: str = ""
    agent_symbol: str = ""
    name: str = DEFAULT_PROFILE_NAME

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
    def from_dict(cls, data: Mapping[str, Any], *, name: str = DEFAULT_PROFILE_NAME) -> TuiProfile:
        """Deserialize profile from a mapping, falling back to safe defaults."""
        raw_url = data.get("base_url")
        raw_token = data.get("token")
        raw_agent = data.get("agent_symbol")

        base_url = _normalize_url(raw_url) if isinstance(raw_url, str) and raw_url.strip() else DEFAULT_BASE_URL
        token = raw_token.strip() if isinstance(raw_token, str) else ""
        agent_symbol = raw_agent.strip() if isinstance(raw_agent, str) else ""
        return cls(base_url=base_url, token=token, agent_symbol=agent_symbol, name=name)


class ProfileStore:
    """Loads and saves multi-profile `profiles.json` with `FT_URL` / `FT_TOKEN` env overrides."""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else DEFAULT_PROFILE_PATH
        self._env = env

    def _read_raw(self) -> tuple[str, dict[str, TuiProfile]]:
        default_name = DEFAULT_PROFILE_NAME
        profiles: dict[str, TuiProfile] = {}
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping):
                    raw_default = raw.get("default")
                    if isinstance(raw_default, str) and raw_default.strip():
                        default_name = raw_default.strip()
                    raw_profiles = raw.get("profiles")
                    if isinstance(raw_profiles, Mapping):
                        for name, entry in raw_profiles.items():
                            if isinstance(name, str) and name.strip() and isinstance(entry, Mapping):
                                clean = name.strip()
                                profiles[clean] = TuiProfile.from_dict(entry, name=clean)
            except (OSError, json.JSONDecodeError):
                return (DEFAULT_PROFILE_NAME, {})
        return (default_name, profiles)

    def _write_raw(self, default_name: str, profiles: dict[str, TuiProfile]) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "default": default_name,
            "profiles": {name: p.to_dict() for name, p in profiles.items()},
        }
        self.path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        return self.path

    def list_profiles(self) -> tuple[str, dict[str, TuiProfile]]:
        """Return `(default_profile_name, {name: TuiProfile})` from `profiles.json`."""
        return self._read_raw()

    def load(self, name: str | None = None) -> TuiProfile:
        """Load the requested or default profile and overlay `FT_URL` / `FT_TOKEN`."""
        default_name, profiles = self._read_raw()
        target_name = (name or "").strip() or default_name
        profile = profiles.get(target_name)
        if profile is None:
            profile = TuiProfile(name=target_name)
        else:
            profile = TuiProfile(
                base_url=profile.base_url,
                token=profile.token,
                agent_symbol=profile.agent_symbol,
                name=target_name,
            )

        env = self._env if self._env is not None else os.environ
        env_url = env.get("FT_URL", "").strip()
        env_token = env.get("FT_TOKEN", "").strip()

        if env_url:
            profile.base_url = _normalize_url(env_url)
        if env_token:
            profile.token = env_token

        return profile

    def save(self, profile: TuiProfile, *, name: str | None = None) -> Path:
        """Persist `profile` into `profiles.json` and mark it as `default`."""
        _, profiles = self._read_raw()
        target_name = (name or profile.name or DEFAULT_PROFILE_NAME).strip() or DEFAULT_PROFILE_NAME
        profile.name = target_name
        profiles[target_name] = profile
        return self._write_raw(target_name, profiles)

    def switch(self, name: str) -> TuiProfile | None:
        """Switch `default` to an existing profile in `profiles.json` and return it."""
        _, profiles = self._read_raw()
        target_name = name.strip()
        if target_name not in profiles:
            return None
        self._write_raw(target_name, profiles)
        return self.load(target_name)

    def clear(self) -> None:
        """Remove the persisted profile file if it exists."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def default_cache_path(profile: TuiProfile) -> Path:
    """Return the per-profile intel cache JSON path under `~/.config/forktraders-tui/cache/`."""
    raw_name = profile.name or profile.agent_symbol or DEFAULT_PROFILE_NAME
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_name).strip("_") or DEFAULT_PROFILE_NAME
    url_hash = hashlib.sha256((_normalize_url(profile.base_url) or DEFAULT_BASE_URL).encode()).hexdigest()[:8]
    return DEFAULT_PROFILE_PATH.parent / "cache" / f"{safe_name}_{url_hash}.json"
