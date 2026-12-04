import pytest
from conftest import *
from app import sms

ADMIN = "00000000-0000-0000-0000-000000000009"

@pytest.fixture(autouse=True)
def capture_sms(monkeypatch):
    monkeypatch.setenv("SMS_BACKEND", "capture"); sms.OUTBOX.clear(); yield

def done_booking(client, db, phone="01712345678", guide=G3, status="completed", start="2026-01-01", end="2026-01-02"):
    h = tourist(client, phone=phone) if phone != "01712345678" else tourist(client)
    tid = db.execute("SELECT id FROM users WHERE phone=%s", (phone,)).fetchone()[0]
    bid = db.execute("INSERT INTO bookings (tourist_id,guide_id,start_date,end_date,group_size,estimated_cost,status) VALUES (%s,%s,%s,%s,1,2000,%s) RETURNING id",
                     (tid, guide, start, end, status)).fetchone()[0]
    return h, str(bid)
def setup(client, db):
    seed(db); db.execute("UPDATE guide_profiles SET rating_avg=0, review_count=0 WHERE user_id=%s", (G3,))
    return session_for(db, ADMIN), session_for(db, G3)
def rating(db, g=G3): return db.execute("SELECT rating_avg, review_count FROM guide_profiles WHERE user_id=%s", (g,)).fetchone()
def profile_reviews(client, g=G3): return client.get(f"/guides/{g}").json()["reviews"]

# ---------- reviews ----------
def test_published_reviews_update_the_average(client, db):
    admin, g = setup(client, db); h1, b1 = done_booking(client, db); h2, b2 = done_booking(client, db, "01855555555")
    assert client.post(f"/bookings/{b1}/review", json={"rating": 5, "comment": "Great"}, headers=h1).json()["status"] == "published"
    assert tuple(map(float, rating(db))) == (5.0, 1.0)
    client.post(f"/bookings/{b2}/review", json={"rating": 3}, headers=h2)
    assert tuple(map(float, rating(db))) == (4.0, 2.0)
    assert [r["comment"] for r in profile_reviews(client)] == [None, "Great"]

def test_review_rules(client, db):
    setup(client, db); h, b = done_booking(client, db); other = tourist(client, phone="01855555555")
    open_b = db.execute("INSERT INTO bookings (tourist_id,guide_id,start_date,end_date,group_size,estimated_cost) SELECT id,%s,'2026-02-01','2026-02-02',1,2000 FROM users WHERE phone='01712345678' RETURNING id", (G3,)).fetchone()[0]
    assert client.post(f"/bookings/{open_b}/review", json={"rating": 5}, headers=h).status_code == 409         # trip not completed
    assert client.post(f"/bookings/{b}/review", json={"rating": 5}, headers=other).status_code == 404          # someone else's trip
    assert client.post(f"/bookings/{b}/review", json={"rating": 6}, headers=h).status_code == 422
    assert client.post(f"/bookings/{b}/review", json={"rating": 0}, headers=h).status_code == 422
    assert client.post(f"/bookings/{b}/review", json={"rating": 5, "comment": "x" * 1001}, headers=h).status_code == 422
    assert client.post(f"/bookings/{b}/review", json={"rating": 5}, headers=session_for(db, G3)).status_code == 403
    assert client.post(f"/bookings/{b}/review", json={"rating": 5}, headers=h).status_code == 201
    assert client.post(f"/bookings/{b}/review", json={"rating": 4}, headers=h).status_code == 409             # BR-25
    assert next(x for x in client.get("/bookings", headers=h).json() if x["id"] == b)["reviewed"] is True

def test_blocked_words_hold_the_review_until_an_admin_decides(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db)
    r = client.post(f"/bookings/{b}/review", json={"rating": 1, "comment": "This guide is a stupid fraud"}, headers=h).json()
    assert r["status"] == "pending_moderation" and profile_reviews(client) == [] and tuple(map(float, rating(db))) == (0.0, 0.0)
    assert client.get("/admin/reviews/flagged", headers=admin).json()[0]["comment"].startswith("This guide")
    assert client.post(f"/admin/reviews/{r['id']}/approve", headers=admin).json()["status"] == "published"
    assert len(profile_reviews(client)) == 1 and tuple(map(float, rating(db))) == (1.0, 1.0)
    assert client.post(f"/admin/reviews/{r['id']}/approve", headers=admin).status_code == 409

def test_removing_a_held_review_never_touches_the_average(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db)
    rid = client.post(f"/bookings/{b}/review", json={"rating": 1, "comment": "idiot"}, headers=h).json()["id"]
    assert client.post(f"/admin/reviews/{rid}/remove", headers=admin).json()["status"] == "removed"
    assert profile_reviews(client) == [] and tuple(map(float, rating(db))) == (0.0, 0.0)
    assert db.execute("SELECT count(*) FROM audit_logs WHERE action='remove_review'").fetchone()[0] == 1

def test_guide_reply_once_and_only_to_own_reviews(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db)
    rid = client.post(f"/bookings/{b}/review", json={"rating": 4, "comment": "Nice"}, headers=h).json()["id"]
    assert client.post(f"/reviews/{rid}/reply", json={"text": "Thank you!"}, headers=session_for(db, G2)).status_code == 404
    assert client.post(f"/reviews/{rid}/reply", json={"text": "x" * 501}, headers=g).status_code == 422
    assert client.post(f"/reviews/{rid}/reply", json={"text": "Thank you!"}, headers=g).status_code == 200
    assert client.post(f"/reviews/{rid}/reply", json={"text": "Again"}, headers=g).status_code == 409           # BR-27
    assert profile_reviews(client)[0]["guide_reply"] == "Thank you!"
    assert client.get("/guide/reviews", headers=g).json()[0]["guide_reply"] == "Thank you!"
    assert client.post(f"/reviews/{rid}/reply", json={"text": "hi"}, headers=h).status_code == 403

def test_flagging_hides_a_review_and_approval_restores_it(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db)
    rid = client.post(f"/bookings/{b}/review", json={"rating": 2, "comment": "Rude"}, headers=h).json()["id"]
    assert tuple(map(float, rating(db))) == (2.0, 1.0)
    assert client.post(f"/reviews/{rid}/flag", headers=g).json()["status"] == "pending_moderation"
    assert profile_reviews(client) == [] and tuple(map(float, rating(db))) == (0.0, 0.0)
    assert client.post(f"/reviews/{rid}/flag", headers=g).status_code == 409                                       # one flag per user
    assert client.post(f"/reviews/{rid}/flag", headers=admin).status_code == 403
    assert client.post(f"/admin/reviews/{rid}/approve", headers=admin).status_code == 200
    assert len(profile_reviews(client)) == 1 and tuple(map(float, rating(db))) == (2.0, 1.0)

# ---------- reports ----------
def test_report_rules_and_privacy(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db); other = tourist(client, phone="01855555555")
    assert client.post(f"/bookings/{b}/report", json={"reason": "rude"}, headers=h).status_code == 422
    assert client.post(f"/bookings/{b}/report", json={"reason": "overcharging"}, headers=other).status_code == 404
    r = client.post(f"/bookings/{b}/report", json={"reason": "overcharging", "details": "Asked for double"}, headers=h)
    assert r.status_code == 201 and client.post(f"/bookings/{b}/report", json={"reason": "other"}, headers=h).status_code == 409
    assert db.execute("SELECT count(*) FROM notifications WHERE kind='admin_alert' AND content LIKE '%%report%%'").fetchone()[0] == 1
    for who in (h, other, g): assert client.get("/admin/reports", headers=who).status_code == 403                 # BR-26
    q = client.get("/admin/reports", headers=admin).json(); assert len(q) == 1 and q[0]["reason"] == "overcharging" and q[0]["guide"] == "Tanvir Ahmed"
    assert q[0]["guide_history"]["verification_status"] == "verified" and q[0]["earlier_reports"] == 0

def test_report_before_the_trip_is_over_is_refused(client, db):
    setup(client, db); h, b = done_booking(client, db, status="accepted")
    assert client.post(f"/bookings/{b}/report", json={"reason": "other"}, headers=h).status_code == 409

def test_dismiss_closes_the_report_and_informs_the_reporter(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db)
    rid = client.post(f"/bookings/{b}/report", json={"reason": "other", "details": "Hmm"}, headers=h).json()["id"]; sms.OUTBOX.clear()
    assert client.post(f"/admin/reports/{rid}/dismiss", json={"note": "Not substantiated"}, headers=admin).json()["status"] == "dismissed"
    assert "reviewed and closed" in sms.OUTBOX[0][1] and client.get("/admin/reports", headers=admin).json() == []
    assert client.post(f"/admin/reports/{rid}/dismiss", json={}, headers=admin).status_code == 409
    assert db.execute("SELECT details FROM audit_logs WHERE action='dismiss_report'").fetchone()[0] == "Not substantiated"

# ---------- suspension ----------
def test_suspend_from_report_removes_guide_cancels_future_bookings_and_is_audited(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db)
    rid = client.post(f"/bookings/{b}/report", json={"reason": "fake_identity"}, headers=h).json()["id"]
    c = add_contact(client, h); fut = book(client, h, guide=G3, start=10, end=11, cids=[c]).json(); sms.OUTBOX.clear()
    assert client.post(f"/admin/reports/{rid}/suspend", json={"reason": ""}, headers=admin).status_code == 422       # BR-28
    r = client.post(f"/admin/reports/{rid}/suspend", json={"reason": "ID does not match"}, headers=admin).json()
    assert r["status"] == "suspended" and r["bookings_cancelled"] == 1
    assert "Tanvir Ahmed" not in [x["name"] for x in client.get("/guides").json()["items"]] and client.get(f"/guides/{G3}").status_code == 404
    assert next(x for x in client.get("/bookings", headers=h).json() if x["id"] == fut["id"])["status"] == "cancelled"
    texts = [t for _, t in sms.OUTBOX]; assert any("booking was cancelled" in t for t in texts) and any("suspended: ID does not match" in t for t in texts)
    assert db.execute("SELECT status FROM reports WHERE id=%s", (rid,)).fetchone()[0] == "actioned"
    assert db.execute("SELECT details FROM audit_logs WHERE action='suspend_guide'").fetchone()[0] == "ID does not match"
    assert client.get("/guide/profile", headers=g).json()["verification_status"] == "suspended"                    # the guide can still log in to appeal
    assert [x["name"] for x in client.get("/admin/guides", headers=admin).json()] == ["Tanvir Ahmed"]

def test_reinstate_and_guards(client, db):
    admin, g = setup(client, db)
    assert client.post(f"/admin/guides/{G3}/reinstate", headers=admin).status_code == 409                          # not suspended
    assert client.post(f"/admin/guides/{G3}/suspend", json={"reason": "Policy breach"}, headers=admin).status_code == 200
    assert client.post(f"/admin/guides/{G3}/suspend", json={"reason": "Again"}, headers=admin).status_code == 409   # only verified guides
    sms.OUTBOX.clear(); assert client.post(f"/admin/guides/{G3}/reinstate", headers=admin).json()["status"] == "verified"
    assert "Tanvir Ahmed" in [x["name"] for x in client.get("/guides").json()["items"]] and "active again" in sms.OUTBOX[0][1]
    assert [r[0] for r in db.execute("SELECT action FROM audit_logs ORDER BY id").fetchall()] == ["suspend_guide", "reinstate_guide"]
    assert client.post(f"/admin/guides/{G3}/suspend", json={"reason": "x y z"}, headers=g).status_code == 403

def test_dashboard_counts(client, db):
    admin, g = setup(client, db); h, b = done_booking(client, db)
    client.post(f"/bookings/{b}/report", json={"reason": "other"}, headers=h)
    h2, b2 = done_booking(client, db, "01855555555"); client.post(f"/bookings/{b2}/review", json={"rating": 1, "comment": "scam"}, headers=h2)
    assert client.get("/admin/dashboard", headers=admin).json() == {"open_sos": 0, "pending_verifications": 0, "open_reports": 1, "flagged_reviews": 1}
    assert client.get("/admin/dashboard", headers=h).status_code == 403
