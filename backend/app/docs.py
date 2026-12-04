"""Private, encrypted storage for identity documents (SRS NFR-SEC6). Files are never served from a public path."""
import os, pathlib, uuid
from cryptography.fernet import Fernet

MAX_BYTES = 5 * 1024 * 1024
def _fernet(): return Fernet(os.environ["DOC_ENCRYPTION_KEY"].encode())
def _dir():
    p = pathlib.Path(os.getenv("DOC_STORAGE_DIR", "private_docs")); p.mkdir(parents=True, exist_ok=True); return p

def sniff(data: bytes) -> str | None:
    """Decide the type from the file's own bytes, never from its name or the browser's claim."""
    if data[:3] == b"\xff\xd8\xff": return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n": return "image/png"
    return None

def save(data: bytes) -> str:
    ref = uuid.uuid4().hex + ".enc"
    (_dir() / ref).write_bytes(_fernet().encrypt(data)); return ref

def load(ref: str) -> bytes: return _fernet().decrypt((_dir() / pathlib.Path(ref).name).read_bytes())

def remove(ref: str) -> None:
    try: (_dir() / pathlib.Path(ref).name).unlink()
    except FileNotFoundError: pass
