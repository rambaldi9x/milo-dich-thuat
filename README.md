# 🤖 Milo Dịch Thuật — TeleWeb Chatbot & Telegram Bot

Chatbot **TeleWeb** (giao diện web phong cách Telegram Web) và **Telegram Bot** hỗ trợ dịch **3 ngôn ngữ**: 🇻🇳 **Tiếng Việt**, 🇺🇸 **Tiếng Anh**, 🇨🇳 **Tiếng Trung**.

## ✨ Tính năng

1. **💬 Giao diện TeleWeb & Telegram Mini App**: Chạy ngay trên trình duyệt tại `http://127.0.0.1:8765` hoặc nhúng làm **Telegram Mini App** ngay bên trong `web.telegram.org` (nút **🌐 TeleWeb** cạnh ô chat, lệnh `/app`, đồng bộ cấu hình 1:1 qua `initData` HMAC-SHA256 và nút **📨 Gửi vào Telegram**). Hỗ trợ chuyển đổi **🤖 Milo AI / ⚡ Milo Basic** ngay ở sidebar & header, giao diện Sáng/Tối và câu mẫu nhanh.
2. **⚡ Dịch thông thường**: Dịch nhanh, sát nghĩa gốc.
3. **✨ Dịch chuẩn ngữ pháp**: Tự động kiểm tra & sửa lỗi ngữ pháp câu gốc (kèm gạch bỏ lỗi sai `<s>` và khung `code` chạm để sao chép), dịch lại tự nhiên và chuẩn ngữ pháp, kèm Pinyin (cho Tiếng Trung) và ghi chú ngữ pháp bằng Tiếng Việt.
4. **🔊 Chọn linh hoạt ngôn ngữ dịch & phát âm theo yêu cầu**: Bật/tắt linh hoạt từng ngôn ngữ (**Việt / Anh / Trung**) kèm nút **🌐 Tự động** cho cả phần **Dịch** (`/lang`) và **Phát âm** (`/audio`). Mặc định **không tự gửi file MP3** sau mỗi tin nhắn dịch để giữ khung chat gọn gàng — chỉ phát âm khi bạn bấm nút **🔊**, gõ `/speak [vi|en|zh] <câu>`, hoặc chủ động bật lại tự động phát; hỗ trợ giọng Nữ/Nam, tốc độ Chậm/Chuẩn/Nhanh và nhận **tin nhắn thoại (Voice)**.
5. **🔄 Đổi chế độ tại chỗ & Inline Mode**: Chuyển nhanh `⚡ Thường` / `✨ Chuẩn` / `🔄 Cả hai` / `🙈 Ẩn ghi chú` ngay dưới mỗi tin nhắn; hỗ trợ gõ `@milo_dich_thuat_2026_bot <câu>` ngay trong bất kỳ khung chat nào trên Telegram Web.

---

## 📁 Cấu trúc thư mục

```text
D:\BOT_CHAT_DICH_THUAT
├── main.py               # Điểm khởi chạy (Cloud Webhook / Polling + TeleWeb)
├── Dockerfile            # Triển khai Cloud (Koyeb, Railway, Cloud Run, VPS...)
├── render.yaml           # Cấu hình deploy 1-click lên Render (gói Free)
├── Procfile              # Lệnh khởi chạy cho Railway / Heroku / Buildpack
├── runtime.txt           # Phiên bản Python cho Cloud
├── run_teleweb.bat       # Mở ngay Chatbot TeleWeb trên trình duyệt
├── run_bot.bat           # Chạy TeleWeb (và Telegram Bot nếu đã điền token)
├── test_features.bat     # Chạy pytest + kiểm tra tính năng thực tế
├── requirements.txt      # Thư viện Python
├── .env.example          # Mẫu biến môi trường
├── src/
│   ├── config.py         # Cấu hình ngôn ngữ, chế độ, AI provider, web host/port
│   ├── language.py       # Nhận diện Việt / Anh / Trung & định tuyến ngôn ngữ đích
│   ├── state.py          # Lưu tùy chọn người dùng & cache audio nút bấm
│   ├── translator.py     # Dịch thông thường + sửa chuẩn ngữ pháp (Gemini/OpenAI + Fallback miễn phí)
│   ├── telegram_webapp.py # Xác thực HMAC-SHA256 Telegram Mini App initData
│   ├── tts.py            # Tạo âm thanh phát âm (edge-tts + gTTS)
│   ├── web.py            # Máy chủ TeleWeb (REST API + phục vụ giao diện web)
│   ├── static/           # Giao diện TeleWeb (HTML/CSS/JS)
│   └── bot.py            # Handler Telegram, menu Inline & ReplyKeyboard
└── tests/                # Unit & integration tests
```

---

## 🚀 Cách chạy nhanh nhất

### Cách 1: Dùng ngay Chatbot TeleWeb (không cần token Telegram)
Nhấp đúp **`run_teleweb.bat`** — ứng dụng tự khởi động máy chủ tại `http://127.0.0.1:8765` và tự mở trình duyệt để bạn chat trực tiếp với **Milo Dịch Thuật**.

### Cách 2: Chạy song song TeleWeb + Telegram Bot thật
1. Mở Telegram, tìm **@BotFather**, gửi `/newbot` để lấy **HTTP API Token**.
2. Mở file `.env` (tạo từ `.env.example`), điền `TELEGRAM_BOT_TOKEN=...`
   - *(Khuyến nghị)* Điền thêm `GEMINI_API_KEY=...` hoặc `OPENAI_API_KEY=...` để sửa ngữ pháp thông minh nhất cho cả Việt / Anh / Trung (nếu chưa có key vẫn dùng chuỗi dịch & kiểm tra ngữ pháp miễn phí).
3. Nhấp đúp **`run_bot.bat`** (hoặc chạy `.\.venv\Scripts\python.exe main.py`).

### Kiểm tra toàn bộ tính năng
Nhấp đúp **`test_features.bat`** để chạy toàn bộ `pytest` và kiểm tra thực tế dịch thuật + âm thanh + TeleWeb.

---

## ☁️ Đưa Bot lên Cloud để chat trên Telegram Web (`web.telegram.org`) 24/7

Dự án đã cấu hình sẵn để chạy ổn định trên Cloud (không cần bật máy tính cá nhân):
- Tự nhận biến môi trường `PORT` và bind `0.0.0.0:$PORT` cho Cloud Web Service.
- Tự bật **Telegram Webhook** khi có `RENDER_EXTERNAL_URL` / `RAILWAY_PUBLIC_DOMAIN` / `KOYEB_PUBLIC_DOMAIN` / `TELEGRAM_WEBHOOK_URL` (giúp bot tự thức dậy ngay khi có tin nhắn từ `web.telegram.org`), hoặc tự chạy **Polling** nếu không dùng Webhook.
- Tích hợp sẵn endpoint kiểm tra sức khỏe `/api/health` và tự đăng ký menu lệnh `/` trên Telegram.

### Cách deploy miễn phí lên Render (khuyến nghị)
1. Mở [web.telegram.org](https://web.telegram.org), tìm **@BotFather**, gõ `/newbot` để tạo bot và lấy `TELEGRAM_BOT_TOKEN`.
2. Đẩy thư mục dự án này lên một repository **GitHub** (file `.gitignore` đã loại trừ sẵn `.env`, `.venv`, `.cache`).
3. Đăng nhập [Render](https://render.com) → chọn **New +** → **Blueprint** (hoặc **Web Service**) và kết nối repository GitHub vừa tạo (Render sẽ tự đọc file `render.yaml`).
4. Ở mục **Environment Variables**, điền:
   - `TELEGRAM_BOT_TOKEN` = token lấy từ `@BotFather`
   - `GEMINI_API_KEY` = key từ [Google AI Studio](https://aistudio.google.com/apikey) *(tùy chọn, giúp sửa ngữ pháp + Pinyin chuẩn hơn)*
5. Nhấn **Deploy**. Khi trạng thái chuyển sang **Live**:
   - Kiểm tra `https://<tên-app>.onrender.com/api/health` thấy `"ok": true` và `"bot_mode": "webhook"`.
   - Mở **[web.telegram.org](https://web.telegram.org)**, tìm tên `@username` bot của bạn và gửi `/start` để dùng ngay!

### Deploy bằng Docker / Railway / Koyeb
- **Railway / Koyeb / Fly.io**: Kết nối repo GitHub (nền tảng sẽ tự dùng `Dockerfile` hoặc `Procfile`), thêm biến môi trường `TELEGRAM_BOT_TOKEN` (và `GEMINI_API_KEY` nếu có), rồi Deploy.

---

## 💬 Các lệnh hỗ trợ (trong TeleWeb & Telegram)

- `/start` — Bắt đầu & hiển thị chào mừng
- `/app` — Mở giao diện TeleWeb Mini App ngay trong Telegram (`web.telegram.org`)
- `/dich [vi|en|zh] <câu>` — Dịch nhanh câu hoặc Reply vào tin nhắn cần dịch (hỗ trợ cả trong nhóm)
- `/fix <câu>` — Sửa lỗi ngữ pháp & dịch chuẩn (hoặc Reply rồi gõ `/fix`)
- `/speak [vi|en|zh] <câu>` — Phát âm trực tiếp văn bản theo ngôn ngữ chọn (hoặc Reply rồi gõ `/speak`)
- `/lang [auto|all|vi,en|...]` — Bật/tắt linh hoạt từng ngôn ngữ đích (Việt / Anh / Trung) hoặc chọn Tự động
- `/mode` — Chọn chế độ (`Dịch thông thường`, `Dịch chuẩn ngữ pháp`, `Cả hai chế độ`)
- `/engine [ai|basic]` — Chuyển đổi giữa **🤖 Milo AI** (Gemini/OpenAI) và **⚡ Milo Basic** (Google + LanguageTool EN miễn phí)
- `/audio [auto|all|vi,zh|male|slow|on|off]` — Chọn ngôn ngữ phát âm, giọng đọc (Nữ/Nam), tốc độ & bật/tắt tự động gửi MP3 (mặc định tắt)
- `/status` — Xem cấu hình hiện tại
- `/help` — Hướng dẫn sử dụng
- **Kế hoạch kiểm thử**: Xem chi tiết tại [docs/TEST_PLAN.md](docs/TEST_PLAN.md)
- **Inline Mode**: Gõ `@milo_dich_thuat_2026_bot nội dung` ở bất kỳ cuộc trò chuyện nào trên Telegram / `web.telegram.org`
