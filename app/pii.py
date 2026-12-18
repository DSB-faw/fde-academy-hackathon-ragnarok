"""Personal data never goes to an AI model.

Every text prompt passes through scrub() in llm.complete before it leaves the app:
- Aadhaar numbers become "XXXX XXXX 1234", PAN numbers "PAN ••••1234X", phone numbers "•••• 1234",
  email addresses "••••@••••", bank account and IFSC numbers "••••1234", vehicle registration numbers
  "[VEHICLE_n]".
- Customer names (from the customers table) become "[PERSON_n]", also "Mr/Mrs/Ms <surname>".
The model's reply is passed through restore(), which puts the names and vehicle numbers back in code, on the
server, so answers still read naturally. Masked numbers stay masked.
"""
import re
import threading

_lock = threading.Lock()
_names = None          # compiled regex of customer full names, longest first
_surnames = None       # "Mr Chatterjee" and similar

AADHAAR = re.compile(r"(?<!\d)(\d{4})[ -]?(\d{4})[ -]?(\d{4})(?!\d)")
PAN = re.compile(r"\b[A-Z]{5}(\d{4})([A-Z])\b")
PHONE = re.compile(r"(?<![\d•])(?:\+?91[\s-]?\d{5}[\s-]?\d{5}|\d{5}[\s-]\d{5}|[6-9]\d{9}|0\d{10})(?![\d])")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
ACCOUNT = re.compile(r"(?i)\b((?:bank\s+)?(?:a/?c|account)(?:\s+(?:number|no\.?))?\s*[:#=]?\s*)(\d[\d -]{7,}\d)")
IFSC = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
VEHICLE = re.compile(r"\b[A-Z]{2}[ -]?\d{1,2}[ -]?[A-Z]{1,3}[ -]?\d{4}\b")


def register_names(full_names):
    """Customer names to keep from the model. Called once with the customers table."""
    global _names, _surnames
    names = sorted({n.strip() for n in full_names if n and len(n.strip()) > 3}, key=len, reverse=True)
    surnames = sorted({n.split()[-1] for n in names if len(n.split()) > 1 and len(n.split()[-1]) > 2}, key=len, reverse=True)
    with _lock:
        _names = re.compile(r"\b(" + "|".join(map(re.escape, names)) + r")\b", re.I) if names else None
        _surnames = re.compile(r"\b((?:Mr|Mrs|Ms|Miss|Shri|Smt|Dr)\.?\s+)(" + "|".join(map(re.escape, surnames)) + r")\b",
                               re.I) if surnames else None


def scrub(text, table):
    """Mask personal data in text. table maps placeholders back to their values for restore()."""
    if not text:
        return text

    def token(kind, value):
        for k, v in table.items():
            if v.lower() == value.lower() and k.startswith(f"[{kind}_"):
                return k
        k = f"[{kind}_{sum(1 for x in table if x.startswith(f'[{kind}_')) + 1}]"
        table[k] = value
        return k

    t = text
    t = EMAIL.sub("••••@••••", t)
    t = PAN.sub(lambda m: f"••••{m.group(1)}{m.group(2)}", t)
    t = ACCOUNT.sub(lambda m: m.group(1) + "••••" + re.sub(r"\D", "", m.group(2))[-4:], t)
    t = IFSC.sub("IFSC ••••", t)
    t = AADHAAR.sub(lambda m: "XXXX XXXX " + m.group(3), t)
    t = PHONE.sub(lambda m: "•••• " + re.sub(r"\D", "", m.group(0))[-4:], t)
    t = VEHICLE.sub(lambda m: token("VEHICLE", m.group(0)), t)
    with _lock:
        names, surnames = _names, _surnames
    if names:
        t = names.sub(lambda m: token("PERSON", m.group(0)), t)
    if surnames:
        t = surnames.sub(lambda m: m.group(1) + token("PERSON", m.group(2)), t)
    return t


def restore(text, table):
    if not text or not table:
        return text
    for k, v in table.items():
        text = text.replace(k, v)
    return text


def leaks(text):
    """What personal data is still in text (used by tests): full Aadhaar, phone, email, PAN, customer names."""
    found = []
    if AADHAAR.search(text):
        found.append("aadhaar")
    if PHONE.search(text):
        found.append("phone")
    if EMAIL.search(text):
        found.append("email")
    if PAN.search(text):
        found.append("pan")
    with _lock:
        if _names and _names.search(text):
            found.append("name")
    return found
