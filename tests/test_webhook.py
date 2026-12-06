import base64
import hmac
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from src.main import REPLY_URL, app, send_reply

SECRET = "local-test-secret"
TOKEN = "local-test-access-token"
USER_ID = "test-line-user"
ADMIN_ID = "test-line-admin"


async def app_with_bindings(scope, receive, send):
    scope["env"] = SimpleNamespace(
        LINE_CHANNEL_SECRET=SECRET, LINE_CHANNEL_ACCESS_TOKEN=TOKEN
    )
    await app(scope, receive, send)


def sign(body):
    return base64.b64encode(hmac.digest(SECRET.encode(), body, "sha256")).decode()


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app_with_bindings)
        self.addCleanup(self.client.close)
        mock = patch("src.main.send_reply", new_callable=AsyncMock)
        self.reply = mock.start()
        self.addCleanup(mock.stop)
        sync = patch("src.main.append_attendance", new_callable=AsyncMock, return_value=True)
        self.sync = sync.start()
        self.addCleanup(sync.stop)
        roles = patch("src.main.LINE_ROLES", {USER_ID: "usr", ADMIN_ID: "admin"})
        roles.start()
        self.addCleanup(roles.stop)

    def post(self, events):
        events = [{"source": {"userId": USER_ID}, **event} for event in events]
        body = json.dumps({"events": events}, ensure_ascii=False).encode()
        return self.client.post(
            "/webhook", content=body, headers={"x-line-signature": sign(body)}
        )

    def test_health(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})

    def test_line_verification(self):
        self.assertEqual(self.post([]).status_code, 200)
        self.reply.assert_not_called()

    def test_invalid_signatures(self):
        body = b'{"events":[]}'
        for headers in ({}, {"x-line-signature": "invalid"},
                        {"x-line-signature": sign(body + b" ")}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.post(
                    "/webhook", content=body, headers=headers
                ).status_code, 401)
        self.reply.assert_not_called()

    def test_unauthorized_and_missing_id_cannot_punch(self):
        punch = {
            "type": "postback",
            "postback": {"data": "action=clock_in"},
            "replyToken": "test-reply",
        }
        unauthorized_text = {
            **punch,
            "type": "message",
            "message": {"type": "text", "text": "測試"},
            "source": {"userId": "unknown"},
        }
        with patch("builtins.print") as output:
            self.assertEqual(self.post([
                {**punch, "source": {"userId": "unknown"}},
                {**punch, "source": {"type": "group", "groupId": "test-group"}},
                unauthorized_text,
            ]).status_code, 200)
        output.assert_not_called()
        self.sync.assert_not_awaited()
        self.assertEqual(self.reply.await_count, 3)
        for request in self.reply.await_args_list:
            self.assertEqual(request.args, (TOKEN, "test-reply", "只限ray公司使用"))

    def test_admin_can_use_the_system(self):
        self.assertEqual(self.post([{
            "type": "message",
            "source": {"userId": ADMIN_ID},
            "message": {"type": "text", "text": "測試"},
            "replyToken": "test-reply",
        }]).status_code, 200)
        self.reply.assert_awaited_once_with(TOKEN, "test-reply", "測試")

    def test_my_id_is_available_to_unlisted_users_in_private_chat(self):
        user_id = "unlisted-user"
        for command in (
            {"type": "message", "message": {"type": "text", "text": "確認我的ID"}},
            {"type": "postback", "postback": {"data": "action=my_id"}},
        ):
            with self.subTest(command=command):
                self.assertEqual(self.post([{
                    **command,
                    "source": {"type": "user", "userId": user_id},
                    "replyToken": "test-reply",
                }]).status_code, 200)
                self.reply.assert_awaited_with(
                    TOKEN, "test-reply", f"你的 LINE 使用者 ID：{user_id}"
                )

    def test_my_id_does_not_disclose_id_in_shared_chats(self):
        for chat_type in ("group", "room"):
            with self.subTest(chat_type=chat_type):
                self.assertEqual(self.post([{
                    "type": "message",
                    "message": {"type": "text", "text": "確認我的ID"},
                    "source": {"type": chat_type, "userId": USER_ID},
                    "replyToken": "test-reply",
                }]).status_code, 200)
                self.reply.assert_awaited_with(
                    TOKEN, "test-reply", "請在官方帳號的一對一聊天室使用「確認我的ID」。"
                )

    def test_buttons(self):
        for action, label in (
            ("clock_in", "上班打卡"), ("clock_out", "下班打卡"),
            ("month_summary", "本月總覽"), ("today_hours", "本日總工時"),
        ):
            with self.subTest(action=action):
                self.assertEqual(self.post([{
                    "type": "postback", "replyToken": "test-reply",
                    "postback": {"data": f"action={action}"},
                }]).status_code, 200)
                self.reply.assert_awaited_with(
                    TOKEN, "test-reply", (
                        f"連線測試成功：收到「{label}」指令，已記錄到 Google 試算表。"
                        if action in ("clock_in", "clock_out")
                        else f"連線測試成功：收到「{label}」指令。"
                    )
                )

    def test_logs_only_verified_punches(self):
        punch = {
            "type": "postback",
            "postback": {"data": "action=clock_in"},
            "source": {"userId": "test-line-user"},
            "timestamp": 1767225600000,
            "webhookEventId": "test-event-id",
            "deliveryContext": {"isRedelivery": True},
            "replyToken": "test-reply",
        }
        clock_out = {**punch, "postback": {"data": "action=clock_out"}}
        summary = {**punch, "postback": {"data": "action=month_summary"}}
        body = json.dumps({"events": [punch]}).encode()
        with patch("builtins.print") as output:
            self.assertEqual(self.client.post("/webhook", content=body).status_code, 401)
            output.assert_not_called()
            self.assertEqual(self.post([punch, clock_out, summary]).status_code, 200)
        lines = [call.args[0] for call in output.call_args_list]
        logs = [json.loads(line) for line in lines]
        self.assertEqual([record["action"] for record in logs], ["clock_in", "clock_out"])
        self.assertEqual(logs[0]["event"], "attendance_punch")
        self.assertEqual(logs[0]["punched_at"], "2026-01-01T08:00:00.000+08:00")
        self.assertEqual(logs[0]["webhook_event_id"], "test-event-id")
        self.assertTrue(logs[0]["is_redelivery"])
        self.assertTrue(logs[0]["user_ref"])
        self.assertEqual(logs[0]["user_ref"], logs[1]["user_ref"])
        self.assertNotIn("test-line-user", lines[0])
        self.assertNotIn("test-reply", lines[0])
        self.assertEqual(self.sync.await_count, 2)
        _, user_ref, timestamp, label = self.sync.await_args_list[0].args
        self.assertEqual(user_ref, logs[0]["user_ref"])
        self.assertEqual(timestamp.isoformat(), "2026-01-01T08:00:00+08:00")
        self.assertEqual(label, "上班打卡")

    def test_echo(self):
        text = "打卡測試\n🙂"
        self.assertEqual(self.post([{
            "type": "message", "replyToken": "test-reply",
            "message": {"type": "text", "text": text},
        }]).status_code, 200)
        self.reply.assert_awaited_once_with(TOKEN, "test-reply", text)

    def test_unrelated_text_only_echoes(self):
        with patch("builtins.print") as output:
            for text in ("我忘了上班打卡", "上班打卡還是下班打卡？", "action=clock_in"):
                with self.subTest(text=text):
                    self.assertEqual(self.post([{
                        "type": "message",
                        "replyToken": "test-reply",
                        "message": {"type": "text", "text": text},
                    }]).status_code, 200)
                    self.reply.assert_awaited_with(TOKEN, "test-reply", text)
        output.assert_not_called()

    def test_text_punch_commands(self):
        for text, label, action in (
            ("上班打卡", "上班打卡", "clock_in"),
            (" 上班打卡囉～ ", "上班打卡", "clock_in"),
            ("下班打卡", "下班打卡", "clock_out"),
            ("下班打卡囉！", "下班打卡", "clock_out"),
        ):
            with self.subTest(text=text), patch("builtins.print") as output:
                self.assertEqual(self.post([{
                    "type": "message",
                    "replyToken": "test-reply",
                    "message": {"type": "text", "text": text},
                }]).status_code, 200)
                self.reply.assert_awaited_with(
                    TOKEN, "test-reply", f"連線測試成功：收到「{label}」指令，已記錄到 Google 試算表。"
                )
                output.assert_called_once()
                self.assertEqual(json.loads(output.call_args.args[0])["action"], action)

    def test_punch_logs_and_replies_without_google_settings(self):
        from src.google_sheets import append_attendance

        self.sync.side_effect = append_attendance
        with patch("builtins.print") as output:
            self.assertEqual(self.post([{
                "type": "message",
                "replyToken": "test-reply",
                "message": {"type": "text", "text": "下班打卡"},
            }]).status_code, 200)
        self.reply.assert_awaited_once_with(
            TOKEN, "test-reply", "連線測試成功：收到「下班打卡」指令。"
        )
        output.assert_called_once()
        record = json.loads(output.call_args.args[0])
        self.assertEqual(record["event"], "attendance_punch")
        self.assertEqual(record["action"], "clock_out")

    def test_punch_reports_a_sync_failure(self):
        from src.google_sheets import SheetsSyncError

        self.sync.side_effect = SheetsSyncError("Missing Sheets settings")
        self.assertEqual(self.post([{
            "type": "message",
            "replyToken": "test-reply",
            "message": {"type": "text", "text": "上班打卡"},
        }]).status_code, 200)
        self.reply.assert_awaited_once_with(
            TOKEN, "test-reply", "已收到打卡，但無法儲存到 Google 試算表。請聯絡管理員。"
        )

    def test_ignored_events(self):
        self.assertEqual(self.post([
            {"type": "follow", "replyToken": "test-reply"},
            {"type": "postback", "replyToken": "test-reply",
             "postback": {"data": "action=unknown"}},
            {"type": "postback", "mode": "standby", "replyToken": "test-reply",
             "postback": {"data": "action=clock_in"}},
        ]).status_code, 200)
        self.reply.assert_not_called()


class ReplyAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_request(self):
        fetch = AsyncMock(return_value=SimpleNamespace(ok=True, status=200))
        with patch.dict(sys.modules, {"workers": SimpleNamespace(fetch=fetch)}):
            await send_reply(TOKEN, "test-reply", "上班打卡")
        fetch.assert_awaited_once()
        request = fetch.await_args
        self.assertEqual(request.args, (REPLY_URL,))
        self.assertEqual(request.kwargs["method"], "POST")
        self.assertEqual(request.kwargs["headers"], {
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        })
        self.assertEqual(json.loads(request.kwargs["body"]), {
            "replyToken": "test-reply",
            "messages": [{"type": "text", "text": "上班打卡"}],
        })
