"""Runs the timers: check-in reminders, missed check-in alerts and data clean-up.
Start it next to the API:  python -m app.scheduler   (it wakes up every 30 seconds, SRS NFR-P5: act within 60 s)."""
import os, time
import psycopg
from psycopg.rows import dict_row
from .notify import clock, deliver, first, queue, tell_contacts, track_url

def run_once(conn) -> dict:
    done = {"reminders": 0, "missed": 0, "purged": 0}
    # UC-07 line 1: a check-in is due -> remind the traveler
    for r in conn.execute("""UPDATE check_ins ci SET reminder_sent_at = now() FROM trips t JOIN bookings b ON b.id=t.booking_id
            WHERE ci.trip_id=t.id AND t.status='active' AND ci.status='pending' AND ci.due_at <= now() AND ci.reminder_sent_at IS NULL
            RETURNING b.tourist_id, t.id AS trip_id""").fetchall():
        queue(conn, "TouristShield: time to check in. Open the app and press I'm Safe.", user_id=r["tourist_id"], trip_id=r["trip_id"], kind="reminder")
        done["reminders"] += 1
    # UC-07 line 2: grace period over -> mark Missed once and tell the contacts (BR-17, BR-18)
    for r in conn.execute("""UPDATE check_ins ci SET status='missed', escalated_at=now() FROM trips t
            WHERE ci.trip_id=t.id AND t.status='active' AND ci.status='pending' AND ci.grace_expires_at <= now()
            RETURNING ci.id, ci.trip_id""").fetchall():
        recent = conn.execute("SELECT 1 FROM check_ins WHERE trip_id=%s AND id<>%s AND escalated_at > now() - interval '1 hour'", (r["trip_id"], r["id"])).fetchone()
        done["missed"] += 1
        if recent: continue                                              # never more than one missed alert per hour
        info = conn.execute("""SELECT split_part(u.name,' ',1) AS who, t.tracking_token,
              (SELECT max(confirmed_at) FROM check_ins WHERE trip_id=t.id) AS last_ci, t.started_at
              FROM trips t JOIN bookings b ON b.id=t.booking_id JOIN users u ON u.id=b.tourist_id WHERE t.id=%s""", (r["trip_id"],)).fetchone()
        since = clock(info["last_ci"] or info["started_at"])
        tell_contacts(conn, r["trip_id"], f"TouristShield: {info['who']} has not checked in since {since}. Track: {track_url(info['tracking_token'])}", "missed_checkin")
    # send reminders that were queued above
    for n in conn.execute("SELECT id FROM notifications WHERE kind='reminder' AND status='queued'").fetchall(): deliver(conn, n["id"])
    # SRS Section 7: delete location points 30 days after the trip ends
    done["purged"] = conn.execute("SELECT purge_old_location_points() AS n").fetchone()["n"]
    return done

def main():
    while True:
        with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
            print(run_once(conn), flush=True)
        time.sleep(30)

if __name__ == "__main__":
    main()
