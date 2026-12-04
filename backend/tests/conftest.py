import os, pathlib, psycopg, pytest
from fastapi.testclient import TestClient

ADMIN_URL = os.getenv("TEST_ADMIN_URL", "postgresql://postgres:YOURPASSWORD@localhost:5432/postgres")
TEST_DB = "ts_auth_test"
os.environ["DATABASE_URL"] = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB
os.environ["APP_ENV"] = "dev"
import tempfile
from cryptography.fernet import Fernet
os.environ["DOC_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["DOC_STORAGE_DIR"] = tempfile.mkdtemp()
from app.main import app          # noqa: E402

@pytest.fixture(scope="session", autouse=True)
def database():
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {TEST_DB}"); c.execute(f"CREATE DATABASE {TEST_DB}")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        for f in sorted(pathlib.Path("db").glob("0*_*.sql")): c.execute(f.read_text())
    yield

@pytest.fixture()
def db():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("TRUNCATE users CASCADE")
        yield c

@pytest.fixture()
def client(db): return TestClient(app)

GOOD = dict(name="Nazmul Hossain", phone="01712345678", password="Passw0rd1", accept_terms=True)
def signup(client, **kw):
    return client.post("/auth/register", json={**GOOD, **kw})
def verified_user(client, **kw):
    code = signup(client, **kw).json()["dev_otp"]
    r = client.post("/auth/verify-otp", json={"phone": kw.get("phone", GOOD["phone"]), "code": code})
    return r.json()

import hashlib, datetime
G1, G2, G3, G4, G5 = [f"00000000-0000-0000-0000-00000000000{i}" for i in range(1, 6)]
def seed(db): db.execute(open("db/99_seed.sql").read())
def session_for(db, user_id):
    tok = "tok-" + user_id[-4:]
    db.execute("INSERT INTO sessions (token_hash, user_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (hashlib.sha256(tok.encode()).hexdigest(), user_id))
    return {"Authorization": "Bearer " + tok}
def tourist(client, **kw): return {"Authorization": "Bearer " + verified_user(client, **kw)["token"]}
def day(n): return (datetime.date.today() + datetime.timedelta(days=n)).isoformat()
def add_contact(client, h, phone="01700000011", name="Abida Rahman"):
    return client.post("/contacts", json={"name": name, "phone": phone, "relation": "sister"}, headers=h).json()["id"]
def book(client, h, guide=G1, start=10, end=13, cids=None, size=2):
    return client.post("/bookings", json={"guide_id": guide, "start_date": day(start), "end_date": day(end), "group_size": size, "contact_ids": cids}, headers=h)
