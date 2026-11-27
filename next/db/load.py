"""Load dekho-campus files into a new empty database.

Refuses admission_setu and admission_setu1 so the working site stays as it is.
Run from this folder after you create the database:

    python db/load.py
"""

import json
import os
import re
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = Path(os.environ.get("CATALOGUE_DIR", r"F:\Rohit Development\admission setu\dekho-campus"))
BLOCKED = {"admission_setu", "admission_setu1", "postgres", "template0", "template1"}
BRAND = re.compile(r"dekhocampus", re.I)


def database_url():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip()
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise SystemExit("Set DATABASE_URL in .env first.")
    return url


def database_name(url):
    return url.rsplit("/", 1)[-1].split("?")[0]


def blank(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def clean(value):
    text = blank(value)
    if not text:
        return None
    text = BRAND.sub("", text)
    return re.sub(r"\s{2,}", " ", text).strip() or None


def lines(name):
    path = CATALOGUE / name
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                yield json.loads(line)


def chunks(rows, size=400):
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def load():
    url = database_url()
    name = database_name(url)
    if name in BLOCKED:
        raise SystemExit(f"Refusing to load into {name}.")
    if not CATALOGUE.exists():
        raise SystemExit(f"Catalogue folder not found: {CATALOGUE}")

    schema = (ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
    with psycopg.connect(url) as db:
        db.execute(schema)
        for table in (
            "faqs",
            "scholarships",
            "articles",
            "exams",
            "course_fees",
            "colleges",
            "courses",
            "states_cities",
        ):
            db.execute(f"TRUNCATE {table} RESTART IDENTITY")
        db.commit()
        load_states(db)
        load_courses(db)
        load_colleges(db)
        load_fees(db)
        load_exams(db)
        load_articles(db)
        load_scholarships(db)
        load_faqs(db)
        counts = {}
        for table in (
            "states_cities",
            "courses",
            "colleges",
            "course_fees",
            "exams",
            "articles",
            "scholarships",
            "faqs",
        ):
            counts[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    print(json.dumps(counts, indent=2))


def load_states(db):
    rows = (
        (clean(row.get("state")), clean(row.get("city")))
        for row in lines("states_cities.jsonl")
        if row.get("is_active", True) and clean(row.get("state")) and clean(row.get("city"))
    )
    seen = set()

    def unique():
        for row in rows:
            if row in seen:
                continue
            seen.add(row)
            yield row

    for batch in chunks(unique()):
        db.cursor().executemany(
            "INSERT INTO states_cities (state, city) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            batch,
        )
    db.commit()


def load_courses(db):
    def rows():
        for row in lines("courses.jsonl"):
            slug = clean(row.get("slug"))
            name = clean(row.get("name"))
            if not slug or not name or not row.get("is_active", True):
                continue
            yield (
                slug,
                name,
                clean(row.get("category")),
                clean(row.get("level")),
                clean(row.get("duration")),
                clean(row.get("short_description") or row.get("description")),
            )

    for batch in chunks(rows()):
        db.cursor().executemany(
            """
            INSERT INTO courses (slug, name, category, level, duration, description)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (slug) DO NOTHING
            """,
            batch,
        )
    db.commit()


def number_or_none(value):
    if value in (None, "", 0, "0"):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number == 0 else number


def load_colleges(db):
    def rows():
        for row in lines("colleges.jsonl"):
            if not row.get("is_active", True):
                continue
            slug = clean(row.get("slug"))
            name = clean(row.get("name"))
            if not slug or not name:
                continue
            established = row.get("established")
            try:
                established = int(established) if established else None
            except (TypeError, ValueError):
                established = None
            approvals = [item for item in (clean(value) for value in row.get("approvals") or []) if item]
            gallery = [item for item in (blank(value) for value in row.get("gallery_images") or []) if item]
            tags = [item for item in (clean(value) for value in row.get("tags") or []) if item and "refresh pending" not in item.lower()]
            yield (
                slug,
                name,
                clean(row.get("city")),
                clean(row.get("state")),
                clean(row.get("type")),
                clean(row.get("category")),
                number_or_none(row.get("rating")),
                int(row["reviews"]) if str(row.get("reviews") or "").isdigit() and int(row["reviews"]) > 0 else None,
                clean(row.get("fees")),
                blank(row.get("image")),
                blank(row.get("logo")),
                approvals,
                established,
                clean(row.get("description")),
                clean(row.get("admission_process")),
                clean(row.get("cutoff")),
                clean(row.get("placement_content")),
                clean(row.get("facilities_content")),
                clean(row.get("hostel_life")),
                gallery[:8],
                tags[:12],
                int(row.get("priority") or 50),
            )

    sql = """
        INSERT INTO colleges (
            slug, name, city, state, ownership, category, rating, reviews, fees_text,
            image_source, logo_source, approvals, established, description, admission,
            cutoff, placement, facilities, hostel, gallery, tags, priority
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s
        )
        ON CONFLICT (slug) DO NOTHING
    """
    for batch in chunks(rows(), 100):
        db.cursor().executemany(sql, batch)
        db.commit()


def load_fees(db):
    def rows():
        for row in lines("course_fees.jsonl"):
            slug = clean(row.get("college_slug"))
            if not slug:
                continue
            amount = row.get("fee_amount")
            try:
                amount = float(amount) if amount not in (None, "") else None
            except (TypeError, ValueError):
                amount = None
            yield (
                slug,
                clean(row.get("course_name")),
                clean(row.get("course_group")),
                clean(row.get("specialization")),
                amount,
                clean(row.get("fee_type")),
                clean(row.get("year")),
            )

    sql = """
        INSERT INTO course_fees (college_slug, course_name, course_group, specialization, fee_amount, fee_type, year)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """
    for batch in chunks(rows()):
        db.cursor().executemany(sql, batch)
    db.commit()


def load_exams(db):
    def rows():
        for row in lines("exams.jsonl"):
            slug = clean(row.get("slug"))
            name = clean(row.get("name"))
            if not slug or not name or not row.get("is_active", True):
                continue
            yield (
                slug,
                name,
                clean(row.get("category")),
                clean(row.get("exam_date")),
                clean(row.get("description")),
                clean(row.get("page_summary") or row.get("summary_content")),
                bool(row.get("is_top_exam")),
            )

    for batch in chunks(rows()):
        db.cursor().executemany(
            """
            INSERT INTO exams (slug, name, category, exam_date, description, summary, is_top)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (slug) DO NOTHING
            """,
            batch,
        )
    db.commit()


def load_articles(db):
    def rows():
        for row in lines("articles.jsonl"):
            if row.get("status") != "Published" or not row.get("is_active", True):
                continue
            slug = clean(row.get("slug"))
            title = clean(row.get("title"))
            if not slug or not title:
                continue
            yield (slug, title, clean(row.get("description")), clean(row.get("category")))

    for batch in chunks(rows()):
        db.cursor().executemany(
            """
            INSERT INTO articles (slug, title, description, category)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (slug) DO NOTHING
            """,
            batch,
        )
    db.commit()


def load_scholarships(db):
    def rows():
        for row in lines("scholarships.jsonl"):
            if not row.get("is_active", True):
                continue
            slug = clean(row.get("slug"))
            title = clean(row.get("title"))
            if not slug or not title:
                continue
            yield (
                slug,
                title,
                clean(row.get("provider")),
                clean(row.get("amount")),
                clean(row.get("deadline")),
                clean(row.get("page_summary") or row.get("description")),
            )

    for batch in chunks(rows()):
        db.cursor().executemany(
            """
            INSERT INTO scholarships (slug, title, provider, amount, deadline, description)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (slug) DO NOTHING
            """,
            batch,
        )
    db.commit()


def load_faqs(db):
    def rows():
        for row in lines("faqs.jsonl"):
            if not row.get("is_active", True):
                continue
            question = clean(row.get("question"))
            answer = clean(row.get("answer"))
            if not question or not answer:
                continue
            yield (
                clean(row.get("page")),
                clean(row.get("item_slug")),
                question,
                answer,
                int(row.get("display_order") or 0),
            )

    for batch in chunks(rows()):
        db.cursor().executemany(
            """
            INSERT INTO faqs (page, item_slug, question, answer, display_order)
            VALUES (%s, %s, %s, %s, %s)
            """,
            batch,
        )
    db.commit()


if __name__ == "__main__":
    load()
