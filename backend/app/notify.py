import os
from zoneinfo import ZoneInfo
from .sms import send_sms

def track_url(token: str) -> str:
    return os.getenv("PUBLIC_BASE_URL", "http://localhost:5500").rstrip("/") + "/track.html?t=" + token

def clock(ts) -> str:
    return ts.astimezone(ZoneInfo("Asia/Dhaka")).strftime("%I:%M %p").lstrip("0")

def first(name: str) -> str: return name.split()[0]

def queue(conn, text, *, contact_id=None, user_id=None, trip_id=None, kind=None, channel="sms"):
    return conn.execute("INSERT INTO notifications (contact_id,user_id,channel,content,trip_id,kind) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                        (contact_id, user_id, channel, text, trip_id, kind)).fetchone()["id"]

def alert_admins(conn, text, trip_id=None):
    for a in conn.execute("SELECT id FROM users WHERE role='admin' AND status='active'").fetchall():
        conn.execute("INSERT INTO notifications (user_id,channel,content,status,sent_at,trip_id,kind) VALUES (%s,'in_app',%s,'sent',now(),%s,'admin_alert')", (a["id"], text, trip_id))

def deliver(conn, nid) -> bool:
    """Send one queued SMS. Retries up to 3 times, then marks it failed and tells the administrators (UC-06 AF3)."""
    n = conn.execute("""SELECT n.*, COALESCE(c.phone,u.phone) AS phone FROM notifications n
        LEFT JOIN trusted_contacts c ON c.id=n.contact_id LEFT JOIN users u ON u.id=n.user_id WHERE n.id=%s""", (nid,)).fetchone()
    for i in range(n["attempts"], 3):
        try:
            send_sms(n["phone"], n["content"])
            conn.execute("UPDATE notifications SET status='sent', attempts=%s, sent_at=now() WHERE id=%s", (i + 1, nid))
            return True
        except Exception:
            conn.execute("UPDATE notifications SET attempts=%s WHERE id=%s", (i + 1, nid))
    conn.execute("UPDATE notifications SET status='failed' WHERE id=%s", (nid,))
    alert_admins(conn, f"SMS ({n['kind']}) to ...{n['phone'][-4:]} failed after 3 tries", n["trip_id"])
    return False

def trip_contacts(conn, trip_id):
    return conn.execute("""SELECT c.id, c.name, c.phone FROM trips t JOIN booking_contacts bc ON bc.booking_id=t.booking_id
        JOIN trusted_contacts c ON c.id=bc.contact_id WHERE t.id=%s AND c.consent_status <> 'opted_out'""", (trip_id,)).fetchall()

def tell_contacts(conn, trip_id, text, kind):
    """Queue and send one SMS per trusted contact. Returns [(name, delivered)]."""
    out = []
    for c in trip_contacts(conn, trip_id):
        nid = queue(conn, text, contact_id=c["id"], trip_id=trip_id, kind=kind)
        out.append({"name": c["name"], "delivered": deliver(conn, nid)})
    return out

def tell_user(conn, user_id, text, kind):
    """In-app message plus SMS to one user (guide, tourist or reporter)."""
    conn.execute("INSERT INTO notifications (user_id,channel,content,status,sent_at,kind) VALUES (%s,'in_app',%s,'sent',now(),%s)", (user_id, text, kind))
    deliver(conn, queue(conn, text, user_id=user_id, kind=kind))
