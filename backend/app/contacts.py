import re
from uuid import UUID
from fastapi import APIRouter, Depends
from psycopg import errors
from pydantic import BaseModel, Field, field_validator
from .deps import fail, get_db, require_role
from .sms import send_sms

router = APIRouter()
RELATIONS = ("sister", "brother", "parent", "spouse", "friend", "other")

class ContactIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    phone: str
    relation: str
    @field_validator("phone")
    @classmethod
    def _p(cls, v):
        v = re.sub(r"^(\+?88)(?=01)", "", re.sub(r"[\s-]", "", v))
        if not re.match(r"^01[3-9][0-9]{8}$", v): raise ValueError("Enter a valid Bangladesh mobile number")
        return v
    @field_validator("relation")
    @classmethod
    def _r(cls, v):
        if v.lower() not in RELATIONS: raise ValueError("Relation must be one of: " + ", ".join(RELATIONS))
        return v.lower()

@router.get("/contacts")
def list_contacts(user=Depends(require_role("tourist")), conn=Depends(get_db)):
    return conn.execute("SELECT id, name, phone, relation, consent_status FROM trusted_contacts WHERE tourist_id=%s ORDER BY created_at", (user["id"],)).fetchall()

@router.post("/contacts", status_code=201)
def add_contact(b: ContactIn, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    try:
        c = conn.execute("INSERT INTO trusted_contacts (tourist_id,name,phone,relation) VALUES (%s,%s,%s,%s) RETURNING id,name,phone,relation,consent_status",
                         (user["id"], b.name, b.phone, b.relation)).fetchone()
    except errors.UniqueViolation:
        conn.rollback(); fail(409, "You already added this phone number")
    except errors.RaiseException:
        conn.rollback(); fail(409, "You can have at most 5 trusted contacts. Remove one first.")      # BR-09
    msg = f"{user['name']} added you as a trusted contact on TouristShield. You will only get messages during their trips. Reply STOP to opt out."
    conn.execute("INSERT INTO notifications (contact_id, channel, content) VALUES (%s,'sms',%s)", (c["id"], msg))
    send_sms(b.phone, msg)
    return c

@router.delete("/contacts/{contact_id}", status_code=204)
def delete_contact(contact_id: UUID, user=Depends(require_role("tourist")), conn=Depends(get_db)):
    own = conn.execute("SELECT 1 FROM trusted_contacts WHERE id=%s AND tourist_id=%s", (contact_id, user["id"])).fetchone()
    if not own: fail(404, "Contact not found")
    active = conn.execute("""SELECT 1 FROM booking_contacts bc JOIN bookings b ON b.id=bc.booking_id
                             WHERE bc.contact_id=%s AND b.status IN ('requested','accepted')""", (contact_id,)).fetchone()
    if active: fail(409, "This contact is linked to an active booking")
    conn.execute("DELETE FROM booking_contacts WHERE contact_id=%s", (contact_id,))
    conn.execute("DELETE FROM notifications WHERE contact_id=%s", (contact_id,))
    conn.execute("DELETE FROM trusted_contacts WHERE id=%s", (contact_id,))
