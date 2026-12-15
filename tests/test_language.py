"""Tests for language detection and routing."""

from src.language import detect_language, resolve_target_languages


def test_detect_vietnamese_with_diacritics():
    assert detect_language("Xin chào, hôm nay bạn khỏe không?") == "vi"
    assert detect_language("Tôi muốn học tiếng Trung") == "vi"


def test_detect_chinese():
    assert detect_language("你好，今天天气怎么样？") == "zh-CN"
    assert detect_language("我喜欢学习英语") == "zh-CN"


def test_detect_english():
    assert detect_language("Hello, how are you today?") == "en"
    assert detect_language("She goes to school every morning.") == "en"


def test_resolve_targets_auto():
    assert resolve_target_languages("vi", "auto") == ["en", "zh-CN"]
    assert resolve_target_languages("en", "auto") == ["vi"]
    assert resolve_target_languages("zh-CN", "auto") == ["vi"]


def test_resolve_targets_specific_and_all():
    assert resolve_target_languages("vi", "en") == ["en"]
    assert resolve_target_languages("en", "en") == ["vi", "zh-CN"]
    assert resolve_target_languages("vi", "all") == ["en", "zh-CN"]
