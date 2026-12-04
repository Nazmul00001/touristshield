import hmac, os, re, secrets
import bcrypt
from psycopg import errors
from fastapi import Depends, FastAPI, Header
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from .sms import send_sms
from .deps import DEV, fail, get_db, sha, current_user, require_role
from . import guides, bookings, contacts, trips, guide, admin, reviews

PHONE_RE = re.compile(r"^01[3-9][0-9]{8}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DUMMY_HASH = bcrypt.hashpw(b"dummy-password-1", bcrypt.gensalt())      # keeps timing equal for unknown users

app = FastAPI(title="TouristShield API")
for r in (guides.router, bookings.router, contacts.router, trips.router, guide.router, admin.router, reviews.router): app.include_router(r)
app.add_middleware(CORSMiddleware, allow_origins=[o for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o],
                   allow_methods=["*"], allow_headers=["*"])

def norm_phone(p: str) -> str:
    p = re.sub(r"[\s-]", "", p)
    return re.sub(r"^(\+?88)", "", p) if re.match(r"^(\+?88)01", p) else p


# ---------- request models ----------
class Register(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    phone: str
    email: str | None = None
    password: str
    language: str = "en"
    role: str = "tourist"
    accept_terms: bool
    @field_validator("phone")
    @classmethod
    def _phone(cls, v):
        v = norm_phone(v)
        if not PHONE_RE.match(v): raise ValueError("Enter a valid Bangladesh mobile number, e.g. 01712345678")
        return v
    @field_validator("email")
    @classmethod
    def _email(cls, v):
        if v in (None, ""): return None
        if not EMAIL_RE.match(v): raise ValueError("Enter a valid email address")
        return v.lower()
    @field_validator("password")
    @classmethod
    def _pw(cls, v):
        if not re.search(r"[A-Za-z]", v) or not re.search(r"\d", v) or len(v) < 8:
            raise ValueError("Password needs 8+ characters with a letter and a digit")
        if len(v.encode()) > 72: raise ValueError("Password is too long (72 bytes at most)")
        return v
    @field_validator("language")
    @classmethod
    def _lang(cls, v):
        if v not in ("bn", "en"): raise ValueError("Language must be bn or en")
        return v
    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v not in ("tourist", "guide"): raise ValueError("Role must be tourist or guide")
        return v
    @field_validator("accept_terms")
    @classmethod
    def _terms(cls, v):
        if not v: raise ValueError("You must accept the Terms of Service and Privacy Policy")
        return v

class PhoneOnly(BaseModel):
    phone: str
    @field_validator("phone")
    @classmethod
    def _p(cls, v): return norm_phone(v)

class Verify(PhoneOnly):
    code: str = Field(pattern=r"^\d{6}$")

class Login(BaseModel):
    identifier: str
    password: str

# ---------- helpers ----------
def issue_otp(conn, user_id, phone):
    last = conn.execute("SELECT extract(epoch FROM now()-created_at) AS age FROM otp_codes WHERE user_id=%s ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()
    if last and last["age"] < 60:
        fail(429, "Please wait before asking for a new code", retry_after=int(60 - last["age"]) + 1)
    locked = conn.execute("SELECT 1 FROM otp_codes WHERE user_id=%s AND locked_until > now()", (user_id,)).fetchone()
    if locked: fail(429, "Too many wrong codes. Try again in 15 minutes.")
    code = f"{secrets.randbelow(10**6):06d}"
    conn.execute("INSERT INTO otp_codes (user_id, code_hash, expires_at) VALUES (%s,%s, now() + interval '5 minutes')",
                 (user_id, sha(f"{user_id}:{code}")))
    send_sms(phone, f"TouristShield code: {code}. It is valid for 5 minutes.")
    return code

def new_session(conn, user_id) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO sessions (token_hash, user_id) VALUES (%s,%s)", (sha(token), user_id))
    return token

PUBLIC = "id, name, phone, email, role, language"

# ---------- routes ----------
@app.get("/health")
def health(): return {"ok": True}

@app.post("/auth/register", status_code=201)
def register(b: Register, conn=Depends(get_db)):
    pw = bcrypt.hashpw(b.password.encode(), bcrypt.gensalt()).decode()
    existing = conn.execute("SELECT id, phone_verified FROM users WHERE phone=%s", (b.phone,)).fetchone()
    try:
        if existing and existing["phone_verified"]:
            fail(409, "This phone number is already registered. Log in or reset your password.")
        if existing:   # abandoned, unverified sign-up: replace it
            uid = existing["id"]
            conn.execute("UPDATE users SET name=%s,email=%s,password_hash=%s,language=%s,role=%s WHERE id=%s",
                         (b.name, b.email, pw, b.language, b.role, uid))
        else:
            uid = conn.execute("INSERT INTO users (name,phone,email,password_hash,language,role) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                               (b.name, b.phone, b.email, pw, b.language, b.role)).fetchone()["id"]
            conn.execute("INSERT INTO consents (user_id, kind) VALUES (%s,'terms')", (uid,))
            if b.role == "guide": conn.execute("INSERT INTO guide_profiles (user_id) VALUES (%s)", (uid,))
    except errors.UniqueViolation:
        conn.rollback(); fail(409, "This email is already registered.")
    code = issue_otp(conn, uid, b.phone)
    out = {"message": "We sent a 6-digit code by SMS. It is valid for 5 minutes."}
    if DEV(): out["dev_otp"] = code      # development only, never in production
    return out

@app.post("/auth/resend-otp")
def resend(b: PhoneOnly, conn=Depends(get_db)):
    u = conn.execute("SELECT id FROM users WHERE phone=%s AND NOT phone_verified", (b.phone,)).fetchone()
    if not u: fail(404, "No pending sign-up for this number")
    code = issue_otp(conn, u["id"], b.phone)
    return {"message": "A new code was sent.", **({"dev_otp": code} if DEV() else {})}

@app.post("/auth/verify-otp")
def verify(b: Verify, conn=Depends(get_db)):
    u = conn.execute("SELECT id FROM users WHERE phone=%s AND NOT phone_verified", (b.phone,)).fetchone()
    otp = conn.execute("SELECT * FROM otp_codes WHERE user_id=%s AND used_at IS NULL ORDER BY created_at DESC LIMIT 1", (u["id"],)).fetchone() if u else None
    if not otp: fail(400, "Code is not valid. Ask for a new one.")
    st = conn.execute("SELECT (locked_until > now()) AS locked, (expires_at < now()) AS expired FROM otp_codes WHERE id=%s", (otp["id"],)).fetchone()
    if st["locked"]: fail(429, "Too many wrong codes. Try again in 15 minutes.")
    if st["expired"]: fail(400, "This code has expired. Ask for a new one.")
    if not hmac.compare_digest(otp["code_hash"], sha(f"{u['id']}:{b.code}")):
        conn.execute("""UPDATE otp_codes SET attempts = attempts+1,
                        locked_until = CASE WHEN attempts+1 >= 5 THEN now() + interval '15 minutes' END WHERE id=%s""", (otp["id"],))
        conn.commit(); fail(400, "Wrong code")
    conn.execute("UPDATE otp_codes SET used_at=now() WHERE id=%s", (otp["id"],))
    conn.execute("UPDATE users SET phone_verified=true WHERE id=%s", (u["id"],))
    user = conn.execute(f"SELECT {PUBLIC} FROM users WHERE id=%s", (u["id"],)).fetchone()
    return {"token": new_session(conn, u["id"]), "user": user}

@app.post("/auth/login")
def login(b: Login, conn=Depends(get_db)):
    ident = b.identifier.strip()
    u = conn.execute("SELECT * FROM users WHERE phone=%s OR lower(email)=lower(%s)", (norm_phone(ident), ident)).fetchone()
    if u and u["locked_until"] and conn.execute("SELECT %s > now() AS l", (u["locked_until"],)).fetchone()["l"]:
        fail(423, "Too many failed attempts. Try again in 15 minutes.")
    try:
        ok = bcrypt.checkpw(b.password.encode()[:72], (u["password_hash"] if u else DUMMY_HASH.decode()).encode())
    except ValueError:          # a malformed or placeholder hash must never crash the login: treat it as a wrong password
        ok = False
    if not (u and ok):
        if u:
            conn.execute("""UPDATE users SET
              locked_until  = CASE WHEN failed_logins+1 >= 5 THEN now() + interval '15 minutes' ELSE locked_until END,
              failed_logins = CASE WHEN failed_logins+1 >= 5 THEN 0 ELSE failed_logins+1 END WHERE id=%s""", (u["id"],))
            conn.commit()
        fail(401, "Wrong phone, email or password")
    if not u["phone_verified"]: fail(403, "Please verify your phone number first")
    if u["status"] != "active": fail(403, "This account is suspended")
    conn.execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=%s", (u["id"],))
    user = {k: u[k] for k in ("id", "name", "phone", "email", "role", "language")}
    return {"token": new_session(conn, u["id"]), "user": user}

@app.post("/auth/logout", status_code=204)
def logout(authorization: str = Header(default=""), conn=Depends(get_db)):
    conn.execute("DELETE FROM sessions WHERE token_hash=%s", (sha(authorization.removeprefix("Bearer ").strip()),))

@app.get("/me")
def me(user=Depends(current_user)): return user

@app.get("/admin/ping")
def admin_ping(user=Depends(require_role("admin"))): return {"hello": user["name"]}
