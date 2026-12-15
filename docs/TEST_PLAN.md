# 📋 Kế hoạch Kiểm thử Toàn diện — Milo Dịch Thuật

Tài liệu này mô tả chiến lược kiểm thử **4 tầng** cho **Milo Dịch Thuật** (Telegram Bot + TeleWeb + TTS phát âm đa ngôn ngữ), đảm bảo mọi nâng cấp về dịch thuật, sửa ngữ pháp, chọn ngôn ngữ phát âm, giọng đọc/tốc độ, và vận hành Cloud đều được kiểm chứng trước khi phát hành.

---

## 1. Phạm vi & Mục tiêu kiểm thử

| Phân hệ | Chức năng trọng tâm | Tiêu chí đạt |
|---|---|---|
| **Nhận diện & định tuyến ngôn ngữ** (`src/language.py`) | Phát hiện `vi` / `en` / `zh-CN` (kể cả không dấu, trộn ngôn ngữ, chứa URL), chuẩn hóa `audio_langs`, phân tích tham số `/dich`, `/fix`, `/speak`, `/audio`, tạo diff `<s>...</s>` an toàn | 100% testcase nhận diện & phân tích tham số chính xác, không XSS/lỗi thẻ HTML |
| **Cấu hình & Trạng thái** (`src/config.py`, `src/state.py`) | Đọc cấu hình môi trường (`DEFAULT_AUDIO_LANGS`, `DEFAULT_AUDIO_VOICE`, `DEFAULT_AUDIO_RATE`, Cloud Webhook), lưu trữ JSON an toàn (atomic write), giữ tối thiểu 1 ngôn ngữ phát âm khi toggle | Reload lại `UserStateStore` giữ nguyên toàn bộ tùy chọn & cache token |
| **Lõi dịch & AI/Fallback** (`src/translator.py`) | Chế độ `normal` / `grammar` / `both`, fallback miễn phí (GTX → clients5 → Bing → MyMemory → LanguageTool EN), fallback AI (Gemini ↔ OpenAI), bỏ qua key mẫu/lỗi auth 400-403 ngay lập tức, chuẩn hóa key `zh`/`zh-cn`, LRU cache, STT Voice | Không lỗi ngoại lệ khi mạng/key lỗi, cache hit chính xác giữa `both`/`normal`/`grammar` |
| **Âm thanh TTS** (`src/tts.py`) | Tạo MP3 trong RAM với `edge-tts` (`female`/`male`, tốc độ `slow`/`normal`/`fast`), fallback `gTTS` (kèm `slow=True`), cache theo `(lang, voice, rate, text)`, lọc ngôn ngữ phát âm `resolve_auto_audio_items` | Đầu ra là MP3 hợp lệ (`ID3` hoặc MPEG sync), tôn trọng `audio_langs` & fallback câu gốc khi chỉ chọn ngôn ngữ nguồn |
| **Telegram Bot** (`src/bot.py`) | Lệnh `/start`, `/help`, `/lang`, `/mode`, `/audio [args]`, `/speak [lang]`, `/dich`, `/fix`, `/status`; inline callbacks (`toggle_audio_lang`, `set_audio_langs:all`, `set_audio_voice`, `set_audio_rate`, `msg_mode`, `msg_notes`, `tts`); Inline Query; Voice Note; bảo vệ nhóm chat; `error_handler` | Toàn bộ handler, callback, reply, inline và audio filtering hoạt động đúng |
| **TeleWeb & Cloud Webhook** (`src/web.py`, `src/static/*`) | `/`, `/api/health`, `/api/status`, `/api/prefs` (kèm `audio_langs`, `audio_voice`, `audio_rate`), `/api/chat` (`/speak`, `/audio`, `/dich`, `/fix`, `/notes`, `suppress_auto_audio`), `/api/audio/{token}?voice=&rate=`, `/api/tts`, `/telegram/webhook` (xác thực secret token) | HTTP status code chuẩn (`200`, `400`, `403`, `404`), UI đồng bộ trạng thái & phát âm đúng |

---

## 2. Ma trận Kiểm thử 4 Tầng

### Tầng 1 — Unit Tests (`pytest`)
- **File**: [tests/test_language.py](file:///D:/BOT_CHAT_DICH_THUAT/tests/test_language.py), [tests/test_translator_and_tts.py](file:///D:/BOT_CHAT_DICH_THUAT/tests/test_translator_and_tts.py)
- **Các nhóm ca kiểm thử**:
  1. **Language & Command Parsing**:
     - `TC-LANG-01`: Tiếng Việt có dấu, Tiếng Việt không dấu, tránh nhận nhầm từ đồng âm Tiếng Anh (`ban`, `on`, `an`, `can`).
     - `TC-LANG-02`: Văn bản chứa URL (`"Xem link https://example.com/english-page giúp mình nhé"` → `vi`).
     - `TC-LANG-03`: Tiếng Trung Giản thể/Phồn thể và văn bản trộn Trung–Anh.
     - `TC-LANG-04`: `normalize_audio_langs` & `parse_audio_command_args` (`/audio en`, `/audio vi,zh`, `/audio male slow`, `/audio all`, tham số sai trả `None`).
  2. **State & Persistence**:
     - `TC-STATE-01`: Lưu & nạp lại `audio_langs`, `audio_voice`, `audio_rate`, `target_lang`, `mode`, `auto_audio`, `show_notes`.
     - `TC-STATE-02`: `toggle_audio_lang` cho phép bật/tắt linh hoạt và chặn tắt ngôn ngữ cuối cùng.
     - `TC-STATE-03`: Atomic JSON write không để lại file `.tmp` tồn đọng.
  3. **Translator & AI Resilience**:
     - `TC-TR-01`: `_parse_ai_json` tách JSON kể cả khi có text thừa/code fence và chuẩn hóa key `zh`/`zh-cn` → `zh-CN`.
     - `TC-TR-02`: `_call_gemini_parts` dừng vòng model ngay khi gặp HTTP `400`/`401`/`403` (tránh trễ mạng), nhưng thử tiếp model dự phòng khi gặp `503`.
     - `TC-TR-03`: `_call_ai_raw` bỏ qua key placeholder (`your_...`), hỗ trợ fallback sang OpenAI khi Gemini lỗi (hoặc ngược lại).
     - `TC-TR-04`: Free fallback + LanguageTool EN + LRU cache giữa `both` → `normal` / `grammar`.
  4. **TTS & Audio Language Filter**:
     - `TC-TTS-01`: `TTSService.synthesize` chọn đúng giọng Nữ/Nam (`edge_voice` vs `edge_voice_alt`) và tốc độ (`-20%`, `+0%`, `+15%`).
     - `TC-TTS-02`: Cache tách biệt theo `(lang_code, voice_gender, rate, text)`.
     - `TC-TTS-03`: Fallback sang `gTTS(..., slow=True)` khi `rate="slow"` và `edge-tts` thất bại.
     - `TC-TTS-04`: `resolve_auto_audio_items` lọc đúng theo `audio_langs` (ví dụ `vi -> en, zh-CN` chỉ đọc `en` khi chọn `["en"]`; `en -> vi` đọc câu gốc tiếng Anh đã sửa khi chỉ chọn `["en"]`).

### Tầng 2 — Integration Tests (`pytest` với mock Telegram & `aiohttp.test_utils`)
- **File**: [tests/test_translator_and_tts.py](file:///D:/BOT_CHAT_DICH_THUAT/tests/test_translator_and_tts.py), [tests/test_web.py](file:///D:/BOT_CHAT_DICH_THUAT/tests/test_web.py)
- **Các ca kiểm thử**:
  1. `TC-BOT-01`: `/audio` hiển thị bảng chọn ngôn ngữ phát âm, giọng đọc, tốc độ; `/audio en male slow` cập nhật ngay cấu hình.
  2. `TC-BOT-02`: Callback `toggle_audio_lang:*`, `set_audio_langs:all`, `set_audio_voice:*`, `set_audio_rate:*`, bảo vệ không cho tắt hết toàn bộ ngôn ngữ.
  3. `TC-BOT-03`: `/speak en Good morning` và `/speak` khi reply tin nhắn tổng hợp & gửi audio đúng ngôn ngữ/giọng/tốc độ.
  4. `TC-BOT-04`: Tự động phát âm trong `_process_translation_request` chỉ gửi các ngôn ngữ thuộc `prefs.audio_langs` (nhưng vẫn giữ nút bấm `🔊` cho người dùng bấm nghe thủ công khi cần).
  5. `TC-BOT-05`: `build_application()` đăng ký đủ command handlers (`/speak`, `/audio`, `/dich`, `/fix`, ...) và `error_handler`.
  6. `TC-WEB-01`: `/api/status`, `/api/prefs` kiểm tra hợp lệ `audio_langs`, `audio_voice`, `audio_rate` (và từ chối giá trị rỗng/sai với HTTP `400`).
  7. `TC-WEB-02`: `/api/chat` hỗ trợ `/speak`, `/audio en male slow`, lọc `auto_audio_urls` theo `audio_langs`, và `/api/audio/{token}?voice=male&rate=slow` cache tách biệt theo tham số.
  8. `TC-WEB-03`: `/api/tts` nhận `voice` & `rate`; `/telegram/webhook` trả `403` khi sai secret, `400` khi JSON lỗi, `200` khi hợp lệ.

### Tầng 3 — Live Smoke Tests (`scripts/verify_features.py` & `test_features.bat`)
- **Lệnh chạy**: `.\test_features.bat --no-pause`
- **Kiểm tra thực tế với mạng thật**:
  1. Dịch thực tế 3 ngôn ngữ (`vi`, `en`, `zh-CN`) qua đủ 3 chế độ (`normal`, `both`, `grammar`).
  2. Kiểm tra LanguageTool EN thật.
  3. Kiểm tra tạo MP3 TTS thật cho cả 3 ngôn ngữ ở cả giọng mặc định lẫn tùy chỉnh (`male` / `slow`).
  4. Khởi tạo `TeleWebApp` live: kiểm tra `/`, `/api/health`, `/api/prefs` (chọn chỉ `en`), `/api/chat`, `/api/chat` với `/speak`, và tải về byte MP3 hợp lệ từ `/api/audio/...`.

### Tầng 4 — Kiểm thử End-to-End (Local TeleWeb Live & Cloud / `web.telegram.org`)
1. Khởi chạy server thực tế (`main.py --mode web --no-browser` hoặc trên Render Cloud).
2. Kiểm tra trên trình duyệt TeleWeb:
   - Bấm bật/tắt từng viên chọn ngôn ngữ phát âm (`🇻🇳 Việt`, `🇺🇸 Anh`, `🇨🇳 Trung`), đổi giọng Nam/Nữ, tốc độ Chậm/Chuẩn/Nhanh.
   - Gửi câu Tiếng Việt → xác nhận chỉ tự phát âm đúng ngôn ngữ đã chọn, đồng thời đổi chế độ `⚡ Thường` / `✨ Chuẩn` ngay trên bong bóng chat.
   - Gửi `/speak zh 你好世界` → xác nhận phát âm chuẩn Tiếng Trung.
3. Kiểm tra trên Telegram Web (`web.telegram.org`):
   - Nhắn `/audio` → bấm toggle từng ngôn ngữ, đổi giọng, đổi tốc độ.
   - Nhắn `/speak en How are you doing today?` → nhận MP3 phát âm trực tiếp.
   - Gửi câu Tiếng Việt khi đang chỉ bật phát âm Tiếng Anh → xác nhận bot chỉ gửi 1 file MP3 Tiếng Anh (vẫn giữ nút bấm nghe Tiếng Trung).
   - Kiểm tra Inline Mode (`@bot ...`) và Voice Note.

---

## 3. Lịch chạy kiểm thử chuẩn mỗi lần sửa mã

```powershell
# Bước 1: Chạy toàn bộ Unit + Integration + Live Smoke
.\test_features.bat --no-pause

# Bước 2: Chạy server TeleWeb kiểm tra live HTTP
.\.venv\Scripts\python.exe main.py --mode web --no-browser --port 18765
```
Mọi thay đổi chỉ được xem là hoàn tất khi `pytest` đạt **100% PASS** (không bỏ qua assertion) và `scripts/verify_features.py` kết thúc với mã thoát `0`.
