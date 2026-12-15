"""User preferences persistence and deterministic audio/message callback cache."""

from __future__ import annotations

import hashlib
import json
import os
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from src.config import (
    AUDIO_LANG_MODES,
    AUDIO_LANG_ORDER,
    AUDIO_RATE_OPTIONS,
    AUDIO_VOICE_OPTIONS,
    BOT_ENGINES,
    SUPPORTED_LANGUAGES,
    Settings,
    TARGET_OPTIONS,
    TRANSLATION_MODES,
)
from src.language import normalize_audio_langs


@dataclass
class UserPreferences:
    target_lang: str = "auto"
    target_langs: list[str] = field(default_factory=lambda: list(AUDIO_LANG_ORDER))
    mode: str = "both"
    auto_audio: bool = False
    show_notes: bool = True
    audio_lang_mode: str = "auto"
    audio_langs: list[str] = field(default_factory=lambda: list(AUDIO_LANG_ORDER))
    audio_voice: str = "female"
    audio_rate: str = "normal"
    bot_engine: str = "ai"

    def validate(self) -> None:
        if self.target_lang not in TARGET_OPTIONS:
            self.target_lang = "auto"
        normalized_targets = normalize_audio_langs(self.target_langs)
        self.target_langs = normalized_targets if normalized_targets else list(AUDIO_LANG_ORDER)
        if self.target_lang in SUPPORTED_LANGUAGES:
            self.target_langs = [self.target_lang]
        elif self.target_lang == "all":
            self.target_langs = list(AUDIO_LANG_ORDER)
        elif self.target_lang == "custom":
            if len(self.target_langs) == 1:
                self.target_lang = self.target_langs[0]
            elif len(self.target_langs) == len(AUDIO_LANG_ORDER):
                self.target_lang = "all"

        if self.mode not in TRANSLATION_MODES:
            self.mode = "both"
        if self.audio_lang_mode not in AUDIO_LANG_MODES:
            self.audio_lang_mode = "auto"
        normalized_audio = normalize_audio_langs(self.audio_langs)
        self.audio_langs = normalized_audio if normalized_audio else list(AUDIO_LANG_ORDER)
        if self.audio_lang_mode == "auto":
            self.audio_langs = list(AUDIO_LANG_ORDER)
        if self.audio_voice not in AUDIO_VOICE_OPTIONS:
            self.audio_voice = "female"
        if self.audio_rate not in AUDIO_RATE_OPTIONS:
            self.audio_rate = "normal"
        if self.bot_engine not in BOT_ENGINES:
            self.bot_engine = "ai"


class UserStateStore:
    """Manages per-user settings and persisted LRU caches for TTS & message callbacks."""

    def __init__(
        self,
        settings: Settings,
        max_audio_cache: int = 500,
        max_msg_cache: int = 300,
    ) -> None:
        self._settings = settings
        self._prefs_file: Path = settings.data_dir / "user_prefs.json"
        self._audio_file: Path = settings.data_dir / "audio_clips.json"
        self._msg_file: Path = settings.data_dir / "message_contexts.json"
        self._prefs: dict[str, UserPreferences] = {}
        self._audio_cache: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._msg_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._max_audio_cache = max_audio_cache
        self._max_msg_cache = max_msg_cache
        self._load()

    def _load(self) -> None:
        if self._prefs_file.exists():
            try:
                raw = json.loads(self._prefs_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for uid, data in raw.items():
                        if isinstance(data, dict):
                            loaded_target = str(data.get("target_lang", self._settings.default_target_lang))
                            raw_target_langs = data.get("target_langs")
                            if isinstance(raw_target_langs, list):
                                target_langs_list = list(raw_target_langs)
                            elif loaded_target in SUPPORTED_LANGUAGES:
                                target_langs_list = [loaded_target]
                            else:
                                target_langs_list = list(AUDIO_LANG_ORDER)

                            raw_audio_langs = data.get("audio_langs", list(self._settings.default_audio_langs))
                            audio_langs_list = (
                                list(raw_audio_langs)
                                if isinstance(raw_audio_langs, list)
                                else list(self._settings.default_audio_langs)
                            )
                            if "audio_lang_mode" in data:
                                audio_lang_mode = str(data["audio_lang_mode"])
                            else:
                                norm_loaded_audio = normalize_audio_langs(audio_langs_list)
                                if 0 < len(norm_loaded_audio) < len(AUDIO_LANG_ORDER):
                                    audio_lang_mode = "custom"
                                else:
                                    audio_lang_mode = self._settings.default_audio_lang_mode

                            pref = UserPreferences(
                                target_lang=loaded_target,
                                target_langs=target_langs_list,
                                mode=str(data.get("mode", self._settings.default_mode)),
                                auto_audio=bool(data.get("auto_audio", self._settings.default_auto_audio)),
                                show_notes=bool(data.get("show_notes", True)),
                                audio_lang_mode=audio_lang_mode,
                                audio_langs=audio_langs_list,
                                audio_voice=str(data.get("audio_voice", self._settings.default_audio_voice)),
                                audio_rate=str(data.get("audio_rate", self._settings.default_audio_rate)),
                                bot_engine=str(data.get("bot_engine", self._settings.default_bot_engine)),
                            )
                            pref.validate()
                            self._prefs[str(uid)] = pref
            except (OSError, ValueError):
                self._prefs = {}

        if self._audio_file.exists():
            try:
                raw_audio = json.loads(self._audio_file.read_text(encoding="utf-8"))
                if isinstance(raw_audio, dict):
                    for token, item in raw_audio.items():
                        if isinstance(item, list) and len(item) == 2:
                            self._audio_cache[str(token)] = (str(item[0]), str(item[1]))
                    while len(self._audio_cache) > self._max_audio_cache:
                        self._audio_cache.popitem(last=False)
            except (OSError, ValueError):
                self._audio_cache.clear()

        if self._msg_file.exists():
            try:
                raw_msg = json.loads(self._msg_file.read_text(encoding="utf-8"))
                if isinstance(raw_msg, dict):
                    for token, item in raw_msg.items():
                        if isinstance(item, dict) and item.get("text"):
                            self._msg_cache[str(token)] = item
                    while len(self._msg_cache) > self._max_msg_cache:
                        self._msg_cache.popitem(last=False)
            except (OSError, ValueError):
                self._msg_cache.clear()

    def _write_json(self, path: Path, payload: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)

    def _save(self) -> None:
        payload = {uid: asdict(pref) for uid, pref in self._prefs.items()}
        self._write_json(self._prefs_file, payload)

    def _save_audio_clips(self) -> None:
        payload = {token: [lang, text] for token, (lang, text) in self._audio_cache.items()}
        self._write_json(self._audio_file, payload)

    def _save_message_contexts(self) -> None:
        self._write_json(self._msg_file, dict(self._msg_cache))

    def get_prefs(self, user_id: int | str) -> UserPreferences:
        key = str(user_id)
        if key not in self._prefs:
            default_targets = (
                [self._settings.default_target_lang]
                if self._settings.default_target_lang in SUPPORTED_LANGUAGES
                else list(AUDIO_LANG_ORDER)
            )
            pref = UserPreferences(
                target_lang=self._settings.default_target_lang,
                target_langs=default_targets,
                mode=self._settings.default_mode,
                auto_audio=self._settings.default_auto_audio,
                show_notes=True,
                audio_lang_mode=self._settings.default_audio_lang_mode,
                audio_langs=list(self._settings.default_audio_langs),
                audio_voice=self._settings.default_audio_voice,
                audio_rate=self._settings.default_audio_rate,
                bot_engine=self._settings.default_bot_engine,
            )
            pref.validate()
            self._prefs[key] = pref
            self._save()
        return self._prefs[key]

    def update_prefs(
        self,
        user_id: int | str,
        *,
        target_lang: str | None = None,
        target_langs: list[str] | None = None,
        mode: str | None = None,
        auto_audio: bool | None = None,
        show_notes: bool | None = None,
        audio_lang_mode: str | None = None,
        audio_langs: list[str] | None = None,
        audio_voice: str | None = None,
        audio_rate: str | None = None,
        bot_engine: str | None = None,
    ) -> UserPreferences:
        pref = self.get_prefs(user_id)
        if target_lang is not None and target_lang in TARGET_OPTIONS:
            pref.target_lang = target_lang
            if target_lang in SUPPORTED_LANGUAGES:
                pref.target_langs = [target_lang]
            elif target_lang == "all":
                pref.target_langs = list(AUDIO_LANG_ORDER)
        if target_langs is not None:
            normalized_targets = normalize_audio_langs(target_langs)
            if normalized_targets:
                pref.target_langs = normalized_targets
                if target_lang != "auto":
                    if len(normalized_targets) == 1:
                        pref.target_lang = normalized_targets[0]
                    elif len(normalized_targets) == len(AUDIO_LANG_ORDER):
                        pref.target_lang = "all"
                    else:
                        pref.target_lang = "custom"
        if mode is not None and mode in TRANSLATION_MODES:
            pref.mode = mode
        if auto_audio is not None:
            pref.auto_audio = auto_audio
        if show_notes is not None:
            pref.show_notes = show_notes
        if audio_lang_mode is not None and audio_lang_mode in AUDIO_LANG_MODES:
            pref.audio_lang_mode = audio_lang_mode
            if audio_lang_mode == "auto":
                pref.audio_langs = list(AUDIO_LANG_ORDER)
        if audio_langs is not None:
            normalized = normalize_audio_langs(audio_langs)
            if normalized:
                pref.audio_langs = normalized
                if audio_lang_mode != "auto":
                    pref.audio_lang_mode = "custom"
        if audio_voice is not None and audio_voice in AUDIO_VOICE_OPTIONS:
            pref.audio_voice = audio_voice
        if audio_rate is not None and audio_rate in AUDIO_RATE_OPTIONS:
            pref.audio_rate = audio_rate
        if bot_engine is not None and bot_engine in BOT_ENGINES:
            pref.bot_engine = bot_engine
        pref.validate()
        self._save()
        return pref

    def toggle_target_lang(self, user_id: int | str, lang_code: str) -> tuple[UserPreferences, bool]:
        """Toggle a translation target language; tapping a language in 'auto' mode starts custom selection."""
        pref = self.get_prefs(user_id)
        if lang_code not in AUDIO_LANG_ORDER:
            return pref, False
        if pref.target_lang == "auto":
            updated = [lang_code]
        else:
            current = list(pref.target_langs)
            if lang_code in current:
                if len(current) <= 1:
                    return pref, False
                updated = [code for code in current if code != lang_code]
            else:
                updated = [code for code in AUDIO_LANG_ORDER if code in set(current) | {lang_code}]
        return self.update_prefs(user_id, target_langs=updated), True

    def toggle_audio_lang(self, user_id: int | str, lang_code: str) -> tuple[UserPreferences, bool]:
        """Toggle a single pronunciation language while keeping at least one language selected."""
        pref = self.get_prefs(user_id)
        if lang_code not in AUDIO_LANG_ORDER:
            return pref, False
        if pref.audio_lang_mode == "auto":
            updated = [lang_code]
        else:
            current = list(pref.audio_langs)
            if lang_code in current:
                if len(current) <= 1:
                    return pref, False
                updated = [code for code in current if code != lang_code]
            else:
                updated = [code for code in AUDIO_LANG_ORDER if code in set(current) | {lang_code}]
        return self.update_prefs(user_id, audio_lang_mode="custom", audio_langs=updated), True

    def register_audio_clip(self, lang_code: str, text: str) -> str:
        """Store (lang_code, text) under a deterministic short token suitable for Telegram callback_data."""
        digest = hashlib.sha1(f"{lang_code}\0{text}".encode("utf-8")).hexdigest()[:12]
        self._audio_cache[digest] = (lang_code, text)
        self._audio_cache.move_to_end(digest)
        while len(self._audio_cache) > self._max_audio_cache:
            self._audio_cache.popitem(last=False)
        self._save_audio_clips()
        return digest

    def get_audio_clip(self, token: str) -> tuple[str, str] | None:
        clip = self._audio_cache.get(token)
        if clip is not None:
            self._audio_cache.move_to_end(token)
        return clip

    def register_message_context(
        self,
        *,
        text: str,
        source_lang: str,
        target_langs: list[str],
        mode: str,
        show_notes: bool,
        user_id: int | str = "default",
        header_prefix: str = "",
    ) -> str:
        """Store translation request context for in-place mode/note toggle callbacks."""
        raw_key = f"{user_id}|{source_lang}|{','.join(target_langs)}|{header_prefix}|{text}"
        token = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:10]
        self._msg_cache[token] = {
            "text": text,
            "source_lang": source_lang,
            "target_langs": list(target_langs),
            "mode": mode,
            "show_notes": show_notes,
            "header_prefix": header_prefix,
        }
        self._msg_cache.move_to_end(token)
        while len(self._msg_cache) > self._max_msg_cache:
            self._msg_cache.popitem(last=False)
        self._save_message_contexts()
        return token

    def get_message_context(self, token: str) -> dict[str, Any] | None:
        ctx = self._msg_cache.get(token)
        if ctx is not None:
            self._msg_cache.move_to_end(token)
        return ctx

    def update_message_context(
        self,
        token: str,
        *,
        mode: str | None = None,
        show_notes: bool | None = None,
    ) -> dict[str, Any] | None:
        ctx = self._msg_cache.get(token)
        if ctx is None:
            return None
        if mode is not None and mode in TRANSLATION_MODES:
            ctx["mode"] = mode
        if show_notes is not None:
            ctx["show_notes"] = show_notes
        self._msg_cache.move_to_end(token)
        self._save_message_contexts()
        return ctx
