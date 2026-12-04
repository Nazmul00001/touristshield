from datetime import date
from uuid import UUID
from fastapi import APIRouter, Depends
from psycopg import errors
from pydantic import BaseModel, Field, model_validator
from .deps import current_user, fail, get_db, require_role
from .sms import send_sms

router = APIRouter()
TODAY = "(now() AT TIME ZONE 'Asia/Dhaka')::date"

class BookingIn(BaseModel):
    guide_id: UUID
    start_date: date
    end_date: date
    group_size: int = Field(ge=1, le=20)
    contact_ids: list[UUID] = Field(min_length=1)               # BR-06
    @model_validator(mode="after")
    def _dates(self):
        if self.end_date < self.start_date: raise ValueError("End date cannot be before the start date")
        if (self.end_date - self.start_date).days + 1 > 30: raise ValueError("Trips can be at most 30 days")
        return self

class Respond(BaseModel):
    decision: str = Field(pattern="^(accept|decline)$")
    reason: str | None = Field(default=None, max_length=300)

def expire_old(conn):                                            # UC-10 AF2: no answer within 48 hours
    conn.execute("UPDATE bookings SET status='expired' WHERE status='requested' AND created_at < now() - interval '48 hours'")

def notify(conn, user_id, phone, text):
    conn.execute("INSERT INTO notifications (user_id, channel, content) VALUES (%s,'in_app',%s)", (user_id, text))
    conn.execute("INSERT INTO notifications (user_id, channel, content, status, sent_at) VALUES (%s,'sms',%s,'sent',now())", (user_id, text))
    send_sms(phone, text)

VIEW = """SELECT b.id, b.guide_id, b.tourist_id, b.start_date, b.end_date, b.group_size, b.estimated_cost, b.status,
          b.decline_reason, b.created_at, gu.name AS guide_name, tu.name AS tourist_name,
          (b.end_date - b.start_date + 1) AS days,
          EXISTS (SELECT 1 FROM reviews r WHERE r.booking_id=b.id) AS reviewed
          FROM bookings b JOIN users gu ON gu.id=b.guide_id JOIN users tu ON tu.id=b.tourist_id"""

@router.post("/bookings", status_code=201)
def create_booking(b: BookingIn, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    if b.start_date < conn.execute(f"SELECT {TODAY} AS d").fetchone()["d"]: fail(422, "Start date cannot be in the past")
    g = conn.execute("""SELECT g.price_per_day, u.phone, u.name FROM guide_profiles g JOIN users u ON u.id=g.user_id
                        WHERE g.user_id=%s AND g.verification_status='verified' AND u.status='active'""", (b.guide_id,)).fetchone()
    if not g: fail(404, "Guide not found")                       # BR-03: only verified guides are bookable
    ids = list(set(b.contact_ids))
    ok = conn.execute("SELECT count(*) AS n FROM trusted_contacts WHERE id = ANY(%s) AND tourist_id=%s AND consent_status <> 'opted_out'", (ids, user["id"])).fetchone()["n"]
    if ok != len(ids): fail(422, "Choose your own trusted contacts who have not opted out")
    days = (b.end_date - b.start_date).days + 1                 # both dates counted
    if conn.execute("SELECT 1 FROM bookings WHERE guide_id=%s AND status='accepted' AND daterange(start_date,end_date,'[]') && daterange(%s,%s,'[]')",
                    (b.guide_id, b.start_date, b.end_date)).fetchone():
        fail(409, "The guide is not available on those dates")
    if conn.execute("SELECT 1 FROM guide_availability WHERE guide_id=%s LIMIT 1", (b.guide_id,)).fetchone():
        n = conn.execute("SELECT count(*) AS n FROM guide_availability WHERE guide_id=%s AND available_on BETWEEN %s AND %s", (b.guide_id, b.start_date, b.end_date)).fetchone()["n"]
        if n != days: fail(409, "The guide is not available on those dates")
    row = conn.execute("INSERT INTO bookings (tourist_id,guide_id,start_date,end_date,group_size,estimated_cost) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                       (user["id"], b.guide_id, b.start_date, b.end_date, b.group_size, days * g["price_per_day"])).fetchone()
    for cid in ids: conn.execute("INSERT INTO booking_contacts (booking_id, contact_id) VALUES (%s,%s)", (row["id"], cid))
    notify(conn, b.guide_id, g["phone"], f"New booking request from {user['name']}: {b.start_date} to {b.end_date}, group of {b.group_size}.")
    return conn.execute(VIEW + " WHERE b.id=%s", (row["id"],)).fetchone()

@router.get("/bookings")
def my_bookings(user=Depends(current_user), conn=Depends(get_db)):
    expire_old(conn); conn.commit()
    col = {"tourist": "b.tourist_id", "guide": "b.guide_id"}.get(user["role"])
    if not col: fail(403, "No bookings for this role")
    return conn.execute(VIEW + f" WHERE {col}=%s ORDER BY b.created_at DESC", (user["id"],)).fetchall()

@router.post("/bookings/{booking_id}/respond")
def respond(booking_id: UUID, r: Respond, user=Depends(require_role("guide")), conn=Depends(get_db)):
    expire_old(conn); conn.commit()
    b = conn.execute("SELECT b.*, t.phone AS tphone FROM bookings b JOIN users t ON t.id=b.tourist_id WHERE b.id=%s AND b.guide_id=%s", (booking_id, user["id"])).fetchone()
    if not b: fail(404, "Booking not found")
    if b["status"] != "requested": fail(409, f"This request is already {b['status']}")
    new = "accepted" if r.decision == "accept" else "declined"
    try:
        conn.execute("UPDATE bookings SET status=%s, decline_reason=%s, responded_at=now() WHERE id=%s", (new, r.reason if new == "declined" else None, booking_id))
    except errors.ExclusionViolation:                            # BR-24
        conn.rollback(); fail(409, "You already accepted another booking on those dates")
    notify(conn, b["tourist_id"], b["tphone"], f"Your booking request was {new}.")
    return conn.execute(VIEW + " WHERE b.id=%s", (booking_id,)).fetchone()

@router.post("/bookings/{booking_id}/cancel")
def cancel(booking_id: UUID, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    b = conn.execute("""SELECT status, ((start_date::timestamp AT TIME ZONE 'Asia/Dhaka') - now() >= interval '24 hours') AS free,
                        guide_id FROM bookings WHERE id=%s AND tourist_id=%s""", (booking_id, user["id"])).fetchone()
    if not b: fail(404, "Booking not found")
    if b["status"] not in ("requested", "accepted"): fail(409, f"A {b['status']} booking cannot be cancelled")
    if not b["free"]: fail(409, "Free cancellation ends 24 hours before the start date")       # BR-08
    conn.execute("UPDATE bookings SET status='cancelled' WHERE id=%s", (booking_id,))
    g = conn.execute("SELECT phone FROM users WHERE id=%s", (b["guide_id"],)).fetchone()
    notify(conn, b["guide_id"], g["phone"], f"{user['name']} cancelled their booking.")
    return conn.execute(VIEW + " WHERE b.id=%s", (booking_id,)).fetchone()
