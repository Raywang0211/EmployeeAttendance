import base64
import hashlib
import hmac
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Request

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
logger = logging.getLogger(__name__)
REPLY_URL = "https://api.line.me/v2/bot/message/reply"
BUTTON_REPLIES = {
    "action=month_summary": "本月總覽",
    "action=today_hours": "本日總工時",
}
PUNCH_TEXT = re.compile(r"(上班打卡|下班打卡)(?:囉)?[!！。~～]*")
TAIPEI_TIME = timezone(timedelta(hours=8))


async def send_reply(access_token: str, reply_token: str, text: str) -> None:
    from workers import fetch

    response = await fetch(
        REPLY_URL,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        body=json.dumps({
            "replyToken": reply_token,
            "messages": [{"type": "text", "text": text}],
        }),
    )
    if not response.ok:
        logger.warning("LINE Reply API returned HTTP %s", response.status)
        raise HTTPException(502, "LINE reply failed")


def log_attendance(event: dict, action: str, label: str) -> None:
    source = event.get("source")
    user_id = source.get("userId") if isinstance(source, dict) else None
    user_ref = (
        hashlib.sha256(user_id.encode()).hexdigest()[:16]
        if isinstance(user_id, str) and user_id else None
    )
    received_at = datetime.now(TAIPEI_TIME)
    timestamp = event.get("timestamp")
    punched_at = None
    if type(timestamp) is int and timestamp >= 0:
        try:
            punched_at = datetime.fromtimestamp(timestamp / 1000, TAIPEI_TIME)
        except (OverflowError, OSError, ValueError):
            pass

    delivery = event.get("deliveryContext")
    event_id = event.get("webhookEventId")
    record = {
        "event": "attendance_punch",
        "action": action,
        "label": label,
        "punched_at": punched_at.isoformat(timespec="milliseconds") if punched_at else None,
        "received_at": received_at.isoformat(timespec="milliseconds"),
        "user_ref": user_ref,
        "webhook_event_id": event_id if isinstance(event_id, str) else None,
        "is_redelivery": isinstance(delivery, dict) and delivery.get("isRedelivery") is True,
    }
    print(json.dumps(record, ensure_ascii=False))


def clock_in(event: dict) -> str:
    log_attendance(event, action="clock_in", label="上班打卡")
    return "連線測試成功：收到「上班打卡」指令。"


def clock_out(event: dict) -> str:
    log_attendance(event, action="clock_out", label="下班打卡")
    return "連線測試成功：收到「下班打卡」指令。"


def handle_event(event: dict) -> str | None:
    if event.get("type") == "postback":
        postback = event.get("postback")
        data = postback.get("data") if isinstance(postback, dict) else None
        if data == "action=clock_in":
            return clock_in(event)
        if data == "action=clock_out":
            return clock_out(event)
        label = BUTTON_REPLIES.get(data) if isinstance(data, str) else None
        if label:
            return f"連線測試成功：收到「{label}」指令。"

    if event.get("type") == "message":
        message = event.get("message")
        if isinstance(message, dict) and message.get("type") == "text":
            text = message.get("text")
            if isinstance(text, str) and text:
                punch = PUNCH_TEXT.fullmatch(text.strip())
                if punch:
                    if punch[1] == "上班打卡":
                        return clock_in(event)
                    return clock_out(event)
                # LINE's text message limit is 5,000 UTF-16 code units.
                return text.encode("utf-16-le")[:10000].decode("utf-16-le", errors="ignore")

    return None


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/webhook")
async def webhook(request: Request):
    env = request.scope.get("env")
    secret = getattr(env, "LINE_CHANNEL_SECRET", None)
    if not isinstance(secret, str) or not secret:
        raise HTTPException(503, "Webhook is not configured")

    body = await request.body()
    signature = request.headers.get("x-line-signature", "").encode("latin-1")
    expected = base64.b64encode(hmac.digest(secret.encode(), body, hashlib.sha256))
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(401, "Invalid LINE signature")

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Invalid JSON") from None
    events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        raise HTTPException(400, "Invalid LINE events")

    for event in events:
        if not isinstance(event, dict) or event.get("mode") == "standby":
            continue
        text = handle_event(event)
        reply_token = event.get("replyToken")
        if not isinstance(reply_token, str) or not reply_token:
            continue
        if text is None:
            continue
        access_token = getattr(env, "LINE_CHANNEL_ACCESS_TOKEN", None)
        if not isinstance(access_token, str) or not access_token:
            raise HTTPException(503, "LINE reply is not configured")
        await send_reply(access_token, reply_token, text)

    return {"status": "ok"}


# Cloudflare supplies workers at runtime. The ASGI app also runs in local tests.
try:
    from workers import asgi
except ModuleNotFoundError as exc:
    if exc.name != "workers":
        raise
else:
    Default = asgi.entrypoint(app)
