"""Tests for language detection and routing."""

from src.language import (
    detect_language,
    format_audio_langs_label,
    format_target_langs_label,
    normalize_audio_langs,
    normalize_lang_code,
    parse_audio_command_args,
    parse_lang_command_args,
    parse_translation_command_args,
    resolve_target_languages,
)


def test_detect_vietnamese_with_diacritics():
    assert detect_language("Xin chào, hôm nay bạn khỏe không?") == "vi"
    assert detect_language("Tôi muốn học tiếng Trung") == "vi"


def test_detect_unaccented_vietnamese_and_avoid_english_false_positives():
    assert detect_language("toi muon hoc tieng anh") == "vi"
    assert detect_language("xin chao cam on nhieu") == "vi"
    assert detect_language("Please ban this item on the list") == "en"
    assert detect_language("I can go to the den on Monday") == "en"


def test_detect_chinese_and_mixed_text():
    assert detect_language("你好，今天天气怎么样？") == "zh-CN"
    assert detect_language("我喜欢学习英语") == "zh-CN"
    assert detect_language("今天我要去 study English") == "zh-CN"
    assert detect_language("Tôi muốn học English") == "vi"


def test_detect_english():
    assert detect_language("Hello, how are you today?") == "en"
    assert detect_language("She goes to school every morning.") == "en"


def test_detect_empty_defaults_to_vietnamese():
    assert detect_language("   ") == "vi"


def test_resolve_targets_auto():
    assert resolve_target_languages("vi", "auto") == ["en", "zh-CN"]
    assert resolve_target_languages("en", "auto") == ["vi"]
    assert resolve_target_languages("zh-CN", "auto") == ["vi"]


def test_resolve_targets_specific_custom_and_all():
    assert resolve_target_languages("vi", "en") == ["en"]
    assert resolve_target_languages("en", "en") == ["vi", "zh-CN"]
    assert resolve_target_languages("vi", "all") == ["en", "zh-CN"]
    assert resolve_target_languages("zh-CN", "custom", ["vi", "en"]) == ["vi", "en"]
    assert resolve_target_languages("vi", "custom", ["vi", "en"]) == ["en"]
    assert resolve_target_languages("en", "custom", ["en"]) == ["vi", "zh-CN"]
    assert resolve_target_languages("vi", "en,zh-CN") == ["en", "zh-CN"]


def test_parse_translation_command_args():
    assert parse_translation_command_args("zh Xin chào") == ("zh-CN", "Xin chào")
    assert parse_translation_command_args("EN hello world") == ("en", "hello world")
    assert parse_translation_command_args("en,zh Xin chào") == ("en,zh-CN", "Xin chào")
    assert parse_translation_command_args("he go home") == (None, "he go home")
    assert parse_translation_command_args("vi") == ("vi", "")
    assert parse_translation_command_args("   ") == (None, "")


def test_detect_language_ignores_urls():
    assert detect_language("Xem giúp mình link https://example.com/english-article nhé") == "vi"


def test_audio_language_normalization_and_command_args():
    assert normalize_lang_code("zh") == "zh-CN"
    assert normalize_lang_code("en-US") == "en"
    assert normalize_lang_code("unknown") is None

    assert normalize_audio_langs(["zh", "vi", "zh-CN"]) == ["vi", "zh-CN"]
    assert normalize_audio_langs("en,zh") == ["en", "zh-CN"]
    assert normalize_audio_langs("all") == ["vi", "en", "zh-CN"]
    assert normalize_audio_langs("") == []

    assert "Tất cả" in format_audio_langs_label(["vi", "en", "zh-CN"])
    assert "Tự động" in format_audio_langs_label(["vi", "en", "zh-CN"], "auto")
    assert "Tiếng Anh" in format_audio_langs_label(["en"])
    assert "Tự động" in format_target_langs_label("auto", ["vi", "en", "zh-CN"])
    assert "Tiếng Việt • 🇺🇸 Tiếng Anh" in format_target_langs_label("custom", ["vi", "en"])

    assert parse_lang_command_args("") == {}
    assert parse_lang_command_args("auto") == {"target_lang": "auto"}
    assert parse_lang_command_args("all") == {"target_lang": "all", "target_langs": ["vi", "en", "zh-CN"]}
    assert parse_lang_command_args("vi,en") == {"target_lang": "custom", "target_langs": ["vi", "en"]}
    assert parse_lang_command_args("zh") == {"target_lang": "zh-CN", "target_langs": ["zh-CN"]}
    assert parse_lang_command_args("auto en") is None
    assert parse_lang_command_args("invalid_xyz") is None

    assert parse_audio_command_args("") == {}
    assert parse_audio_command_args("auto") == {
        "audio_lang_mode": "auto",
        "audio_langs": ["vi", "en", "zh-CN"],
    }
    assert parse_audio_command_args("en male slow") == {
        "audio_lang_mode": "custom",
        "audio_langs": ["en"],
        "audio_voice": "male",
        "audio_rate": "slow",
    }
    assert parse_audio_command_args("off") == {"auto_audio": False}
    assert parse_audio_command_args("vi,zh on") == {
        "audio_lang_mode": "custom",
        "audio_langs": ["vi", "zh-CN"],
        "auto_audio": True,
    }
    assert parse_audio_command_args("auto en") is None
    assert parse_audio_command_args("invalid_xyz") is None
