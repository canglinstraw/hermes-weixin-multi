#!/usr/bin/env python3
"""Add a WeChat account to Hermes (iLink bot QR login).

Two modes:

  default   Fetch a QR, render it as a PNG, drop ``weixin/pending_qr.json`` and
            exit. The running gateway's ``weixin_multi`` adapter picks the file
            up, finishes the login and starts polling the new account — no
            restart needed.
  --wait    Do the whole login here and save the account file directly. Use it
            when no gateway/adapter is running (headless setup).

Usage:
  python3 wechat-login-script.py            # prints JSON: {"png": ..., "link": ...}
  python3 wechat-login-script.py --wait     # blocks until scanned, then saves
"""

import argparse
import asyncio
import json
import os
import sys
import time

try:
    import aiohttp
except ImportError:
    print(json.dumps({"error": "aiohttp not installed: pip install aiohttp"}))
    sys.exit(1)

ILINK_BASE_URL = "https://ilinkai.weixin.qq.com"
EP_GET_BOT_QR = "ilink/bot/get_bot_qrcode"
EP_GET_QR_STATUS = "ilink/bot/get_qrcode_status"
QR_TIMEOUT_MS = 5000
LOGIN_TTL_SECONDS = 300


def hermes_home() -> str:
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home())
    except Exception:
        return os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")


def _connector():
    try:
        return aiohttp.TCPConnector(ssl=False, limit=10)
    except Exception:
        return None


async def _get(session, base_url, endpoint):
    url = f"{base_url.rstrip('/')}/{endpoint}"
    timeout = aiohttp.ClientTimeout(total=QR_TIMEOUT_MS / 1000)
    async with session.get(url, timeout=timeout) as resp:
        return await resp.json(content_type=None)


async def _fetch_qr(session):
    resp = await _get(session, ILINK_BASE_URL, f"{EP_GET_BOT_QR}?bot_type=3")
    return str(resp.get("qrcode") or ""), str(resp.get("qrcode_img_content") or "")


def _render_png(link: str) -> str | None:
    try:
        import qrcode
    except ImportError:
        return None
    qr_dir = os.path.join(hermes_home(), "weixin", "qr")
    os.makedirs(qr_dir, exist_ok=True)
    path = os.path.join(qr_dir, f"wechat-login-{int(time.time())}.png")
    qrcode.make(link).save(path)
    return path


def _write_pending(qrcode_value: str, link: str) -> str:
    path = os.path.join(hermes_home(), "weixin", "pending_qr.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump({"qrcode": qrcode_value, "link": link, "created_at": time.time()}, fh)
    return path


def _save_account(bot_id: str, token: str, base_url: str, user_id: str) -> str:
    accounts_dir = os.path.join(hermes_home(), "weixin", "accounts")
    os.makedirs(accounts_dir, exist_ok=True)
    account_id = bot_id or f"wechat-{int(time.time())}"
    path = os.path.join(accounts_dir, f"{account_id}.json")
    payload = {
        "token": token,
        "base_url": base_url or ILINK_BASE_URL,
        "cdn_base_url": "https://novac2c.cdn.weixin.qq.com/c2c",
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if user_id:
        payload["user_id"] = user_id
    with open(path, "w") as fh:
        json.dump(payload, fh, indent=2)
    return path


async def login(wait: bool) -> dict:
    async with aiohttp.ClientSession(trust_env=True, connector=_connector()) as session:
        qrcode_value, link = await _fetch_qr(session)
        if not qrcode_value:
            return {"error": "iLink returned no qrcode"}
        png = _render_png(link or qrcode_value)
        pending = _write_pending(qrcode_value, link) if not wait else ""
        result = {
            "qrcode": qrcode_value,
            "link": link,
            "png": png,
            "pending_file": pending,
            "mode": "gateway" if not wait else "standalone",
        }
        if not wait:
            return result

        status_base = ILINK_BASE_URL
        deadline = time.time() + LOGIN_TTL_SECONDS
        while time.time() < deadline:
            try:
                resp = await _get(session, status_base, f"{EP_GET_QR_STATUS}?qrcode={qrcode_value}")
            except Exception:
                await asyncio.sleep(2)
                continue
            status = str(resp.get("status") or "wait")
            if status == "confirmed":
                token = str(resp.get("bot_token") or "")
                if not token:
                    return {"error": "confirmed but no bot_token in response"}
                result["account_file"] = _save_account(
                    str(resp.get("ilink_bot_id") or "").strip(),
                    token,
                    str(resp.get("baseurl") or ILINK_BASE_URL),
                    str(resp.get("ilink_user_id") or "").strip(),
                )
                return result
            if status == "scaned_but_redirect":
                host = str(resp.get("redirect_host") or "").strip()
                if host:
                    status_base = f"https://{host}"
                await asyncio.sleep(2)
                continue
            if status == "expired":
                return {"error": "QR expired, run again"}
            await asyncio.sleep(2)
        return {"error": "login timed out"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait", action="store_true", help="complete the login in this process")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(login(args.wait)), ensure_ascii=False, indent=2))
