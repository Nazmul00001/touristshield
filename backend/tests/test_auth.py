from conftest import GOOD, signup, verified_user

def test_full_signup_flow_and_me(client):
    r = signup(client); assert r.status_code == 201 and len(r.json()["dev_otp"]) == 6
    v = client.post("/auth/verify-otp", json={"phone": GOOD["phone"], "code": r.json()["dev_otp"]})
    assert v.status_code == 200
    me = client.get("/me", headers={"Authorization": "Bearer " + v.json()["token"]})
    assert me.status_code == 200 and me.json()["name"] == "Nazmul Hossain" and me.json()["role"] == "tourist"

def test_password_is_hashed_and_otp_not_stored_in_clear(client, db):
    r = signup(client)
    assert db.execute("SELECT password_hash FROM users").fetchone()[0].startswith("$2")
    assert r.json()["dev_otp"] not in db.execute("SELECT code_hash FROM otp_codes").fetchone()[0]

def test_validation(client):
    assert signup(client, phone="12345").status_code == 422
    assert signup(client, password="short1").status_code == 422
    assert signup(client, password="onlyletters").status_code == 422
    assert signup(client, accept_terms=False).status_code == 422
    assert signup(client, role="admin").status_code == 422
    assert signup(client, name="A").status_code == 422

def test_phone_with_country_code_is_normalised(client):
    assert signup(client, phone="+8801712345678").status_code == 201
    assert signup(client, phone="01712345678").status_code in (201, 429)   # same number: resend limit applies

def test_duplicate_verified_phone_is_rejected(client):
    verified_user(client)
    assert signup(client).status_code == 409

def test_duplicate_email_is_rejected(client):
    verified_user(client, email="a@b.com")
    assert signup(client, phone="01899999999", email="A@B.com").status_code == 409

def test_wrong_otp_five_times_blocks_registration(client):
    signup(client)
    codes = [c for c in ("000000", "111111", "222222", "333333", "444444")]
    for c in codes:
        r = client.post("/auth/verify-otp", json={"phone": GOOD["phone"], "code": c})
        assert r.status_code == 400
    assert client.post("/auth/verify-otp", json={"phone": GOOD["phone"], "code": "555555"}).status_code == 429

def test_expired_otp(client, db):
    code = signup(client).json()["dev_otp"]
    db.execute("UPDATE otp_codes SET expires_at = now() - interval '1 second'")
    assert client.post("/auth/verify-otp", json={"phone": GOOD["phone"], "code": code}).status_code == 400

def test_resend_needs_60_seconds(client, db):
    signup(client)
    assert client.post("/auth/resend-otp", json={"phone": GOOD["phone"]}).status_code == 429
    db.execute("UPDATE otp_codes SET created_at = now() - interval '61 seconds'")
    assert client.post("/auth/resend-otp", json={"phone": GOOD["phone"]}).status_code == 200

def test_login_ok_and_generic_errors(client):
    verified_user(client)
    ok = client.post("/auth/login", json={"identifier": GOOD["phone"], "password": GOOD["password"]})
    assert ok.status_code == 200 and "token" in ok.json()
    bad1 = client.post("/auth/login", json={"identifier": GOOD["phone"], "password": "wrongpass1"})
    bad2 = client.post("/auth/login", json={"identifier": "01800000000", "password": "wrongpass1"})
    assert bad1.status_code == bad2.status_code == 401 and bad1.json() == bad2.json()   # no hint which part was wrong

def test_login_by_email(client):
    verified_user(client, email="n@x.com")
    assert client.post("/auth/login", json={"identifier": "N@X.com", "password": GOOD["password"]}).status_code == 200

def test_unverified_user_cannot_login(client):
    signup(client)
    assert client.post("/auth/login", json={"identifier": GOOD["phone"], "password": GOOD["password"]}).status_code == 403

def test_account_locks_after_five_failed_logins(client):
    verified_user(client)
    for _ in range(5):
        assert client.post("/auth/login", json={"identifier": GOOD["phone"], "password": "wrongpass1"}).status_code == 401
    # even the right password is refused while locked
    assert client.post("/auth/login", json={"identifier": GOOD["phone"], "password": GOOD["password"]}).status_code == 423

def test_lock_ends_after_15_minutes(client, db):
    verified_user(client)
    for _ in range(5): client.post("/auth/login", json={"identifier": GOOD["phone"], "password": "wrongpass1"})
    db.execute("UPDATE users SET locked_until = now() - interval '1 second'")
    assert client.post("/auth/login", json={"identifier": GOOD["phone"], "password": GOOD["password"]}).status_code == 200

def test_session_expires_after_30_minutes_idle(client, db):
    t = verified_user(client)["token"]; h = {"Authorization": "Bearer " + t}
    assert client.get("/me", headers=h).status_code == 200
    db.execute("UPDATE sessions SET last_seen_at = now() - interval '31 minutes'")
    assert client.get("/me", headers=h).status_code == 401

def test_logout_and_missing_token(client):
    t = verified_user(client)["token"]; h = {"Authorization": "Bearer " + t}
    assert client.post("/auth/logout", headers=h).status_code == 204
    assert client.get("/me", headers=h).status_code == 401
    assert client.get("/me").status_code == 401

def test_role_checks_on_the_server(client):
    h = {"Authorization": "Bearer " + verified_user(client)["token"]}
    assert client.get("/admin/ping", headers=h).status_code == 403

def test_guide_signup_creates_empty_profile(client, db):
    signup(client, role="guide")
    row = db.execute("SELECT verification_status FROM guide_profiles").fetchone()
    assert row[0] == "not_submitted"

def test_suspended_user_cannot_login(client, db):
    verified_user(client)
    db.execute("UPDATE users SET status='suspended'")
    assert client.post("/auth/login", json={"identifier": GOOD["phone"], "password": GOOD["password"]}).status_code == 403

def test_placeholder_hash_cannot_log_in_and_does_not_crash(client, db):
    from conftest import seed
    seed(db)
    r = client.post("/auth/login", json={"identifier": "01700000001", "password": "Passw0rd1"})
    assert r.status_code == 401
