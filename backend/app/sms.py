"""SMS adapter. Swap the backend without touching the rest of the code (SRS: Interoperability).
SMS_BACKEND=console prints messages (development). A real gateway is still TBD-1 in the SRS.
capture/fail exist for the automated tests."""
import os

OUTBOX: list[tuple[str, str]] = []

def send_sms(phone: str, text: str) -> None:
    backend = os.getenv("SMS_BACKEND", "console")
    if backend == "console":
        print(f"[SMS to {phone}] {text}")
    elif backend == "capture":
        OUTBOX.append((phone, text))
    elif backend == "fail":
        raise RuntimeError("SMS gateway unreachable")
    else:
        raise NotImplementedError("Add your SMS gateway here (HTTPS + JSON, API key from the environment).")
