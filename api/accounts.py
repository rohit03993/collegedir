"""Public WhatsApp sign-in. Staff email login stays on /api/admin."""

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Header, HTTPException
from psycopg.errors import UniqueViolation

from api.admin import connection, require_admin
from api.auth import expiry, new_token
from api.predictor import student_from_form
from api.whatsapp import (
    _account,
    _column_ready,
    _configured,
    _guard,
    _table_ready,
    _template_status,
    accept_login_code,
    indian_mobile,
    send_otp,
)

OWNER_PHONE = "918109462946"

router = APIRouter(prefix="/api/account")
admin_router = APIRouter(prefix="/api/admin/accounts")
SQL = "Apply db/accounts.sql to admission_setu1, then restart the API."


def person_name(value):
    text = " ".join(str(value or "").split())
    if len(text) < 2 or len(text) > 60 or "<" in text or ">" in text:
        raise HTTPException(status_code=400, detail="Enter the person's name.")
    return text


def _accounts_ready(db):
    if not _table_ready(db, "accounts") or not _table_ready(db, "account_sessions"):
        raise HTTPException(status_code=503, detail=SQL)


def channel_problem(db):
    try:
        settings = _guard(db)
    except HTTPException as exc:
        return str(exc.detail)
    if not _configured(settings):
        return "WhatsApp sign-in is not available yet."
    account = _account(settings, db)
    if account.get("tone") != "green":
        return "WhatsApp sign-in is not available until the connection is green."
    if _template_status(settings) != "APPROVED":
        return "WhatsApp is connected. The login code template is still with Meta."
    if not _table_ready(db, "accounts"):
        return SQL
    return ""


def _staff_row(db, phone, bind):
    if not _column_ready(db, "staff", "phone"):
        return None
    with db.cursor() as cursor:
        cursor.execute(
            "SELECT id, name, role, is_active FROM staff WHERE phone = %s",
            (phone,),
        )
        row = cursor.fetchone()
        if row is not None:
            if not row["is_active"]:
                raise HTTPException(status_code=403, detail="This number's access is turned off.")
            return row
        if phone != OWNER_PHONE:
            return None
        if not bind:
            return {"id": 0, "name": "Admin", "role": "admin", "is_active": True}
        cursor.execute(
            """
            SELECT id, name, role
            FROM staff
            WHERE role = 'admin' AND is_active
            ORDER BY id
            LIMIT 1
            """
        )
        admin = cursor.fetchone()
        if admin is None:
            raise HTTPException(status_code=503, detail="Create the first staff admin, then this number can open the dashboard.")
        cursor.execute("UPDATE staff SET phone = %s WHERE id = %s", (OWNER_PHONE, admin["id"]))
    try:
        db.commit()
    except UniqueViolation:
        db.rollback()
        raise HTTPException(status_code=400, detail="That admin number is already saved on another staff account.")
    with db.cursor() as cursor:
        cursor.execute(
            "SELECT id, name, role, is_active FROM staff WHERE phone = %s",
            (OWNER_PHONE,),
        )
        return cursor.fetchone()


def _staff_session(db, staff_id):
    token = new_token()
    with db.cursor() as cursor:
        cursor.execute(
            "INSERT INTO staff_sessions (token, staff_id, expires_at) VALUES (%s, %s, %s)",
            (token, staff_id, expiry()),
        )
    db.commit()
    return token


def _find(db, phone):
    with db.cursor() as cursor:
        cursor.execute("SELECT id, phone, name FROM accounts WHERE phone = %s", (phone,))
        return cursor.fetchone()


def _public(row):
    return {"id": row["id"], "name": row["name"], "phone": row["phone"]}


def _open_session(db, account_id):
    token = new_token()
    with db.cursor() as cursor:
        cursor.execute(
            "INSERT INTO account_sessions (token, account_id, expires_at) VALUES (%s, %s, %s)",
            (token, account_id, expiry()),
        )
    db.commit()
    return token


def current_account(authorization: str = Header(default=""), db=Depends(connection)):
    token = authorization.removeprefix("Bearer ").strip()
    if not token or token == authorization:
        raise HTTPException(status_code=401, detail="Sign in again.")
    try:
        with db.cursor() as cursor:
            cursor.execute(
                """
                SELECT accounts.id, accounts.name, accounts.phone
                FROM account_sessions
                JOIN accounts ON accounts.id = account_sessions.account_id
                WHERE account_sessions.token = %s AND account_sessions.expires_at > now()
                """,
                (token,),
            )
            row = cursor.fetchone()
    except Exception as exc:
        if getattr(exc, "sqlstate", "") == "42P01":
            raise HTTPException(status_code=503, detail=SQL) from exc
        raise
    if row is None:
        raise HTTPException(status_code=401, detail="Sign in again.")
    return row


@router.get("/status")
def status(db=Depends(connection)):
    problem = channel_problem(db)
    return {"ready": problem == "", "message": problem}


@router.post("/start")
def start(body: dict, db=Depends(connection)):
    problem = channel_problem(db)
    if problem:
        raise HTTPException(status_code=503, detail=problem)
    _accounts_ready(db)
    phone = indian_mobile(body.get("phone"))
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    staff = _staff_row(db, phone, bind=False)
    if staff is not None:
        send_otp(db, phone, "login")
        return {"step": "code", "phone": phone, "name": staff["name"], "kind": "staff"}
    row = _find(db, phone)
    if row is None:
        return {"step": "name", "phone": phone}
    send_otp(db, phone, "login")
    return {"step": "code", "phone": phone, "name": row["name"], "kind": "account"}


@router.post("/code")
def send_code(body: dict, db=Depends(connection)):
    problem = channel_problem(db)
    if problem:
        raise HTTPException(status_code=503, detail=problem)
    _accounts_ready(db)
    phone = indian_mobile(body.get("phone"))
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    staff = _staff_row(db, phone, bind=False)
    if staff is not None:
        send_otp(db, phone, "login")
        return {"step": "code", "phone": phone, "name": staff["name"], "kind": "staff"}
    row = _find(db, phone)
    name = row["name"] if row else person_name(body.get("name"))
    send_otp(db, phone, "login")
    return {"step": "code", "phone": phone, "name": name, "kind": "account"}


@router.post("/verify")
def verify(body: dict, db=Depends(connection)):
    _accounts_ready(db)
    phone = indian_mobile(body.get("phone"))
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    staff = _staff_row(db, phone, bind=False)
    row = _find(db, phone)
    if staff is None and row is None:
        person_name(body.get("name"))
    phone, _proof = accept_login_code(db, phone, body.get("code"))
    staff = _staff_row(db, phone, bind=True)
    if staff is not None:
        token = _staff_session(db, staff["id"])
        return {"token": token, "kind": "staff", "name": staff["name"], "role": staff["role"]}
    row = _find(db, phone)
    name = row["name"] if row else person_name(body.get("name"))
    if row is None:
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO accounts (phone, name) VALUES (%s, %s) RETURNING id, phone, name",
                    (phone, name),
                )
                row = cursor.fetchone()
            db.commit()
        except UniqueViolation:
            db.rollback()
            row = _find(db, phone)
            if row is None:
                raise HTTPException(status_code=400, detail="That number could not be saved. Try the code again.")
    token = _open_session(db, row["id"])
    return {"token": token, "kind": "account", "account": _public(row)}


@router.post("/gate")
def gate(body: dict, db=Depends(connection)):
    """Name and phone first. WhatsApp sends the code to that number. The account is created after the code matches."""
    _accounts_ready(db)
    phone = indian_mobile(body.get("phone"))
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    name = person_name(body.get("name"))
    code = str(body.get("code") or "").strip()
    if not code:
        problem = channel_problem(db)
        if problem:
            raise HTTPException(status_code=503, detail=problem)
        send_otp(db, phone, "login")
        return {"step": "code", "phone": phone, "name": name}
    phone, _proof = accept_login_code(db, phone, code)
    row = _find(db, phone)
    if row is None:
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO accounts (phone, name) VALUES (%s, %s) RETURNING id, phone, name",
                    (phone, name),
                )
                row = cursor.fetchone()
            db.commit()
        except UniqueViolation:
            db.rollback()
            row = _find(db, phone)
            if row is None:
                raise HTTPException(status_code=400, detail="That number could not be saved. Ask for a new code.")
    token = _open_session(db, row["id"])
    return {"token": token, "kind": "account", "account": _public(row), "step": "ready"}


PREDICTION_SQL = """
CREATE TABLE IF NOT EXISTS account_predictions (
    account_id bigint PRIMARY KEY REFERENCES accounts (id) ON DELETE CASCADE,
    exam text NOT NULL,
    category text NOT NULL,
    gender text NOT NULL,
    home_state text NOT NULL,
    input_type text NOT NULL,
    rank integer,
    percentile numeric,
    marks numeric,
    crl integer,
    updated_at timestamptz NOT NULL DEFAULT now()
)
"""
CHOICES_SQL = """
CREATE TABLE IF NOT EXISTS account_choices (
    account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    position smallint NOT NULL,
    seat_key text NOT NULL,
    college text NOT NULL,
    slug text NOT NULL DEFAULT '',
    branch text NOT NULL,
    quota text NOT NULL DEFAULT '',
    round_name text NOT NULL DEFAULT '',
    gender text NOT NULL DEFAULT '',
    opening_rank integer,
    closing_rank integer,
    chance text NOT NULL DEFAULT '',
    PRIMARY KEY (account_id, seat_key)
)
"""
CHOICE_LIMIT = 40
CATEGORY_LABELS = {
    "OPEN": "General",
    "EWS": "EWS",
    "OBC-NCL": "OBC-NCL",
    "SC": "SC",
    "ST": "ST",
}


def _ensure_predictions(db):
    _accounts_ready(db)
    with db.cursor() as cursor:
        cursor.execute(PREDICTION_SQL)
        cursor.execute(CHOICES_SQL)
    db.commit()


def _number(value):
    if value is None:
        return None
    number = float(value)
    return int(number) if number.is_integer() else number


def _stored_check(body):
    try:
        student = student_from_form(
            str(body.get("exam") or ""),
            str(body.get("rank") or ""),
            str(body.get("category") or ""),
            str(body.get("gender") or ""),
            str(body.get("home_state") or ""),
            str(body.get("crl") or ""),
            str(body.get("input_type") or "rank"),
            str(body.get("percentile") or ""),
            str(body.get("marks") or ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    kind = str(body.get("input_type") or "rank").strip().lower()
    if kind not in ("rank", "percentile", "marks"):
        kind = "rank"
    return {
        "exam": student["exam"],
        "category": student["category"],
        "gender": student["gender"],
        "home_state": student["home_state"],
        "input_type": kind,
        "rank": student["rank"] if kind == "rank" else None,
        "percentile": _number(body.get("percentile")) if kind == "percentile" else None,
        "marks": _number(body.get("marks")) if kind == "marks" else None,
        "crl": student["crl"] if student["exam"] == "JEE Main" and student["category"] != "OPEN" else None,
    }


def _prediction_public(row):
    if row is None:
        return {"saved": False}
    pairs = {
        "exam": row["exam"],
        "category": row["category"],
        "gender": row["gender"],
        "home_state": row["home_state"],
        "input_type": row["input_type"],
    }
    if row["input_type"] == "percentile" and row["percentile"] is not None:
        pairs["percentile"] = _number(row["percentile"])
    elif row["input_type"] == "marks" and row["marks"] is not None:
        pairs["marks"] = _number(row["marks"])
    elif row["rank"] is not None:
        pairs["rank"] = row["rank"]
    if row["crl"] is not None and row["category"] != "OPEN":
        pairs["crl"] = row["crl"]
    entered = row["rank"]
    if row["input_type"] == "percentile":
        entered = _number(row["percentile"])
    elif row["input_type"] == "marks":
        entered = _number(row["marks"])
    return {
        "saved": True,
        "exam": row["exam"],
        "category": CATEGORY_LABELS.get(row["category"], row["category"]),
        "gender": "Female" if row["gender"] == "female" else "Male",
        "homeState": row["home_state"],
        "inputType": row["input_type"],
        "entered": entered,
        "href": "/predictor?" + urlencode(pairs),
        "savedOn": row["updated_at"].strftime("%d %b %Y"),
    }


@router.get("/me")
def me(account=Depends(current_account)):
    return _public(account)


@router.get("/prediction")
def read_prediction(account=Depends(current_account), db=Depends(connection)):
    _ensure_predictions(db)
    with db.cursor() as cursor:
        cursor.execute("SELECT * FROM account_predictions WHERE account_id = %s", (account["id"],))
        row = cursor.fetchone()
    return _prediction_public(row)


@router.put("/prediction")
def save_prediction(body: dict, account=Depends(current_account), db=Depends(connection)):
    _ensure_predictions(db)
    saved = _stored_check(body)
    with db.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO account_predictions (
                account_id, exam, category, gender, home_state, input_type, rank, percentile, marks, crl, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (account_id) DO UPDATE SET
                exam = EXCLUDED.exam,
                category = EXCLUDED.category,
                gender = EXCLUDED.gender,
                home_state = EXCLUDED.home_state,
                input_type = EXCLUDED.input_type,
                rank = EXCLUDED.rank,
                percentile = EXCLUDED.percentile,
                marks = EXCLUDED.marks,
                crl = EXCLUDED.crl,
                updated_at = now()
            """,
            (
                account["id"],
                saved["exam"],
                saved["category"],
                saved["gender"],
                saved["home_state"],
                saved["input_type"],
                saved["rank"],
                saved["percentile"],
                saved["marks"],
                saved["crl"],
            ),
        )
    db.commit()
    return {"ok": True}


def _whole_number(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clip(value, limit):
    return str(value or "").strip()[:limit]


def _clean_choice(item, position):
    if not isinstance(item, dict):
        raise HTTPException(status_code=400, detail="Each choice needs a college and a branch.")
    college = _clip(item.get("college"), 300)
    branch = _clip(item.get("branch"), 300)
    seat_key = _clip(item.get("seatKey"), 400)
    if not college or not branch or not seat_key:
        raise HTTPException(status_code=400, detail="Each choice needs a college and a branch.")
    return {
        "position": position,
        "seat_key": seat_key,
        "college": college,
        "slug": _clip(item.get("slug"), 200),
        "branch": branch,
        "quota": _clip(item.get("quota"), 80),
        "round_name": _clip(item.get("roundName"), 40),
        "gender": _clip(item.get("gender"), 40),
        "opening_rank": _whole_number(item.get("openingRank")),
        "closing_rank": _whole_number(item.get("closingRank")),
        "chance": _clip(item.get("chance"), 20),
    }


def _choice_public(row):
    return {
        "position": row["position"],
        "seatKey": row["seat_key"],
        "college": row["college"],
        "slug": row["slug"] or None,
        "branch": row["branch"],
        "quota": row["quota"],
        "roundName": row["round_name"],
        "gender": row["gender"],
        "openingRank": row["opening_rank"],
        "closingRank": row["closing_rank"],
        "chance": row["chance"],
    }


@router.get("/choices")
def read_choices(account=Depends(current_account), db=Depends(connection)):
    _ensure_predictions(db)
    with db.cursor() as cursor:
        cursor.execute(
            "SELECT * FROM account_choices WHERE account_id = %s ORDER BY position, seat_key",
            (account["id"],),
        )
        rows = cursor.fetchall()
    return {"choices": [_choice_public(row) for row in rows], "limit": CHOICE_LIMIT}


@router.put("/choices")
def save_choices(body: dict, account=Depends(current_account), db=Depends(connection)):
    _ensure_predictions(db)
    items = body.get("choices")
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="Send the choice list.")
    if len(items) > CHOICE_LIMIT:
        raise HTTPException(status_code=400, detail="A choice list can hold 40 seats.")
    cleaned = []
    seen = set()
    for item in items:
        choice = _clean_choice(item, len(cleaned) + 1)
        if choice["seat_key"] in seen:
            continue
        seen.add(choice["seat_key"])
        cleaned.append(choice)
    with db.cursor() as cursor:
        cursor.execute("DELETE FROM account_choices WHERE account_id = %s", (account["id"],))
        for choice in cleaned:
            cursor.execute(
                """
                INSERT INTO account_choices (
                    account_id, position, seat_key, college, slug, branch, quota,
                    round_name, gender, opening_rank, closing_rank, chance
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    account["id"],
                    choice["position"],
                    choice["seat_key"],
                    choice["college"],
                    choice["slug"],
                    choice["branch"],
                    choice["quota"],
                    choice["round_name"],
                    choice["gender"],
                    choice["opening_rank"],
                    choice["closing_rank"],
                    choice["chance"],
                ),
            )
    db.commit()
    return {"ok": True, "count": len(cleaned)}


@router.delete("")
def withdraw(account=Depends(current_account), db=Depends(connection)):
    _accounts_ready(db)
    with db.cursor() as cursor:
        cursor.execute("DELETE FROM accounts WHERE id = %s", (account["id"],))
    db.commit()
    return {"ok": True}


@router.post("/logout")
def logout(authorization: str = Header(default=""), db=Depends(connection)):
    token = authorization.removeprefix("Bearer ").strip()
    if token and token != authorization and _table_ready(db, "account_sessions"):
        with db.cursor() as cursor:
            cursor.execute("DELETE FROM account_sessions WHERE token = %s", (token,))
        db.commit()
    return {"ok": True}


@admin_router.get("")
def list_accounts(staff=Depends(require_admin), db=Depends(connection)):
    _accounts_ready(db)
    phone = ""
    if _column_ready(db, "staff", "phone"):
        with db.cursor() as cursor:
            cursor.execute("SELECT phone FROM staff WHERE id = %s", (staff["id"],))
            found = cursor.fetchone()
            phone = (found["phone"] if found else "") or ""
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, name, phone, created_at
            FROM accounts
            ORDER BY created_at DESC
            LIMIT 200
            """
        )
        rows = cursor.fetchall()
    return {
        "staffPhone": phone,
        "items": [
            {
                "id": row["id"],
                "name": row["name"],
                "phone": row["phone"],
                "created": row["created_at"].strftime("%d %b %Y"),
            }
            for row in rows
        ],
    }


@admin_router.post("")
def create_account(body: dict, staff=Depends(require_admin), db=Depends(connection)):
    del staff
    _accounts_ready(db)
    phone = indian_mobile(body.get("phone"))
    if phone is None:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    name = person_name(body.get("name"))
    if _find(db, phone):
        raise HTTPException(status_code=400, detail="That number already has an account. They can sign in with a WhatsApp code.")
    try:
        with db.cursor() as cursor:
            cursor.execute(
                "INSERT INTO accounts (phone, name) VALUES (%s, %s) RETURNING id",
                (phone, name),
            )
            account_id = cursor.fetchone()["id"]
        db.commit()
    except UniqueViolation:
        db.rollback()
        raise HTTPException(status_code=400, detail="That number already has an account. They can sign in with a WhatsApp code.")
    return {"ok": True, "id": account_id}


@admin_router.post("/phone")
def save_staff_phone(body: dict, staff=Depends(require_admin), db=Depends(connection)):
    if not _column_ready(db, "staff", "phone"):
        raise HTTPException(status_code=503, detail=SQL)
    raw = str(body.get("phone") or "").strip()
    phone = ""
    if raw:
        phone = indian_mobile(raw) or ""
        if not phone:
            raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number, or leave it blank.")
    try:
        with db.cursor() as cursor:
            cursor.execute("UPDATE staff SET phone = %s WHERE id = %s", (phone, staff["id"]))
        db.commit()
    except UniqueViolation:
        db.rollback()
        raise HTTPException(status_code=400, detail="That number is already saved on another staff account.")
    return {"ok": True, "phone": phone}
