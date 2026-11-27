"""Catalogue and rank check for the new Admission Setu site.

This process is meant for port 8020. It does not read admission_setu1.
"""

import hashlib
import sys
from pathlib import Path
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from api.db import ROOT, connect

PREDICTION = ROOT / "prediction"
sys.path.insert(0, str(PREDICTION))
from institutes import HOME_STATES  # noqa: E402
from match import family_counts, shortlist  # noqa: E402
from match import predict as match_seats  # noqa: E402
from predict import CATEGORIES, load_all_seats  # noqa: E402
from score import estimate_marks, estimate_percentile  # noqa: E402

STORAGE = ROOT / "storage" / "media"
COLLECTION = "admission_setu_next"
PAGE_SIZE = 20
NEET_COURSES = ("MBBS", "BDS", "B.Sc Nursing")
PREDICTABLE = {"JEE Main", "JEE Advanced", "NEET"}

app = FastAPI(title="Admission Setu")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:4322", "http://localhost:4322"],
    allow_methods=["*"],
    allow_headers=["*"],
)

SEATS = None


def seats():
    global SEATS
    if SEATS is None:
        SEATS = load_all_seats()
    return SEATS


def rupee(amount, fee_type):
    if amount is None or float(amount) <= 0:
        return None
    text = f"₹{int(amount):,}"
    if fee_type:
        text = f"{text} / {fee_type}"
    return text


def card_row(row):
    return {
        "slug": row["slug"],
        "name": row["name"],
        "city": row.get("city"),
        "state": row.get("state"),
        "ownership": row.get("ownership"),
        "course_group": row.get("course_group"),
        "fee": rupee(row.get("fee_amount"), row.get("fee_type")),
        "rating": float(row["rating"]) if row.get("rating") is not None else None,
        "image": f"/media/college/{row['slug']}" if row.get("image_source") else None,
    }


LIST_SQL = """
    SELECT c.slug, c.name, c.city, c.state, c.ownership, c.category, c.rating, c.image_source,
           fee.course_group, fee.fee_amount, fee.fee_type
    FROM colleges c
    LEFT JOIN LATERAL (
        SELECT course_group, fee_amount, fee_type
        FROM course_fees
        WHERE college_slug = c.slug AND fee_amount IS NOT NULL
        ORDER BY fee_amount
        LIMIT 1
    ) fee ON true
"""


def filters_sql(state, city, stream, course, branch, q):
    where = ["TRUE"]
    values = []
    if state:
        where.append("c.state = %s")
        values.append(state)
    if city:
        where.append("c.city = %s")
        values.append(city)
    if stream:
        where.append("c.category = %s")
        values.append(stream)
    if course:
        where.append(
            "EXISTS (SELECT 1 FROM course_fees f WHERE f.college_slug = c.slug AND f.course_group = %s)"
        )
        values.append(course)
    if branch:
        where.append(
            """
            EXISTS (
                SELECT 1 FROM course_fees f
                WHERE f.college_slug = c.slug
                  AND (f.course_name = %s OR f.specialization = %s)
            )
            """
        )
        values.extend([branch, branch])
    if q:
        where.append("(c.name ILIKE %s OR c.city ILIKE %s OR c.state ILIKE %s OR EXISTS (SELECT 1 FROM course_fees f WHERE f.college_slug = c.slug AND f.course_name ILIKE %s))")
        like = f"%{q}%"
        values.extend([like, like, like, like])
    return " AND ".join(where), values


@app.get("/api/health")
def health():
    with connect() as db:
        colleges = db.execute("SELECT count(*) AS n FROM colleges").fetchone()["n"]
    return {"ok": True, "database": "admission_setu_next", "colleges": colleges}


@app.get("/api/home")
def home():
    with connect() as db:
        streams = db.execute(
            """
            SELECT category AS name, count(*) AS count
            FROM colleges
            WHERE category IS NOT NULL AND category <> ''
            GROUP BY category
            ORDER BY count(*) DESC, category
            LIMIT 12
            """
        ).fetchall()
        colleges = db.execute(
            LIST_SQL + " ORDER BY c.priority, c.name LIMIT 8"
        ).fetchall()
        exams = db.execute(
            """
            SELECT slug, name, category, exam_date
            FROM exams
            WHERE name ILIKE 'JEE Main%'
               OR name ILIKE 'JEE Advanced%'
               OR name ILIKE 'NEET%'
               OR name ILIKE 'CUET%'
               OR name = 'CAT'
               OR name ILIKE 'CLAT%'
               OR name = 'GATE'
               OR name ILIKE 'BITSAT%'
            ORDER BY
              CASE
                WHEN name ILIKE 'JEE Main%' THEN 1
                WHEN name ILIKE 'JEE Advanced%' THEN 2
                WHEN name ILIKE 'NEET%' THEN 3
                WHEN name ILIKE 'CUET%' THEN 4
                WHEN name = 'CAT' THEN 5
                WHEN name ILIKE 'CLAT%' THEN 6
                WHEN name = 'GATE' THEN 7
                ELSE 8
              END,
              name
            LIMIT 8
            """
        ).fetchall()
        courses = db.execute(
            """
            SELECT course_group AS name, count(DISTINCT college_slug) AS count
            FROM course_fees
            WHERE course_group IS NOT NULL AND course_group <> ''
            GROUP BY course_group
            ORDER BY count(*) DESC
            LIMIT 8
            """
        ).fetchall()
    return {
        "suggestions": [row["name"] for row in courses],
        "streams": [{"name": row["name"], "count": row["count"]} for row in streams],
        "colleges": [card_row(row) for row in colleges],
        "exams": [dict(row) for row in exams],
    }


@app.get("/api/colleges")
def colleges(
    q: str = "",
    state: str = "",
    city: str = "",
    stream: str = "",
    course: str = "",
    branch: str = "",
    page: int = Query(1, ge=1),
):
    where, values = filters_sql(state, city, stream, course, branch, q.strip())
    offset = (page - 1) * PAGE_SIZE
    with connect() as db:
        total = db.execute(f"SELECT count(*) AS n FROM colleges c WHERE {where}", values).fetchone()["n"]
        rows = db.execute(
            LIST_SQL + f" WHERE {where} ORDER BY c.priority, c.name LIMIT %s OFFSET %s",
            [*values, PAGE_SIZE, offset],
        ).fetchall()
        facets = {
            "state": facet(db, "c.state", where, values),
            "city": facet(db, "c.city", where, values),
            "stream": facet(db, "c.category", where, values),
            "course": fee_facet(db, "course_group", where, values),
            "branch": fee_facet(db, "course_name", where, values),
        }
    return {
        "total": total,
        "page": page,
        "page_size": PAGE_SIZE,
        "colleges": [card_row(row) for row in rows],
        "facets": facets,
    }


def facet(db, column, where, values):
    rows = db.execute(
        f"""
        SELECT {column} AS name, count(*) AS count
        FROM colleges c
        WHERE {where} AND {column} IS NOT NULL AND {column} <> ''
        GROUP BY {column}
        ORDER BY count(*) DESC, {column}
        LIMIT 40
        """,
        values,
    ).fetchall()
    return [{"name": row["name"], "count": row["count"]} for row in rows]


def fee_facet(db, column, where, values):
    rows = db.execute(
        f"""
        SELECT f.{column} AS name, count(DISTINCT f.college_slug) AS count
        FROM course_fees f
        JOIN colleges c ON c.slug = f.college_slug
        WHERE {where} AND f.{column} IS NOT NULL AND f.{column} <> ''
        GROUP BY f.{column}
        ORDER BY count(*) DESC, f.{column}
        LIMIT 40
        """,
        values,
    ).fetchall()
    return [{"name": row["name"], "count": row["count"]} for row in rows]


@app.get("/api/colleges/{slug}")
def college(slug: str):
    with connect() as db:
        row = db.execute("SELECT * FROM colleges WHERE slug = %s", (slug,)).fetchone()
        if row is None:
            raise HTTPException(404, "College not found")
        fees = db.execute(
            """
            SELECT course_name, course_group, specialization, fee_amount, fee_type, year
            FROM course_fees
            WHERE college_slug = %s
            ORDER BY course_group, course_name
            """,
            (slug,),
        ).fetchall()
        answers = db.execute(
            """
            SELECT question, answer
            FROM faqs
            WHERE item_slug = %s
            ORDER BY display_order, id
            LIMIT 12
            """,
            (slug,),
        ).fetchall()
    data = dict(row)
    data.pop("image_source", None)
    data.pop("logo_source", None)
    data["image"] = f"/media/college/{slug}" if row["image_source"] else None
    data["logo"] = f"/media/logo/{slug}" if row["logo_source"] else None
    data["gallery"] = [f"/media/gallery/{slug}/{index}" for index, _url in enumerate(row["gallery"] or [])]
    data["rating"] = float(row["rating"]) if row["rating"] is not None else None
    data["fees"] = [
        {
            "course_name": item["course_name"],
            "course_group": item["course_group"],
            "specialization": item["specialization"],
            "fee": rupee(item["fee_amount"], item["fee_type"]),
            "year": item["year"],
        }
        for item in fees
        if item["course_name"] or item["fee_amount"] is not None
    ]
    data["answers"] = [dict(item) for item in answers]
    return data


@app.get("/api/exams")
def exams():
    with connect() as db:
        rows = db.execute(
            "SELECT slug, name, category, exam_date, summary, is_top FROM exams ORDER BY is_top DESC, name"
        ).fetchall()
    return {"exams": [dict(row) for row in rows]}


@app.get("/api/exams/{slug}")
def exam(slug: str):
    with connect() as db:
        row = db.execute("SELECT * FROM exams WHERE slug = %s", (slug,)).fetchone()
    if row is None:
        raise HTTPException(404, "Exam not found")
    data = dict(row)
    data["can_predict"] = row["name"] in PREDICTABLE
    return data


@app.get("/api/courses")
def courses(q: str = ""):
    sql = "SELECT slug, name, category, level, duration FROM courses"
    values = []
    if q.strip():
        sql += " WHERE name ILIKE %s"
        values.append(f"%{q.strip()}%")
    sql += " ORDER BY name LIMIT 60"
    with connect() as db:
        rows = db.execute(sql, values).fetchall()
    return {"courses": [dict(row) for row in rows]}


class PredictBody(BaseModel):
    exam: str
    category: str
    gender: str
    home_state: str
    course: str = ""
    input_type: str = "rank"
    rank: int | None = None
    percentile: float | None = None
    marks: float | None = None


@app.post("/api/predict")
def predict(body: PredictBody):
    exam_name = body.exam.strip()
    if exam_name not in PREDICTABLE:
        raise HTTPException(400, "This exam does not have a 2026 rank file.")
    category = CATEGORIES.get(body.category.strip().upper())
    if category is None:
        raise HTTPException(400, "Category must be General, EWS, OBC-NCL, SC, or ST.")
    if body.gender not in ("male", "female"):
        raise HTTPException(400, "Gender must be male or female.")
    if body.home_state not in HOME_STATES:
        raise HTTPException(400, "Choose a home state from the list.")
    course = body.course.strip()
    if exam_name == "NEET" and course not in NEET_COURSES:
        raise HTTPException(400, "NEET needs MBBS, BDS, or B.Sc Nursing.")
    if exam_name != "NEET":
        course = ""

    kind = (body.input_type or "rank").strip().lower()
    allowed = kind == "rank" or (exam_name == "JEE Main" and category == "OPEN" and kind in ("percentile", "marks"))
    if not allowed:
        raise HTTPException(400, "Percentile and marks are only for JEE Main General.")

    estimate = None
    if kind == "percentile":
        if body.percentile is None or not (0 < body.percentile <= 100):
            raise HTTPException(400, "Percentile must be above 0 and at most 100.")
        estimate = estimate_percentile(body.percentile)
        rank = estimate["rank"]
    elif kind == "marks":
        if body.marks is None or not (0 <= body.marks <= 300):
            raise HTTPException(400, "Marks must be from 0 to 300.")
        estimate = estimate_marks(body.marks)
        rank = estimate["rank"]
    else:
        if body.rank is None or body.rank < 1:
            raise HTTPException(400, "Rank must be 1 or more.")
        rank = body.rank

    student = {
        "rank": rank,
        "category": category,
        "gender": body.gender,
        "home_state": body.home_state,
        "exam": exam_name,
        "course": course,
    }
    matched = match_seats(student, seats())
    shown, counts = shortlist(matched, rank)
    cards = []
    for row in shown[:40]:
        cards.append(
            {
                "name": row["college"],
                "state": row["college_state"],
                "course_group": row["branch"],
                "opening_rank": row.get("opening_rank"),
                "closing_rank": row["closing_rank"],
                "chance": row["probability"].replace("-", " ").title(),
                "quota": row["quota"],
            }
        )
    return {
        "exam": exam_name,
        "rank": rank,
        "estimate": estimate,
        "total": len(shown),
        "counts": counts,
        "branches": family_counts(shown),
        "colleges": cards,
        "note": "The same marks can land on a different rank in another shift. This list uses the middle rank." if estimate and estimate["source"] == "marks" else None,
    }


@app.get("/api/states")
def states():
    return {"states": list(HOME_STATES)}


def cached_image(kind, slug, index=None):
    column = "logo_source" if kind == "logo" else "image_source"
    with connect() as db:
        row = db.execute(f"SELECT {column}, gallery FROM colleges WHERE slug = %s", (slug,)).fetchone()
    if row is None:
        raise HTTPException(404, "College not found")
    if kind == "gallery":
        gallery = row["gallery"] or []
        if index is None or index >= len(gallery):
            raise HTTPException(404, "Photo not found")
        source = gallery[index]
        name = f"{slug}-gallery-{index}"
    else:
        source = row[column]
        name = f"{slug}-{kind}"
    if not source or not str(source).startswith("https://"):
        raise HTTPException(404, "Photo not found")
    digest = hashlib.sha256(source.encode()).hexdigest()[:20]
    path = STORAGE / f"{name}-{digest}"
    if not path.exists():
        STORAGE.mkdir(parents=True, exist_ok=True)
        request = Request(source, headers={"User-Agent": "AdmissionSetu/1.0"})
        try:
            with urlopen(request, timeout=20) as response:
                path.write_bytes(response.read())
        except Exception:
            raise HTTPException(404, "Photo not available")
    return path


@app.get("/media/college/{slug}")
def college_photo(slug: str):
    return FileResponse(cached_image("college", slug))


@app.get("/media/logo/{slug}")
def college_logo(slug: str):
    return FileResponse(cached_image("logo", slug))


@app.get("/media/gallery/{slug}/{index}")
def gallery_photo(slug: str, index: int):
    return FileResponse(cached_image("gallery", slug, index))


@app.get("/api/search-engine")
def search_engine():
    """Confirms the new index name. It never opens the live colleges collection."""
    return {"collection": COLLECTION}
