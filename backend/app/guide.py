from datetime import date
from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field, field_validator
from . import docs
from .deps import fail, get_db, require_role
from .notify import alert_admins

router = APIRouter(prefix="/guide")
DOC_TYPES = ("national_id", "other_gov_id", "selfie")
EDITABLE = {"bio", "areas_covered", "languages", "price_per_day", "experience_years"}

class ProfileIn(BaseModel):
    bio: str | None = Field(default=None, max_length=1000)
    areas_covered: list[str] | None = Field(default=None, min_length=1, max_length=10)
    languages: list[str] | None = Field(default=None, min_length=1, max_length=5)
    price_per_day: int | None = Field(default=None, gt=0, le=1_000_000)
    experience_years: int | None = Field(default=None, ge=0, le=60)
    @field_validator("areas_covered", "languages")
    @classmethod
    def _clean(cls, v):
        if v is None: return v
        out = []
        for x in v:
            x = x.strip()
            if not 1 <= len(x) <= 60: raise ValueError("Each item must be 1 to 60 characters")
            if x.lower() not in [o.lower() for o in out]: out.append(x)
        return out

class AvailabilityIn(BaseModel):
    dates: list[date] = Field(max_length=366)

def profile_view(conn, uid):
    p = conn.execute("""SELECT bio, areas_covered, languages, price_per_day, experience_years, verification_status, rating_avg, review_count
                        FROM guide_profiles WHERE user_id=%s""", (uid,)).fetchone()
    p["documents"] = conn.execute("SELECT doc_type, submitted_at, review_status FROM verification_documents WHERE guide_id=%s ORDER BY doc_type", (uid,)).fetchall()
    last = conn.execute("SELECT reason, reviewed_at FROM verification_documents WHERE guide_id=%s AND reason IS NOT NULL ORDER BY reviewed_at DESC LIMIT 1", (uid,)).fetchone()
    p["review_note"] = last["reason"] if last and p["verification_status"] in ("rejected", "more_info_needed") else None
    p["review_target"] = "Reviewed within 48 hours"                                            # BR-22
    return p

@router.get("/profile")
def get_profile(user=Depends(require_role("guide")), conn=Depends(get_db)): return profile_view(conn, user["id"])

@router.put("/profile")
def put_profile(b: ProfileIn, user=Depends(require_role("guide")), conn=Depends(get_db)):
    data = b.model_dump(exclude_unset=True)
    if "price_per_day" in data and data["price_per_day"] is None: fail(422, "Price per day cannot be empty")
    for k in data:
        if k not in EDITABLE: fail(422, "Unknown field")
    if data:
        sets = ", ".join(f"{k}=%({k})s" for k in data)                                         # keys come from the fixed whitelist above
        conn.execute(f"UPDATE guide_profiles SET {sets} WHERE user_id=%(uid)s", {**data, "uid": user["id"]})
    return profile_view(conn, user["id"])

@router.post("/documents", status_code=201)
async def upload_document(doc_type: str = Form(...), file: UploadFile = File(...),
                          user=Depends(require_role("guide")), conn=Depends(get_db)):
    if doc_type not in DOC_TYPES: fail(422, "Document type must be national_id, other_gov_id or selfie")
    st = conn.execute("SELECT verification_status FROM guide_profiles WHERE user_id=%s", (user["id"],)).fetchone()["verification_status"]
    if st not in ("not_submitted", "rejected", "more_info_needed"):
        fail(409, "Documents cannot be changed while the profile is being reviewed or after it is verified")
    data = await file.read(docs.MAX_BYTES + 1)
    if len(data) > docs.MAX_BYTES: fail(413, "The file is larger than 5 MB")                  # UC-08 AF1
    mime = docs.sniff(data)
    if not mime: fail(422, "Only JPEG or PNG images are accepted")
    ref = docs.save(data)
    old = conn.execute("DELETE FROM verification_documents WHERE guide_id=%s AND doc_type=%s RETURNING file_ref", (user["id"], doc_type)).fetchone()
    conn.execute("INSERT INTO verification_documents (guide_id, doc_type, file_ref, mime) VALUES (%s,%s,%s,%s)", (user["id"], doc_type, ref, mime))
    conn.commit()
    if old: docs.remove(old["file_ref"])
    return {"doc_type": doc_type, "mime": mime, "bytes": len(data)}

@router.post("/submit-verification")
def submit(user=Depends(require_role("guide")), conn=Depends(get_db)):
    p = conn.execute("SELECT * FROM guide_profiles WHERE user_id=%s FOR UPDATE", (user["id"],)).fetchone()
    if p["verification_status"] not in ("not_submitted", "rejected", "more_info_needed"): fail(409, "Your profile is already " + p["verification_status"].replace("_", " "))
    missing = [k for k in ("bio", "areas_covered", "languages", "price_per_day", "experience_years") if not p[k] and p[k] != 0]
    if missing: fail(422, "Complete your profile first", missing=missing)
    have = {r["doc_type"] for r in conn.execute("SELECT doc_type FROM verification_documents WHERE guide_id=%s", (user["id"],)).fetchall()}
    if "selfie" not in have or not ({"national_id", "other_gov_id"} & have): fail(422, "Upload an identity document and a selfie first")
    conn.execute("UPDATE guide_profiles SET verification_status='pending' WHERE user_id=%s", (user["id"],))
    conn.execute("UPDATE verification_documents SET review_status='pending', reviewed_by=NULL, reviewed_at=NULL, reason=NULL, submitted_at=now() WHERE guide_id=%s", (user["id"],))
    alert_admins(conn, f"New guide verification request from {user['name']}")
    return profile_view(conn, user["id"])

@router.get("/availability")
def get_availability(user=Depends(require_role("guide")), conn=Depends(get_db)):
    return {"dates": [r["available_on"] for r in conn.execute("SELECT available_on FROM guide_availability WHERE guide_id=%s ORDER BY available_on", (user["id"],)).fetchall()]}

@router.put("/availability")
def put_availability(b: AvailabilityIn, user=Depends(require_role("guide")), conn=Depends(get_db)):
    today = conn.execute("SELECT (now() AT TIME ZONE 'Asia/Dhaka')::date AS d").fetchone()["d"]
    ds = sorted({d for d in b.dates if d >= today})
    conn.execute("DELETE FROM guide_availability WHERE guide_id=%s AND available_on >= %s", (user["id"], today))
    for d in ds: conn.execute("INSERT INTO guide_availability (guide_id, available_on) VALUES (%s,%s)", (user["id"], d))
    return {"dates": ds}
