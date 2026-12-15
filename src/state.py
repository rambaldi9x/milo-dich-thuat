"""User preferences persistence and short-lived audio/text callback cache."""

from __future__ import annotations

import json
import uuid
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path

from src.config import Settings, TARGET_OPTIONS, TRANSLATION_MODES


@dataclass
class UserPreferences:
    target_lang: str = "auto"
    mode: str = "both"
    auto_audio: bool = True

    def validate(self) -> None:
        if self.target_lang not in TARGET_OPTIONS:
            self.target_lang = "auto"
        if self.mode not in TRANSLATION_MODES:
            self.mode = "both"


class UserStateStore:
    """Manages per-user settings on disk and an in-memory LRU cache for TTS callbacks."""

    def __init__(self, settings: Settings, max_audio_cache: int = 500) -> None:
        self._settings = settings
        self._prefs_file: Path = settings.data_dir / "user_prefs.json"
        self._prefs: dict[str, UserPreferences] = {}
        self._audio_cache: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._max_audio_cache = max_audio_cache
        self._load()

    def _load(self) -> None:
        if not self._prefs_file.exists():
            return
        try:
            raw = json.loads(self._prefs_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for uid, data in raw.items():
                    if isinstance(data, dict):
                        pref = UserPreferences(
                            target_lang=str(data.get("target_lang", self._settings.default_target_lang)),
                            mode=str(data.get("mode", self._settings.default_mode)),
                            auto_audio=bool(data.get("auto_audio", self._settings.default_auto_audio)),
                        )
                        pref.validate()
                        self._prefs[str(uid)] = pref
        except (OSError, ValueError):
            self._prefs = {}

    def _save(self) -> None:
        self._prefs_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {uid: asdict(pref) for uid, pref in self._prefs.items()}
        self._prefs_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_prefs(self, user_id: int) -> UserPreferences:
        key = str(user_id)
        if key not in self._prefs:
            pref = UserPreferences(
                target_lang=self._settings.default_target_lang,
                mode=self._settings.default_mode,
                auto_audio=self._settings.default_auto_audio,
            )
            pref.validate()
            self._prefs[key] = pref
            self._save()
        return self._prefs[key]

    def update_prefs(
        self,
        user_id: int,
        *,
        target_lang: str | None = None,
        mode: str | None = None,
        auto_audio: bool | None = None,
    ) -> UserPreferences:
        pref = self.get_prefs(user_id)
        if target_lang is not None and target_lang in TARGET_OPTIONS:
            pref.target_lang = target_lang
        if mode is not None and mode in TRANSLATION_MODES:
            pref.mode = mode
        if auto_audio is not None:
            pref.auto_audio = auto_audio
        self._save()
        return pref

    def register_audio_clip(self, lang_code: str, text: str) -> str:
        """Store (lang_code, text) under a short token suitable for Telegram callback_data."""
        token = uuid.uuid4().hex[:10]
        self._audio_cache[token] = (lang_code, text)
        self._audio_cache.move_to_end(token)
        while len(self._audio_cache) > self._max_audio_cache:
            self._audio_cache.popitem(last=False)
        return token

    def get_audio_clip(self, token: str) -> tuple[str, str] | None:
        return self._audio_cache.get(token)
