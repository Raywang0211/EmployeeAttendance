import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from src.google_sheets import append_attendance


class SheetsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = SimpleNamespace(
            GOOGLE_SHEETS_SPREADSHEET_ID="test-sheet",
            GOOGLE_SERVICE_ACCOUNT_JSON="test-credentials",
        )
        self.timestamp = datetime.fromisoformat("2026-12-06T09:00:01+08:00")
        self.token = self.enterContext(patch(
            "src.google_sheets.service_account_token", new_callable=AsyncMock,
            return_value="test-token",
        ))
        self.request = self.enterContext(patch(
            "src.google_sheets.sheets_request", new_callable=AsyncMock,
        ))

    def tab_lookup(self, *titles):
        return SimpleNamespace(ok=True, json=AsyncMock(return_value={
            "sheets": [{"properties": {"title": title}} for title in titles],
        }))

    async def test_first_punch_creates_distinct_user_tab_with_header_and_row(self):
        self.request.side_effect = [
            self.tab_lookup("usr_bbbbbbbbbbbbbbbb"), SimpleNamespace(ok=True),
        ]
        await append_attendance(self.env, "aaaaaaaaaaaaaaaa", self.timestamp, "上班打卡")
        create = self.request.await_args
        self.assertTrue(create.args[0].endswith("/test-sheet:batchUpdate"))
        add_tab, write_rows = create.kwargs["payload"]["requests"]
        self.assertEqual(add_tab["addSheet"]["properties"]["title"], "usr_aaaaaaaaaaaaaaaa")
        rows = write_rows["updateCells"]["rows"]
        self.assertEqual([
            [cell["userEnteredValue"]["stringValue"] for cell in row["values"]]
            for row in rows
        ], [["日期", "時間", "上下班"], ["2026-12-06", "09:00:01", "上班打卡"]])

    async def test_second_punch_appends_to_existing_tab(self):
        self.request.side_effect = [
            self.tab_lookup("usr_aaaaaaaaaaaaaaaa"), SimpleNamespace(ok=True),
        ]
        await append_attendance(self.env, "aaaaaaaaaaaaaaaa", self.timestamp, "下班打卡")
        request = self.request.await_args
        self.assertIn("usr_aaaaaaaaaaaaaaaa", request.args[0])
        self.assertIn(":append?", request.args[0])
        self.assertEqual(request.kwargs["payload"]["values"], [
            ["2026-12-06", "09:00:01", "下班打卡"],
        ])

    async def test_concurrent_tab_creation_appends_after_tab_appears(self):
        self.request.side_effect = [
            self.tab_lookup(), SimpleNamespace(ok=False, status=400),
            self.tab_lookup("usr_aaaaaaaaaaaaaaaa"), SimpleNamespace(ok=True),
        ]
        await append_attendance(self.env, "aaaaaaaaaaaaaaaa", self.timestamp, "上班打卡")
        self.assertIn(":append?", self.request.await_args.args[0])
