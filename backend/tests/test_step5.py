import os, pathlib
import pytest
from conftest import *
from app import sms

ADMIN = "00000000-0000-0000-0000-000000000009"
JPG = b"\xff\xd8\xff\xe0" + b"SECRET-ID-PHOTO" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"SELFIE-BYTES" * 100

@pytest.fixture(autouse=True)
def capture_sms(monkeypatch):
    monkeypatch.setenv("SMS_BACKEND", "capture"); sms.OUTBOX.clear(); yield

def new_guide(client, phone="01733333333"):
    return {"Authorization": "Bearer " + verified_user(client, role="guide", phone=phone, name="Farhana Islam")["token"]}
def full_profile(client, h):
    return client.put("/guide/profile", json={"bio": "Local guide.", "areas_covered": ["Cox’s Bazar"], "languages": ["Bangla"], "price_per_day": 1100, "experience_years": 3}, headers=h)
def upload(client, h, t="national_id", data=JPG, name="id.jpg"):
    return client.post("/guide/documents", data={"doc_type": t}, files={"file": (name, data, "image/jpeg")}, headers=h)
def ready_guide(client, phone="01733333333"):
    h = new_guide(client, phone); full_profile(client, h); upload(client, h); upload(client, h, "selfie", PNG, "me.png"); return h
def admin(db): seed(db); return session_for(db, ADMIN)
def search_names(client): return [g["name"] for g in client.get("/guides").json()["items"]]

# ---------- profile ----------
def test_profile_edit_validation_and_partial_save(client, db):
    h = new_guide(client)
    assert client.put("/guide/profile", json={"price_per_day": 0}, headers=h).status_code == 422
    assert client.put("/guide/profile", json={"areas_covered": [f"A{i}" for i in range(11)]}, headers=h).status_code == 422
    assert client.put("/guide/profile", json={"languages": ["a", "b", "c", "d", "e", "f"]}, headers=h).status_code == 422
    assert client.put("/guide/profile", json={"bio": "x" * 1001}, headers=h).status_code == 422
    assert client.put("/guide/profile", json={"experience_years": 61}, headers=h).status_code == 422
    r = client.put("/guide/profile", json={"areas_covered": ["Sylhet", " sylhet ", "Sreemangal"], "price_per_day": 900}, headers=h).json()
    assert r["areas_covered"] == ["Sylhet", "Sreemangal"] and r["price_per_day"] == 900 and r["verification_status"] == "not_submitted"
    assert client.put("/guide/profile", json={"bio": "Hello"}, headers=h).json()["price_per_day"] == 900      # a draft keeps earlier fields
    assert client.put("/guide/profile", json={"verification_status": "verified"}, headers=h).json()["verification_status"] == "not_submitted"
    assert client.get("/guide/profile", headers=tourist(client, phone="01855555555")).status_code == 403

# ---------- documents ----------
def test_upload_rules(client, db):
    h = new_guide(client)
    assert upload(client, h, data=b"MZ this is an exe", name="id.jpg").status_code == 422         # name says jpg, bytes say no
    assert upload(client, h, data=JPG + b"0" * (5 * 1024 * 1024)).status_code == 413
    assert upload(client, h, t="passport").status_code == 422
    assert upload(client, h).status_code == 201 and upload(client, h, "selfie", PNG, "m.png").json()["mime"] == "image/png"
    assert client.post("/guide/documents", data={"doc_type": "selfie"}, files={"file": ("a.jpg", JPG, "image/jpeg")}, headers=tourist(client, phone="01855555555")).status_code == 403

def test_documents_are_encrypted_on_disk_and_replaced_on_reupload(client, db):
    h = new_guide(client); upload(client, h)
    d = pathlib.Path(os.environ["DOC_STORAGE_DIR"]); before = set(d.iterdir())
    assert all(b"SECRET-ID-PHOTO" not in f.read_bytes() for f in before)
    upload(client, h, data=JPG.replace(b"SECRET", b"OTHER-0"))
    after = set(d.iterdir()); assert len(db.execute("SELECT 1 FROM verification_documents").fetchall()) == 1
    assert len(after - before) == 1 and len(before - after) == 1                                    # old file removed, new file added

# ---------- submit ----------
def test_submit_needs_complete_profile_and_both_documents(client, db):
    h = new_guide(client)
    r = client.post("/guide/submit-verification", headers=h); assert r.status_code == 422 and "price_per_day" in r.json()["detail"]["missing"]
    full_profile(client, h); assert client.post("/guide/submit-verification", headers=h).status_code == 422
    upload(client, h); assert client.post("/guide/submit-verification", headers=h).status_code == 422     # selfie still missing
    upload(client, h, "selfie", PNG, "m.png")
    r = client.post("/guide/submit-verification", headers=h); assert r.status_code == 200 and r.json()["verification_status"] == "pending"

def test_pending_guide_is_hidden_locked_and_admins_are_alerted(client, db):
    seed(db); h = ready_guide(client); client.post("/guide/submit-verification", headers=h)
    assert "Farhana Islam" not in search_names(client)                                              # BR-19
    assert upload(client, h).status_code == 409 and client.post("/guide/submit-verification", headers=h).status_code == 409
    assert db.execute("SELECT count(*) FROM notifications WHERE kind='admin_alert' AND content LIKE '%%verification request%%'").fetchone()[0] == 1

# ---------- admin review ----------
def test_queue_oldest_first_overdue_flag_and_detail(client, db):
    a = admin(db); h1 = ready_guide(client, "01733333331"); h2 = ready_guide(client, "01733333332")
    client.post("/guide/submit-verification", headers=h2); client.post("/guide/submit-verification", headers=h1)
    db.execute("UPDATE verification_documents SET submitted_at = now() - interval '50 hours' WHERE guide_id = (SELECT id FROM users WHERE phone='01733333332')")
    q = client.get("/admin/verifications", headers=a).json()
    assert len(q) == 2 and q[0]["overdue"] is True and q[1]["overdue"] is False
    d = client.get(f"/admin/verifications/{q[0]['guide_id']}", headers=a).json()
    assert {x["doc_type"] for x in d["documents"]} == {"national_id", "selfie"} and d["bio"] == "Local guide."

def test_only_admins_can_see_documents_and_every_view_is_logged(client, db):
    a = admin(db); h = ready_guide(client); client.post("/guide/submit-verification", headers=h)
    gid = client.get("/admin/verifications", headers=a).json()[0]["guide_id"]
    doc = client.get(f"/admin/verifications/{gid}", headers=a).json()["documents"][0]
    r = client.get(doc["url"], headers=a)
    assert r.status_code == 200 and r.content in (JPG, PNG) and r.headers["cache-control"] == "no-store"
    for who in (h, tourist(client, phone="01855555555")): assert client.get(doc["url"], headers=who).status_code == 403
    assert client.get(doc["url"]).status_code == 401
    assert db.execute("SELECT count(*) FROM audit_logs WHERE action='view_document'").fetchone()[0] == 1

def test_reject_needs_reason_and_guide_can_fix_and_resubmit(client, db):
    a = admin(db); h = ready_guide(client); client.post("/guide/submit-verification", headers=h)
    gid = client.get("/admin/verifications", headers=a).json()[0]["guide_id"]
    assert client.post(f"/admin/verifications/{gid}/decision", json={"decision": "reject"}, headers=a).status_code == 422       # BR-21
    sms.OUTBOX.clear()
    assert client.post(f"/admin/verifications/{gid}/decision", json={"decision": "reject", "reason": "Photo is blurry"}, headers=a).json()["status"] == "rejected"
    assert "Photo is blurry" in sms.OUTBOX[0][1] and "Farhana Islam" not in search_names(client)
    p = client.get("/guide/profile", headers=h).json(); assert p["verification_status"] == "rejected" and p["review_note"] == "Photo is blurry"
    assert upload(client, h, data=JPG + b"clearer").status_code == 201                              # allowed again
    assert client.post("/guide/submit-verification", headers=h).json()["verification_status"] == "pending"
    assert client.post(f"/admin/verifications/{gid}/decision", json={"decision": "approve"}, headers=a).status_code == 200

def test_approve_makes_the_guide_searchable_and_is_audited(client, db):
    a = admin(db); h = ready_guide(client); client.post("/guide/submit-verification", headers=h)
    gid = client.get("/admin/verifications", headers=a).json()[0]["guide_id"]; sms.OUTBOX.clear()
    assert client.post(f"/admin/verifications/{gid}/decision", json={"decision": "approve"}, headers=a).json()["status"] == "verified"
    assert "Farhana Islam" in search_names(client) and "is verified" in sms.OUTBOX[0][1]
    assert db.execute("SELECT count(*) FROM notifications WHERE user_id=%s AND kind='verification' AND channel='in_app'", (gid,)).fetchone()[0] == 1
    log = client.get("/admin/audit", headers=a).json(); assert log[0]["action"] == "verification_approve" and log[0]["actor"] == "Site Admin"
    assert client.post(f"/admin/verifications/{gid}/decision", json={"decision": "approve"}, headers=a).status_code == 409        # decided already
    assert client.put("/guide/profile", json={"price_per_day": 1300}, headers=h).json()["verification_status"] == "verified"        # edits keep the badge
    assert client.get("/admin/audit", headers=h).status_code == 403

def test_more_information_flow(client, db):
    a = admin(db); h = ready_guide(client); client.post("/guide/submit-verification", headers=h)
    gid = client.get("/admin/verifications", headers=a).json()[0]["guide_id"]
    assert client.post(f"/admin/verifications/{gid}/decision", json={"decision": "more_info"}, headers=a).status_code == 422
    client.post(f"/admin/verifications/{gid}/decision", json={"decision": "more_info", "reason": "Send the back of the ID"}, headers=a)
    p = client.get("/guide/profile", headers=h).json(); assert p["verification_status"] == "more_info_needed" and p["review_note"] == "Send the back of the ID"
    assert client.post("/guide/submit-verification", headers=h).json()["verification_status"] == "pending"
    assert client.get("/admin/verifications", headers=a).json()[0]["guide_id"] == gid

def test_availability_calendar(client, db):
    h = new_guide(client)
    r = client.put("/guide/availability", json={"dates": [day(-3), day(5), day(6), day(5)]}, headers=h).json()
    assert r["dates"] == [day(5), day(6)]                                                           # past dates dropped, duplicates merged
    assert client.put("/guide/availability", json={"dates": [day(9)]}, headers=h).json()["dates"] == [day(9)]
    assert client.get("/guide/availability", headers=h).json()["dates"] == [day(9)]
