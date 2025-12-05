import asyncio
import base64
import json
import os
import urllib.parse
from pathlib import Path

import aiohttp
from flask import Flask, request, jsonify
from cryptography.fernet import Fernet

# ============================================================
# Load Encryption Key (ONLY stored on Railway)
# ============================================================
SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY missing! Add it in Railway Variables.")

fernet = Fernet(SECRET_KEY)

# ============================================================
# Token Key Storage
# ============================================================
TOKEN_FILE = "tokens.txt"

def load_keys():
    if not Path(TOKEN_FILE).exists():
        return set()
    with open(TOKEN_FILE, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}

def save_keys(keys):
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        for k in keys:
            f.write(k + "\n")

valid_keys = load_keys()

# ============================================================
# Ubisoft + Brawlhalla Logic
# ============================================================
def encode_credentials(email, password):
    raw = f"{email}:{password}".encode()
    return base64.b64encode(raw).decode()

async def ubisoft_login(session, email, password):
    headers = {
        "Authorization": f"Basic {encode_credentials(email, password)}",
        "Ubi-AppId": "d1c666c8-51bb-42c8-8b76-1e224f451176",
        "User-Agent": "UbiServices_SDK_2019.Release.29_PC64_unicode",
        "Content-Type": "application/json",
    }

    body = {"audience": "UbisoftConnect_PC"}

    try:
        async with session.post(
            "https://public-ubiservices.ubi.com/v3/profiles/sessions",
            json=body,
            headers=headers,
            timeout=15
        ) as r:
            if r.status != 200:
                return None
            return await r.json()
    except Exception:
        return None


async def brawlhalla_link(session, auth_data, oauth_url):
    parsed = urllib.parse.urlparse(oauth_url)
    params = urllib.parse.parse_qs(parsed.query)

    k = params.get("k", [None])[0]
    if not k:
        return False

    data = {
        "k": k,
        "ubiticket": auth_data.get("ticket", ""),
        "sessionid": auth_data.get("sessionId", ""),
        "ubisoftid": auth_data.get("userId", ""),
        "platform": "1",
        "confirmcheckbox": "confirmcheckbox",
    }

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }

    try:
        async with session.post(
            "https://oauth.brawlhalla.com/linkaccount_confirm.php",
            data=data,
            headers=headers,
            timeout=15
        ) as r:
            return r.status in (200, 201)
    except Exception:
        return False

# ============================================================
# Flask App (server API)
# ============================================================
app = Flask(__name__)

@app.post("/redeem")
def redeem():
    global valid_keys

    # ------------------------------
    # 0. Decrypt encrypted request
    # ------------------------------
    try:
        encrypted_blob = request.get_data()
        decrypted = fernet.decrypt(encrypted_blob)
        data = json.loads(decrypted.decode())
    except Exception:
        return jsonify({"ok": False, "error": "bad_encryption"}), 400

    key = data.get("key", "").strip()
    url = data.get("url", "").strip()
    login = data.get("login", "").strip()

    # ------------------------------
    # 1. Validate License Key
    # ------------------------------
    if key not in valid_keys:
        return jsonify({"ok": False, "error": "invalid_key"}), 403

    # ------------------------------
    # 2. Validate Login Format
    # ------------------------------
    if ":" not in login:
        return jsonify({"ok": False, "error": "bad_login_format"}), 400

    email, pwd = login.split(":", 1)
    email, pwd = email.strip(), pwd.strip()

    if not email or not pwd:
        return jsonify({"ok": False, "error": "missing_email_or_password"}), 400

    # ------------------------------
    # 3. Run async Ubisoft/Brawlhalla workflow
    # ------------------------------
    async def job():
        async with aiohttp.ClientSession() as session:
            auth = await ubisoft_login(session, email, pwd)
            if not auth:
                return {"ok": False, "error": "login_failed"}

            linked = await brawlhalla_link(session, auth, url)
            if not linked:
                return {"ok": False, "error": "link_failed"}

            # burn key on success
            valid_keys.remove(key)
            save_keys(valid_keys)

            return {"ok": True}

    result = asyncio.run(job())
    return jsonify(result)

# ============================================================
# Startup (Railway)
# ============================================================
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
