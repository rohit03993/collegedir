import os
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
BLOCKED = {"admission_setu", "admission_setu1", "postgres"}


def database_url():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip()
    return os.environ.get("DATABASE_URL", "")


def connect():
    url = database_url()
    name = url.rsplit("/", 1)[-1].split("?")[0]
    if name in BLOCKED:
        raise RuntimeError(f"Refusing to use {name}.")
    return psycopg.connect(url, row_factory=psycopg.rows.dict_row)
