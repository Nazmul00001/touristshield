import os, re
from uuid import UUID
from fastapi import APIRouter, Depends
from psycopg import errors
from pydantic import BaseModel, Field
from .deps import current_user, fail, get_db, require_role
from .notify import alert_admins

router = APIRouter()
REASONS = "^(overcharging|unsafe_behaviour|fake_identity|other)$"

def blocked(text: str | None) -> bool:                                  # UC-11 AF2: blocked words hold a review for moderation
    words = [w.strip() for w in os.getenv("BLOCKED_WORDS", "idiot,stupid,fraud,scam").split(",") if w.strip()]
    return bool(text and words and re.search(r"\b(" + "|".join(map(re.escape, words)) + r")\b", text, re.I))

def add_rating(conn, guide_id, rating):                                 # BR-05: the average counts published reviews only
    conn.execute("""UPDATE guide_profiles SET rating_avg = round((rating_avg*review_count + %s)::numeric/(review_count+1), 1),
                    review_count = review_count+1 WHERE user_id=%s""", (rating, guide_id))

def remove_rating(conn, guide_id, rating):
    conn.execute("""UPDATE guide_profiles SET
        rating_avg = CASE WHEN review_count <= 1 THEN 0 ELSE round((rating_avg*review_count - %s)::numeric/(review_count-1), 1) END,
        review_count = GREATEST(review_count-1, 0) WHERE user_id=%s""", (rating, guide_id))

class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)

class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)

class ReportIn(BaseModel):
    reason: str = Field(pattern=REASONS)
    details: str | None = Field(default=None, max_length=1000)

def own_completed(conn, booking_id, user_id):
    b = conn.execute("SELECT status, guide_id FROM bookings WHERE id=%s AND tourist_id=%s", (booking_id, user_id)).fetchone()
    if not b: fail(404, "Booking not found")
    if b["status"] != "completed": fail(409, "You can review or report a guide after the trip is completed")
    return b

@router.post("/bookings/{booking_id}/review", status_code=201)
def write_review(booking_id: UUID, r: ReviewIn, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    b = own_completed(conn, booking_id, user["id"])
    held = blocked(r.comment)
    try:
        row = conn.execute("INSERT INTO reviews (booking_id,guide_id,tourist_id,rating,comment,status) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id,status",
                           (booking_id, b["guide_id"], user["id"], r.rating, (r.comment or "").strip() or None, "pending_moderation" if held else "published")).fetchone()
    except errors.UniqueViolation:
        conn.rollback(); fail(409, "You already reviewed this trip")                                  # BR-25
    if held: alert_admins(conn, "A review is waiting for moderation")
    else: add_rating(conn, b["guide_id"], r.rating)
    return row

@router.post("/reviews/{review_id}/reply")
def reply(review_id: UUID, b: ReplyIn, user=Depends(require_role("guide")), conn=Depends(get_db)):
    r = conn.execute("SELECT guide_id, guide_reply, status FROM reviews WHERE id=%s FOR UPDATE", (review_id,)).fetchone()
    if not r or r["guide_id"] != user["id"] or r["status"] == "removed": fail(404, "Review not found")
    if r["guide_reply"]: fail(409, "You already replied to this review")                              # BR-27
    conn.execute("UPDATE reviews SET guide_reply=%s WHERE id=%s", (b.text.strip(), review_id))
    return {"ok": True}

@router.get("/guide/reviews")
def my_reviews(user=Depends(require_role("guide")), conn=Depends(get_db)):
    return conn.execute("""SELECT r.id, r.rating, r.comment, r.guide_reply, r.status, r.created_at, split_part(t.name,' ',1) AS tourist
        FROM reviews r JOIN users t ON t.id=r.tourist_id WHERE r.guide_id=%s AND r.status IN ('published','pending_moderation') ORDER BY r.created_at DESC""", (user["id"],)).fetchall()

@router.post("/reviews/{review_id}/flag")
def flag(review_id: UUID, user=Depends(current_user), conn=Depends(get_db)):
    if user["role"] not in ("tourist", "guide"): fail(403, "Not allowed")
    r = conn.execute("SELECT guide_id, rating, status FROM reviews WHERE id=%s FOR UPDATE", (review_id,)).fetchone()
    if not r or r["status"] == "removed": fail(404, "Review not found")
    try:
        conn.execute("INSERT INTO reports (reporter_id, guide_id, review_id, reason, details) VALUES (%s,%s,%s,'other','Review flagged by a user')", (user["id"], r["guide_id"], review_id))
    except errors.UniqueViolation:
        conn.rollback(); fail(409, "You already flagged this review")
    if r["status"] == "published":                                       # UC-11 AF2: hidden until an administrator decides
        conn.execute("UPDATE reviews SET status='pending_moderation' WHERE id=%s", (review_id,)); remove_rating(conn, r["guide_id"], r["rating"])
    alert_admins(conn, "A review was flagged and is waiting for moderation")
    return {"status": "pending_moderation"}

@router.post("/bookings/{booking_id}/report", status_code=201)
def report_guide(booking_id: UUID, b: ReportIn, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    bk = own_completed(conn, booking_id, user["id"])
    try:
        row = conn.execute("INSERT INTO reports (reporter_id, guide_id, booking_id, reason, details) VALUES (%s,%s,%s,%s,%s) RETURNING id, status",
                           (user["id"], bk["guide_id"], booking_id, b.reason, (b.details or "").strip() or None)).fetchone()
    except errors.UniqueViolation:
        conn.rollback(); fail(409, "You already have an open report for this trip")
    alert_admins(conn, f"New report against a guide: {b.reason.replace('_', ' ')}")
    return row                                                           # BR-26: no endpoint shows reports to other tourists
