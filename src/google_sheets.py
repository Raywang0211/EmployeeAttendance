"""Write attendance to one tab per user in a Google spreadsheet."""

import base64
import json
import time
from datetime import datetime
from urllib.parse import quote, urlencode

TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
HEADERS = ("日期", "時間", "上下班")


class SheetsSyncError(Exception):
    """An attendance row could not be written to Google Sheets."""


def base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


async def service_account_token(credentials_json: str) -> str:
    from js import JSON, Uint8Array, crypto
    from pyodide.ffi import to_js
    from workers import fetch

    try:
        credentials = json.loads(credentials_json)
        email = credentials["client_email"]
        pem = credentials["private_key"]
        if not isinstance(email, str) or not email or not isinstance(pem, str):
            raise ValueError("Invalid service account fields")
        key_data = base64.b64decode(
            "".join(line for line in pem.splitlines() if not line.startswith("-----")),
            validate=True,
        )
    except (KeyError, TypeError, ValueError):
        raise SheetsSyncError("Invalid Google service account configuration") from None

    try:
        algorithm = JSON.parse('{"name":"RSASSA-PKCS1-v1_5","hash":"SHA-256"}')
        key = await crypto.subtle.importKey(
            "pkcs8", Uint8Array.new(to_js(list(key_data))), algorithm, False, to_js(["sign"])
        )
        issued_at = int(time.time())
        claims = {
            "iss": email,
            "scope": SHEETS_SCOPE,
            "aud": TOKEN_URL,
            "iat": issued_at,
            "exp": issued_at + 3600,
        }
        header = base64url(b'{"alg":"RS256","typ":"JWT"}')
        body = base64url(json.dumps(claims).encode())
        unsigned = f"{header}.{body}"
        signature = await crypto.subtle.sign(
            "RSASSA-PKCS1-v1_5", key, Uint8Array.new(to_js(list(unsigned.encode("ascii"))))
        )
        jwt = f"{unsigned}.{base64url(bytes(Uint8Array.new(signature).to_py()))}"
        response = await fetch(
            TOKEN_URL,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=urlencode({
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": jwt,
            }),
        )
        if not response.ok:
            raise SheetsSyncError(f"Google OAuth returned HTTP {response.status}")
        token = (await response.json()).get("access_token")
        if not isinstance(token, str) or not token:
            raise SheetsSyncError("Google OAuth returned no access token")
        return token
    except SheetsSyncError:
        raise
    except Exception:
        raise SheetsSyncError("Google service account authentication failed") from None


async def sheets_request(url: str, token: str, *, method: str = "GET", payload=None):
    from workers import fetch

    headers = {"Authorization": f"Bearer {token}"}
    try:
        if payload is None:
            return await fetch(url, method=method, headers=headers)
        headers["Content-Type"] = "application/json"
        return await fetch(url, method=method, headers=headers, body=json.dumps(payload))
    except Exception:
        raise SheetsSyncError("Google Sheets request failed") from None


async def has_user_tab(spreadsheet_url: str, token: str, title: str) -> bool:
    response = await sheets_request(f"{spreadsheet_url}?fields=sheets.properties.title", token)
    if not response.ok:
        raise SheetsSyncError(f"Google Sheets tab lookup returned HTTP {response.status}")
    data = await response.json()
    return any(tab["properties"]["title"] == title for tab in data.get("sheets", []))


async def append_attendance(env, user_ref: str, timestamp: datetime, label: str) -> bool:
    spreadsheet_id = getattr(env, "GOOGLE_SHEETS_SPREADSHEET_ID", None)
    credentials = getattr(env, "GOOGLE_SERVICE_ACCOUNT_JSON", None)
    if not spreadsheet_id and not credentials:
        return False
    if not spreadsheet_id or not credentials:
        raise SheetsSyncError("Google Sheets settings are missing")

    token = await service_account_token(credentials)
    url = f"{SHEETS_URL}/{quote(spreadsheet_id, safe='')}"
    title = f"usr_{user_ref}"
    row = [timestamp.date().isoformat(), timestamp.strftime("%H:%M:%S"), label]
    if not await has_user_tab(url, token, title):
        # A single batch creates the tab, its header, and the first punch together.
        sheet_id = int(user_ref[:8], 16) & 0x7FFFFFFF
        rows = [
            {"values": [{"userEnteredValue": {"stringValue": value}} for value in values]}
            for values in (HEADERS, row)
        ]
        created = await sheets_request(
            f"{url}:batchUpdate", token, method="POST",
            payload={"requests": [
                {"addSheet": {"properties": {"title": title, "sheetId": sheet_id}}},
                {"updateCells": {
                    "start": {"sheetId": sheet_id, "rowIndex": 0, "columnIndex": 0},
                    "rows": rows,
                    "fields": "userEnteredValue",
                }},
            ]},
        )
        if created.ok:
            return True
        # A simultaneous first punch may have created the tab in the meantime.
        if created.status != 400 or not await has_user_tab(url, token, title):
            raise SheetsSyncError(f"Google Sheets tab creation returned HTTP {created.status}")

    cell_range = quote(f"'{title}'!A:C", safe="")
    response = await sheets_request(
        f"{url}/values/{cell_range}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
        token, method="POST", payload={"values": [row]},
    )
    if not response.ok:
        raise SheetsSyncError(f"Google Sheets row append returned HTTP {response.status}")
    return True
