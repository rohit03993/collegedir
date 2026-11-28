"""WhatsApp Cloud API: one number, used only to send a login code."""

import hashlib
import hmac
import json
import re
import secrets
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from api.admin import connection, require_admin

GRAPH = "https://graph.facebook.com/v20.0"
OTP_MINUTES = 5
TEMPLATE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
LANGUAGE = re.compile(r"^[a-z]{2}(?:_[A-Z]{2})?$")

otp_router = APIRouter(prefix="/api/otp")
hook_router = APIRouter(prefix="/api/whatsapp")
admin_router = APIRouter(prefix="/api/admin/whatsapp")


def meta_id(value, label):
    raw = str(value or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail=f"Enter the {label}. It is a number from Meta, not an email.")
    if not raw.isdigit():
        raise HTTPException(status_code=400, detail=f"The {label} is a number from Meta. An email address does not go in this box.")
    return raw


def indian_mobile(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) != 10 or digits[0] not in "6789":
        return None
    return "91" + digits


def otp_code():
    return f"{secrets.randbelow(10000):04d}"


def otp_digest(phone, purpose, code):
    return hashlib.sha256(f"{purpose}:{phone}:{code}".encode()).hexdigest()


def template_payload(name, language):
    return {
        "name": name,
        "language": language or "en",
        "category": "AUTHENTICATION",
        "allow_category_change": False,
        "message_send_ttl_seconds": OTP_MINUTES * 60,
        "components": [
            {"type": "BODY", "add_security_recommendation": True},
            {"type": "FOOTER", "code_expiration_minutes": OTP_MINUTES},
            {"type": "BUTTONS", "buttons": [{"type": "OTP", "otp_type": "COPY_CODE"}]},
        ],
    }


def message_payload(phone, code, template, language, include_button):
    components = [{"type": "body", "parameters": [{"type": "text", "text": code}]}]
    if include_button:
        components.append({
            "type": "button",
            "sub_type": "url",
            "index": "0",
            "parameters": [{"type": "text", "text": code}],
        })
    return {
        "messaging_product": "whatsapp",
        "to": phone,
        "type": "template",
        "template": {
            "name": template,
            "language": {"code": language or "en"},
            "components": components,
        },
    }


def graph(method, path, token, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(f"{GRAPH}/{path.lstrip('/')}", data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            raw = response.read()
            return response.status, json.loads(raw.decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"error": {"message": raw[:300]}}
        return exc.code, parsed
    except urllib.error.URLError as exc:
        return 0, {"error": {"message": f"Meta could not be reached. {exc.reason}"}}


def meta_error(payload):
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return "Meta did not accept the request."
    for key in ("error_user_msg", "message"):
        text = str(error.get(key) or "").strip()
        if text:
            return text
    return "Meta did not accept the request."


def _missing_table(exc):
    return getattr(exc, "sqlstate", "") == "42P01" or "whatsapp_" in str(exc)


def _table_ready(db, name):
    with db.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s) AS name", (f"public.{name}",))
        return bool(cursor.fetchone()["name"])


def _template_body(components):
    for item in components or []:
        if str(item.get("type") or "").upper() == "BODY":
            return str(item.get("text") or "")
    return ""


def remember(db, phone, direction, kind, body, template_name="", message_id="", status=""):
    if not _table_ready(db, "whatsapp_messages"):
        return
    with db.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO whatsapp_messages (phone, direction, kind, body, template_name, message_id, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (phone, direction, kind[:40], body[:1000], template_name[:80], message_id[:160], status[:40]),
        )


def inbound_preview(message):
    kind = str(message.get("type") or "text")
    if kind == "text":
        return kind, str((message.get("text") or {}).get("body") or "")
    if kind == "button":
        return kind, str((message.get("button") or {}).get("text") or "Button")
    if kind == "interactive":
        interactive = message.get("interactive") or {}
        reply = interactive.get("button_reply") or interactive.get("list_reply") or {}
        return kind, str(reply.get("title") or "Reply")
    labels = {
        "image": "Photo",
        "video": "Video",
        "audio": "Voice message",
        "document": "Document",
        "sticker": "Sticker",
        "location": "Location",
    }
    return kind, labels.get(kind, "Message")


def _load(db):
    with db.cursor() as cursor:
        cursor.execute("SELECT * FROM whatsapp_settings WHERE id = 1")
        row = cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=503, detail="Apply db/whatsapp.sql to admission_setu1, then restart the API.")
    return {
        "phone_number_id": (row["phone_number_id"] or "").strip(),
        "waba_id": (row["waba_id"] or "").strip(),
        "access_token": (row["access_token"] or "").strip(),
        "app_secret": (row["app_secret"] or "").strip(),
        "verify_token": (row["verify_token"] or "").strip(),
        "template_name": (row["template_name"] or "login_otp").strip() or "login_otp",
        "template_language": (row["template_language"] or "en").strip() or "en",
        "include_button": bool(row["include_button"]),
        "has_token": bool(row["access_token"]),
        "has_secret": bool(row["app_secret"]),
    }


def _configured(settings):
    return bool(settings["phone_number_id"] and settings["waba_id"] and settings["access_token"] and settings["template_name"])


def _public_settings(settings, account, template_status):
    return {
        "ready": True,
        "configured": _configured(settings),
        "phoneNumberId": settings["phone_number_id"],
        "wabaId": settings["waba_id"],
        "hasToken": bool(settings["access_token"]),
        "hasAppSecret": bool(settings["app_secret"]),
        "verifyToken": settings["verify_token"],
        "templateName": settings["template_name"] or "login_otp",
        "templateLanguage": settings["template_language"] or "en",
        "includeButton": settings["include_button"],
        "account": account,
        "templateStatus": template_status,
        "webhookUrl": "https://admissionsetu.co.in/api/whatsapp/webhook",
    }


def _account(settings):
    if not settings["phone_number_id"] or not settings["access_token"]:
        return {"ok": False, "name": "", "number": "", "error": "Add the phone number ID and the access token."}
    status, payload = graph("GET", f"{settings['phone_number_id']}?fields=display_phone_number,verified_name", settings["access_token"])
    if status != 200:
        return {"ok": False, "name": "", "number": "", "error": meta_error(payload)}
    return {
        "ok": True,
        "name": str(payload.get("verified_name") or ""),
        "number": str(payload.get("display_phone_number") or ""),
        "error": "",
    }


def _template_status(settings):
    if not settings["waba_id"] or not settings["access_token"] or not settings["template_name"]:
        return ""
    status, payload = graph(
        "GET",
        f"{settings['waba_id']}/message_templates?name={settings['template_name']}&limit=20",
        settings["access_token"],
    )
    if status != 200:
        return ""
    wanted = (settings["template_language"] or "en").lower()
    for item in payload.get("data") or []:
        if str(item.get("name") or "") != settings["template_name"]:
            continue
        language = str(item.get("language") or "").lower()
        if language == wanted or language.startswith(wanted):
            return str(item.get("status") or "")
    first = (payload.get("data") or [None])[0]
    return str(first.get("status") or "") if isinstance(first, dict) else ""


def _guard(db):
    try:
        return _load(db)
    except psycopg.Error as exc:
        if _missing_table(exc):
            raise HTTPException(status_code=503, detail="Apply db/whatsapp.sql to admission_setu1, then restart the API.") from exc
        raise


@admin_router.get("")
def read_settings(staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    return _public_settings(settings, _account(settings), _template_status(settings))


@admin_router.put("")
def save_settings(body: dict, staff=Depends(require_admin), db=Depends(connection)):
    del staff
    current = _guard(db)
    phone_number_id = meta_id(body.get("phoneNumberId"), "phone number ID")
    waba_id = meta_id(body.get("wabaId"), "WhatsApp business account ID")
    template_name = current["template_name"] or "login_otp"
    language = current["template_language"] or "en"
    verify_token = str(body.get("verifyToken") or "").strip()
    if len(verify_token) < 8:
        raise HTTPException(status_code=400, detail="Choose a verify token of at least 8 characters, then paste that same word into Meta.")
    token_input = str(body.get("accessToken") or "").strip()
    secret_input = str(body.get("appSecret") or "").strip()
    access_token = token_input or None
    app_secret = secret_input or None
    if access_token is None and not current["has_token"]:
        access_token = ""
    if app_secret is None and not current["has_secret"]:
        app_secret = ""
    with db.cursor() as cursor:
        cursor.execute(
            """
            UPDATE whatsapp_settings SET
                phone_number_id = %s,
                waba_id = %s,
                access_token = COALESCE(%s, access_token),
                app_secret = COALESCE(%s, app_secret),
                verify_token = %s,
                template_name = %s,
                template_language = %s,
                include_button = %s,
                updated_at = now()
            WHERE id = 1
            """,
            (
                phone_number_id,
                waba_id,
                access_token,
                app_secret,
                verify_token,
                template_name,
                language,
                current["include_button"],
                ),
        )
    db.commit()
    saved = _load(db)
    return _public_settings(saved, _account(saved), _template_status(saved))


@admin_router.post("/template")
def create_template(staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    if not settings["waba_id"] or not settings["access_token"]:
        raise HTTPException(status_code=400, detail="Save the WhatsApp business account ID and the access token first.")
    status, payload = graph(
        "POST",
        f"{settings['waba_id']}/message_templates",
        settings["access_token"],
        template_payload(settings["template_name"], settings["template_language"]),
    )
    if status not in (200, 201):
        raise HTTPException(status_code=400, detail=meta_error(payload))
    return {"ok": True, "status": str(payload.get("status") or "PENDING"), "id": str(payload.get("id") or "")}


@admin_router.get("/templates")
def list_templates(staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    if not _table_ready(db, "whatsapp_templates"):
        raise HTTPException(status_code=503, detail="Apply db/whatsapp_desk.sql to admission_setu1, then restart the API.")
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT name, language, category, status, body
            FROM whatsapp_templates
            ORDER BY name, language
            """
        )
        rows = cursor.fetchall()
    return {
        "loginTemplate": settings["template_name"],
        "items": [
            {
                "name": row["name"],
                "language": row["language"],
                "category": row["category"],
                "status": row["status"],
                "body": row["body"],
            }
            for row in rows
        ],
    }


@admin_router.post("/sync")
def sync_templates(staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    if not _table_ready(db, "whatsapp_templates"):
        raise HTTPException(status_code=503, detail="Apply db/whatsapp_desk.sql to admission_setu1, then restart the API.")
    if not settings["waba_id"] or not settings["access_token"]:
        raise HTTPException(status_code=400, detail="Save the connection first.")
    status, payload = graph(
        "GET",
        f"{settings['waba_id']}/message_templates?limit=100&fields=id,name,language,status,category,components",
        settings["access_token"],
    )
    if status != 200:
        raise HTTPException(status_code=400, detail=meta_error(payload))
    with db.cursor() as cursor:
        for item in payload.get("data") or []:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            cursor.execute(
                """
                INSERT INTO whatsapp_templates (meta_id, name, language, category, status, body, synced_at)
                VALUES (%s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (name, language) DO UPDATE SET
                    meta_id = EXCLUDED.meta_id,
                    category = EXCLUDED.category,
                    status = EXCLUDED.status,
                    body = EXCLUDED.body,
                    synced_at = now()
                """,
                (
                    str(item.get("id") or ""),
                    name,
                    str(item.get("language") or "en"),
                    str(item.get("category") or ""),
                    str(item.get("status") or ""),
                    _template_body(item.get("components")),
                ),
            )
    db.commit()
    return list_templates(None, db)


@admin_router.get("/inbox")
def read_inbox(phone: str = Query(default=""), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _guard(db)
    if not _table_ready(db, "whatsapp_messages"):
        raise HTTPException(status_code=503, detail="Apply db/whatsapp_desk.sql to admission_setu1, then restart the API.")
    chosen = indian_mobile(phone) if phone else ""
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT DISTINCT ON (phone) phone, body, direction, created_at
            FROM whatsapp_messages
            ORDER BY phone, created_at DESC
            """
        )
        threads = cursor.fetchall()
        messages = []
        window_open = False
        if chosen:
            cursor.execute(
                """
                SELECT direction, kind, body, template_name, status, created_at
                FROM whatsapp_messages
                WHERE phone = %s
                ORDER BY created_at
                """,
                (chosen,),
            )
            messages = cursor.fetchall()
            cursor.execute(
                """
                SELECT created_at FROM whatsapp_messages
                WHERE phone = %s AND direction = 'in' AND created_at > now() - interval '24 hours'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (chosen,),
            )
            window_open = cursor.fetchone() is not None
    threads = sorted(threads, key=lambda row: row["created_at"], reverse=True)
    return {
        "phone": chosen or "",
        "windowOpen": window_open,
        "threads": [
            {
                "phone": row["phone"],
                "preview": row["body"],
                "direction": row["direction"],
                "at": row["created_at"].isoformat(),
            }
            for row in threads
        ],
        "messages": [
            {
                "direction": row["direction"],
                "kind": row["kind"],
                "body": row["body"],
                "templateName": row["template_name"],
                "status": row["status"],
                "at": row["created_at"].isoformat(),
            }
            for row in messages
        ],
    }


@admin_router.post("/reply")
def reply_inbox(body: dict, staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    phone = indian_mobile(body.get("phone"))
    text = str(body.get("text") or "").strip()
    if phone is None:
        raise HTTPException(status_code=400, detail="Choose a conversation.")
    if not text:
        raise HTTPException(status_code=400, detail="Write a reply.")
    if not _configured(settings):
        raise HTTPException(status_code=400, detail="Save the connection first.")
    inbox = read_inbox(phone, None, db)
    if not inbox["windowOpen"]:
        raise HTTPException(status_code=400, detail="The 24-hour reply window is closed. Send an approved template instead.")
    status, payload = graph(
        "POST",
        f"{settings['phone_number_id']}/messages",
        settings["access_token"],
        {
            "messaging_product": "whatsapp",
            "to": phone,
            "type": "text",
            "text": {"preview_url": False, "body": text[:4096]},
        },
    )
    if status != 200:
        raise HTTPException(status_code=400, detail=meta_error(payload))
    message_id = str((payload.get("messages") or [{}])[0].get("id") or "")
    remember(db, phone, "out", "text", text, "", message_id, "sent")
    db.commit()
    return {"ok": True}


@admin_router.post("/test")
def send_test(body: dict, staff=Depends(require_admin), db=Depends(connection)):
    del staff
    result = send_otp(db, str(body.get("phone") or ""), "test")
    return {"ok": True, "message": result["message"]}


@otp_router.post("/send")
def send_login_code(body: dict, db=Depends(connection)):
    result = send_otp(db, str(body.get("phone") or ""), "login")
    return {"ok": True, "message": result["message"]}


@otp_router.post("/verify")
def verify_login_code(body: dict, db=Depends(connection)):
    phone = indian_mobile(body.get("phone"))
    code = re.sub(r"\D", "", str(body.get("code") or ""))
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    if not re.fullmatch(r"\d{4}", code):
        raise HTTPException(status_code=400, detail="Enter the 4-digit code from WhatsApp.")
    try:
        with db.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, digest, attempts, expires_at
                FROM whatsapp_otp
                WHERE phone = %s AND purpose = 'login' AND status = 'sent' AND used_at IS NULL
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (phone,),
            )
            row = cursor.fetchone()
    except psycopg.Error as exc:
        if _missing_table(exc):
            raise HTTPException(status_code=503, detail="Apply db/whatsapp.sql to admission_setu1, then restart the API.") from exc
        raise
    if row is None:
        raise HTTPException(status_code=400, detail="That code is not active. Ask for a new one.")
    expires = row["expires_at"]
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc) or row["attempts"] >= 5:
        raise HTTPException(status_code=400, detail="That code has expired. Ask for a new one.")
    if not hmac.compare_digest(row["digest"], otp_digest(phone, "login", code)):
        with db.cursor() as cursor:
            cursor.execute("UPDATE whatsapp_otp SET attempts = attempts + 1 WHERE id = %s", (row["id"],))
        db.commit()
        raise HTTPException(status_code=400, detail="That code is wrong.")
    proof = secrets.token_urlsafe(24)
    with db.cursor() as cursor:
        cursor.execute(
            """
            UPDATE whatsapp_otp
            SET status = 'used', used_at = now(), proof_hash = %s
            WHERE id = %s
            """,
            (hashlib.sha256(proof.encode()).hexdigest(), row["id"]),
        )
    db.commit()
    return {"ok": True, "phone": phone, "proof": proof}


@hook_router.get("/webhook")
def verify_webhook(request: Request, db=Depends(connection)):
    settings = _guard(db)
    params = request.query_params
    if params.get("hub.mode") != "subscribe":
        raise HTTPException(status_code=403, detail="Verification failed.")
    if not settings["verify_token"] or not hmac.compare_digest(params.get("hub.verify_token") or "", settings["verify_token"]):
        raise HTTPException(status_code=403, detail="Verification failed.")
    return PlainTextResponse(params.get("hub.challenge") or "")


@hook_router.post("/webhook")
async def receive_webhook(request: Request, db=Depends(connection)):
    raw = await request.body()
    settings = _guard(db)
    signature = request.headers.get("x-hub-signature-256", "")
    if not settings["app_secret"] or not signature.startswith("sha256="):
        raise HTTPException(status_code=403, detail="Signature missing.")
    expected = hmac.new(settings["app_secret"].encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.removeprefix("sha256="), expected):
        raise HTTPException(status_code=403, detail="Signature rejected.")
    try:
        payload = json.loads(raw.decode() or "{}")
    except json.JSONDecodeError:
        return {"ok": True}
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for item in value.get("statuses") or []:
                message_id = str(item.get("id") or "")
                delivery = str(item.get("status") or "")
                if message_id and delivery:
                    with db.cursor() as cursor:
                        cursor.execute(
                            "UPDATE whatsapp_otp SET delivery = %s WHERE message_id = %s",
                            (delivery[:40], message_id),
                        )
                        if _table_ready(db, "whatsapp_messages"):
                            cursor.execute(
                                "UPDATE whatsapp_messages SET status = %s WHERE message_id = %s",
                                (delivery[:40], message_id),
                            )
            for item in value.get("messages") or []:
                phone = indian_mobile(item.get("from"))
                if phone is None:
                    continue
                kind, text = inbound_preview(item)
                remember(db, phone, "in", kind, text, "", str(item.get("id") or ""), "received")
    db.commit()
    return {"ok": True}


def send_otp(db, raw_phone, purpose):
    phone = indian_mobile(raw_phone)
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    if purpose not in ("login", "test"):
        raise HTTPException(status_code=400, detail="This code cannot be sent.")
    settings = _guard(db)
    if not _configured(settings):
        raise HTTPException(status_code=400, detail="Save the WhatsApp number, business account, token, and template name first.")
    now = datetime.now(timezone.utc)
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'sent' AND created_at > %s)::int AS recent,
                COUNT(*) FILTER (WHERE status = 'sent' AND created_at > %s)::int AS hour_phone
            FROM whatsapp_otp
            WHERE phone = %s
            """,
            (now - timedelta(seconds=60), now - timedelta(hours=1), phone),
        )
        counts = cursor.fetchone()
        cursor.execute(
            "SELECT COUNT(*)::int AS total FROM whatsapp_otp WHERE status = 'sent' AND created_at > %s",
            (now - timedelta(hours=1),),
        )
        total = cursor.fetchone()["total"]
    if counts["recent"]:
        raise HTTPException(status_code=429, detail="Wait a minute before asking for another code.")
    if counts["hour_phone"] >= 5 or total >= 100:
        raise HTTPException(status_code=429, detail="Too many codes were sent. Try again later.")
    code = otp_code()
    digest = otp_digest(phone, purpose, code)
    with db.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO whatsapp_otp (phone, purpose, digest, expires_at)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (phone, purpose, digest, now + timedelta(minutes=OTP_MINUTES)),
        )
        row_id = cursor.fetchone()["id"]
    db.commit()
    status, payload = graph(
        "POST",
        f"{settings['phone_number_id']}/messages",
        settings["access_token"],
        message_payload(phone, code, settings["template_name"], settings["template_language"], settings["include_button"]),
    )
    message_id = ""
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if isinstance(messages, list) and messages:
        message_id = str(messages[0].get("id") or "")
    if status != 200 or not message_id:
        error = meta_error(payload)
        with db.cursor() as cursor:
            cursor.execute(
                "UPDATE whatsapp_otp SET status = 'failed', error = %s WHERE id = %s",
                (error[:400], row_id),
            )
        db.commit()
        raise HTTPException(status_code=400, detail=error)
    with db.cursor() as cursor:
        cursor.execute(
            "UPDATE whatsapp_otp SET status = 'sent', message_id = %s, delivery = 'sent' WHERE id = %s",
            (message_id, row_id),
        )
    remember(db, phone, "out", "template", "Login code", settings["template_name"], message_id, "sent")
    db.commit()
    return {"message": "A 4-digit code was sent on WhatsApp. It expires in 5 minutes."}
