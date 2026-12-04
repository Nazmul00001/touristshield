from uuid import UUID
from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from . import docs
from .deps import fail, get_db, require_role
from .notify import deliver, queue

router = APIRouter(prefix="/admin")

class Decision(BaseModel):
    decision: str = Field(pattern="^(approve|reject|more_info)$")
    reason: str | None = Field(default=None, max_length=500)

def audit(conn, actor, action, target_type, target_id):
    conn.execute("INSERT INTO audit_logs (actor_id, action, target_type, target_id) VALUES (%s,%s,%s,%s)", (actor, action, target_type, str(target_id)))

@router.get("/verifications")
def queue_list(user=Depends(require_role("admin")), conn=Depends(get_db)):          # UC-09 line 1: pending requests, oldest first
    return conn.execute("""SELECT g.user_id AS guide_id, u.name, g.areas_covered, g.price_per_day, min(d.submitted_at) AS submitted_at,
              (min(d.submitted_at) < now() - interval '48 hours') AS overdue
        FROM guide_profiles g JOIN users u ON u.id=g.user_id JOIN verification_documents d ON d.guide_id=g.user_id AND d.review_status='pending'
        WHERE g.verification_status='pending' GROUP BY g.user_id, u.name, g.areas_covered, g.price_per_day ORDER BY min(d.submitted_at)""").fetchall()

@router.get("/verifications/{guide_id}")
def verification_detail(guide_id: UUID, user=Depends(require_role("admin")), conn=Depends(get_db)):
    g = conn.execute("""SELECT g.user_id AS guide_id, u.name, u.phone, g.bio, g.areas_covered, g.languages, g.price_per_day, g.experience_years, g.verification_status
        FROM guide_profiles g JOIN users u ON u.id=g.user_id WHERE g.user_id=%s""", (guide_id,)).fetchone()
    if not g: fail(404, "Guide not found")
    g["documents"] = [{**d, "url": f"/admin/verifications/{guide_id}/documents/{d['id']}"} for d in
        conn.execute("SELECT id, doc_type, submitted_at, review_status FROM verification_documents WHERE guide_id=%s ORDER BY doc_type", (guide_id,)).fetchall()]
    return g

@router.get("/verifications/{guide_id}/documents/{doc_id}")
def view_document(guide_id: UUID, doc_id: UUID, user=Depends(require_role("admin")), conn=Depends(get_db)):
    d = conn.execute("SELECT file_ref, mime FROM verification_documents WHERE id=%s AND guide_id=%s", (doc_id, guide_id)).fetchone()
    if not d: fail(404, "Document not found")
    audit(conn, user["id"], "view_document", "verification_document", doc_id)               # who looked at identity documents is recorded
    return Response(docs.load(d["file_ref"]), media_type=d["mime"], headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

@router.post("/verifications/{guide_id}/decision")
def decide(guide_id: UUID, b: Decision, user=Depends(require_role("admin")), conn=Depends(get_db)):
    if b.decision in ("reject", "more_info") and not (b.reason or "").strip():
        fail(422, "A reason is required")                                                   # BR-21
    g = conn.execute("SELECT g.verification_status, u.phone FROM guide_profiles g JOIN users u ON u.id=g.user_id WHERE g.user_id=%s FOR UPDATE", (guide_id,)).fetchone()
    if not g: fail(404, "Guide not found")
    if g["verification_status"] != "pending": fail(409, "This request is not waiting for review")
    new, dstat, text = {"approve": ("verified", "approved", "Your TouristShield profile is verified. Tourists can now find and book you."),
                        "reject": ("rejected", "rejected", "Your verification was rejected: " + (b.reason or "")),
                        "more_info": ("more_info_needed", "more_info_needed", "We need more information: " + (b.reason or ""))}[b.decision]
    reason = (b.reason or "").strip() or None
    conn.execute("UPDATE guide_profiles SET verification_status=%s WHERE user_id=%s", (new, guide_id))
    conn.execute("UPDATE verification_documents SET review_status=%s, reviewed_by=%s, reviewed_at=now(), reason=%s WHERE guide_id=%s", (dstat, user["id"], reason, guide_id))
    audit(conn, user["id"], "verification_" + b.decision, "guide", guide_id)                 # BR-23
    for ch in ("in_app", "sms"):
        nid = queue(conn, text, user_id=guide_id, kind="verification", channel=ch)
        if ch == "sms": deliver(conn, nid)
        else: conn.execute("UPDATE notifications SET status='sent', sent_at=now() WHERE id=%s", (nid,))
    return {"guide_id": guide_id, "status": new}

@router.get("/audit")
def audit_list(limit: int = 100, user=Depends(require_role("admin")), conn=Depends(get_db)):
    return conn.execute("""SELECT a.id, a.action, a.target_type, a.target_id, a.details, a.created_at, u.name AS actor FROM audit_logs a JOIN users u ON u.id=a.actor_id
                           ORDER BY a.id DESC LIMIT %s""", (max(1, min(limit, 500)),)).fetchall()

# ---------------- step 6: reports, review moderation, suspension (UC-12) ----------------
from .notify import tell_user
from .reviews import add_rating, remove_rating

class Note(BaseModel):
    note: str | None = Field(default=None, max_length=500)

class Reason(BaseModel):
    reason: str = Field(min_length=3, max_length=500)                                   # BR-28: a suspension always has a reason

def audit2(conn, actor, action, target_type, target_id, details=None):
    conn.execute("INSERT INTO audit_logs (actor_id, action, target_type, target_id, details) VALUES (%s,%s,%s,%s,%s)", (actor, action, target_type, str(target_id), details))

@router.get("/dashboard")
def dashboard(user=Depends(require_role("admin")), conn=Depends(get_db)):
    q = lambda sql: conn.execute(sql).fetchone()["n"]
    return {"open_sos": q("SELECT count(*) AS n FROM sos_events WHERE status <> 'resolved'"),
            "pending_verifications": q("SELECT count(*) AS n FROM guide_profiles WHERE verification_status='pending'"),
            "open_reports": q("SELECT count(*) AS n FROM reports WHERE status='open' AND review_id IS NULL"),
            "flagged_reviews": q("SELECT count(*) AS n FROM reviews WHERE status='pending_moderation'")}

@router.get("/reports")
def open_reports(user=Depends(require_role("admin")), conn=Depends(get_db)):
    rows = conn.execute("""SELECT r.id, r.reason, r.details, r.created_at, r.guide_id, g.name AS guide, rep.name AS reporter, r.booking_id,
              (SELECT count(*) FROM reports x WHERE x.guide_id=r.guide_id AND x.id<>r.id) AS earlier_reports
        FROM reports r JOIN users g ON g.id=r.guide_id JOIN users rep ON rep.id=r.reporter_id
        WHERE r.status='open' AND r.review_id IS NULL ORDER BY r.created_at""").fetchall()
    for r in rows:
        r["guide_history"] = conn.execute("SELECT verification_status, rating_avg, review_count FROM guide_profiles WHERE user_id=%s", (r["guide_id"],)).fetchone()
        r["related_reviews"] = conn.execute("SELECT rating, comment FROM reviews WHERE guide_id=%s AND status='published' ORDER BY created_at DESC LIMIT 3", (r["guide_id"],)).fetchall()
    return rows

@router.post("/reports/{report_id}/dismiss")
def dismiss(report_id: UUID, b: Note, user=Depends(require_role("admin")), conn=Depends(get_db)):
    r = conn.execute("SELECT reporter_id, status FROM reports WHERE id=%s FOR UPDATE", (report_id,)).fetchone()
    if not r: fail(404, "Report not found")
    if r["status"] != "open": fail(409, "This report is already closed")
    conn.execute("UPDATE reports SET status='dismissed', handled_by=%s, note=%s WHERE id=%s", (user["id"], b.note, report_id))
    audit2(conn, user["id"], "dismiss_report", "report", report_id, b.note)
    tell_user(conn, r["reporter_id"], "TouristShield: your report was reviewed and closed. Thank you for telling us.", "report_closed")
    return {"status": "dismissed"}

def suspend_guide(conn, admin, guide_id, reason):
    g = conn.execute("SELECT verification_status FROM guide_profiles WHERE user_id=%s FOR UPDATE", (guide_id,)).fetchone()
    if not g: fail(404, "Guide not found")
    if g["verification_status"] != "verified": fail(409, "Only a verified guide can be suspended")
    conn.execute("UPDATE guide_profiles SET verification_status='suspended' WHERE user_id=%s", (guide_id,))          # leaves search at once (BR-03)
    cancelled = conn.execute("""UPDATE bookings SET status='cancelled' WHERE guide_id=%s AND status IN ('requested','accepted')
        AND start_date >= (now() AT TIME ZONE 'Asia/Dhaka')::date RETURNING tourist_id""", (guide_id,)).fetchall()
    for c in cancelled:
        tell_user(conn, c["tourist_id"], "TouristShield: your booking was cancelled because the guide is no longer available. Please choose another guide.", "booking_cancelled")
    tell_user(conn, guide_id, "Your TouristShield profile was suspended: " + reason + " You can appeal by contacting the administrators.", "suspension")       # BR-29
    audit2(conn, admin, "suspend_guide", "guide", guide_id, reason)
    return len(cancelled)

@router.post("/guides/{guide_id}/suspend")
def suspend(guide_id: UUID, b: Reason, user=Depends(require_role("admin")), conn=Depends(get_db)):
    return {"status": "suspended", "bookings_cancelled": suspend_guide(conn, user["id"], guide_id, b.reason)}

@router.post("/reports/{report_id}/suspend")
def suspend_from_report(report_id: UUID, b: Reason, user=Depends(require_role("admin")), conn=Depends(get_db)):
    r = conn.execute("SELECT guide_id, status FROM reports WHERE id=%s FOR UPDATE", (report_id,)).fetchone()
    if not r: fail(404, "Report not found")
    if r["status"] != "open": fail(409, "This report is already closed")
    n = suspend_guide(conn, user["id"], r["guide_id"], b.reason)
    conn.execute("UPDATE reports SET status='actioned', handled_by=%s, note=%s WHERE id=%s", (user["id"], b.reason, report_id))
    return {"status": "suspended", "bookings_cancelled": n}

@router.post("/guides/{guide_id}/reinstate")                                                                          # UC-12 AF2
def reinstate(guide_id: UUID, user=Depends(require_role("admin")), conn=Depends(get_db)):
    g = conn.execute("SELECT verification_status FROM guide_profiles WHERE user_id=%s FOR UPDATE", (guide_id,)).fetchone()
    if not g: fail(404, "Guide not found")
    if g["verification_status"] != "suspended": fail(409, "This guide is not suspended")
    conn.execute("UPDATE guide_profiles SET verification_status='verified' WHERE user_id=%s", (guide_id,))
    audit2(conn, user["id"], "reinstate_guide", "guide", guide_id)
    tell_user(conn, guide_id, "Your TouristShield profile is active again. Tourists can find and book you.", "reinstated")
    return {"status": "verified"}

@router.get("/guides")
def guides_by_status(status: str = "suspended", user=Depends(require_role("admin")), conn=Depends(get_db)):
    if status not in ("suspended", "verified", "pending", "rejected"): fail(422, "Unknown status")
    return conn.execute("SELECT u.id, u.name, u.phone, g.verification_status FROM guide_profiles g JOIN users u ON u.id=g.user_id WHERE g.verification_status=%s ORDER BY u.name", (status,)).fetchall()

@router.get("/reviews/flagged")
def flagged_reviews(user=Depends(require_role("admin")), conn=Depends(get_db)):
    return conn.execute("""SELECT r.id, r.rating, r.comment, r.created_at, g.name AS guide, split_part(t.name,' ',1) AS tourist
        FROM reviews r JOIN users g ON g.id=r.guide_id JOIN users t ON t.id=r.tourist_id WHERE r.status='pending_moderation' ORDER BY r.created_at""").fetchall()

def decide_review(conn, admin, review_id, approve):
    r = conn.execute("SELECT guide_id, rating, status FROM reviews WHERE id=%s FOR UPDATE", (review_id,)).fetchone()
    if not r: fail(404, "Review not found")
    if r["status"] != "pending_moderation": fail(409, "This review is not waiting for moderation")
    conn.execute("UPDATE reviews SET status=%s WHERE id=%s", ("published" if approve else "removed", review_id))
    if approve: add_rating(conn, r["guide_id"], r["rating"])
    conn.execute("UPDATE reports SET status=%s, handled_by=%s WHERE review_id=%s AND status='open'", ("dismissed" if approve else "actioned", admin, review_id))
    audit2(conn, admin, "approve_review" if approve else "remove_review", "review", review_id)
    return {"status": "published" if approve else "removed"}

@router.post("/reviews/{review_id}/approve")
def approve_review(review_id: UUID, user=Depends(require_role("admin")), conn=Depends(get_db)): return decide_review(conn, user["id"], review_id, True)

@router.post("/reviews/{review_id}/remove")
def remove_review(review_id: UUID, user=Depends(require_role("admin")), conn=Depends(get_db)): return decide_review(conn, user["id"], review_id, False)
