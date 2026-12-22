import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_syllabus_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import db  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def make_syllabus(client, subject="CIS 1068"):
    res = client.post(
        "/syllabi",
        json={
            "subject_name": subject,
            "raw_text": "Week 1: intro. Final exam 40%.",
            "grading_text": "Final exam 40%, homework 60%",
            "schedule_text": "Week 1 intro, week 2 loops",
        },
    )
    assert res.status_code == 201
    return res.json()


def test_syllabus_crud(client):
    created = make_syllabus(client)
    assert created["subject_name"] == "CIS 1068"
    assert client.get("/syllabi").json()[0]["id"] == created["id"]
    # One syllabus per subject.
    dup = client.post("/syllabi", json={"subject_name": "CIS 1068", "raw_text": "x"})
    assert dup.status_code == 409
    updated = client.put(
        f"/syllabi/{created['id']}",
        json={"subject_name": "CIS 1068", "raw_text": "new text"},
    )
    assert updated.status_code == 200
    assert updated.json()["raw_text"] == "new text"
    assert client.delete(f"/syllabi/{created['id']}").status_code == 204
    assert client.get(f"/syllabi/{created['id']}").status_code == 404


def test_extract_text_file(client):
    res = client.post(
        "/syllabi/extract-file",
        content="シラバス本文です。期末試験40%。".encode("utf-8"),
        headers={"Content-Type": "text/plain"},
    )
    assert res.status_code == 200
    assert "期末試験" in res.json()["text"]
    bad = client.post(
        "/syllabi/extract-file",
        content=b"hello",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert bad.status_code == 415


def test_extract_pdf_file(client):
    # Smallest hand-made PDF with one text line.
    stream = b"BT /F1 24 Tf 100 700 Td (Final exam 40 percent) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
        b" /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(objects) + 1}\n".encode()
    pdf += b"0000000000 65535 f \n"
    for offset in offsets:
        pdf += f"{offset:010d} 00000 n \n".encode()
    pdf += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF"
    ).encode()
    res = client.post(
        "/syllabi/extract-file",
        content=bytes(pdf),
        headers={"Content-Type": "application/pdf"},
    )
    assert res.status_code == 200
    assert "Final exam" in res.json()["text"]
    broken = client.post(
        "/syllabi/extract-file",
        content=b"not a pdf",
        headers={"Content-Type": "application/pdf"},
    )
    assert broken.status_code == 422


ICS_AMBIGUOUS = "\r\n".join(
    [
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT",
        "UID:amb-1",
        "SUMMARY:Homework 1 [CIS]",
        "DTSTART:20270210T140000Z",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:amb-2",
        "SUMMARY:CIS 1068 quiz prep",
        "DTSTART:20270211T140000Z",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:amb-3",
        "SUMMARY:Homework 2 [CIS 1068]",
        "DTSTART:20270212T140000Z",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
)


def test_ics_subject_candidates(client):
    make_syllabus(client)
    res = client.post(
        "/imports/ics",
        content=ICS_AMBIGUOUS.encode(),
        headers={"Content-Type": "text/calendar"},
    )
    assert res.status_code == 200
    candidates = res.json()["subject_candidates"]
    # [CIS] is ambiguous and the no-subject title mentions CIS 1068.
    # The exact [CIS 1068] event needs no question.
    assert len(candidates) == 2
    assert all(c["candidates"] == ["CIS 1068"] for c in candidates)
    # User chooses: assign via the normal TODO update.
    first = candidates[0]
    updated = client.put(
        f"/todos/{first['assignment_id']}", json={"subject_name": "CIS 1068"}
    )
    assert updated.json()["subject_name"] == "CIS 1068"
    # Re-import does not ask again for the chosen one.
    res2 = client.post(
        "/imports/ics",
        content=ICS_AMBIGUOUS.encode(),
        headers={"Content-Type": "text/calendar"},
    )
    # The chosen subject is kept and not asked again; only the
    # still-undecided event is suggested again.
    assert res2.json()["created"] == 0
    assert len(res2.json()["subject_candidates"]) == 1
    todo = client.get(f"/todos/{first['assignment_id']}").json()
    assert todo["subject_name"] == "CIS 1068"


def test_syllabus_in_export_and_old_import_keeps_it(client):
    make_syllabus(client)
    exported = client.get("/export").json()
    assert exported["syllabi"][0]["raw_text"].startswith("Week 1")
    # Old export without syllabi: importing it keeps current syllabi.
    old = {key: value for key, value in exported.items() if key != "syllabi"}
    assert client.post("/import", json=old).status_code == 200
    assert len(client.get("/syllabi").json()) == 1
