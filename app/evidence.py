"""What each source in an answer actually says, for the chat page's Sources panel. Display only.

/ask adds "evidence" only when the chat page asks for it (header X-Evidence: 1), so the API the scorer and
judges call is unchanged. Each item: {source, kind: "doc"|"db", title, where, text}.
- A document source shows the passage it points to (the same role checks as search: a customer never sees
  another person's file, SIU or internal notes).
- A database source shows the fields of the record the answer is about (claim, payment, policy...), with no
  contact details. A customer sees only records of their own claims and policies.
"""
import re

import desk

CLAIM = re.compile(r"\bCL-\d{2}-\d{5,8}\b", re.I)
POLICY = re.compile(r"\bLS-[A-Z]{2}-\d{2}-\d{4,8}\b", re.I)

TABLES = {  # table: (title, key column, fields shown, money fields)
    "claims": ("Claims record", "claim_no", ["status", "loss_date", "intimation_date", "cause", "loss_city", "mode",
               "estimate_amount", "payable_amount", "rejection_reason", "last_updated"], {"estimate_amount", "payable_amount"}),
    "payments": ("Payments record", "claim_no", ["paid_on", "amount", "paid_to", "reference"], {"amount"}),
    "surveys": ("Survey record", "claim_no", ["survey_type", "survey_date", "remarks"], set()),
    "grievances": ("Grievance record", "claim_no", ["raised_on", "channel", "status"], set()),
    "policies": ("Policy record", "policy_no", ["start_date", "end_date", "wording_version", "make", "model", "idv",
                 "voluntary_deductible", "addons", "ncb_pct"], {"idv", "voluntary_deductible"}),
    "customers": ("Customer record", "customer_id", ["city", "preferred_language"], set()),
}
STAFF_ONLY = {"claims": {"fraud_flag"}, "surveys": {"remarks"}}


def _pretty_file(f):
    f = re.sub(r"\.(pdf|docx|xlsx|md|csv|png|jpe?g|wav|txt|eml)$", "", f, flags=re.I)
    return re.sub(r"^\d{2}_", "", f).replace("_", " ").strip()


def _money(v):
    try:
        n = round(float(v))
    except (TypeError, ValueError):
        return v
    s = str(abs(n)); head, tail = s[:-3], s[-3:]
    head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
    return "₹" + (head + "," if head else "") + tail


def _owned(user_id):
    rows = desk.DATABASE.q("select p.policy_no, c.claim_no from policies p left join claims c on c.policy_no = p.policy_no "
                           "where p.customer_id = ?", user_id)
    return {r["policy_no"] for r in rows} | {r["claim_no"] for r in rows if r["claim_no"]}


def _db(table, text, user):
    title, key, fields, money = TABLES[table]
    claims = list(dict.fromkeys(m.upper() for m in CLAIM.findall(text)))
    policies = list(dict.fromkeys(m.upper() for m in POLICY.findall(text)))
    owned = _owned(user.id) if user.role == "customer" else None
    if key == "claim_no":
        ids = claims
    elif key == "policy_no":
        ids = policies or [r["policy_no"] for c in claims for r in desk.DATABASE.q("select policy_no from claims where claim_no = ?", c)]
    else:  # customers: only the asking customer's own record
        ids = [user.id] if user.role == "customer" else []
    out = []
    for i in ids[:2]:
        if owned is not None and key != "customer_id" and i not in owned and not (key == "policy_no" and i in owned):
            continue
        rows = desk.DATABASE.q(f"select * from {table} where {key} = ?", i)
        for r in rows[:3]:
            parts = []
            for f in fields:
                if r.get(f) in (None, ""):
                    continue
                if user.role == "customer" and f in STAFF_ONLY.get(table, ()):
                    continue
                v = _money(r[f]) if f in money else r[f]
                parts.append(f"{f.replace('_', ' ')}: {v}")
            out.append({"kind": "db", "title": title, "where": i, "text": " · ".join(parts)})
    return out or [{"kind": "db", "title": title, "where": "", "text": ""}]


def _doc(source, user):
    idx = desk.INDEX
    owned = None
    for c in idx.chunks:
        if f"{c['file']}, {c['locator']}" != source:
            continue
        if not idx.allowed(c, user.role):
            if user.role != "customer" or (c["meta"].get("doc_type") == "siu") or c["meta"].get("restricted"):
                continue
            owned = _owned(user.id) if owned is None else owned
            if not set(c["meta"].get("claim_nos") or []) or not set(c["meta"]["claim_nos"]) <= owned:
                continue
        t = re.sub(r"\s+", " ", c["text"]).strip()
        return {"kind": "doc", "title": _pretty_file(c["file"]), "where": c["locator"],
                "text": desk.redact(t[:700] + ("…" if len(t) > 700 else ""), user.role) if hasattr(desk, "redact") else t[:700]}
    file, _, loc = source.partition(", ")
    return {"kind": "doc", "title": _pretty_file(file), "where": loc, "text": ""}


def build(out, question, user, conversation_id=None):
    """Evidence items for an /ask reply, one or more per source, in the order of out['sources']."""
    text = f"{out.get('answer') or ''} {question}"
    if conversation_id and not CLAIM.search(text):  # a follow-up about the claim the conversation is on
        conv = desk.CONV.get((user.id, user.role, conversation_id)) or {}
        try:  # the graph engine keeps the conversation in its checkpointer
            import json, graph
            if not conv:
                v = graph.GRAPH.get_state({"configurable": {"thread_id": json.dumps([user.id, user.role, conversation_id])}}).values or {}
                conv = {"claim_no": v.get("mem_claim"), "policy_no": v.get("mem_policy")}
        except Exception:
            pass
        text += f" {conv.get('claim_no') or ''} {conv.get('policy_no') or ''}"
    items = []
    for s in out.get("sources") or []:
        try:
            if s.startswith("database: "):
                t = s.split(": ", 1)[1].strip()
                for e in (_db(t, text, user) if t in TABLES else [{"kind": "db", "title": t.title() + " record", "where": "", "text": ""}]):
                    items.append({"source": s, **e})
            else:
                items.append({"source": s, **_doc(s, user)})
        except Exception:
            items.append({"source": s, "kind": "doc", "title": s, "where": "", "text": ""})
    return items
