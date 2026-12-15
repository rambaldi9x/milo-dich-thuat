"""Tests for language detection and routing."""

from src.language import (
    detect_language,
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


def test_resolve_targets_specific_and_all():
    assert resolve_target_languages("vi", "en") == ["en"]
    assert resolve_target_languages("en", "en") == ["vi", "zh-CN"]
    assert resolve_target_languages("vi", "all") == ["en", "zh-CN"]


def test_parse_translation_command_args():
    assert parse_translation_command_args("zh Xin chào") == ("zh-CN", "Xin chào")
    assert parse_translation_command_args("EN hello world") == ("en", "hello world")
    assert parse_translation_command_args("he go home") == (None, "he go home")
    assert parse_translation_command_args("vi") == ("vi", "")
    assert parse_translation_command_args("   ") == (None, "")
