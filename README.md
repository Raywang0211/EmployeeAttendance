# EmployeeAttendance

這版確認 LINE 圖文選單能呼叫 Cloudflare Worker。收到已驗證的按鈕事件時，機器人會回覆「連線測試成功：收到『上班打卡』指令。」等訊息。一般文字會原樣回覆。打卡會記錄在 Cloudflare，設定 Google 試算表後也會同步。

## 部署到已連接 GitHub 的 Worker

1. 先確認 wrangler.toml 的 name 與 Cloudflare 上既有 Worker 的名稱一致。
2. Cloudflare Workers Builds 的根目錄指向含 pyproject.toml 的目錄。建置環境需有 Node.js 和 uv。部署指令設為 `uv run pywrangler deploy`，讓 Pywrangler 將 Python 相依套件一起打包。
3. 在 Cloudflare Worker 的 **Settings → Variables and Secrets** 新增兩個 Secret：

   - `LINE_CHANNEL_SECRET` 使用 LINE Developers Console 的 **Basic settings** 裡的 Channel secret。
   - `LINE_CHANNEL_ACCESS_TOKEN` 使用同一個 Messaging API channel 的 Channel access token。

   如果先前貼過任一憑證，請先重新發行該憑證並更新 Worker。實際值只存入 Cloudflare Secrets，本機測試可用不納入 Git 的 .dev.vars。
4. 部署後打開 `https://你的-worker-網址/health`，應看到 `{"status":"ok"}`。
5. 在 LINE Developers Console 的 **Messaging API**，把 Webhook URL 設成 `https://你的-worker-網址/webhook`，按 **Verify**，成功後打開 **Use webhook**。

## 設定可使用的 LINE 帳號

在 `src/id.json` 的 `admin` 或 `usr` 陣列填入對應頻道 webhook 裡的 `source.userId`（以 `U` 開頭），兩類目前都能使用打卡功能。兩個陣列一開始是空的，部署前先加入自己的 ID。請使用 LINE Messaging API 的使用者 ID，和聊天室顯示名稱、加好友用的 LINE ID 是不同的欄位。

修改名單後重新部署 Worker，Cloudflare 才會讀到新的名單。名單中的使用者 ID 屬於個人識別資訊，請把存放實際名單的儲存庫設為私人。未列入名單的使用者收到「只限ray公司使用」，且不會觸發打卡。

### 確認我的 ID

在 LINE 圖文選單把按鈕命名為「確認我的ID」，動作類型選「文字」，內容也填 `確認我的ID`。也可以在官方帳號的一對一聊天室手打這句。若使用 postback，請將 data 設為 `action=my_id`。

尚未加入名單的使用者也可透過這個指令在私聊取得自己的 ID。請同事將 ID 私下提供給管理員，再由管理員加入名單。

## 在 Cloudflare 查看打卡日誌

部署後，在 Worker 的 **Observability → Logs** 選擇最近的時間範圍，篩選 `event = attendance_punch`。再用 `action` 篩選 `clock_in`（上班）或 `clock_out`（下班），或用 `user_ref` 查看同一位使用者。也可以先開啟 **Live**，再從 LINE 測試上班或下班打卡。兩個 Google 設定都空白時，打卡只記錄到 Cloudflare 日誌。

## 同步打卡到 Google 試算表

1. 在 Google Cloud 專案啟用 **Google Sheets API**，建立服務帳戶，取得服務帳戶的 JSON 金鑰。
2. 建立一份私人的 Google 試算表，把該試算表以「編輯者」分享給服務帳戶 JSON 裡的 `client_email`。
3. 在 Cloudflare Worker 的「變數和機密」新增 `GOOGLE_SHEETS_SPREADSHEET_ID`。值是試算表網址中 `/d/` 與下一個斜線之間的字串。
4. 在同一個 Worker 新增 `GOOGLE_SERVICE_ACCOUNT_JSON`，類型選 **Secret**，貼上完整的服務帳戶 JSON。請把金鑰保存在 Cloudflare Secrets。

第一次打卡時會在同一份試算表中建立該使用者的分頁。分頁名稱為 `usr_` 加上打卡日誌中的 `user_ref`，欄位為「日期」、「時間」、「上下班」。時間採台北時間，優先使用 LINE 事件時間。為維持分頁對應，請保留分頁名稱。LINE 重送同一事件時，試算表可能出現重複列，請以 Cloudflare 日誌中的事件編號核對。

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

先將 LINE 使用者 ID 綁定到員工編號。使用一次性綁定碼確認身分，再加入工時計算與查詢。打卡事件用 webhookEventId 去重，避免 LINE 重送或連點重複記錄。報表依 Asia/Taipei 劃分日期與月份，分開呈現已結束的工時與進行中的班次。

- [Cloudflare FastAPI 部署](https://developers.cloudflare.com/workers/languages/python/packages/fastapi/)
- [LINE Postback 動作](https://developers.line.biz/en/reference/messaging-api/#postback-action)
- [LINE 簽章驗證](https://developers.line.biz/en/docs/messaging-api/verify-webhook-signature/)
