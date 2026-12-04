import hashlib, os
import psycopg
from psycopg.rows import dict_row
from fastapi import Depends, Header, HTTPException

DATABASE_URL = lambda: os.environ["DATABASE_URL"]
DEV = lambda: os.getenv("APP_ENV", "prod") == "dev"

def get_db():
    with psycopg.connect(DATABASE_URL(), row_factory=dict_row) as conn:
        yield conn

def sha(s: str) -> str: return hashlib.sha256(s.encode()).hexdigest()
def fail(code: int, msg: str, **extra): raise HTTPException(code, {"error": msg, **extra})

def current_user(authorization: str = Header(default=""), conn=Depends(get_db)):
    token = authorization.removeprefix("Bearer ").strip()
    row = conn.execute("""UPDATE sessions s SET last_seen_at = now() FROM users u
        WHERE s.token_hash=%s AND u.id=s.user_id AND u.status='active'
          AND s.last_seen_at > now() - interval '30 minutes'
        RETURNING u.id, u.name, u.phone, u.email, u.role, u.language""", (sha(token),)).fetchone() if token else None
    if not row:
        fail(401, "Please log in again")
    conn.commit()
    return row

def require_role(*roles):
    def dep(user=Depends(current_user)):
        if user["role"] not in roles: fail(403, "You do not have access to this page")
        return user
    return dep
