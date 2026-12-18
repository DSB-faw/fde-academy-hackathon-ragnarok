
"""New claims filed by customers (the claim form and the chat flow).

The claims database (data/database/lanesure_claims.db) is opened read-only everywhere, as the brief requires,
so new claims live in their own small SQLite file: app/new_claims.db by default, or NEW_CLAIMS_DB if set.
It is kept out of git. If the app's folder can't be written to (a read-only deploy), it falls back to /tmp.

Only a customer can file, and only on a policy of their own. Each claim gets a number in its own range,
CL-26-9xxxxxx, so it can never clash with a claim in the database (those run up to CL-26-0005576).
A new claim starts at status "intimated", the first step in the claims manual.
"""
import os
import re
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(HERE, "..", "data"))
CLAIMS_DB = os.path.join(DATA_DIR, "database", "lanesure_claims.db")

CAUSES = {"collision": "Accident or collision",
          "flood_body": "Flood or water damage to the body",
          "flood_engine": "Flood or water damage to the engine"}
MODES = {"cashless": "Cashless (LaneSure pays the network garage)",
         "reimbursement": "Reimbursement (you pay the garage, LaneSure pays you back)"}
REQUIRED = ["policy_no", "loss_date", "loss_city", "cause", "mode", "garage_id", "description"]
FIRST_NO = 9000001          # new claims are CL-26-9000001 upwards
IST = timezone(timedelta(hours=5, minutes=30))
_LOCK = threading.Lock()


def today():
    """Today's date in India. APP_TODAY=YYYY-MM-DD pins it, for tests and demos."""
    pinned = os.environ.get("APP_TODAY")
    return date.fromisoformat(pinned) if pinned else datetime.now(IST).date()


# ------------------------------------------------------------------------------------------ storage

def _store_path():
    path = os.environ.get("NEW_CLAIMS_DB") or os.path.join(HERE, "new_claims.db")
    folder = os.path.dirname(os.path.abspath(path))
    if os.access(folder, os.W_OK):
        return path
    return os.path.join("/tmp", "lanesure_new_claims.db")   # read-only deploy: keep claims for this instance only


def _store():
    con = sqlite3.connect(_store_path(), timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS new_claims (
        claim_no TEXT PRIMARY KEY, policy_no TEXT NOT NULL, customer_id TEXT NOT NULL,
        loss_date TEXT NOT NULL, intimation_date TEXT NOT NULL, cause TEXT NOT NULL, loss_city TEXT NOT NULL,
        garage_id TEXT NOT NULL, mode TEXT NOT NULL, description TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'intimated', notes TEXT, filed_at TEXT NOT NULL, channel TEXT NOT NULL)""")
    return con


def _claims_db():
    """The main claims database, read-only (mode=ro), used to check policies and garages."""
    con = sqlite3.connect(f"file:{os.path.abspath(CLAIMS_DB)}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args).fetchall()]


# --------------------------------------------------------------------------------------- reference

def policies_of(customer_id):
    """The customer's policies, newest first, with whether each is in force today."""
    con = _claims_db()
    try:
        rows = _rows(con, "SELECT policy_no, start_date, end_date, make, model, registration_no, addons, wording_version "
                          "FROM policies WHERE customer_id = ? ORDER BY start_date DESC", (customer_id,))
    finally:
        con.close()
    t = today().isoformat()
    for r in rows:
        r["in_force"] = r["start_date"] <= t <= r["end_date"]
    return rows


def garages(city=None):
    con = _claims_db()
    try:
        if city:
            return _rows(con, "SELECT garage_id, name, city, rating FROM garages WHERE lower(city) = lower(?) "
                              "ORDER BY rating DESC, name", (city.strip(),))
        return _rows(con, "SELECT garage_id, name, city, rating FROM garages ORDER BY city, rating DESC, name")
    finally:
        con.close()


def cities():
    con = _claims_db()
    try:
        return [r["city"] for r in _rows(con, "SELECT DISTINCT city FROM garages ORDER BY city")]
    finally:
        con.close()


def options(customer_id):
    """Everything the claim form needs to draw its choices."""
    return {"policies": policies_of(customer_id), "garages": garages(), "cities": cities(),
            "causes": [{"key": k, "label": v} for k, v in CAUSES.items()],
            "modes": [{"key": k, "label": v} for k, v in MODES.items()],
            "today": today().isoformat()}


# --------------------------------------------------------------------------------------- checking

def governing_wording(start_date):
    """Clause A2: the wording in force on the policy's start date governs the whole policy year."""
    if start_date >= "2026-12-15":
        return "v5"
    if start_date >= "2026-10-01":
        return "v4"
    return "v3"


def notes_for(policy, loss_date, filed_on):
    """Points the claims desk should see. These never stop a customer filing: the desk decides (SOP 3)."""
    notes = []
    days = (filed_on - loss_date).days
    w = governing_wording(policy["start_date"])
    limit_days, limit_text = (7, "7 days") if w == "v3" else (2, "48 hours")
    if days > limit_days:
        notes.append(f"Reported {days} days after the loss. Wording {w} asks for intimation within {limit_text}, "
                     "so the claims desk will review the delay. Late reporting is referred, not rejected automatically.")
    elif days == limit_days and w != "v3":
        notes.append(f"Reported {days} days after the loss: the desk will check this is within the 48 hours in wording {w}.")
    if (loss_date - date.fromisoformat(policy["start_date"])).days <= 30:
        notes.append("Loss within 30 days of the policy start, which the desk reviews before approval (SOP 7).")
    return notes


def check(customer_id, data):
    """Validate a new claim. Returns (clean_fields, policy, errors). errors maps a field to a message."""
    errors, clean = {}, {}
    for f in REQUIRED:
        v = str(data.get(f) or "").strip()
        if not v:
            errors[f] = "This is required."
        clean[f] = v
    clean["policy_no"] = clean["policy_no"].upper()
    clean["garage_id"] = clean["garage_id"].upper()
    clean["cause"] = clean["cause"].lower()
    clean["mode"] = clean["mode"].lower()

    policy = next((p for p in policies_of(customer_id) if p["policy_no"] == clean["policy_no"]), None)
    if clean["policy_no"] and not policy:
        errors["policy_no"] = "That policy isn't one of yours. You can file a claim only on your own policy."

    loss = None
    if clean["loss_date"]:
        try:
            loss = date.fromisoformat(clean["loss_date"])
        except ValueError:
            errors["loss_date"] = "Use a date like 2026-12-17."
    if loss:
        if loss > today():
            errors["loss_date"] = "The date of loss can't be in the future."
        elif policy and not (policy["start_date"] <= loss.isoformat() <= policy["end_date"]):
            errors["loss_date"] = (f"Policy {policy['policy_no']} covers {policy['start_date']} to {policy['end_date']}, "
                                   "so a loss on this date isn't covered by it.")

    if clean["cause"] and clean["cause"] not in CAUSES:
        errors["cause"] = "Choose collision, flood damage to the body, or flood damage to the engine."
    if clean["mode"] and clean["mode"] not in MODES:
        errors["mode"] = "Choose cashless or reimbursement."

    if clean["garage_id"]:
        g = next((g for g in garages() if g["garage_id"] == clean["garage_id"]), None)
        if not g:
            errors["garage_id"] = "That garage isn't in LaneSure's network list."
        else:
            clean["garage_name"] = g["name"]
    if clean["loss_city"] and clean["loss_city"].lower() not in {c.lower() for c in cities()}:
        errors["loss_city"] = "Choose one of the cities where LaneSure has network garages."
    else:
        clean["loss_city"] = next((c for c in cities() if c.lower() == clean["loss_city"].lower()), clean["loss_city"])

    if clean["description"] and len(clean["description"]) < 15:
        errors["description"] = "Please describe what happened in a sentence or two."
    clean["description"] = clean["description"][:2000]
    return clean, policy, errors


# ------------------------------------------------------------------------------------------ filing

def file(customer_id, data, channel="form"):
    """Check and save a new claim. Returns {"claim": {...}} or {"errors": {...}}."""
    clean, policy, errors = check(customer_id, data)
    if errors:
        return {"errors": errors}
    filed_on = today()
    notes = notes_for(policy, date.fromisoformat(clean["loss_date"]), filed_on)
    with _LOCK:
        con = _store()
        try:
            last = con.execute("SELECT MAX(CAST(substr(claim_no, 7) AS INTEGER)) FROM new_claims").fetchone()[0]
            claim_no = f"CL-26-{max(FIRST_NO, (last or 0) + 1):07d}"
            con.execute("INSERT INTO new_claims (claim_no, policy_no, customer_id, loss_date, intimation_date, cause, "
                        "loss_city, garage_id, mode, description, status, notes, filed_at, channel) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?, 'intimated', ?, ?, ?)",
                        (claim_no, clean["policy_no"], customer_id, clean["loss_date"], filed_on.isoformat(),
                         clean["cause"], clean["loss_city"], clean["garage_id"], clean["mode"], clean["description"],
                         "\n".join(notes), datetime.now(IST).isoformat(timespec="seconds"), channel))
            con.commit()
        finally:
            con.close()
    return {"claim": get(claim_no)}


def _shape(r):
    if not r:
        return None
    r = dict(r)
    r["notes"] = [n for n in (r.get("notes") or "").split("\n") if n]
    r["cause_label"] = CAUSES.get(r["cause"], r["cause"])
    return r


def get(claim_no):
    con = _store()
    try:
        return _shape(con.execute("SELECT * FROM new_claims WHERE claim_no = ?", (claim_no.upper(),)).fetchone())
    finally:
        con.close()


def mine(customer_id):
    con = _store()
    try:
        return [_shape(r) for r in con.execute("SELECT * FROM new_claims WHERE customer_id = ? ORDER BY filed_at DESC",
                                               (customer_id,)).fetchall()]
    finally:
        con.close()


def all_new(limit=200):
    """For the staff dashboard: newest first, with the garage name."""
    con = _store()
    try:
        rows = [_shape(r) for r in con.execute("SELECT * FROM new_claims ORDER BY filed_at DESC LIMIT ?", (limit,)).fetchall()]
    finally:
        con.close()
    names = {g["garage_id"]: g["name"] for g in garages()}
    for r in rows:
        r["garage_name"] = names.get(r["garage_id"], r["garage_id"])
    return rows


def status_text(c, to_customer=True):
    """One reply about a filed claim, used by the chat."""
    who = "You filed it" if to_customer else f"Customer {c['customer_id']} filed it in the app"
    text = (f"Claim {c['claim_no']} is at status intimated. {who} on {c['intimation_date']} for a loss on "
            f"{c['loss_date']} in {c['loss_city']} ({c['cause_label'].lower()}), on policy {c['policy_no']}, "
            f"{c['mode']} at garage {c['garage_id']}. The next step is a survey of the damage; the claims desk "
            "will contact " + ("you" if to_customer else "the customer") + " to arrange it.")
    if c["notes"]:
        text += " The desk will also look at: " + " ".join(c["notes"])
    return text


# --------------------------------------------------------------------------- reading chat answers

MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun",
                                          "jul", "aug", "sep", "oct", "nov", "dec"])}


def parse_date(text):
    """Read a date from a chat reply: today, yesterday, 2026-12-17, 17/12/2026, 17 Dec, Dec 17 2026."""
    t = text.strip().lower()
    if re.search(r"\btoday\b", t):
        return today()
    if re.search(r"\byesterday\b", t):
        return today() - timedelta(days=1)
    m = re.search(r"(\d{1,2})\s+days?\s+ago", t)
    if m:
        return today() - timedelta(days=int(m.group(1)))
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", t)
        if m:                                           # Indian order: day/month/year
            y = int(m.group(3))
            return date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
        m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*\.?(?:,?\s+(\d{4}))?", t) or \
            re.search(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", t)
        if m:
            a, b, y = m.groups()
            day, mon = (a, b) if a.isdigit() else (b, a)
            if mon[:3] in MONTHS:
                year = int(y) if y else today().year
                d = date(year, MONTHS[mon[:3]], int(day))
                return d if y or d <= today() else date(year - 1, d.month, d.day)
    except ValueError:
        return None
    return None
