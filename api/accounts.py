"""Public WhatsApp sign-in. Staff email login stays on /api/admin."""

from fastapi import APIRouter, Depends, Header, HTTPException
from psycopg.errors import UniqueViolation

from api.admin import connection, require_admin
from api.auth import expiry, new_token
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


@router.get("/me")
def me(account=Depends(current_account)):
    return _public(account)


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
