"""Telegram Mini App (WebApp) initData verification helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl


@dataclass(frozen=True)
class TelegramWebAppUser:
    """Verified Telegram user extracted from WebApp initData."""

    id: int
    first_name: str = ""
    last_name: str = ""
    username: str = ""
    language_code: str = ""

    @property
    def display_name(self) -> str:
        full = " ".join(part for part in (self.first_name, self.last_name) if part).strip()
        if full:
            return full
        if self.username:
            return f"@{self.username}"
        return f"User {self.id}"


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = 86400 * 7,
    now_ts: int | None = None,
) -> TelegramWebAppUser | None:
    """Verify Telegram WebApp initData HMAC-SHA256 signature and return user info if valid."""
    cleaned_data = (init_data or "").strip()
    cleaned_token = (bot_token or "").strip()
    if not cleaned_data or not cleaned_token:
        return None

    pairs = parse_qsl(cleaned_data, keep_blank_values=True)
    if not pairs:
        return None

    data_map: dict[str, str] = {}
    check_parts: list[tuple[str, str]] = []
    received_hash = ""

    for key, value in pairs:
        if key == "hash":
            received_hash = value
        else:
            data_map[key] = value
            check_parts.append((key, value))

    if not received_hash or not check_parts:
        return None

    if max_age_seconds > 0:
        auth_date_raw = data_map.get("auth_date", "").strip()
        try:
            auth_date = int(auth_date_raw)
        except ValueError:
            return None
        current_ts = int(time.time()) if now_ts is None else int(now_ts)
        if auth_date > current_ts + 300:
            return None
        if current_ts - auth_date > max_age_seconds:
            return None

    check_parts.sort(key=lambda item: item[0])
    data_check_string = "\n".join(f"{k}={v}" for k, v in check_parts)

    secret_key = hmac.new(b"WebAppData", cleaned_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash.lower()):
        return None

    raw_user = data_map.get("user")
    if not raw_user:
        return None

    try:
        user_obj = json.loads(raw_user)
    except ValueError:
        return None

    if not isinstance(user_obj, dict) or "id" not in user_obj:
        return None

    try:
        user_id = int(user_obj["id"])
    except (TypeError, ValueError):
        return None

    return TelegramWebAppUser(
        id=user_id,
        first_name=str(user_obj.get("first_name") or ""),
        last_name=str(user_obj.get("last_name") or ""),
        username=str(user_obj.get("username") or ""),
        language_code=str(user_obj.get("language_code") or ""),
    )
