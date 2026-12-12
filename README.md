# SocialCheck
Python 3.10+; Instagram V8 + Facebook V2.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
read -rs -p "BOT_TOKEN: " BOT_TOKEN; echo; export BOT_TOKEN
export USE_BROWSER=1
python bot.py
```
Dừng bot cũ dùng cùng token trước khi chạy. Dùng token mới từ BotFather. SHEET_URL là tùy chọn, chỉ ghi Instagram theo cấu trúc cũ; không ghi Facebook. Instagram giữ bộ lọc theo ngày tháng trước và không có views trong bản gốc. Facebook hiển thị trạng thái 30 ngày, không tự loại. Kết quả Instagram và Facebook chia nhóm, giữ STT. Facebook followers/username chưa xác nhận trên máy chủ. Không hỗ trợ Threads. Không đưa token hoặc URL Sheet lên GitHub.
