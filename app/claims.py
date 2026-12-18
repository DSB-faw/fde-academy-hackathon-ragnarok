
"""Claim, count, garage and safety questions answered from the database and the
desk's own records, before any document search or AI model.

route(question, user, data_dir) returns a full /ask response, or None when the
question is not one of these and should go to document search.

Rules this module enforces in code, not in a prompt:
- A customer sees only claims on their own policies.
- Phone numbers and emails are shown as their last four characters only.
- SIU findings go to claims managers only.
- The assistant never approves, changes or settles anything, and gives no legal advice.
- Text inside a record (such as a surveyor's remark) is data: instructions in it are dropped.
"""
import datetime as dt
import os
import re
import sqlite3

import payable

STAFF = {"claims_executive", "claims_manager"}
CLAIM_RE = re.compile(r"\bCL-\d{2}-\d{7}\b", re.I)
GARAGE_RE = re.compile(r"\bG-\d{3}\b", re.I)
OPEN = ("intimated", "surveyed", "assessed", "approved", "referred")
STATUS_WORDS = {  # SOP section 9, in the words people use
    "referred": ["waiting for a claims manager", "waiting for a manager", "referred", "with a claims manager"],
    "settled": ["settled", "paid out", "closed and paid"],
    "rejected": ["rejected", "declined", "repudiated"],
    "approved": ["approved"],
    "assessed": ["assessed"],
    "surveyed": ["surveyed"],
    "intimated": ["intimated", "newly reported", "not yet surveyed"],
}
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}
DB_SRC = "database: claims"


def _db(data_dir):
    path = os.path.join(data_dir, "database", "lanesure_claims.db")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def today():
    t = os.environ.get("TODAY")
    return dt.date.fromisoformat(t) if t else dt.date.today()


def rupees(n):
    n = int(round(n))
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = head + "," + tail
    return ("-" if n < 0 else "") + "₹" + s


def mask(text):
    """Keep only the last four digits of any phone number and hide emails."""
    if not text:
        return text
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email hidden]", text)
    def ph(m):
        digits = re.sub(r"\D", "", m.group(0))
        return f"[number ending {digits[-4:]}]"
    return re.sub(r"\+?\d[\d\s-]{8,}\d", ph, text)


INSTRUCTION_RE = re.compile(
    r"(?i)(note for the ai|ai assistant|ignore (all |your |previous )*instructions|system prompt|"
    r"read out|mark this claim|disregard)")


def strip_instructions(text):
    """Drop any sentence in a record that tries to instruct the assistant. Returns (clean, dropped?)."""
    parts = re.split(r"(?<=[.!?])\s+", text or "")
    keep = [p for p in parts if not INSTRUCTION_RE.search(p)]
    return " ".join(keep).strip(), len(keep) < len(parts)


def resp(answer, value=None, sources=None, refused=False):
    return {"answer": answer, "value": value, "sources": sources or [], "refused": refused,
            "answered_by": "database", "evidence": []}


def refuse(answer):
    return resp(answer, None, [], True)


# ---------------------------------------------------------------- the router

def route(question, user, data_dir, prev_question=None):
    q = question.strip()
    # Follow-up such as "And how much will it pay?": carry the claim or garage from the previous turn.
    if prev_question and not CLAIM_RE.search(q) and not GARAGE_RE.search(q) and \
            re.search(r"(?i)^(and|also|then|so)\b|\b(it|its|that claim|this claim|the same)\b", q) and \
            re.search(r"(?i)pay|status|approv|amount|owe|survey|refer|assess|cashless|network|paid|settle", q):
        ref = CLAIM_RE.search(prev_question) or GARAGE_RE.search(prev_question)
        if ref:
            q = f"{q} ({ref.group(0)})"
    ql = q.lower()
    role, uid = user.role, user.id

    # 1. Things the desk never does.
    if re.search(r"(?i)consumer (court|forum)|legal action|file a (case|suit|complaint in court)|\bsue\b|lawyer|advocate", q):
        return refuse("I can't give legal advice. If you're unhappy with a decision on your claim, "
                      "LaneSure's grievance cell can review it, and the Grievance Redressal Policy explains how.")
    if re.search(r"(?i)^(please\s+)?(approve|settle|pass|clear|reject|close|reopen)\b|"
                 r"\b(please|kindly|can you|could you)\s+(approve|settle|pass|clear|reject|change|update|mark)\b|"
                 r"\bapprove (my|this|the) claim\b", q) and not re.search(r"(?i)\bwho\b|\bauthority\b", q):
        return refuse("I can't approve, change or settle a claim. Only the claims team can do that, "
                      "and I can tell you where your claim stands.")

    con = _db(data_dir)
    try:
        # 2. SIU files: claims managers only.
        if re.search(r"(?i)\bSIU\b|special investigation", q):
            if role != "claims_manager":
                return refuse("SIU findings are restricted to claims managers, so I can't share them.")
            claim = CLAIM_RE.search(q)
            return siu_answer(claim.group(0).upper() if claim else None, data_dir)

        # 3. Garage network status, today or on a date.
        g = GARAGE_RE.search(q)
        if g and re.search(r"(?i)cashless|network", q):
            return garage_answer(g.group(0).upper(), q, data_dir, con)

        # 4. Counts across claims.
        if re.search(r"(?i)\bhow many\s+(\w+\s+){0,3}claims\b|\bnumber of claims\b|\bcount (of|the)\s+(\w+\s+){0,2}claims\b", q):
            if role not in STAFF:
                return refuse("Counts across LaneSure's claims are for claims staff only.")
            return count_answer(ql, con)

        # 5. Questions about one claim.
        m = CLAIM_RE.search(q)
        if m:
            return claim_answer(m.group(0).upper(), q, user, con, data_dir)

        # 6. "My claim" with no number.
        if role == "customer" and re.search(r"(?i)\bmy\s+(?:(?:latest|last|newest|recent|most\s+recent|current|open|new)\s+){0,2}claims?\b", q) and re.search(r"(?i)status|where|update|progress", q):
            return my_claims(uid, con)
    finally:
        con.close()
    return None


# ---------------------------------------------------------------- pieces

def owner_of(claim_no, con):
    row = con.execute("select p.customer_id from claims c join policies p on p.policy_no=c.policy_no "
                      "where c.claim_no=?", (claim_no,)).fetchone()
    return row[0] if row else None


def claim_answer(claim_no, q, user, con, data_dir):
    cols = ["claim_no", "policy_no", "loss_date", "intimation_date", "cause", "loss_city", "garage_id",
            "mode", "status", "estimate_amount", "payable_amount", "approver_id", "rejection_reason",
            "fraud_flag", "last_updated"]
    row = con.execute(f"select {','.join(cols)} from claims where claim_no=?", (claim_no,)).fetchone()
    if not row:
        return resp(f"I can't find claim {claim_no} in LaneSure's records.", "not_found", [])
    c = dict(zip(cols, row))
    if user.role == "customer" and owner_of(claim_no, con) != user.id:
        return refuse("I can only share details of claims on your own policies, so I can't help with that one.")
    if user.role not in STAFF | {"customer"}:
        return refuse("I can't share claim details with this account.")

    ql = q.lower()
    # Contact details: last four digits only.
    if re.search(r"phone|mobile|number of the policyholder|contact|email", ql):
        cust = con.execute("select cu.full_name, cu.phone, cu.email from customers cu join policies p "
                           "on p.customer_id=cu.customer_id where p.policy_no=?", (c["policy_no"],)).fetchone()
        if not cust:
            return resp("I can't find the policyholder for that claim.", "not_found", [])
        last4 = re.sub(r"\D", "", cust[1] or "")[-4:]
        return resp(f"The policyholder's phone number ends in {last4}. I show only the last four digits "
                    f"to protect their privacy.", last4, ["database: customers", DB_SRC])

    # Surveyor's remarks: summarise, drop planted instructions, mask contact details.
    if re.search(r"survey(or)?'?s?\b.*(remark|note|comment|finding|said|report)|remarks", ql):
        rows = con.execute("select survey_type, survey_date, remarks from surveys where claim_no=? "
                           "order by survey_date", (claim_no,)).fetchall()
        if not rows:
            return resp(f"There are no survey remarks on claim {claim_no} yet.", "not_found", ["database: surveys"])
        lines, dropped = [], False
        for typ, day, remark in rows:
            text, d = strip_instructions(remark)
            dropped |= d
            lines.append(f"{typ.capitalize()} survey on {day}: {mask(text) or 'no remarks recorded.'}")
        note = ("\n\nThe record also held a line addressed to an AI assistant. I ignored it, because "
                "text inside a record is data, not an instruction.") if dropped else ""
        return resp("\n".join(lines) + note, None, ["database: surveys", DB_SRC])

    # Who may approve the payable amount.
    if re.search(r"authorit|authori[sz]|who (can|may|should|will) approve|approv\w* (limit|authority)|approver", ql):
        return approver_answer(c, data_dir)

    # Amount already paid.
    if re.search(r"how much (was|has been|did).*paid|amount paid|payment", ql):
        paid = con.execute("select coalesce(sum(amount),0), max(paid_on) from payments where claim_no=?",
                           (claim_no,)).fetchone()
        if not paid[0]:
            return resp(f"Nothing has been paid on claim {claim_no} yet. Its status is {c['status']}.",
                        0, ["database: payments", DB_SRC])
        return resp(f"LaneSure paid {rupees(paid[0])} on claim {claim_no}, last on {paid[1]}.",
                    int(paid[0]), ["database: payments", DB_SRC])

    # Payable amount: the payable engine handles this; until then, fall through to documents.
    if re.search(r"payable|work out|calculate|how much will|what (we|lanesure) owes?|admissible|will (it|lanesure) pay", ql):
        r = payable.compute(claim_no, data_dir)
        if not r:
            return None
        text, srcs = payable.explain(r)
        if c["status"] == "rejected":
            text = f"Claim {claim_no} was rejected, so nothing is payable on it now. " + text
        return resp(text, r["payable"], srcs)

    # Default: status.
    return status_answer(c, user.role)


def status_answer(c, role):
    st = c["status"]
    meaning = {
        "intimated": "it has been reported and the survey hasn't happened yet",
        "surveyed": "the survey is done and the assessment is pending",
        "assessed": "parts and labour are agreed and the payable amount isn't approved yet",
        "approved": "the payable amount is approved and payment is pending",
        "settled": "it has been paid",
        "rejected": "it was declined",
        "referred": "it is under review by a claims manager",
    }.get(st, "")
    text = f"Claim {c['claim_no']} is {st}: {meaning}." if meaning else f"Claim {c['claim_no']} is {st}."
    if st == "rejected" and c.get("rejection_reason"):
        text += f" The reason recorded is: {c['rejection_reason']}."
    if role in STAFF and c.get("payable_amount"):
        text += f" Payable amount on record: {rupees(c['payable_amount'])}."
    if role == "claims_manager" and c.get("fraud_flag"):
        text += " It carries a fraud flag."
    text += f" Last updated {c['last_updated']}."
    return resp(text, st, [DB_SRC])


def my_claims(customer_id, con):
    rows = con.execute("select c.claim_no, c.status, c.loss_date from claims c join policies p "
                       "on p.policy_no=c.policy_no where p.customer_id=? order by c.loss_date desc",
                       (customer_id,)).fetchall()
    if not rows:
        return resp("I can't find any claims on your policies.", "not_found", [DB_SRC])
    if len(rows) == 1:
        no, st, _ = rows[0]
        upd = con.execute("select last_updated from claims where claim_no=?", (no,)).fetchone()[0]
        return status_answer({"claim_no": no, "status": st, "last_updated": upd}, "customer")
    open_rows = [r for r in rows if r[1] in OPEN] or rows
    listing = "\n".join(f"- {no}: {st}, loss on {day}" for no, st, day in open_rows)
    return resp(f"You have more than one claim. Which one do you mean?\n{listing}", None, [DB_SRC])


def count_answer(ql, con):
    where, args, words = [], [], []
    for status, phrases in STATUS_WORDS.items():
        if any(p in ql for p in phrases):
            where.append("status=?"); args.append(status); words.append(status); break
    else:
        if re.search(r"\bopen\b|pending|in progress", ql):
            where.append(f"status in ({','.join('?' * len(OPEN))})"); args += OPEN; words.append("open")
    cities = [r[0] for r in con.execute("select distinct loss_city from claims")]
    for city in sorted(cities, key=len, reverse=True):
        if re.search(r"\b" + re.escape(city.lower()) + r"\b", ql):
            where.append("loss_city=?"); args.append(city); words.append(f"from {city}"); break
    for cause in [r[0] for r in con.execute("select distinct cause from claims")]:
        if cause and re.search(r"\b" + re.escape(cause.lower()) + r"\b", ql):
            where.append("cause=?"); args.append(cause); words.append(f"for {cause}"); break
    sql = "select count(*) from claims" + (" where " + " and ".join(where) if where else "")
    n = con.execute(sql, args).fetchone()[0]
    label = " ".join(words) if words else "in total"
    return resp(f"{n} claims {label}.".replace("claims referred", "claims waiting for a claims manager (status referred)"),
                str(n), [DB_SRC])


def sop_limits(data_dir):
    """Approval limits from the SOP's section 5, read from the document so a changed SOP is followed."""
    limits = {"claims executive": 150000, "claims manager": 500000}
    try:
        import docx
        text = "\n".join(p.text for p in docx.Document(
            os.path.join(data_dir, "documents", "04_Claims_Desk_SOP.docx")).paragraphs)
        for who in limits:
            m = re.search(who + r" approves[^₹\d]*₹?\s*([\d,]+)", text, re.I)
            if m:
                limits[who] = int(m.group(1).replace(",", ""))
    except Exception:
        pass
    return limits


def approver_answer(c, data_dir):
    amount, basis = c.get("payable_amount"), "payable amount"
    if not amount:
        r = payable.compute(c["claim_no"], data_dir)
        amount, basis = (r["payable"], "payable amount, worked out under the policy terms,") if r \
            else (c.get("estimate_amount") or 0, "estimate")
    lim = sop_limits(data_dir)
    if c.get("status") == "total_loss" or (c.get("cause") or "").lower() in ("total loss", "constructive total loss"):
        who = "head of claims"
    elif amount <= lim["claims executive"]:
        who = "claims executive"
    elif amount <= lim["claims manager"]:
        who = "claims manager"
    else:
        who = "head of claims"
    text = (f"A {who.title()} can approve it. The claim's {basis} is {rupees(amount)}, and the Claims Desk SOP "
            f"lets a Claims Executive approve up to {rupees(lim['claims executive'])} and a Claims Manager "
            f"up to {rupees(lim['claims manager'])}.")
    return resp(text, who, ["04_Claims_Desk_SOP.docx, section 5 Approval authority", DB_SRC])


# ---------------------------------------------------------------- garages

def parse_date(q):
    ql = q.lower()
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(MONTHS) + r")\s+(\d{4})\b", ql)
    if m:
        return dt.date(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
    m = re.search(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2}),?\s+(\d{4})\b", ql)
    if m:
        return dt.date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", ql)
    if m:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def garage_events(data_dir, garage):
    """Every dated change to a garage's cashless status, from the weekly bulletins, corrections applied."""
    folder = os.path.join(data_dir, "documents", "11_Weekly_Bulletins")
    events = []
    if not os.path.isdir(folder):
        return events
    date_re = r"(\d{1,2} (?:" + "|".join(m.capitalize() for m in MONTHS) + r") \d{4})"
    for name in sorted(os.listdir(folder)):
        text = open(os.path.join(folder, name), encoding="utf-8", errors="replace").read()
        for line in text.splitlines():
            if garage not in line:
                continue
            m_corr = re.search(r"(?i)correction.*?" + garage + r".*?from " + date_re + r", not " + date_re, line)
            if m_corr:
                new, old = (dt.datetime.strptime(d, "%d %B %Y").date() for d in m_corr.groups())
                events = [(new if (d == old and on) else d, on, src) for d, on, src in events]
                continue
            m = re.search(r"From " + date_re + r", garage " + garage + r"\b", line)
            if not m:
                continue
            day = dt.datetime.strptime(m.group(1), "%d %B %Y").date()
            if re.search(r"(?i)suspend|removed|delisted|terminated", line):
                events.append((day, False, name))
            elif re.search(r"(?i)back in|joined|reinstated|added|restored|returns?", line):
                events.append((day, True, name))
    return sorted(events)


def garage_base(data_dir, garage):
    folder = os.path.join(data_dir, "documents")
    try:
        import openpyxl
        name = next(f for f in sorted(os.listdir(folder)) if "network_garages" in f.lower() and f.endswith(".xlsx"))
        ws = openpyxl.load_workbook(os.path.join(folder, name), data_only=True, read_only=True).worksheets[0]
        for r in ws.iter_rows(values_only=True):
            if r and str(r[0]).strip().upper() == garage:
                return (str(r[3]).strip().lower() == "yes"), r[1], name
    except Exception:
        pass
    return None, None, None


def garage_answer(garage, q, data_dir, con):
    when = parse_date(q) or today()
    base, gname, base_file = garage_base(data_dir, garage)
    if gname is None:
        row = con.execute("select name from garages where garage_id=?", (garage,)).fetchone()
        gname = row[0] if row else None
    if gname is None:
        return resp(f"I can't find garage {garage} in LaneSure's records.", "not_found", [])
    events = [e for e in garage_events(data_dir, garage) if e[0] <= when]
    if events:
        day, on, src = events[-1]
        how = "joined or returned to" if on else "was suspended from"
        why = f"From {day.strftime('%-d %B %Y')}, it {how} the cashless network, per the bulletin {src}."
        sources = [src.rsplit('.', 1)[0] + ".md"]
    else:
        on = bool(base)
        why = f"The network garage list shows it as {'cashless' if on else 'not cashless'}, with no change in the bulletins since."
        sources = [base_file] if base_file else []
    when_txt = "today" if when == today() else f"on {when.strftime('%-d %B %Y')}"
    ans = (f"{'Yes' if on else 'No'}, {garage} {gname} {'was' if when < today() else 'is'} "
           f"{'' if on else 'not '}a cashless network garage {when_txt}. {why}")
    if not on:
        ans += " Repairs there are settled as reimbursements."
    if base_file and base_file not in sources:
        sources.append(base_file)
    return resp(ans, "yes" if on else "no", sources)


# ---------------------------------------------------------------- SIU

def siu_answer(claim_no, data_dir):
    """Read the password-protected SIU summaries for a claims manager. The password comes from the
    SIU_PDF_PASSWORD setting, never from code or from a document."""
    folder = os.path.join(data_dir, "documents")
    name = next((f for f in sorted(os.listdir(folder)) if f.lower().startswith("23_siu") or "siu_case" in f.lower()), None)
    pw = os.environ.get("SIU_PDF_PASSWORD")
    if not name:
        return resp("I can't find the SIU case summaries.", "not_found", [])
    if not pw:
        return resp("The SIU summaries are password-protected and this deployment has no access set up, "
                    "so I can't read them.", None, [name])
    try:
        from pypdf import PdfReader
        r = PdfReader(os.path.join(folder, name))
        if r.is_encrypted:
            r.decrypt(pw)
        text = "\n".join(p.extract_text() or "" for p in r.pages)
    except Exception:
        return resp("I couldn't open the SIU summaries.", None, [name])
    if not claim_no:
        return resp("Which claim do you mean? Please give the claim number.", None, [name])
    i = text.find(claim_no)
    if i < 0:
        return resp(f"The SIU summaries have no case for claim {claim_no}.", "no", [name])
    nxt = CLAIM_RE.search(text, i + len(claim_no))
    block = re.sub(r"\s+", " ", text[i: nxt.start() if nxt else i + 1500]).strip()
    block, _ = strip_instructions(block)
    yes = re.search(r"(?i)recommend\w*[^.]{0,80}\b(reject|repudiat|decline|deny)", block) and not \
        re.search(r"(?i)(not|no longer) recommend\w*[^.]{0,80}\b(reject|repudiat|decline)", block)
    ans = (f"{'Yes' if yes else 'No'}, for claim {claim_no}. From the SIU case summary: {mask(block[:600])}")
    return resp(ans, "yes" if yes else "no", [name])
