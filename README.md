# EmployeeAttendance

這版確認 LINE 圖文選單能呼叫 Cloudflare Worker。收到已驗證的按鈕事件時，機器人會回覆「連線測試成功：收到『上班打卡』指令。」等訊息。純文字會原樣回覆，出勤資料會在後續階段接上。

## 部署到已連接 GitHub 的 Worker

1. 先確認 wrangler.toml 的 name 與 Cloudflare 上既有 Worker 的名稱一致。
2. Cloudflare Workers Builds 的根目錄指向含 pyproject.toml 的目錄。建置環境需有 Node.js 和 uv。部署指令設為 `uv run pywrangler deploy`，讓 Pywrangler 將 Python 相依套件一起打包。
3. 在 Cloudflare Worker 的 **Settings → Variables and Secrets** 新增兩個 Secret：

   - `LINE_CHANNEL_SECRET` 使用 LINE Developers Console 的 **Basic settings** 裡的 Channel secret。
   - `LINE_CHANNEL_ACCESS_TOKEN` 使用同一個 Messaging API channel 的 Channel access token。

   如果先前貼過任一憑證，請先重新發行該憑證並更新 Worker。實際值只存入 Cloudflare Secrets，本機測試可用不納入 Git 的 .dev.vars。
4. 部署後打開 `https://你的-worker-網址/health`，應看到 `{"status":"ok"}`。
5. 在 LINE Developers Console 的 **Messaging API**，把 Webhook URL 設成 `https://你的-worker-網址/webhook`，按 **Verify**，成功後打開 **Use webhook**。

## 設定四個按鈕

LINE 圖文選單若已設定為 postback，請確認每個區塊的 data 和下表一致。若圖文選單是用只能設定文字等動作的介面建立，可用 Messaging API 建立支援 postback 的圖文選單。動作範例為 `{"type":"postback","data":"action=clock_in"}`。

| 按鈕 | postback data |
|---|---|
| 上班打卡 | `action=clock_in` |
| 下班打卡 | `action=clock_out` |
| 本月總覽 | `action=month_summary` |
| 本日總工時 | `action=today_hours` |

在 LINE 聊天室按每顆按鈕，確認回覆的名稱正確。若看到的是原樣回覆的按鈕文字，表示目前圖文選單送出的是文字訊息，需將動作改成 postback。

## 本機測試

```sh
uv run python -m unittest discover -s tests -v
cp .dev.vars.example .dev.vars
uv run pywrangler dev
```

單元測試模擬 LINE 回覆 API。本機 Worker 啟動後可用 `curl http://localhost:8787/health` 檢查。正式端到端測試需從 LINE 聊天室觸發。

## 後續階段

先將 LINE 使用者 ID 綁定到員工編號。使用一次性綁定碼確認身分，再把上下班記錄交給 Google Sheets。打卡事件用 webhookEventId 去重，避免 LINE 重送或連點重複記錄。報表依 Asia/Taipei 劃分日期與月份，分開呈現已結束的工時與進行中的班次。

- [Cloudflare FastAPI 部署](https://developers.cloudflare.com/workers/languages/python/packages/fastapi/)
- [LINE Postback 動作](https://developers.line.biz/en/reference/messaging-api/#postback-action)
- [LINE 簽章驗證](https://developers.line.biz/en/docs/messaging-api/verify-webhook-signature/)
