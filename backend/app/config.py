from __future__ import annotations

import base64
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SQLITE_PATH = "./data/monitor.db"


def _find_dotenv() -> Path | None:
    candidates = [Path.cwd() / ".env"] + [
        parent / ".env" for parent in Path(__file__).resolve().parents[:4]
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    openai_api_key: str = ""
    serpapi_key: str = ""
    openai_model: str = "gpt-5.4-mini"

    # Optional cloud passcode (protects UI + /api/* + /api/cron/run when set)
    app_password: str = ""

    # Optional live Google Search Console API credentials
    google_application_credentials: str = ""
    google_service_account_json: str = ""

    # Storage (auto-detects Railway attached volume via RAILWAY_VOLUME_MOUNT_PATH)
    sqlite_path: str = DEFAULT_SQLITE_PATH
    railway_volume_mount_path: str = ""
    cors_origins: str = "http://localhost:5173"

    def resolved_sqlite_path(self) -> Path:
        if self.sqlite_path != DEFAULT_SQLITE_PATH:
            raw = Path(self.sqlite_path)
            if raw.is_absolute():
                return raw
            backend_root = Path(__file__).resolve().parents[1]
            return (backend_root / raw).resolve()

        if self.railway_volume_mount_path.strip():
            return Path(self.railway_volume_mount_path.strip()) / "monitor.db"

        backend_root = Path(__file__).resolve().parents[1]
        return (backend_root / self.sqlite_path).resolve()

    @property
    def using_persistent_volume(self) -> bool:
        return bool(self.railway_volume_mount_path.strip()) or self.sqlite_path.startswith("/data")

    def get_google_service_account_info(self) -> dict[str, Any] | None:
        raw = self.google_service_account_json.strip()
        if raw:
            if raw.startswith("{"):
                return json.loads(raw)
            decoded = base64.b64decode(raw).decode("utf-8")
            return json.loads(decoded)
        if self.google_application_credentials:
            cred_path = Path(self.google_application_credentials).expanduser()
            if cred_path.is_file():
                return json.loads(cred_path.read_text(encoding="utf-8"))
        return None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    dotenv_path = _find_dotenv()
    file_vals: dict[str, Any] = {}
    if dotenv_path is not None:
        loaded = dotenv_values(dotenv_path, interpolate=False)
        for k, v in loaded.items():
            if v is not None and k not in os.environ:
                os.environ[k] = v
            if v is not None:
                file_vals[k.lower()] = v
    merged: dict[str, Any] = {**file_vals}
    for k, v in os.environ.items():
        merged[k.lower()] = v
    return Settings(**merged)
