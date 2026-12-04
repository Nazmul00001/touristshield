from conftest import *

def names(r): return [g["name"] for g in r.json()["items"]]

# ---------- search and profile ----------
def test_search_by_area_sorted_by_rating(client, db):
    seed(db); r = client.get("/guides", params={"area": "bandarban"})
    assert r.status_code == 200 and names(r) == ["Rakib Hasan", "Nila Chakma", "Tanvir Ahmed"] and r.json()["total"] == 3

def test_search_filters_and_sort(client, db):
    seed(db)
    assert names(client.get("/guides", params={"area": "Sylhet"})) == ["Mitu Akter"]
    assert names(client.get("/guides", params={"language": "chakma"})) == ["Rakib Hasan"]
    assert set(names(client.get("/guides", params={"min_rating": 4.7}))) == {"Rakib Hasan", "Nila Chakma", "Mitu Akter", "Shimul Das"}
    assert names(client.get("/guides", params={"area": "Bandarban", "sort": "price"}))[0] == "Tanvir Ahmed"
    assert client.get("/guides", params={"sort": "evil; DROP TABLE users"}).status_code == 422

def test_search_hides_unverified_and_suspended(client, db):
    seed(db)
    db.execute("UPDATE guide_profiles SET verification_status='pending' WHERE user_id=%s", (G1,))
    db.execute("UPDATE users SET status='suspended' WHERE id=%s", (G2,))
    assert names(client.get("/guides", params={"area": "Bandarban"})) == ["Tanvir Ahmed"]

def test_search_text_is_not_a_wildcard(client, db):
    seed(db); assert client.get("/guides", params={"area": "%"}).json()["total"] == 0

def test_search_paging(client, db):
    seed(db); r = client.get("/guides", params={"page": 2}); assert r.json()["items"] == [] and r.json()["total"] == 5

def test_profile_shows_verification_text_and_published_reviews_only(client, db):
    seed(db); t = tourist(client)
    bid = db.execute("INSERT INTO bookings (tourist_id,guide_id,start_date,end_date,group_size,estimated_cost,status) SELECT id,%s,'2026-01-01','2026-01-02',1,2400,'completed' FROM users WHERE role='tourist' RETURNING id", (G1,)).fetchone()[0]
    tid = db.execute("SELECT id FROM users WHERE role='tourist'").fetchone()[0]
    db.execute("INSERT INTO reviews (booking_id,guide_id,tourist_id,rating,comment,status) VALUES (%s,%s,%s,5,'Great trip','published')", (bid, G1, tid))
    p = client.get(f"/guides/{G1}").json()
    assert "ID and selfie" in p["verification"] and [x["comment"] for x in p["reviews"]] == ["Great trip"] and p["reviews"][0]["tourist"] == "Nazmul"
    db.execute("UPDATE reviews SET status='pending_moderation'")
    assert client.get(f"/guides/{G1}").json()["reviews"] == []
    db.execute("UPDATE guide_profiles SET verification_status='pending' WHERE user_id=%s", (G1,))
    assert client.get(f"/guides/{G1}").status_code == 404

# ---------- trusted contacts ----------
def test_contacts_add_list_delete(client, db):
    h = tourist(client); cid = add_contact(client, h)
    assert [c["name"] for c in client.get("/contacts", headers=h).json()] == ["Abida Rahman"]
    assert client.delete(f"/contacts/{cid}", headers=h).status_code == 204
    assert client.get("/contacts", headers=h).json() == []

def test_contacts_rules(client, db):
    h = tourist(client)
    assert client.post("/contacts", json={"name": "X", "phone": "01700000011", "relation": "friend"}, headers=h).status_code == 422
    assert client.post("/contacts", json={"name": "Abida", "phone": "123", "relation": "friend"}, headers=h).status_code == 422
    for i in range(5): add_contact(client, h, phone=f"0170000002{i}", name=f"Friend {i}")
    assert client.post("/contacts", json={"name": "Sixth", "phone": "01700000099", "relation": "friend"}, headers=h).status_code == 409
    assert client.post("/contacts", json={"name": "Dup", "phone": "01700000020", "relation": "friend"}, headers=h).status_code == 409

def test_contacts_are_private_and_tourist_only(client, db):
    seed(db); h1 = tourist(client); cid = add_contact(client, h1)
    h2 = tourist(client, phone="01855555555")
    assert client.get("/contacts", headers=h2).json() == []
    assert client.delete(f"/contacts/{cid}", headers=h2).status_code == 404
    assert client.get("/contacts", headers=session_for(db, G1)).status_code == 403

# ---------- bookings ----------
def test_booking_cost_counts_both_dates_and_notifies_guide(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h)
    r = book(client, h, cids=[c]); b = r.json()
    assert r.status_code == 201 and b["days"] == 4 and b["estimated_cost"] == 4800 and b["status"] == "requested" and b["guide_name"] == "Rakib Hasan"
    assert db.execute("SELECT count(*) FROM notifications WHERE user_id=%s AND channel='in_app'", (G1,)).fetchone()[0] == 1
    assert client.get("/bookings", headers=h).json()[0]["id"] == b["id"]
    assert client.get("/bookings", headers=session_for(db, G1)).json()[0]["id"] == b["id"]

def test_booking_validation(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h)
    assert book(client, h, cids=[]).status_code == 422                         # BR-06 needs a contact
    assert book(client, h, start=-2, end=1, cids=[c]).status_code == 422       # past start
    assert book(client, h, start=10, end=9, cids=[c]).status_code == 422
    assert book(client, h, start=10, end=45, cids=[c]).status_code == 422      # over 30 days
    assert book(client, h, cids=[c], size=21).status_code == 422
    assert book(client, h, cids=["00000000-0000-0000-0000-0000000000ff"]).status_code == 422
    db.execute("UPDATE guide_profiles SET verification_status='pending' WHERE user_id=%s", (G1,))
    assert book(client, h, cids=[c]).status_code == 404                        # BR-03
    assert client.post("/bookings", json={}, headers=session_for(db, G1)).status_code == 403
    assert client.post("/bookings", json={}).status_code == 401

def test_cannot_book_with_someone_elses_or_opted_out_contact(client, db):
    seed(db); h1 = tourist(client); c1 = add_contact(client, h1)
    h2 = tourist(client, phone="01855555555"); c2 = add_contact(client, h2, phone="01700000033")
    assert book(client, h2, cids=[c1]).status_code == 422
    db.execute("UPDATE trusted_contacts SET consent_status='opted_out' WHERE id=%s", (c2,))
    assert book(client, h2, cids=[c2]).status_code == 422

def test_guide_accepts_and_overlap_is_blocked(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h); g = session_for(db, G1)
    b1 = book(client, h, start=10, end=13, cids=[c]).json(); b2 = book(client, h, start=12, end=15, cids=[c]).json()   # both only requested
    assert client.post(f"/bookings/{b1['id']}/respond", json={"decision": "accept"}, headers=g).json()["status"] == "accepted"
    assert client.post(f"/bookings/{b2['id']}/respond", json={"decision": "accept"}, headers=g).status_code == 409    # BR-24
    assert book(client, h, start=11, end=12, cids=[c]).status_code == 409                                             # now unavailable
    d = client.post(f"/bookings/{b2['id']}/respond", json={"decision": "decline", "reason": "Busy"}, headers=g).json()
    assert d["status"] == "declined" and d["decline_reason"] == "Busy"
    assert client.post(f"/bookings/{b2['id']}/respond", json={"decision": "accept"}, headers=g).status_code == 409    # already answered

def test_only_the_booked_guide_can_respond(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h); b = book(client, h, cids=[c]).json()
    assert client.post(f"/bookings/{b['id']}/respond", json={"decision": "accept"}, headers=session_for(db, G2)).status_code == 404
    assert client.post(f"/bookings/{b['id']}/respond", json={"decision": "accept"}, headers=h).status_code == 403

def test_request_expires_after_48_hours(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h); b = book(client, h, cids=[c]).json()
    db.execute("UPDATE bookings SET created_at = now() - interval '49 hours'")
    assert client.get("/bookings", headers=h).json()[0]["status"] == "expired"
    assert client.post(f"/bookings/{b['id']}/respond", json={"decision": "accept"}, headers=session_for(db, G1)).status_code == 409

def test_cancel_rules(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h)
    far = book(client, h, start=10, end=11, cids=[c]).json(); near = book(client, h, guide=G2, start=0, end=1, cids=[c]).json()
    assert client.post(f"/bookings/{far['id']}/cancel", headers=h).json()["status"] == "cancelled"
    assert client.post(f"/bookings/{far['id']}/cancel", headers=h).status_code == 409
    assert client.post(f"/bookings/{near['id']}/cancel", headers=h).status_code == 409          # BR-08

def test_guide_availability_calendar_is_respected(client, db):
    seed(db); h = tourist(client); c = add_contact(client, h)
    db.execute("INSERT INTO guide_availability SELECT %s, d::date FROM generate_series(%s::date, %s::date, '1 day') d", (G1, day(10), day(12)))
    assert book(client, h, start=10, end=13, cids=[c]).status_code == 409     # 13th is not offered
    assert book(client, h, start=10, end=12, cids=[c]).status_code == 201
