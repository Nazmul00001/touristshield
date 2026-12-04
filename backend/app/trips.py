from datetime import datetime
from uuid import UUID
from fastapi import APIRouter, Depends
from psycopg import errors
from pydantic import BaseModel, Field
from .deps import fail, get_db, require_role
from .notify import alert_admins, clock, first, queue, deliver, tell_contacts, track_url

router = APIRouter()
TODAY = "(now() AT TIME ZONE 'Asia/Dhaka')::date"

class StartIn(BaseModel):
    booking_id: UUID
    share_location: bool = True
    check_in_hours: int = Field(default=3, ge=1, le=12)          # BR-12

class Point(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0)

class SosIn(BaseModel):
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

class ResolveIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)

def my_active_trip(conn, trip_id, user_id):
    t = conn.execute("""SELECT t.* FROM trips t JOIN bookings b ON b.id=t.booking_id
                        WHERE t.id=%s AND b.tourist_id=%s""", (trip_id, user_id)).fetchone()
    if not t: fail(404, "Trip not found")
    if t["status"] != "active": fail(409, "This trip has ended")
    return t

def schedule_next(conn, trip_id, hours):
    conn.execute("""INSERT INTO check_ins (trip_id, due_at, grace_expires_at)
        VALUES (%s, now() + make_interval(hours => %s), now() + make_interval(hours => %s) + interval '15 minutes')""", (trip_id, hours, hours))

def trip_view(conn, t):
    last = conn.execute("SELECT max(confirmed_at) AS c FROM check_ins WHERE trip_id=%s", (t["id"],)).fetchone()["c"]
    nxt = conn.execute("SELECT due_at, status FROM check_ins WHERE trip_id=%s AND status IN ('pending','missed') ORDER BY due_at DESC LIMIT 1", (t["id"],)).fetchone()
    sos = conn.execute("SELECT id, status, triggered_at FROM sos_events WHERE trip_id=%s", (t["id"],)).fetchone()
    return {"id": t["id"], "booking_id": t["booking_id"], "status": t["status"], "started_at": t["started_at"], "check_in_hours": t["check_in_hours"],
            "share_location": t["share_location"], "tracking_url": track_url(t["tracking_token"]),
            "last_check_in_at": last or t["started_at"], "next_check_in": nxt, "sos": sos}

@router.post("/trips", status_code=201)
def start_trip(b: StartIn, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    bk = conn.execute(f"""SELECT status, start_date, end_date, ({TODAY} BETWEEN start_date AND end_date) AS in_window
                         FROM bookings WHERE id=%s AND tourist_id=%s""", (b.booking_id, user["id"])).fetchone()
    if not bk: fail(404, "Booking not found")
    if bk["status"] != "accepted": fail(409, "The guide has not accepted this booking")
    if not bk["in_window"]: fail(409, f"You can start this trip from {bk['start_date']} until {bk['end_date']}")
    n = conn.execute("""SELECT count(*) AS n FROM booking_contacts bc JOIN trusted_contacts c ON c.id=bc.contact_id
                        WHERE bc.booking_id=%s AND c.consent_status <> 'opted_out'""", (b.booking_id,)).fetchone()["n"]
    if n == 0: fail(409, "Add at least one trusted contact before starting a trip")
    try:
        t = conn.execute("INSERT INTO trips (booking_id, share_location, check_in_hours) VALUES (%s,%s,%s) RETURNING *",
                         (b.booking_id, b.share_location, b.check_in_hours)).fetchone()
    except errors.UniqueViolation:
        conn.rollback(); fail(409, "This booking already has a trip")
    if b.share_location: conn.execute("INSERT INTO consents (user_id, kind) VALUES (%s,'location')", (user["id"],))       # NFR-SEC11
    schedule_next(conn, t["id"], b.check_in_hours)
    from .notify import track_url as tu
    tell_contacts(conn, t["id"], f"{first(user['name'])} started a trip. You can follow it here: {tu(t['tracking_token'])}", "trip_start")
    return trip_view(conn, t)

@router.get("/trips/current")
def current_trip(user=Depends(require_role("tourist")), conn=Depends(get_db)):
    t = conn.execute("""SELECT t.* FROM trips t JOIN bookings b ON b.id=t.booking_id
                        WHERE b.tourist_id=%s AND t.status='active' ORDER BY t.started_at DESC LIMIT 1""", (user["id"],)).fetchone()
    return trip_view(conn, t) if t else None

@router.post("/trips/{trip_id}/location", status_code=204)
def post_location(trip_id: UUID, p: Point, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    t = my_active_trip(conn, trip_id, user["id"])
    if not t["share_location"]: fail(409, "Location sharing is off for this trip")                       # BR-11
    conn.execute("INSERT INTO location_points (trip_id, latitude, longitude, accuracy_m) VALUES (%s,%s,%s,%s)", (trip_id, p.latitude, p.longitude, p.accuracy_m))

@router.post("/trips/{trip_id}/check-in")
def check_in(trip_id: UUID, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    t = my_active_trip(conn, trip_id, user["id"])
    ci = conn.execute("SELECT id, status FROM check_ins WHERE trip_id=%s AND status IN ('pending','missed') ORDER BY due_at DESC LIMIT 1 FOR UPDATE", (trip_id,)).fetchone()
    late = bool(ci and ci["status"] == "missed")
    if ci: conn.execute("UPDATE check_ins SET status=%s, confirmed_at=now() WHERE id=%s", ("confirmed_late" if late else "confirmed", ci["id"]))
    conn.execute("DELETE FROM check_ins WHERE trip_id=%s AND status='pending'", (trip_id,))            # restart the schedule from now
    schedule_next(conn, trip_id, t["check_in_hours"])
    if late: tell_contacts(conn, trip_id, f"{first(user['name'])} has checked in and is safe.", "safe")
    return trip_view(conn, t)

@router.post("/trips/{trip_id}/end")
def end_trip(trip_id: UUID, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    t = my_active_trip(conn, trip_id, user["id"])
    conn.execute("UPDATE trips SET status='completed', ended_at=now() WHERE id=%s", (trip_id,))
    conn.execute("UPDATE bookings SET status='completed' WHERE id=%s", (t["booking_id"],))
    tell_contacts(conn, trip_id, f"{first(user['name'])}'s trip has ended. Location sharing has stopped.", "trip_end")
    return trip_view(conn, conn.execute("SELECT * FROM trips WHERE id=%s", (trip_id,)).fetchone())

@router.post("/trips/{trip_id}/revoke-link", status_code=204)
def revoke_link(trip_id: UUID, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    my_active_trip(conn, trip_id, user["id"])
    conn.execute("UPDATE trips SET tracking_revoked_at=now() WHERE id=%s", (trip_id,))                  # NFR-SEC7

# ---------------- SOS ----------------
@router.post("/trips/{trip_id}/sos", status_code=201)
def trigger_sos(trip_id: UUID, b: SosIn, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    t = my_active_trip(conn, trip_id, user["id"])
    lat, lng = b.latitude, b.longitude
    if lat is None or lng is None:
        p = conn.execute("SELECT latitude, longitude FROM location_points WHERE trip_id=%s ORDER BY recorded_at DESC LIMIT 1", (trip_id,)).fetchone()
        lat, lng = (p["latitude"], p["longitude"]) if p else (None, None)
    try:
        s = conn.execute("INSERT INTO sos_events (trip_id, last_latitude, last_longitude) VALUES (%s,%s,%s) RETURNING *", (trip_id, lat, lng)).fetchone()
    except errors.UniqueViolation:                                    # at most one SOS per trip: repeat presses return the existing one
        conn.rollback()
        s = conn.execute("SELECT * FROM sos_events WHERE trip_id=%s", (trip_id,)).fetchone()
        return {"sos": s, "already_sent": True, "contacts": []}
    where = f" Last seen {float(lat):.4f},{float(lng):.4f}." if lat is not None else ""
    text = f"SOS from {first(user['name'])} at {clock(s['triggered_at'])}.{where} Track: {track_url(t['tracking_token'])}"
    contacts = tell_contacts(conn, trip_id, text, "sos")
    alert_admins(conn, f"SOS: {user['name']} pressed SOS at {clock(s['triggered_at'])}", trip_id)
    conn.execute("UPDATE sos_events SET status='notified' WHERE id=%s", (s["id"],))
    return {"sos": {**s, "status": "notified"}, "already_sent": False, "contacts": contacts}

@router.post("/sos/{sos_id}/resolve")
def resolve_sos(sos_id: UUID, b: ResolveIn, user=Depends(require_role("tourist", "admin")), conn=Depends(get_db)):
    s = conn.execute("""SELECT s.*, bk.tourist_id, tu.name AS tname FROM sos_events s JOIN trips t ON t.id=s.trip_id
        JOIN bookings bk ON bk.id=t.booking_id JOIN users tu ON tu.id=bk.tourist_id WHERE s.id=%s""", (sos_id,)).fetchone()
    if not s or (user["role"] == "tourist" and s["tourist_id"] != user["id"]): fail(404, "SOS event not found")
    if s["status"] == "resolved": fail(409, "This SOS event is already resolved")
    conn.execute("UPDATE sos_events SET status='resolved', resolved_by=%s, resolved_at=now(), resolution_note=%s WHERE id=%s", (user["id"], b.note, sos_id))
    if user["role"] == "admin":
        conn.execute("INSERT INTO audit_logs (actor_id, action, target_type, target_id) VALUES (%s,'resolve_sos','sos_event',%s)", (user["id"], str(sos_id)))
    tell_contacts(conn, s["trip_id"], f"{first(s['tname'])}'s SOS alert was marked resolved.", "sos_resolved")
    return {"status": "resolved"}

@router.get("/admin/sos")
def admin_sos(user=Depends(require_role("admin")), conn=Depends(get_db)):
    rows = conn.execute("""SELECT s.id, s.status, s.triggered_at, s.last_latitude, s.last_longitude, tu.name AS traveler, gu.name AS guide, s.trip_id
        FROM sos_events s JOIN trips t ON t.id=s.trip_id JOIN bookings b ON b.id=t.booking_id
        JOIN users tu ON tu.id=b.tourist_id JOIN users gu ON gu.id=b.guide_id
        WHERE s.status <> 'resolved' ORDER BY s.triggered_at DESC""").fetchall()
    for r in rows:
        r["deliveries"] = conn.execute("""SELECT c.name, n.status, n.attempts FROM notifications n JOIN trusted_contacts c ON c.id=n.contact_id
            WHERE n.trip_id=%s AND n.kind='sos' ORDER BY c.name""", (r["trip_id"],)).fetchall()
    return rows

# ---------------- public tracking link (no login) ----------------
@router.get("/track/{token}")
def track(token: str, conn=Depends(get_db)):
    t = conn.execute("""SELECT t.id, t.started_at, t.share_location, split_part(u.name,' ',1) AS traveler FROM trips t
        JOIN bookings b ON b.id=t.booking_id JOIN users u ON u.id=b.tourist_id
        WHERE t.tracking_token=%s AND t.status='active' AND t.tracking_revoked_at IS NULL""", (token,)).fetchone()
    if not t: fail(404, "This tracking link is not active")                                          # BR-13
    loc = conn.execute("SELECT latitude, longitude, recorded_at FROM location_points WHERE trip_id=%s ORDER BY recorded_at DESC LIMIT 1", (t["id"],)).fetchone() if t["share_location"] else None
    last = conn.execute("SELECT max(confirmed_at) AS c FROM check_ins WHERE trip_id=%s", (t["id"],)).fetchone()["c"]
    sos = conn.execute("SELECT 1 FROM sos_events WHERE trip_id=%s AND status <> 'resolved'", (t["id"],)).fetchone()
    return {"traveler": t["traveler"], "started_at": t["started_at"], "last_check_in_at": last or t["started_at"],
            "location": loc, "location_shared": t["share_location"], "sos_active": bool(sos)}
