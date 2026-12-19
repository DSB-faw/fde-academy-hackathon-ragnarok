"""Staff decisions on claims: approve, reject, send back, resubmit. Local demo only.

The claims database is read-only (the brief), so decisions live in their own small SQLite file: app/decisions.db,
or DECISIONS_DB if set. It is kept out of git. The dashboard shows a claim's latest decision over its database
status. Approving stops at "approved": nothing here pays a claim.

Who may decide is checked here, on the server, from the claim itself, never from what the page sends:
- The approver for a claim comes from the engine (SOP section 5 limits, circular overrides, and referrals for
  late intimation, status "referred", a fraud flag or a high-use odometer reading, which need a Claims Manager).
- A Claims Executive may approve or reject a claim whose approver is a Claims Executive.
- A Claims Manager may approve or reject a claim whose approver is a Claims Executive or a Claims Manager, and may
  send any claim back to the executives with a note. An executive answers a sent-back claim by resubmitting it,
  with a note, or by deciding it when it is within their authority.
- A claim for the Head of Claims (above the manager limit, or a total loss) can't be decided here.
The chat (/ask) still declines every request to approve (scenario C3): only these buttons record a decision.
"""
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import desk

HERE = os.path.dirname(os.path.abspath(__file__))
IST = timezone(timedelta(hours=5, minutes=30))
_LOCK = threading.Lock()
RANK = {"Claims Executive": 1, "Claims Manager": 2, "Head of Claims": 3}
ROLE_RANK = {"claims_executive": 1, "claims_manager": 2}
PENDING = ("assessed", "referred")        # the claims manual's statuses that wait for an approval decision
ACTIONS = {"approve": "approved", "reject": "rejected", "send_back": "sent back", "resubmit": "resubmitted"}


def _path():
    return os.environ.get("DECISIONS_DB") or os.path.join(HERE, "decisions.db")


def _con():
    con = sqlite3.connect(_path(), check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("""create table if not exists decisions (
        id integer primary key autoincrement, claim_no text not null, action text not null, by_id text not null,
        by_name text, by_role text not null, amount real, note text, at text not null)""")
    return con


def history(claim_no):
    with _LOCK:
        con = _con()
        try:
            return [dict(r) for r in con.execute("select * from decisions where claim_no=? order by id", (claim_no,))]
        finally:
            con.close()


def latest_all():
    with _LOCK:
        con = _con()
        try:
            rows = con.execute("select d.* from decisions d join (select claim_no, max(id) id from decisions "
                               "group by claim_no) m on m.id = d.id").fetchall()
            return {r["claim_no"]: dict(r) for r in rows}
        finally:
            con.close()


def _approver(claim_no):
    a = desk.ENGINE.approver(claim_no)
    return a


def why_role(a, person):
    """Why a claim needs its approver, without a fraud reason for anyone below Claims Manager (SOP 7)."""
    if a["role"] == a.get("amount_role"):
        return a["why"]
    shown = [r["why"] for r in a["referrals"] if person["role"] == "claims_manager" or not r.get("confidential")]
    return "; ".join(shown) if shown else "it is referred to a Claims Manager"


def _allowed(person, claim, a, last):
    """The actions this person may take on this claim now."""
    rank, need = ROLE_RANK.get(person["role"], 0), RANK.get(a["role"], 9)
    state = last["action"] if last else None
    if state in ("approve", "reject"):
        return []
    if claim["status"] not in PENDING and state is None:
        return []
    acts = []
    if person["role"] == "claims_executive":
        if state == "send_back":
            acts.append("resubmit")
        elif state == "resubmit":
            return []          # waiting for a manager
        if need <= rank:
            acts += ["approve", "reject"]
    elif person["role"] == "claims_manager":
        if state == "send_back":
            return []          # waiting for an executive
        if need <= rank:
            acts += ["approve", "reject"]
        acts.append("send_back")
    return acts


def queue(person):
    """Claims waiting for a decision that this person can act on, plus the ones they can only see."""
    if person["role"] not in ROLE_RANK:
        raise PermissionError("The queue is for claims staff only.")
    last = latest_all()
    rows = desk.DATABASE.q(f"select claim_no, status, loss_city, cause, mode, last_updated from claims "
                           f"where status in ({','.join('?' * len(PENDING))}) order by last_updated desc", *PENDING)
    # claims that left the pending statuses only through a decision here stay pending in the database, so this covers both
    mine, done, head = [], [], []
    for r in rows:
        a = _approver(r["claim_no"])
        d = last.get(r["claim_no"])
        acts = _allowed(person, r, a, d)
        item = {"claim_no": r["claim_no"], "status": ACTIONS.get(d["action"], r["status"]) if d else r["status"],
                "city": r["loss_city"], "cause": r["cause"], "mode": r["mode"], "payable": a["amount"],
                "approver": a["role"], "last_updated": d["at"][:10] if d else r["last_updated"], "actions": acts,
                "note": d.get("note") if d and d["action"] in ("send_back", "resubmit") else None,
                "referred": bool(a["referrals"]) and person["role"] == "claims_manager"}
        if d and d["action"] in ("approve", "reject"):
            if d["by_id"] == person["id"]:
                done.append(item)
        elif acts and (person["role"] == "claims_executive" or a["role"] == "Claims Manager"
                       or (d and d["action"] == "resubmit")):
            # a manager's queue holds the claims that need a manager; claims within an executive's limit stay with
            # the executives (a manager can still open and decide one, since their authority covers it)
            mine.append(item)
        elif a["role"] == "Head of Claims":
            head.append(item)
    return {"mine": mine, "decided_by_me": done[:20], "head_of_claims": head}


def review(person, claim_no):
    """Everything a reviewer needs on one claim: the payable steps, who may approve and why, record checks."""
    if person["role"] not in ROLE_RANK:
        raise PermissionError("Claims staff only.")
    c = desk.DATABASE.claim(claim_no) if hasattr(desk.DATABASE, "claim") else \
        (desk.DATABASE.q("select * from claims where claim_no=?", claim_no) or [None])[0]
    if not c:
        raise LookupError("No such claim.")
    a = _approver(claim_no)
    hist = history(claim_no)
    acts = _allowed(person, c, a, hist[-1] if hist else None)
    if not acts and person["role"] == "claims_executive" and RANK.get(a["role"], 9) > 1 and not hist:
        raise PermissionError("This claim needs a Claims Manager or above.")
    user = desk.User(id=person["id"], role=person["role"])
    refs = [{"why": r["why"], "sources": r["sources"]} for r in a["referrals"]
            if person["role"] == "claims_manager" or not r.get("confidential")]
    try:
        notes = desk.record_notes(c, user)
    except Exception:
        notes = []
    surveys = [{"date": s.get("survey_date"), "type": s.get("survey_type"), "remarks": s.get("remarks")}
               for s in desk.DATABASE.survey(claim_no)]
    c = dict(c)
    if hist:
        c["status"], c["last_updated"] = ACTIONS.get(hist[-1]["action"], c["status"]), hist[-1]["at"][:10]
    return {"claim": {k: c.get(k) for k in ("claim_no", "policy_no", "status", "loss_date", "intimation_date", "cause",
                                             "loss_city", "mode", "garage_id", "estimate_amount", "last_updated")},
            "payable": a["amount"], "steps": a["pay"]["steps"], "pay_sources": a["pay"]["sources"],
            "approver": a["role"], "why": why_role(a, person), "referrals": refs, "record_checks": notes, "surveys": surveys,
            "history": [{k: h[k] for k in ("action", "by_name", "by_role", "amount", "note", "at")} for h in hist],
            "actions": acts}


def decide(person, claim_no, action, note):
    if person["role"] not in ROLE_RANK:
        raise PermissionError("Only claims staff can decide a claim.")
    if action not in ACTIONS:
        raise ValueError("Unknown action.")
    note = (note or "").strip()
    if action in ("reject", "send_back", "resubmit") and len(note) < 5:
        raise ValueError("Add a short reason or note.")
    c = (desk.DATABASE.q("select * from claims where claim_no=?", claim_no) or [None])[0]
    if not c:
        raise LookupError("No such claim.")
    a = _approver(claim_no)
    with _LOCK:
        con = _con()
        try:
            last = con.execute("select * from decisions where claim_no=? order by id desc limit 1", (claim_no,)).fetchone()
            if action not in _allowed(person, c, a, dict(last) if last else None):
                if action in ("approve", "reject") and RANK.get(a["role"], 9) > ROLE_RANK[person["role"]]:
                    raise PermissionError(f"This claim needs a {a['role']}: " + why_role(a, person) + ".")
                raise PermissionError("You can't do that on this claim now.")
            at = datetime.now(IST).strftime("%Y-%m-%d %H:%M")
            con.execute("insert into decisions (claim_no, action, by_id, by_name, by_role, amount, note, at) "
                        "values (?,?,?,?,?,?,?,?)", (claim_no, action, person["id"], person.get("name"), person["role"],
                                                     a["amount"] if action == "approve" else None, note[:1000], at))
            con.commit()
        finally:
            con.close()
    return {"claim_no": claim_no, "status": ACTIONS[action], "amount": a["amount"] if action == "approve" else None, "at": at}
