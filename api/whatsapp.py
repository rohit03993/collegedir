"""WhatsApp Cloud API for Admission Setu: login codes, templates, lists, and the inbox."""

import hashlib
import hmac
import json
import re
import secrets
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Optional

import psycopg
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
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


def graph(method, path, token, payload=None, timeout=20):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(f"{GRAPH}/{path.lstrip('/')}", data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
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


def _column_ready(db, table, column):
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
            """,
            (table, column),
        )
        return cursor.fetchone() is not None


def placeholder_order(text):
    seen = []
    for number in re.findall(r"\{\{\s*(\d+)\s*\}\}", text or ""):
        index = int(number)
        if index not in seen:
            seen.append(index)
    return seen


def _sample_list(value):
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [part.strip() for part in re.split(r"[\n,]", str(value or "")) if part.strip()]


def _buttons(body):
    kind = str(body.get("buttonKind") or "none").strip().lower()
    if kind in ("", "none"):
        return []
    if kind == "replies":
        labels = [line.strip() for line in str(body.get("replies") or "").splitlines() if line.strip()][:3]
        if not labels:
            raise HTTPException(status_code=400, detail="Write at least one quick reply, one per line.")
        buttons = []
        for label in labels:
            if len(label) > 25:
                raise HTTPException(status_code=400, detail="A quick reply is 25 characters or fewer.")
            buttons.append({"type": "QUICK_REPLY", "text": label})
        return buttons
    text = str(body.get("buttonText") or "").strip()
    if not text or len(text) > 25:
        raise HTTPException(status_code=400, detail="The button label is required and must be 25 characters or fewer.")
    if kind == "url":
        url = str(body.get("buttonValue") or "").strip()
        if not url.startswith("https://") or "{{" in url:
            raise HTTPException(status_code=400, detail="The button link must start with https:// and must not contain a variable.")
        return [{"type": "URL", "text": text, "url": url}]
    if kind == "phone":
        phone = indian_mobile(body.get("buttonValue"))
        if phone is None:
            raise HTTPException(status_code=400, detail="The call button needs an Indian mobile number.")
        return [{"type": "PHONE_NUMBER", "text": text, "phone_number": f"+{phone}"}]
    raise HTTPException(status_code=400, detail="Choose a button type.")


def custom_template_payload(body):
    name = re.sub(r"[^a-z0-9_]", "", re.sub(r"\s+", "_", str(body.get("name") or "").strip().lower()))
    language = str(body.get("language") or "en").strip()
    category = str(body.get("category") or "").strip().upper()
    if category not in {"MARKETING", "UTILITY", "AUTHENTICATION"}:
        raise HTTPException(status_code=400, detail="Choose Marketing, Utility, or Authentication.")
    if not TEMPLATE_NAME.fullmatch(name) or len(name) < 3:
        raise HTTPException(status_code=400, detail="The template name must be at least 3 characters: lowercase letters, numbers, and underscores.")
    if language not in {"en", "en_US", "hi"}:
        raise HTTPException(status_code=400, detail="Choose English, English (US), or Hindi.")
    if category == "AUTHENTICATION":
        return template_payload(name, language)
    text = str(body.get("body") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Write the message.")
    if len(text) > 1024:
        raise HTTPException(status_code=400, detail="The message must be 1024 characters or fewer.")
    if re.search(r"\{\{\s*[A-Za-z_]", text):
        raise HTTPException(status_code=400, detail="Use numbered placeholders such as {{1}} and {{2}}.")
    if re.match(r"^\{\{\s*\d+\s*\}\}", text) or re.search(r"\{\{\s*\d+\s*\}\}\s*$", text):
        raise HTTPException(status_code=400, detail="Add words before the first {{n}} and after the last one. Meta rejects a variable at the start or the end.")
    order = placeholder_order(text)
    samples = _sample_list(body.get("samples"))
    if len(samples) < len(order):
        raise HTTPException(status_code=400, detail=f"This message has {len(order)} variable(s). Add that many sample words, separated by commas.")
    components = []
    header = str(body.get("header") or "").strip()
    footer = str(body.get("footer") or "").strip()
    if header:
        if len(header) > 60 or "{{" in header:
            raise HTTPException(status_code=400, detail="The header is plain text, up to 60 characters, with no variables.")
        components.append({"type": "HEADER", "format": "TEXT", "text": header})
    body_component = {"type": "BODY", "text": text}
    if order:
        body_component["example"] = {"body_text": [samples[: len(order)]]}
    components.append(body_component)
    if footer:
        if len(footer) > 60 or "{{" in footer:
            raise HTTPException(status_code=400, detail="The footer is plain text, up to 60 characters, with no variables.")
        components.append({"type": "FOOTER", "text": footer})
    buttons = _buttons(body)
    if buttons:
        components.append({"type": "BUTTONS", "buttons": buttons})
    payload = {
        "name": name,
        "language": language,
        "category": category,
        "allow_category_change": True,
        "components": components,
    }
    if order:
        payload["parameter_format"] = "positional"
    return payload


def _template_body(components):
    for item in components or []:
        if str(item.get("type") or "").upper() == "BODY":
            return str(item.get("text") or "")
    return ""


CONTACTS_SQL = """
CREATE TABLE IF NOT EXISTS whatsapp_contacts (
    phone text PRIMARY KEY,
    name text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now()
)
"""


def _ensure_contacts(db):
    if _table_ready(db, "whatsapp_contacts"):
        return
    with db.cursor() as cursor:
        cursor.execute(CONTACTS_SQL)


def remember(db, phone, direction, kind, body, template_name="", message_id="", status="", sent_at=None):
    if not _table_ready(db, "whatsapp_messages"):
        return
    message_id = message_id[:160]
    with db.cursor() as cursor:
        if message_id:
            cursor.execute("SELECT 1 FROM whatsapp_messages WHERE message_id = %s LIMIT 1", (message_id,))
            if cursor.fetchone():
                return
        if sent_at is None:
            cursor.execute(
                """
                INSERT INTO whatsapp_messages (phone, direction, kind, body, template_name, message_id, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (phone, direction, kind[:40], body[:1000], template_name[:80], message_id, status[:40]),
            )
        else:
            cursor.execute(
                """
                INSERT INTO whatsapp_messages (phone, direction, kind, body, template_name, message_id, status, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (phone, direction, kind[:40], body[:1000], template_name[:80], message_id, status[:40], sent_at),
            )


def _sent_at(message):
    raw = str((message or {}).get("timestamp") or "").strip()
    if not raw.isdigit():
        return None
    try:
        return datetime.fromtimestamp(int(raw), timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _save_contact(db, phone, name):
    phone = indian_mobile(phone)
    name = str(name or "").strip()[:80]
    if phone is None or not name:
        return
    _ensure_contacts(db)
    with db.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO whatsapp_contacts (phone, name)
            VALUES (%s, %s)
            ON CONFLICT (phone) DO UPDATE
            SET name = EXCLUDED.name, updated_at = now()
            """,
            (phone, name),
        )


def _store_chat_message(db, message, phone, direction):
    if not isinstance(message, dict):
        return
    phone = indian_mobile(phone)
    if phone is None:
        return
    kind, text = inbound_preview(message)
    remember(
        db,
        phone,
        direction,
        kind,
        text,
        message_id=str(message.get("id") or ""),
        status="received" if direction == "in" else "sent",
        sent_at=_sent_at(message),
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


def _people_today(db):
    if not _table_ready(db, "whatsapp_messages"):
        return 0
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT COUNT(DISTINCT phone)::int AS people
            FROM whatsapp_messages
            WHERE direction = 'out'
              AND template_name <> ''
              AND status <> 'failed'
              AND created_at > now() - interval '24 hours'
            """
        )
        return cursor.fetchone()["people"]


def _account(settings, db):
    empty = {
        "ok": False,
        "name": "",
        "number": "",
        "error": "Add the phone number ID and the access token.",
        "tone": "red",
        "label": "Disconnected",
        "quality": "",
        "qualityLabel": "",
        "limitLabel": "",
        "people": 0,
    }
    if not settings["phone_number_id"] or not settings["access_token"]:
        return empty
    fields = "display_phone_number,verified_name,quality_rating,status,whatsapp_business_manager_messaging_limit"
    status, payload = graph("GET", f"{settings['phone_number_id']}?fields={fields}", settings["access_token"])
    if status != 200:
        status, payload = graph(
            "GET",
            f"{settings['phone_number_id']}?fields=display_phone_number,verified_name,quality_rating,status",
            settings["access_token"],
        )
    if status != 200:
        empty["error"] = meta_error(payload)
        return empty
    quality = str(payload.get("quality_rating") or "").upper()
    limit = str(payload.get("whatsapp_business_manager_messaging_limit") or "").upper()
    phone_status = str(payload.get("status") or "").upper()
    quality_labels = {"GREEN": "Good", "YELLOW": "Falling", "RED": "Poor"}
    limit_labels = {
        "TIER_50": "50 people in 24 hours",
        "TIER_250": "250 people in 24 hours",
        "TIER_1K": "1,000 people in 24 hours",
        "TIER_2K": "2,000 people in 24 hours",
        "TIER_10K": "10,000 people in 24 hours",
        "TIER_100K": "100,000 people in 24 hours",
        "TIER_UNLIMITED": "Unlimited",
    }
    status_labels = {
        "CONNECTED": "Connected",
        "FLAGGED": "Flagged",
        "RESTRICTED": "Restricted",
        "BANNED": "Banned",
        "RATE_LIMITED": "Rate limited",
        "PENDING": "Pending",
        "UNVERIFIED": "Not verified",
        "DISCONNECTED": "Disconnected",
    }
    label = status_labels.get(phone_status, "Connected")
    if phone_status in {"BANNED", "RESTRICTED", "DISCONNECTED"} or quality == "RED":
        tone = "red"
    elif phone_status in {"FLAGGED", "RATE_LIMITED", "PENDING", "UNVERIFIED"} or quality == "YELLOW":
        tone = "amber"
    else:
        tone = "green"
    return {
        "ok": True,
        "name": str(payload.get("verified_name") or ""),
        "number": str(payload.get("display_phone_number") or ""),
        "error": "",
        "tone": tone,
        "label": label,
        "quality": quality,
        "qualityLabel": quality_labels.get(quality, "Not rated yet"),
        "limitLabel": limit_labels.get(limit, ""),
        "people": _people_today(db),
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
    return _public_settings(settings, _account(settings, db), _template_status(settings))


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
    return _public_settings(saved, _account(saved, db), _template_status(saved))


@admin_router.post("/template")
def create_template(body: Optional[dict] = Body(default=None), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    body = body or {}
    settings = _guard(db)
    if not settings["waba_id"] or not settings["access_token"]:
        raise HTTPException(status_code=400, detail="Save the WhatsApp business account ID and the access token first.")
    if body.get("category") or body.get("name"):
        payload = custom_template_payload(body)
    else:
        payload = template_payload(settings["template_name"], settings["template_language"])
    status, result = graph(
        "POST",
        f"{settings['waba_id']}/message_templates",
        settings["access_token"],
        payload,
    )
    if status not in (200, 201):
        raise HTTPException(status_code=400, detail=meta_error(result))
    if _table_ready(db, "whatsapp_templates"):
        try:
            sync_templates(None, db)
        except HTTPException:
            pass
    return {
        "ok": True,
        "status": str(result.get("status") or "PENDING"),
        "name": payload["name"],
        "id": str(result.get("id") or ""),
    }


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
                "variables": len(placeholder_order(row["body"])),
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
    keep_components = _column_ready(db, "whatsapp_templates", "components")
    with db.cursor() as cursor:
        for item in payload.get("data") or []:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            values = (
                str(item.get("id") or ""),
                name,
                str(item.get("language") or "en"),
                str(item.get("category") or ""),
                str(item.get("status") or ""),
                _template_body(item.get("components")),
            )
            if keep_components:
                cursor.execute(
                    """
                    INSERT INTO whatsapp_templates (meta_id, name, language, category, status, body, components, synced_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, now())
                    ON CONFLICT (name, language) DO UPDATE SET
                        meta_id = EXCLUDED.meta_id,
                        category = EXCLUDED.category,
                        status = EXCLUDED.status,
                        body = EXCLUDED.body,
                        components = EXCLUDED.components,
                        synced_at = now()
                    """,
                    (*values, json.dumps(item.get("components") or [])),
                )
            else:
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
                    values,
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
    names = {}
    templates = []
    with db.cursor() as cursor:
        if _table_ready(db, "accounts"):
            cursor.execute("SELECT phone, name FROM accounts WHERE name <> ''")
            names = {row["phone"]: row["name"] for row in cursor.fetchall()}
        if _table_ready(db, "whatsapp_list_members"):
            cursor.execute(
                """
                SELECT DISTINCT ON (phone) phone, name
                FROM whatsapp_list_members
                WHERE name <> ''
                ORDER BY phone, id DESC
                """
            )
            names.update({row["phone"]: row["name"] for row in cursor.fetchall()})
        if _table_ready(db, "whatsapp_contacts"):
            cursor.execute("SELECT phone, name FROM whatsapp_contacts WHERE name <> ''")
            names.update({row["phone"]: row["name"] for row in cursor.fetchall()})
        if _table_ready(db, "whatsapp_templates"):
            cursor.execute(
                """
                SELECT name, language, category, body
                FROM whatsapp_templates
                WHERE status = 'APPROVED' AND category <> 'AUTHENTICATION'
                ORDER BY name, language
                """
            )
            templates = cursor.fetchall()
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
                "name": names.get(row["phone"], ""),
                "preview": row["body"],
                "direction": row["direction"],
                "at": row["created_at"].isoformat(),
            }
            for row in threads
        ],
        "templates": [
            {
                "name": row["name"],
                "language": row["language"],
                "category": row["category"],
                "body": row["body"],
                "variables": len(placeholder_order(row["body"])),
            }
            for row in templates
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
        raise HTTPException(status_code=400, detail="A free reply is allowed for 24 hours after their last message. Send an approved template to continue.")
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


def accept_login_code(db, raw_phone, raw_code):
    phone = indian_mobile(raw_phone)
    code = re.sub(r"\D", "", str(raw_code or ""))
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
    return phone, proof


@otp_router.post("/verify")
def verify_login_code(body: dict, db=Depends(connection)):
    phone, proof = accept_login_code(db, body.get("phone"), body.get("code"))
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
                    errors = item.get("errors") or []
                    error_text = ""
                    if errors and isinstance(errors[0], dict):
                        error_text = str(errors[0].get("title") or errors[0].get("message") or "")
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
                        if _table_ready(db, "whatsapp_campaign_recipients"):
                            cursor.execute(
                                """
                                UPDATE whatsapp_campaign_recipients
                                SET status = %s,
                                    error = CASE WHEN %s = '' THEN error ELSE %s END
                                WHERE message_id = %s
                                """,
                                (delivery[:40], error_text[:300], error_text[:300], message_id),
                            )
            for contact in value.get("contacts") or []:
                if isinstance(contact, dict):
                    profile = contact.get("profile") if isinstance(contact.get("profile"), dict) else {}
                    _save_contact(db, contact.get("wa_id"), profile.get("name"))
            for item in value.get("messages") or []:
                if isinstance(item, dict):
                    _store_chat_message(db, item, item.get("from"), "in")
            for item in value.get("message_echoes") or []:
                if isinstance(item, dict):
                    _store_chat_message(db, item, item.get("to"), "out")
            for block in value.get("history") or []:
                if not isinstance(block, dict):
                    continue
                for thread in block.get("threads") or []:
                    if not isinstance(thread, dict):
                        continue
                    customer = indian_mobile(thread.get("id"))
                    if customer is None:
                        continue
                    for item in thread.get("messages") or []:
                        if not isinstance(item, dict):
                            continue
                        sender = indian_mobile(item.get("from"))
                        _store_chat_message(db, item, customer, "in" if sender == customer else "out")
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
