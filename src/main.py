import base64
import hashlib
import hmac
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

if __package__:
    from .google_sheets import SheetsSyncError, append_attendance
else:
    from google_sheets import SheetsSyncError, append_attendance

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
logger = logging.getLogger(__name__)
REPLY_URL = "https://api.line.me/v2/bot/message/reply"
BUTTON_REPLIES = {
    "action=month_summary": "本月總覽",
    "action=today_hours": "本日總工時",
}
PUNCH_TEXT = re.compile(r"(上班打卡|下班打卡)(?:囉)?[!！。~～]*")
TAIPEI_TIME = timezone(timedelta(hours=8))


with Path(__file__).with_name("id.json").open(encoding="utf-8") as allowlist_file:
    allowlist = json.load(allowlist_file)
LINE_ROLES = {
    user_id: role
    for role in ("usr", "admin")
    for user_id in allowlist[role]
}


def check_line_id(event: dict) -> str | None:
    source = event.get("source")
    user_id = source.get("userId") if isinstance(source, dict) else None
    if isinstance(user_id, str) and user_id:
        return LINE_ROLES.get(user_id)
    return None


def my_line_id_reply(event: dict) -> str | None:
    if event.get("type") == "message":
        message = event.get("message")
        if not isinstance(message, dict) or message.get("type") != "text":
            return None
        text = message.get("text")
        if not isinstance(text, str) or text.strip().casefold() != "確認我的id":
            return None
    elif event.get("type") == "postback":
        postback = event.get("postback")
        if not isinstance(postback, dict) or postback.get("data") != "action=my_id":
            return None
    else:
        return None

    source = event.get("source")
    if not isinstance(source, dict) or source.get("type") != "user":
        return "請在官方帳號的一對一聊天室使用「確認我的ID」。"
    user_id = source.get("userId")
    if not isinstance(user_id, str) or not user_id:
        return "目前無法取得你的 LINE 使用者 ID。"
    return f"你的 LINE 使用者 ID：{user_id}"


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


async def record_attendance(env, event: dict, action: str, label: str) -> str:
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
    record["message"] = f"{label} {record['punched_at'] or record['received_at']} ({user_ref})"
    serialized = json.dumps(record, ensure_ascii=False)
    try:
        from js import JSON, console
    except ImportError:
        print(serialized)
    else:
        console.log(JSON.parse(serialized))

    try:
        synced = await append_attendance(env, user_ref, punched_at or received_at, label)
    except SheetsSyncError as error:
        logger.warning("Attendance sync failed: %s", error)
        return "已收到打卡，但無法儲存到 Google 試算表。請聯絡管理員。"
    reply = f"連線測試成功：收到「{label}」指令"
    if synced:
        reply += "，已記錄到 Google 試算表"
    return reply + "。"


async def clock_in(env, event: dict) -> str:
    return await record_attendance(env, event, action="clock_in", label="上班打卡")


async def clock_out(env, event: dict) -> str:
    return await record_attendance(env, event, action="clock_out", label="下班打卡")


async def handle_event(env, event: dict) -> str | None:
    if event.get("type") == "postback":
        postback = event.get("postback")
        data = postback.get("data") if isinstance(postback, dict) else None
        if data == "action=clock_in":
            return await clock_in(env, event)
        if data == "action=clock_out":
            return await clock_out(env, event)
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
                        return await clock_in(env, event)
                    return await clock_out(env, event)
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
        text = my_line_id_reply(event)
        if text is None:
            if check_line_id(event) is None:
                text = "只限ray公司使用"
            else:
                text = await handle_event(env, event)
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
