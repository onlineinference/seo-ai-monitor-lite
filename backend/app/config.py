from __future__ import annotations

import base64
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SQLITE_PATH = "./data/monitor.db"

_QUERY_KEY_RE = re.compile(r"(?i)([?&](?:api_key|key|token|access_token|password)=)([^&\s\"')]+)")
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+/=]+")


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

    # Framing judge. Kept separate from OPENAI_MODEL so changing the model that answers
    # prompts does not silently change the model that grades the answers.
    judge_model: str = "gpt-5.4-mini"
    # Each answer is judged this many times and the majority label is kept
    judge_passes: int = 3

    # Cloud passcode (required automatically when running in Railway/Fly/Render/Cloud Run)
    app_password: str = ""
    allow_unauthenticated_cloud: bool = False

    # Optional live Google Search Console API credentials
    google_application_credentials: str = ""
    google_service_account_json: str = ""

    # Optional W&B Weave tracing, human annotations & scorer calibration
    wandb_api_key: str = ""
    wandb_entity: str = ""
    wandb_run_entity: str = ""
    wandb_project: str = "seo-ai-monitor-lite"

    @property
    def weave_project_path(self) -> str:
        ent = (self.wandb_entity or self.wandb_run_entity).strip()
        proj = self.wandb_project.strip() or "seo-ai-monitor-lite"
        return f"{ent}/{proj}" if ent else proj

    # Cloud & storage detection
    sqlite_path: str = DEFAULT_SQLITE_PATH
    railway_volume_mount_path: str = ""
    railway_environment: str = ""
    railway_project_id: str = ""
    fly_app_name: str = ""
    render: str = ""
    k_service: str = ""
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

    @property
    def is_cloud_environment(self) -> bool:
        return any(
            bool(v.strip())
            for v in (
                self.railway_environment,
                self.railway_project_id,
                self.fly_app_name,
                self.render,
                self.k_service,
            )
        )

    @property
    def cloud_missing_password(self) -> bool:
        return (
            self.is_cloud_environment
            and not self.allow_unauthenticated_cloud
            and not self.app_password.strip()
        )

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


def redact_secrets(raw: Any) -> str:
    """Scrubs API keys, passcodes, query-string tokens, and Bearer secrets from error messages."""
    text = str(raw or "")
    if not text:
        return ""
    s = get_settings()
    for secret in (s.serpapi_key, s.openai_api_key, s.app_password, s.wandb_api_key):
        val = (secret or "").strip()
        if len(val) >= 4 and val in text:
            text = text.replace(val, "[REDACTED]")
    text = _QUERY_KEY_RE.sub(r"\1[REDACTED]", text)
    text = _BEARER_RE.sub(r"\1[REDACTED]", text)
    return text
