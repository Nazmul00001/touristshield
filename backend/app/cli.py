"""Small helper commands for setting up and testing.
  python -m app.cli create-admin "Site Admin" 01700000009 Passw0rd1
  python -m app.cli set-password 01700000001 Passw0rd1      (the sample guides have no password until you set one)"""
import os, re, sys
import bcrypt, psycopg

def main(a: list[str]) -> int:
    if len(a) < 2 or a[1] not in ("create-admin", "set-password"):
        print(__doc__); return 1
    phone, pw = (a[3], a[4]) if a[1] == "create-admin" and len(a) == 5 else (a[2], a[3]) if a[1] == "set-password" and len(a) == 4 else (None, None)
    if not phone: print(__doc__); return 1
    if not re.match(r"^01[3-9][0-9]{8}$", phone): print("Phone must be a Bangladesh mobile number such as 01700000009"); return 1
    if len(pw) < 8 or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw): print("Password needs 8+ characters with a letter and a digit"); return 1
    h = bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if a[1] == "create-admin":
            c.execute("INSERT INTO users (name, phone, role, password_hash, phone_verified) VALUES (%s,%s,'admin',%s,true)", (a[2], phone, h)); print("Admin created:", phone)
        else:
            n = c.execute("UPDATE users SET password_hash=%s, failed_logins=0, locked_until=NULL WHERE phone=%s", (h, phone)).rowcount
            print("Password set" if n else "No user with that phone number")
    return 0

if __name__ == "__main__": sys.exit(main(sys.argv))
