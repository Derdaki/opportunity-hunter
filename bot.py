import os
import requests

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

message = """🤖 Opportunity Hunter

✅ GitHub Actions خدام
✅ Telegram مربوط
✅ البوت واجد

المرحلة الجاية: البحث الأوتوماتيكي على الفرص 🌍
"""

url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

response = requests.post(
    url,
    data={
        "chat_id": CHAT_ID,
        "text": message,
    },
    timeout=30,
)

print("Telegram status:", response.status_code)
print("Telegram response:", response.text)

response.raise_for_status()

print("Telegram message sent successfully.")
