import os, psycopg, pytest
from psycopg.rows import dict_row
from conftest import *
from app import sms
from app.scheduler import run_once

@pytest.fixture(autouse=True)
def capture_sms(monkeypatch):
    monkeypatch.setenv("SMS_BACKEND", "capture"); sms.OUTBOX.clear(); yield

def run_scheduler():
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, autocommit=True) as c: return run_once(c)

def texts(): return [t for _, t in sms.OUTBOX]

def setup_trip(client, db, hours=3, share=True, contacts=1):
    seed(db); h = tourist(client)
    cids = [add_contact(client, h, phone=f"0170000010{i}", name=f"Contact {i}") for i in range(contacts)]
    b = book(client, h, start=0, end=3, cids=cids).json()
    client.post(f"/bookings/{b['id']}/respond", json={"decision": "accept"}, headers=session_for(db, G1))
    sms.OUTBOX.clear()
    r = client.post("/trips", json={"booking_id": b["id"], "share_location": share, "check_in_hours": hours}, headers=h)
    return h, b, r

# ---------- starting a trip ----------
def test_start_trip_notifies_contacts_and_schedules_first_check_in(client, db):
    h, b, r = setup_trip(client, db, contacts=2); t = r.json()
    assert r.status_code == 201 and t["status"] == "active" and "track.html?t=" in t["tracking_url"] and t["next_check_in"]["status"] == "pending"
    assert len(sms.OUTBOX) == 2 and "started a trip" in texts()[0]
    assert db.execute("SELECT count(*) FROM consents WHERE kind='location'").fetchone()[0] == 1
    assert client.get("/trips/current", headers=h).json()["id"] == t["id"]

def test_cannot_start_trip_without_acceptance_or_before_start_date_or_twice(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h)
    b = book(client, h, start=0, end=2, cids=[c]).json()
    assert client.post("/trips", json={"booking_id": b["id"]}, headers=h).status_code == 409                # not accepted yet
    client.post(f"/bookings/{b['id']}/respond", json={"decision": "accept"}, headers=session_for(db, G1))
    f = book(client, h, guide=G2, start=10, end=12, cids=[c]).json()
    client.post(f"/bookings/{f['id']}/respond", json={"decision": "accept"}, headers=session_for(db, G2))
    assert client.post("/trips", json={"booking_id": f["id"]}, headers=h).status_code == 409                # future trip
    assert client.post("/trips", json={"booking_id": b["id"]}, headers=h).status_code == 201
    assert client.post("/trips", json={"booking_id": b["id"]}, headers=h).status_code == 409                # already started
    assert client.post("/trips", json={"booking_id": b["id"], "check_in_hours": 13}, headers=h).status_code == 422

def test_cannot_start_when_all_contacts_opted_out(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h); b = book(client, h, start=0, end=2, cids=[c]).json()
    client.post(f"/bookings/{b['id']}/respond", json={"decision": "accept"}, headers=session_for(db, G1))
    db.execute("UPDATE trusted_contacts SET consent_status='opted_out'")
    assert client.post("/trips", json={"booking_id": b["id"]}, headers=h).status_code == 409

def test_someone_elses_booking_is_not_found(client, db):
    h, b, r = setup_trip(client, db)
    other = tourist(client, phone="01855555555")
    assert client.post("/trips", json={"booking_id": b["id"]}, headers=other).status_code == 404
    assert client.post(f"/trips/{r.json()['id']}/check-in", headers=other).status_code == 404

# ---------- location ----------
def test_location_points_and_privacy_switch(client, db):
    h, b, r = setup_trip(client, db); tid = r.json()["id"]
    assert client.post(f"/trips/{tid}/location", json={"latitude": 22.19, "longitude": 92.21, "accuracy_m": 12}, headers=h).status_code == 204
    assert client.post(f"/trips/{tid}/location", json={"latitude": 95, "longitude": 92}, headers=h).status_code == 422
    assert db.execute("SELECT count(*) FROM location_points").fetchone()[0] == 1

def test_no_location_when_sharing_is_off(client, db):
    h, b, r = setup_trip(client, db, share=False); tid = r.json()["id"]
    assert client.post(f"/trips/{tid}/location", json={"latitude": 22.19, "longitude": 92.21}, headers=h).status_code == 409
    assert db.execute("SELECT count(*) FROM consents WHERE kind='location'").fetchone()[0] == 0
    tok = r.json()["tracking_url"].split("=")[1]
    assert client.get(f"/track/{tok}").json()["location_shared"] is False

# ---------- check-ins and escalation ----------
def test_manual_check_in_resets_the_schedule(client, db):
    h, b, r = setup_trip(client, db); tid = r.json()["id"]
    c = client.post(f"/trips/{tid}/check-in", headers=h).json()
    assert c["last_check_in_at"] and db.execute("SELECT count(*) FROM check_ins WHERE status='confirmed'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM check_ins WHERE status='pending'").fetchone()[0] == 1

def test_reminder_then_missed_alert_once_with_calm_wording(client, db):
    h, b, r = setup_trip(client, db, contacts=2); sms.OUTBOX.clear()
    db.execute("UPDATE check_ins SET due_at = now() - interval '1 minute', grace_expires_at = now() + interval '14 minutes'")
    assert run_scheduler()["reminders"] == 1 and "time to check in" in texts()[0]
    assert run_scheduler()["reminders"] == 0                                                 # reminder only once
    db.execute("UPDATE check_ins SET grace_expires_at = now() - interval '1 second'"); sms.OUTBOX.clear()
    assert run_scheduler()["missed"] == 1
    msgs = texts(); assert len(msgs) == 2 and all("has not checked in" in m and "danger" not in m.lower() and len(m) <= 160 for m in msgs)
    assert db.execute("SELECT status FROM check_ins").fetchone()[0] == "missed"
    sms.OUTBOX.clear(); run_scheduler(); assert sms.OUTBOX == []                             # BR-17: no repeat

def test_late_check_in_tells_contacts_the_traveler_is_safe_and_restarts(client, db):
    h, b, r = setup_trip(client, db); tid = r.json()["id"]
    db.execute("UPDATE check_ins SET due_at = now() - interval '20 minutes', grace_expires_at = now() - interval '5 minutes'"); run_scheduler(); sms.OUTBOX.clear()
    client.post(f"/trips/{tid}/check-in", headers=h)
    assert "is safe" in texts()[0]
    assert sorted(x[0] for x in db.execute("SELECT status FROM check_ins").fetchall()) == ["confirmed_late", "pending"]

def test_ending_the_trip_cancels_escalation_and_kills_the_link(client, db):
    h, b, r = setup_trip(client, db); t = r.json(); tok = t["tracking_url"].split("=")[1]
    assert client.get(f"/track/{tok}").status_code == 200
    db.execute("UPDATE check_ins SET due_at = now() - interval '20 minutes', grace_expires_at = now() - interval '5 minutes'"); sms.OUTBOX.clear()
    e = client.post(f"/trips/{t['id']}/end", headers=h).json()
    assert e["status"] == "completed" and "trip has ended" in texts()[0]
    sms.OUTBOX.clear(); assert run_scheduler()["missed"] == 0 and sms.OUTBOX == []
    assert client.get(f"/track/{tok}").status_code == 404                                    # BR-13
    assert db.execute("SELECT status FROM bookings").fetchall()[0][0] == "completed"
    assert client.post(f"/trips/{t['id']}/check-in", headers=h).status_code == 409

# ---------- public tracking link ----------
def test_tracking_link_shows_only_what_it_should(client, db):
    h, b, r = setup_trip(client, db); t = r.json(); tok = t["tracking_url"].split("=")[1]
    client.post(f"/trips/{t['id']}/location", json={"latitude": 22.19, "longitude": 92.21}, headers=h)
    d = client.get(f"/track/{tok}").json()
    assert d["traveler"] == "Nazmul" and d["location"]["latitude"] == 22.19 and d["sos_active"] is False
    body = str(d); assert "01711111111" not in body and "phone" not in body and "email" not in body
    assert client.get("/track/not-a-real-token").status_code == 404
    client.post(f"/trips/{t['id']}/revoke-link", headers=h)
    assert client.get(f"/track/{tok}").status_code == 404                                    # NFR-SEC7

# ---------- SOS ----------
def test_sos_notifies_contacts_and_admins_with_location(client, db):
    h, b, r = setup_trip(client, db, contacts=2); t = r.json()
    client.post(f"/trips/{t['id']}/location", json={"latitude": 22.1912, "longitude": 92.2155}, headers=h); sms.OUTBOX.clear()
    s = client.post(f"/trips/{t['id']}/sos", json={}, headers=h); d = s.json()
    assert s.status_code == 201 and d["sos"]["status"] == "notified" and [c["delivered"] for c in d["contacts"]] == [True, True]
    assert len(sms.OUTBOX) == 2 and all("SOS from Nazmul" in m and "22.1912,92.2155" in m and "track.html?t=" in m and len(m) <= 160 for m in texts())
    assert db.execute("SELECT count(*) FROM notifications WHERE kind='admin_alert' AND channel='in_app'").fetchone()[0] == 1
    again = client.post(f"/trips/{t['id']}/sos", json={}, headers=h).json()
    assert again["already_sent"] is True and len(sms.OUTBOX) == 2                            # a second press sends nothing new
    assert client.get(f"/track/{t['tracking_url'].split('=')[1]}").json()["sos_active"] is True

def test_sos_uses_the_location_sent_with_it(client, db):
    h, b, r = setup_trip(client, db)
    s = client.post(f"/trips/{r.json()['id']}/sos", json={"latitude": 23.5, "longitude": 90.4}, headers=h).json()
    assert float(s["sos"]["last_latitude"]) == 23.5

def test_sms_failure_retries_three_times_then_alerts_admins(client, db, monkeypatch):
    h, b, r = setup_trip(client, db); t = r.json()
    monkeypatch.setenv("SMS_BACKEND", "fail")
    d = client.post(f"/trips/{t['id']}/sos", json={}, headers=h).json()
    assert d["contacts"][0]["delivered"] is False and d["sos"]["status"] == "notified"       # the SOS exists even if SMS fails
    row = db.execute("SELECT status, attempts FROM notifications WHERE kind='sos'").fetchone(); assert row == ("failed", 3)
    assert db.execute("SELECT count(*) FROM notifications WHERE kind='admin_alert' AND content LIKE '%%failed after 3 tries%%'").fetchone()[0] == 1

def test_resolve_by_traveler_and_by_admin_with_audit_entry(client, db):
    h, b, r = setup_trip(client, db); t = r.json()
    sid = client.post(f"/trips/{t['id']}/sos", json={}, headers=h).json()["sos"]["id"]
    other = tourist(client, phone="01855555555")
    assert client.post(f"/sos/{sid}/resolve", json={}, headers=other).status_code == 404
    admin = session_for(db, "00000000-0000-0000-0000-000000000009")
    lst = client.get("/admin/sos", headers=admin).json()
    assert len(lst) == 1 and lst[0]["traveler"] == "Nazmul Hossain" and lst[0]["guide"] == "Rakib Hasan" and lst[0]["deliveries"][0]["status"] == "sent"
    assert client.get("/admin/sos", headers=h).status_code == 403
    sms.OUTBOX.clear()
    assert client.post(f"/sos/{sid}/resolve", json={"note": "Spoke to traveler"}, headers=admin).status_code == 200
    assert "marked resolved" in texts()[0]
    assert db.execute("SELECT count(*) FROM audit_logs WHERE action='resolve_sos'").fetchone()[0] == 1
    assert client.post(f"/sos/{sid}/resolve", json={}, headers=h).status_code == 409
    assert client.get("/admin/sos", headers=admin).json() == []

# ---------- clean-up ----------
def test_location_points_are_deleted_30_days_after_the_trip_ends(client, db):
    h, b, r = setup_trip(client, db); t = r.json()
    client.post(f"/trips/{t['id']}/location", json={"latitude": 22.1, "longitude": 92.2}, headers=h)
    client.post(f"/trips/{t['id']}/end", headers=h)
    assert run_scheduler()["purged"] == 0
    db.execute("UPDATE trips SET ended_at = now() - interval '31 days'")
    assert run_scheduler()["purged"] == 1 and db.execute("SELECT count(*) FROM location_points").fetchone()[0] == 0
