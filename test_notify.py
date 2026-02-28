"""Script temporal para testear notificaciones."""
import smtplib
from email.mime.text import MIMEText
from config import SMTP_CONFIG, TEAMS_WEBHOOK_URL, TEAMS_MONITOR_URL, TEAMS_SETUP_URL
import requests

# ── Test EMAIL ──
print("=== TEST EMAIL ===")
print("Server:", SMTP_CONFIG["server"], SMTP_CONFIG["port"])
print("User:", SMTP_CONFIG["user"])
try:
    with smtplib.SMTP(SMTP_CONFIG["server"], SMTP_CONFIG["port"], timeout=15) as s:
        s.ehlo()
        s.starttls()
        s.ehlo()
        s.login(SMTP_CONFIG["user"], SMTP_CONFIG["password"])
        msg = MIMEText("<h2>Test BOT OTRS</h2><p>Si ves esto, el email funciona.</p>", "html", "utf-8")
        msg["From"] = SMTP_CONFIG["user"]
        msg["To"] = "hugo.cisneros@oneseq.es"
        msg["Subject"] = "TEST BOT OTRS - Prueba email"
        s.send_message(msg)
        print("-> EMAIL ENVIADO OK")
except Exception as e:
    print("-> EMAIL ERROR:", e)

# ── Test TEAMS ──
print("\n=== TEST TEAMS ===")
print("URL:", TEAMS_WEBHOOK_URL[:60] + "..." if len(TEAMS_WEBHOOK_URL) > 60 else TEAMS_WEBHOOK_URL)
if TEAMS_WEBHOOK_URL:
    card = {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": [{
                    "type": "TextBlock",
                    "text": "🧪 **TEST BOT OTRS** — Si ves esto, el webhook funciona.",
                    "wrap": True,
                }],
            },
        }],
    }
    try:
        resp = requests.post(TEAMS_WEBHOOK_URL, json=card, timeout=10)
        print("-> HTTP status:", resp.status_code)
        print("-> Response:", resp.text[:200])
    except Exception as e:
        print("-> TEAMS ERROR:", e)
else:
    print("-> URL vacía, no se envía")

# ── Test TEAMS SETUP ──
print("\n=== TEST TEAMS SETUP ===")
if TEAMS_SETUP_URL:
    card = {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": [{
                    "type": "TextBlock",
                    "text": "🔧 **TEST SET-UP** — Si ves esto, el webhook de set-up funciona.",
                    "wrap": True,
                }],
            },
        }],
    }
    try:
        resp = requests.post(TEAMS_SETUP_URL, json=card, timeout=10)
        print("-> HTTP status:", resp.status_code)
        print("-> Response:", resp.text[:200])
    except Exception as e:
        print("-> SETUP ERROR:", e)
else:
    print("-> URL vacía, no se envía")
