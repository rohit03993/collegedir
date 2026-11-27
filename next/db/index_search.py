"""Build a new Typesense collection named admission_setu_next.

This script never drops or writes the live "colleges" collection.
"""

import os
from pathlib import Path

import psycopg
import typesense

ROOT = Path(__file__).resolve().parents[1]
COLLECTION = "admission_setu_next"


def env(name, default=""):
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    return os.environ.get(name, default)


def main():
    url = env("DATABASE_URL")
    name = url.rsplit("/", 1)[-1].split("?")[0]
    if name in {"admission_setu", "admission_setu1", "postgres"}:
        raise SystemExit(f"Refusing to index from {name}.")
    client = typesense.Client(
        {
            "nodes": [
                {
                    "host": env("TYPESENSE_HOST", "127.0.0.1"),
                    "port": env("TYPESENSE_PORT", "8108"),
                    "protocol": env("TYPESENSE_PROTOCOL", "http"),
                }
            ],
            "api_key": env("TYPESENSE_API_KEY", "admission-setu-dev"),
            "connection_timeout_seconds": 8,
        }
    )
    existing = {item["name"] for item in client.collections.retrieve()}
    if "colleges" in existing and COLLECTION == "colleges":
        raise SystemExit("Refusing to replace the live colleges collection.")
    if COLLECTION in existing:
        client.collections[COLLECTION].delete()
    client.collections.create(
        {
            "name": COLLECTION,
            "fields": [
                {"name": "name", "type": "string"},
                {"name": "city", "type": "string", "facet": True, "optional": True},
                {"name": "state", "type": "string", "facet": True, "optional": True},
                {"name": "category", "type": "string", "facet": True, "optional": True},
                {"name": "course_groups", "type": "string[]", "facet": True, "optional": True},
                {"name": "branches", "type": "string[]", "facet": True, "optional": True},
            ],
        }
    )
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as db:
        colleges = db.execute("SELECT slug, name, city, state, category FROM colleges").fetchall()
        fees = db.execute(
            """
            SELECT college_slug, course_group, course_name, specialization
            FROM course_fees
            """
        ).fetchall()
    grouped = {}
    for row in fees:
        item = grouped.setdefault(row["college_slug"], {"groups": set(), "branches": set()})
        if row["course_group"]:
            item["groups"].add(row["course_group"])
        if row["course_name"]:
            item["branches"].add(row["course_name"])
        if row["specialization"]:
            item["branches"].add(row["specialization"])
    documents = []
    for college in colleges:
        extra = grouped.get(college["slug"], {"groups": set(), "branches": set()})
        documents.append(
            {
                "id": college["slug"],
                "name": college["name"],
                "city": college["city"] or "",
                "state": college["state"] or "",
                "category": college["category"] or "",
                "course_groups": sorted(extra["groups"]),
                "branches": sorted(extra["branches"]),
            }
        )
    if documents:
        client.collections[COLLECTION].documents.import_(documents, {"action": "upsert"})
    print(f"{COLLECTION}: {len(documents)} colleges")


if __name__ == "__main__":
    main()
