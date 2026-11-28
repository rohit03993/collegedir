"""Lists, campaigns, template delete, and usage for the WhatsApp desk."""

import json
import re
import time
from urllib.parse import quote

from fastapi import Body, Depends, HTTPException, Query

from api.admin import connection, require_admin
from api.whatsapp import (
    admin_router,
    graph,
    indian_mobile,
    message_payload,
    meta_error,
    placeholder_order,
    remember,
    _configured,
    _guard,
    _table_ready,
)

RATES = {"MARKETING": 0.8631, "UTILITY": 0.1150, "AUTHENTICATION": 0.1150}
OFFICE_SQL = "Apply db/whatsapp_office.sql to admission_setu1, then restart the API."


def _lines(value):
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


def parse_people(text):
    people = []
    seen = set()
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.lower().startswith("name"):
            continue
        if "," in line or "\t" in line or ";" in line:
            name, raw = re.split(r"[,;\t]", line, maxsplit=1)
        else:
            bits = line.rsplit(None, 1)
            if len(bits) == 2 and indian_mobile(bits[1]):
                name, raw = bits
            else:
                name, raw = "", line
        phone = indian_mobile(raw)
        if phone is None or phone in seen:
            continue
        seen.add(phone)
        people.append((name.strip()[:80], phone))
    return people


def _fill(text, values):
    result = text or ""
    for index, value in enumerate(values, start=1):
        result = re.sub(r"\{\{\s*" + str(index) + r"\s*\}\}", value, result)
    return result


def _resolve(stored, person_name):
    values = []
    for item in stored or []:
        text = str(item)
        values.append(person_name or "there" if text.strip().upper() == "NAME" else text)
    return values


def template_message(phone, row, values):
    category = str(row["category"] or "").upper()
    if category == "AUTHENTICATION":
        code = (values[0] if values else "").strip()
        if not re.fullmatch(r"\d{4,8}", code):
            raise HTTPException(status_code=400, detail="An authentication template needs the code as its value.")
        return message_payload(phone, code, row["name"], row["language"], True), "Login code"
    order = placeholder_order(row["body"])
    if len(values) < len(order):
        raise HTTPException(status_code=400, detail=f"Enter {len(order)} value(s), one for each {{{{n}}}} in the message.")
    chosen = [value.strip() or "-" for value in values[: len(order)]]
    components = []
    if order:
        components.append({
            "type": "body",
            "parameters": [{"type": "text", "text": value[:1024]} for value in chosen],
        })
    payload = {
        "messaging_product": "whatsapp",
        "to": phone,
        "type": "template",
        "template": {
            "name": row["name"],
            "language": {"code": row["language"] or "en"},
            "components": components,
        },
    }
    return payload, _fill(row["body"], chosen) or row["name"]


def _template(db, name, language):
    with db.cursor() as cursor:
        if language:
            cursor.execute(
                """
                SELECT name, language, category, status, body
                FROM whatsapp_templates
                WHERE name = %s AND language = %s
                """,
                (name, language),
            )
        else:
            cursor.execute(
                """
                SELECT name, language, category, status, body
                FROM whatsapp_templates
                WHERE name = %s
                ORDER BY CASE WHEN status = 'APPROVED' THEN 0 ELSE 1 END, language
                LIMIT 1
                """,
                (name,),
            )
        return cursor.fetchone()


def _office(db):
    if not _table_ready(db, "whatsapp_lists") or not _table_ready(db, "whatsapp_campaigns"):
        raise HTTPException(status_code=503, detail=OFFICE_SQL)


@admin_router.post("/template/delete")
def delete_template(body: dict = Body(...), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    name = re.sub(r"[^a-z0-9_]", "", str(body.get("name") or "").strip().lower())
    if not name:
        raise HTTPException(status_code=400, detail="Choose a template.")
    if not settings["waba_id"] or not settings["access_token"]:
        raise HTTPException(status_code=400, detail="Save the connection first.")
    status, payload = graph(
        "DELETE",
        f"{settings['waba_id']}/message_templates?name={quote(name)}",
        settings["access_token"],
    )
    if status not in (200, 201):
        raise HTTPException(status_code=400, detail=meta_error(payload))
    with db.cursor() as cursor:
        cursor.execute("DELETE FROM whatsapp_templates WHERE name = %s", (name,))
    db.commit()
    return {"ok": True}


@admin_router.post("/send")
def send_template(body: dict = Body(...), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    phone = indian_mobile(body.get("phone"))
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    if not _configured(settings):
        raise HTTPException(status_code=400, detail="Save the connection first.")
    if not _table_ready(db, "whatsapp_templates"):
        raise HTTPException(status_code=503, detail="Apply db/whatsapp_desk.sql to admission_setu1, then restart the API.")
    row = _template(db, str(body.get("template") or "").strip(), str(body.get("language") or "").strip())
    if row is None:
        raise HTTPException(status_code=400, detail="Sync templates, then choose one.")
    if row["status"] != "APPROVED":
        raise HTTPException(status_code=400, detail="Meta has not approved this template yet. Press Sync after it is approved.")
    values = _lines(body.get("values"))
    payload, preview = template_message(phone, row, values)
    status, result = graph("POST", f"{settings['phone_number_id']}/messages", settings["access_token"], payload)
    if status != 200:
        raise HTTPException(status_code=400, detail=meta_error(result))
    message_id = str((result.get("messages") or [{}])[0].get("id") or "")
    remember(db, phone, "out", "template", preview, row["name"], message_id, "sent")
    db.commit()
    return {"ok": True, "message": "The template was sent."}


@admin_router.get("/lists")
def read_lists(staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _guard(db)
    _office(db)
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT lists.id, lists.name, lists.created_at, COUNT(members.id)::int AS people
            FROM whatsapp_lists AS lists
            LEFT JOIN whatsapp_list_members AS members ON members.list_id = lists.id
            GROUP BY lists.id
            ORDER BY lists.created_at DESC
            """
        )
        rows = cursor.fetchall()
    return {
        "items": [
            {"id": row["id"], "name": row["name"], "people": row["people"], "createdAt": row["created_at"].isoformat()}
            for row in rows
        ]
    }


@admin_router.post("/lists")
def create_list(body: dict = Body(...), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _guard(db)
    _office(db)
    name = str(body.get("name") or "").strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Name the list.")
    people = parse_people(body.get("people"))
    if not people:
        raise HTTPException(status_code=400, detail="Add at least one Indian mobile number.")
    if len(people) > 5000:
        raise HTTPException(status_code=400, detail="A list can hold 5,000 numbers. Split this one.")
    with db.cursor() as cursor:
        cursor.execute("INSERT INTO whatsapp_lists (name) VALUES (%s) RETURNING id", (name[:80],))
        list_id = cursor.fetchone()["id"]
        for person, phone in people:
            cursor.execute(
                "INSERT INTO whatsapp_list_members (list_id, name, phone) VALUES (%s, %s, %s)",
                (list_id, person, phone),
            )
    db.commit()
    return {"ok": True, "id": list_id, "people": len(people)}


@admin_router.post("/lists/delete")
def delete_list(body: dict = Body(...), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _guard(db)
    _office(db)
    with db.cursor() as cursor:
        cursor.execute("DELETE FROM whatsapp_lists WHERE id = %s", (int(body.get("id") or 0),))
    db.commit()
    return {"ok": True}


def _campaign_rows(db, campaign_id):
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT
                campaigns.id, campaigns.name, campaigns.template_name, campaigns.template_language,
                campaigns.category, campaigns.created_at,
                COUNT(recipients.id)::int AS people,
                COUNT(recipients.id) FILTER (WHERE recipients.status = 'pending')::int AS pending,
                COUNT(recipients.id) FILTER (WHERE recipients.status IN ('sent', 'delivered', 'read'))::int AS sent,
                COUNT(recipients.id) FILTER (WHERE recipients.status IN ('delivered', 'read'))::int AS delivered,
                COUNT(recipients.id) FILTER (WHERE recipients.status = 'read')::int AS read,
                COUNT(recipients.id) FILTER (WHERE recipients.status = 'failed')::int AS failed
            FROM whatsapp_campaigns AS campaigns
            LEFT JOIN whatsapp_campaign_recipients AS recipients ON recipients.campaign_id = campaigns.id
            GROUP BY campaigns.id
            ORDER BY campaigns.created_at DESC
            """
        )
        rows = cursor.fetchall()
        detail = None
        if campaign_id:
            cursor.execute(
                """
                SELECT phone, name, status, error, sent_at
                FROM whatsapp_campaign_recipients
                WHERE campaign_id = %s
                ORDER BY id
                LIMIT 300
                """,
                (campaign_id,),
            )
            detail = cursor.fetchall()
    return rows, detail


@admin_router.get("/campaigns")
def read_campaigns(campaign: int = Query(default=0), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _guard(db)
    _office(db)
    rows, detail = _campaign_rows(db, campaign)
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT lists.id, lists.name, COUNT(members.id)::int AS people
            FROM whatsapp_lists AS lists
            LEFT JOIN whatsapp_list_members AS members ON members.list_id = lists.id
            GROUP BY lists.id
            ORDER BY lists.name
            """
        )
        lists = cursor.fetchall()
        cursor.execute(
            """
            SELECT name, language, category, body
            FROM whatsapp_templates
            WHERE status = 'APPROVED' AND category IN ('MARKETING', 'UTILITY')
            ORDER BY name, language
            """
        )
        templates = cursor.fetchall()
    def pack(row):
        return {
            "id": row["id"],
            "name": row["name"],
            "templateName": row["template_name"],
            "language": row["template_language"],
            "category": row["category"],
            "createdAt": row["created_at"].isoformat(),
            "people": row["people"],
            "pending": row["pending"],
            "sent": row["sent"],
            "delivered": row["delivered"],
            "read": row["read"],
            "failed": row["failed"],
            "estimate": round(row["people"] * RATES.get(row["category"], 0), 2),
        }
    return {
        "rates": RATES,
        "lists": [{"id": row["id"], "name": row["name"], "people": row["people"]} for row in lists],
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
        "campaigns": [pack(row) for row in rows],
        "recipients": [
            {
                "phone": row["phone"],
                "name": row["name"],
                "status": row["status"],
                "error": row["error"],
                "sentAt": row["sent_at"].isoformat() if row["sent_at"] else "",
            }
            for row in (detail or [])
        ],
    }


@admin_router.post("/campaigns")
def create_campaign(body: dict = Body(...), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _guard(db)
    _office(db)
    name = str(body.get("name") or "").strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Name the campaign.")
    row = _template(db, str(body.get("template") or "").strip(), str(body.get("language") or "").strip())
    if row is None or row["status"] != "APPROVED" or row["category"] not in {"MARKETING", "UTILITY"}:
        raise HTTPException(status_code=400, detail="Choose an approved Marketing or Utility template. Authentication templates stay on the login-code form.")
    needed = len(placeholder_order(row["body"]))
    values = _lines(body.get("values"))
    if len(values) < needed:
        raise HTTPException(status_code=400, detail=f"Enter {needed} value(s). Write NAME on its own line to use each person's name.")
    list_id = int(body.get("listId") or 0)
    with db.cursor() as cursor:
        cursor.execute("SELECT name, phone FROM whatsapp_list_members WHERE list_id = %s ORDER BY id", (list_id,))
        members = cursor.fetchall()
        if not members:
            raise HTTPException(status_code=400, detail="That list has no numbers.")
        cursor.execute(
            """
            INSERT INTO whatsapp_campaigns (name, template_name, template_language, category, variables)
            VALUES (%s, %s, %s, %s, %s::jsonb)
            RETURNING id
            """,
            (name[:80], row["name"], row["language"], row["category"], json.dumps(values[:needed])),
        )
        campaign_id = cursor.fetchone()["id"]
        for member in members:
            cursor.execute(
                """
                INSERT INTO whatsapp_campaign_recipients (campaign_id, phone, name)
                VALUES (%s, %s, %s)
                """,
                (campaign_id, member["phone"], member["name"]),
            )
    db.commit()
    estimate = round(len(members) * RATES.get(row["category"], 0), 2)
    return {"ok": True, "id": campaign_id, "people": len(members), "estimate": estimate}


@admin_router.post("/campaigns/send")
def send_campaign(body: dict = Body(...), staff=Depends(require_admin), db=Depends(connection)):
    del staff
    settings = _guard(db)
    _office(db)
    if not _configured(settings):
        raise HTTPException(status_code=400, detail="Save the connection first.")
    campaign_id = int(body.get("id") or 0)
    with db.cursor() as cursor:
        cursor.execute(
            "SELECT template_name, template_language, variables FROM whatsapp_campaigns WHERE id = %s",
            (campaign_id,),
        )
        campaign = cursor.fetchone()
    if campaign is None:
        raise HTTPException(status_code=404, detail="That campaign was not found.")
    row = _template(db, campaign["template_name"], campaign["template_language"])
    if row is None or row["status"] != "APPROVED":
        raise HTTPException(status_code=400, detail="This template is no longer approved. Sync templates before sending.")
    stored = campaign["variables"] if isinstance(campaign["variables"], list) else json.loads(campaign["variables"] or "[]")
    deadline = time.monotonic() + 30
    sent = 0
    failed = 0
    while time.monotonic() < deadline and sent + failed < 40:
        with db.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, phone, name
                FROM whatsapp_campaign_recipients
                WHERE campaign_id = %s AND status = 'pending'
                ORDER BY id
                LIMIT 1
                """,
                (campaign_id,),
            )
            person = cursor.fetchone()
        if person is None:
            break
        try:
            payload, preview = template_message(person["phone"], row, _resolve(stored, person["name"]))
            status, result = graph(
                "POST",
                f"{settings['phone_number_id']}/messages",
                settings["access_token"],
                payload,
            )
            if status != 200:
                message = meta_error(result)
                if status in (0, 429) or "rate" in message.lower():
                    break
                raise HTTPException(status_code=400, detail=message)
            message_id = str((result.get("messages") or [{}])[0].get("id") or "")
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE whatsapp_campaign_recipients
                    SET status = 'sent', message_id = %s, error = '', sent_at = now()
                    WHERE id = %s
                    """,
                    (message_id, person["id"]),
                )
            remember(db, person["phone"], "out", "template", preview, row["name"], message_id, "sent")
            sent += 1
        except HTTPException as exc:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE whatsapp_campaign_recipients
                    SET status = 'failed', error = %s, sent_at = now()
                    WHERE id = %s
                    """,
                    (str(exc.detail)[:300], person["id"]),
                )
            failed += 1
        db.commit()
    with db.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*)::int AS pending FROM whatsapp_campaign_recipients WHERE campaign_id = %s AND status = 'pending'",
            (campaign_id,),
        )
        pending = cursor.fetchone()["pending"]
    return {"ok": True, "sent": sent, "failed": failed, "pending": pending}


@admin_router.get("/usage")
def read_usage(staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _guard(db)
    if not _table_ready(db, "whatsapp_messages"):
        raise HTTPException(status_code=503, detail="Apply db/whatsapp_desk.sql to admission_setu1, then restart the API.")
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE direction = 'out')::int AS sent,
                COUNT(*) FILTER (WHERE direction = 'out' AND status IN ('delivered', 'read'))::int AS delivered,
                COUNT(*) FILTER (WHERE direction = 'out' AND status = 'read')::int AS read,
                COUNT(*) FILTER (WHERE direction = 'out' AND status = 'failed')::int AS failed,
                COUNT(*) FILTER (WHERE direction = 'in')::int AS inbound
            FROM whatsapp_messages
            WHERE created_at > now() - interval '30 days'
            """
        )
        totals = cursor.fetchone()
        groups = []
        if _table_ready(db, "whatsapp_templates"):
            cursor.execute(
                """
                SELECT
                    CASE
                        WHEN messages.template_name = '' THEN 'SERVICE'
                        ELSE COALESCE(templates.category, 'UNKNOWN')
                    END AS category,
                    COUNT(*)::int AS total
                FROM whatsapp_messages AS messages
                LEFT JOIN (
                    SELECT DISTINCT ON (name) name, category
                    FROM whatsapp_templates
                    ORDER BY name, synced_at DESC
                ) AS templates ON templates.name = messages.template_name
                WHERE messages.direction = 'out'
                  AND messages.status <> 'failed'
                  AND messages.created_at > now() - interval '30 days'
                GROUP BY 1
                ORDER BY 2 DESC
                """
            )
            groups = cursor.fetchall()
    estimate = 0
    items = []
    for group in groups:
        category = group["category"] or "UNKNOWN"
        rate = 0 if category == "SERVICE" else RATES.get(category, 0)
        amount = round(group["total"] * rate, 2)
        estimate += amount
        items.append({"category": category, "total": group["total"], "rate": rate, "amount": amount})
    return {
        "days": 30,
        "sent": totals["sent"],
        "delivered": totals["delivered"],
        "read": totals["read"],
        "failed": totals["failed"],
        "inbound": totals["inbound"],
        "estimate": round(estimate, 2),
        "rates": RATES,
        "items": items,
    }
