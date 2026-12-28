#!/usr/bin/env python3
"""Write a small made-up corpus, so tests can run without the full corpus package.

    python scripts/make_sample_corpus.py --out /tmp/sample-corpus

The full package is not part of this repository. This sample has the documents,
users and rows the integration tests rely on, in the same layout. It is too
small to measure retrieval quality: do not run the evaluation gates against it.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import bcrypt
import openpyxl
from docx import Document

DEMO_PASSWORD = b"Demo1234!"
USERS = {"admin": "admin", "dana": "hr", "yuval": "finance", "maya": "support", "ori": "employee"}

FINANCE = ["finance", "admin"]
FINANCE_AND_SUPPORT = ["finance", "support", "admin"]
HR = ["hr", "admin"]
EVERYONE = ["admin", "hr", "finance", "support", "employee"]

# Appended to every section so that chunks are above the minimum size.
FILLER = (
    "סעיף זה חל על כלל יחידות החברה ועל כל עובד המטפל בפניות לקוחות, "
    "בכפוף להנחיות הרגולטור ולבקרה הפנימית התקופתית של החברה."
)

# doc_id, title, domain, allowed roles, status, sections
POLICIES = [
    ("FIN-001", "נוהל זיכויים", "finance", FINANCE_AND_SUPPORT, "active", [
        ("4.1 מועד ביצוע", "זיכוי שאושר יבוצע בתוך 14 ימי עסקים ממועד אישור הבקשה."),
        ("5.1 סמכות נציג", 'נציג מוקד מוסמך לאשר זיכוי עד 2,500 ש"ח.'),
        ("5.2 סמכות מנהל צוות", 'מנהל צוות מוסמך לאשר זיכוי בסך 2,501 עד 15,000 ש"ח.'),
        ("5.3 ועדת זיכויים", "מעל סכום זה נדרש אישור ועדת הזיכויים."),
    ]),
    ("FIN-001-OLD", "נוהל זיכויים ישן", "finance", FINANCE_AND_SUPPORT, "superseded", [
        ("4.1 מועד ביצוע", "זיכוי יבוצע בתוך 21 ימי עסקים."),
    ]),
    ("FIN-002", "מדיניות ריבית", "finance", FINANCE, "active", [
        ("5.2 ריבית פיגורים", "שיעור ריבית הפיגורים הוא 8.5 אחוזים בשנה."),
    ]),
    ("FIN-005", "נוהל אשראי", "finance", FINANCE, "active", [
        ("3.2 סמכות", 'מנהל צוות אשראי מוסמך לאשר מסגרת עד 75,000 ש"ח.'),
    ]),
    ("HR-001", "נוהל חופשות", "hr", HR, "active", [
        ("3.1 ימי חופשה", "לעובד עם 8 שנות ותק מגיעים 24 ימים בשנה."),
    ]),
    ("PUB-001", "מידע לציבור", "public", EVERYONE, "active", [
        ("1.1 שעות פעילות", "מוקד השירות פעיל בין 08:00 ל-20:00 בימי חול."),
    ]),
]

SALARY_ROWS = [
    ("דרגה", "שכר מינימום", "שכר מקסימום"),
    (6, 16000, 20000),
    (7, 18500, 24300),
    (8, 22000, 29000),
]


def write_documents(out: Path) -> list[dict]:
    manifest = []
    for doc_id, title, domain, roles, status, sections in POLICIES:
        doc = Document()
        doc.add_heading(title, 1)
        for heading, body in sections:
            doc.add_heading(heading, 2)
            doc.add_paragraph(body)
            doc.add_paragraph(FILLER)
        doc.save(out / f"{doc_id}.docx")
        manifest.append({
            "doc_id": doc_id, "title": title, "source_path": f"{doc_id}.docx",
            "domain": domain, "allowed_roles": roles, "status": status,
        })

    book = openpyxl.Workbook()
    book.active.title = "שכר"
    for row in SALARY_ROWS:
        book.active.append(row)
    book.save(out / "HR-003.xlsx")
    manifest.append({
        "doc_id": "HR-003", "title": "טבלת שכר", "source_path": "HR-003.xlsx",
        "domain": "hr", "allowed_roles": HR,
    })
    return manifest


def auth_seed() -> str:
    password_hash = bcrypt.hashpw(DEMO_PASSWORD, bcrypt.gensalt(4)).decode()
    names = ", ".join(f"('{r}')" for r in EVERYONE)
    lines = [f"INSERT INTO roles (name) VALUES {names} ON CONFLICT DO NOTHING;"]
    for name, role in USERS.items():
        email = f"{name}@meridian.local"
        lines.append(
            "INSERT INTO users (email, password_hash, display_name) "
            f"VALUES ('{email}', '{password_hash}', '{name}');"
        )
        lines.append(
            "INSERT INTO user_roles (user_id, role_id) SELECT u.id, r.id FROM users u, roles r "
            f"WHERE u.email = '{email}' AND r.name = '{role}';"
        )
    return "\n".join(lines) + "\n"


OPERATIONAL_SEED = """\
INSERT INTO customers (full_name) VALUES ('דנה לוי');
INSERT INTO refund_requests (customer_id, amount, opened_at)
SELECT id, 100, now() - interval '20 days' FROM customers;
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    out: Path = ap.parse_args().out

    if (out / "manifest.json").exists():
        raise SystemExit(f"{out} already holds a corpus; choose an empty folder.")
    seed = out / "data" / "seed"
    seed.mkdir(parents=True, exist_ok=True)

    manifest = write_documents(out)
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (seed / "seed_auth.sql").write_text(auth_seed(), encoding="utf-8")
    (seed / "seed_operational.sql").write_text(OPERATIONAL_SEED, encoding="utf-8")
    print(f"Wrote {len(manifest)} sample documents to {out}")


if __name__ == "__main__":
    main()
