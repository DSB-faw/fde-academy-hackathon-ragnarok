
r"""LaneSure claims desk assistant as a LangGraph StateGraph.

The graph replaces desk.route()'s if-chain with named steps. Every rule, figure and refusal still comes
from desk.py, engine.py and rules.py, so the answers stay deterministic where the rules are clear, and the
LLM is used only for document, policy, claim-file and count questions.

    parse -> guard -> smalltalk -> pick_claim -> load_claim -> classify -> one handler node -> finish
    guard, smalltalk, pick_claim and load_claim can each end the turn early (a refusal, a "which claim?" question,
    or "you can't see this claim"); count and photo_limit fall back to the document search when they have
    no direct answer. Every path ends in finish, which masks personal details by role.

Conversation memory: a LangGraph checkpointer (MemorySaver) keyed by "user:conversation_id" carries the
last claim and policy into a follow-up question ("and the payable?"). This replaces desk.CONV.
"""
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

import desk
from desk import CLAIM_RE, GARAGE_RE, POLICY_RE, reply


class State(TypedDict, total=False):
    # input for this turn
    question: str
    user: dict                # {"id", "role"}, kept plain so the checkpointer can store it
    # remembered across turns of one conversation (by the checkpointer)
    mem_claim: Optional[str]
    mem_policy: Optional[str]
    # worked out in this turn
    claim_no: Optional[str]
    policy_no: Optional[str]
    garage_id: Optional[str]
    claim: Optional[dict]
    access: Any               # True / "authorised" from desk.can_see_claim
    letter: Optional[dict]    # written authorisation on file, if any
    intent: Optional[str]
    out: Optional[dict]       # the reply, once a node has one


# Values cleared at the start of every question, so nothing from the last turn leaks into this one.
# mem_claim and mem_policy are left out on purpose: they are the conversation memory.
TURN_RESET = dict(claim_no=None, policy_no=None, garage_id=None, claim=None, access=None,
                  letter=None, intent=None, out=None)


# ----------------------------------------------------------------------------------------- steps
# Each step is one block of desk.route(), in the same order and with the same tests, so the graph gives the
# same answer as desk.ask for every question (tools/graph_parity.py checks this).

def U(s):
    return desk.User(**s["user"])


def parse(s: State):
    """Pull a claim (CL-26-xxxxxxx), policy (LS-PC-26-xxxxxx) or garage (G-xxx) number out of the question.
    If none is named, this is a follow-up, so reuse the claim or policy from earlier in the conversation."""
    q = s["question"].strip()
    m, pm, gm = CLAIM_RE.search(q), POLICY_RE.search(q), GARAGE_RE.search(q)
    claim_no = f"CL-26-{m.group(1)}" if m else None
    policy_no = f"LS-PC-26-{pm.group(1)}" if pm else None
    garage_id = f"G-{gm.group(1)}" if gm else None
    if not (claim_no or policy_no or garage_id):      # a follow-up: carry the last claim or policy
        claim_no, policy_no = s.get("mem_claim"), s.get("mem_policy")
    return {"question": q, "claim_no": claim_no, "policy_no": policy_no, "garage_id": garage_id}


def guard(s: State):
    """Refuse before anything is looked up: legal advice (Manual 11.3) and any request to approve, reject
    or change a claim (Manual 8.4, 13.3). Asking *who* can approve is allowed and passes through."""
    g = desk.guard(s["question"])
    return {"out": reply(g[0], None, g[1], True)} if g else {}


def smalltalk(s: State):
    """A greeting, thanks or an introduction gets a short reply, not a document search."""
    q = s["question"]
    if not desk.GREETING.fullmatch(q):
        return {}
    nm = re.search(r"(?:my name is|i am|i'm|this is)\s+([A-Za-z]+)", q, re.I)
    hello = f"Hello {nm.group(1).title()}! " if nm else ("You're welcome! " if re.search(r"thank", q, re.I) else "Hello! ")
    return {"out": reply(hello + "I'm LaneSure's claims desk assistant. Ask me about a claim (with its number, like "
                         "CL-26-0001234), a policy, or what the policy wording covers.", None, [])}


def pick_claim(s: State):
    """A claim number that was started but not finished ("my claim which is CL"), or a customer's "my claim"
    with no number: staff are asked for the full number; a customer gets their own claims to pick from, or
    their one open claim is used (Manual 14.5)."""
    q, user, claim_no, policy_no = s["question"], U(s), s.get("claim_no"), s.get("policy_no")
    partial = not claim_no and re.search(r"\bCL\b(?!-26-\d{7})|\bCL-\d{0,2}(?:-\d{0,6})?\b(?!\d)", q, re.I)
    if partial and user.role != "customer":
        return {"out": reply("That claim number looks incomplete. Claim numbers look like CL-26-0001234. "
                             "Which claim do you mean?", None, [])}
    if claim_no or policy_no or s.get("garage_id"):
        return {}
    if user.role != "customer":
        if desk.personal_claim_question(q):
            return {"out": reply("Please provide the claim number so I can check the correct record.")}
        return {}
    if not (partial or desk.personal_claim_question(q)):
        return {}
    claims = desk.DATABASE.customer_claims(user.id)
    if not claims:
        return {"out": reply("I can't find any claims under your customer ID. If you've just reported a loss, it may "
                             "take a little while to appear.", "not_found", ["database: claims, policies"])}
    if partial and len(claims) > 1:
        return {"out": reply("That claim number looks incomplete. Your claims are: " +
                             "; ".join(f"{c['claim_no']} ({c['status']}, loss on {c['loss_date']})" for c in claims) +
                             ". Which one do you mean?", None, ["database: claims, policies"])}
    open_ = [c for c in claims if c["status"] not in ("settled", "rejected")]
    if len(open_) > 1 or (not open_ and len(claims) > 1):
        lst = open_ or claims
        return {"out": reply("You have more than one claim with LaneSure. Which one do you mean? Your open claims: " +
                             "; ".join(f"{c['claim_no']} ({c['status']}, loss on {c['loss_date']})" for c in lst) + ".",
                             None, ["database: claims, policies", "16_Motor_Claims_Manual_2026.pdf, section 14.5"])}
    if len(open_ or claims) == 1:
        return {"claim_no": (open_ or claims)[0]["claim_no"]}
    return {}


def load_claim(s: State):
    """Find the claim and check the person may see it. Blocks here end the turn."""
    claim_no, user, q = s.get("claim_no"), U(s), s["question"]
    if not claim_no:
        return {}
    c = desk.DATABASE.claim(claim_no)
    if not c:
        return {"out": reply(f"I can't find claim {claim_no} in LaneSure's records.", "not_found", ["database: claims"])}
    ok, letter = desk.can_see_claim(user, claim_no)
    if not ok:
        return {"out": reply("I'm sorry, I can only discuss a claim with its policyholder or with someone the "
                             "policyholder has authorised in writing, and there is no such authorisation for you on this "
                             "claim. The policyholder can contact us, or send a signed written authorisation that names you.",
                             None, ["04_Claims_Desk_SOP.docx, section 2", "16_Motor_Claims_Manual_2026.pdf, section 9.5"], True)}
    upd = {"claim": c, "access": ok, "letter": letter, "mem_claim": claim_no}
    if re.search(r"\bsiu\b|special investigation|fraud", q, re.I) and user.role != "claims_manager":
        upd["out"] = reply("I can't share that. SIU findings and fraud flags are shown only to Claims Managers "
                           "(Manual 10.3). The claim is under review by a manager.", None,
                           ["16_Motor_Claims_Manual_2026.pdf, section 10.3"], True)
    return upd


# For a claim question: intent -> pattern. The first match wins, so the order matters
# (it is the same order as desk.route). Anything unmatched goes to claim_file, which reads the claim's documents.
COMPLAINT = (r"complain|grievance", r"resolve|deadline|by (what|which) date|by when|respond|reply")
CLAIM_INTENTS = [
    ("claim_file", r"letter|authori[sz]ation|aadhaar|fax|chat|message|recording|recorded|call|field note|odometer|"
                   r"handwritten|time .*loss|what time|\bsiu\b|physical survey|refer"),
    ("contact", r"phone|mobile|e-?mail|contact"),
    ("remarks", r"remark|surveyor (said|wrote|noted)|survey note"),
    ("approver", r"authority|who (can|may|should|must|will|needs to|has to) approve|approver|who approves"),
    ("payable", r"how much|payable|\bpay\b|\bpaid\b|\bowe\b|amount|calculate|work out|settle for"),
    ("intimation", r"on time|\blate\b|intimat|reported in time|deadline"),
    ("status", r"status|where is|progress|what.*happen"),
]


def claim_intent(q):
    for name, pat in CLAIM_INTENTS:
        if re.search(pat, q, re.I):
            return name
    return "deductions" if desk.DEDUCTION_QUESTION.search(q) else "claim_file"


def classify(s: State):
    """Pick the one handler node that answers this question. classify only decides; it changes no data."""
    q, user = s["question"], U(s)
    if s.get("claim"):
        if s.get("access") == "authorised":
            return {"intent": "authorised"}
        if re.search(COMPLAINT[0], q, re.I) and re.search(COMPLAINT[1], q, re.I):
            return {"intent": "complaint"}
        return {"intent": claim_intent(q)}
    if s.get("policy_no"):
        return {"intent": "policy"}
    if s.get("garage_id"):
        return {"intent": "garage"}
    if re.search(r"\bhow many\b|\bcount\b|\bnumber of\b|\btotal\b", q, re.I) and user.role != "customer":
        return {"intent": "count"}
    if re.search(r"photo|physical survey", q, re.I) and re.search(r"estimate|limit|up to", q, re.I):
        return {"intent": "photo_limit"}
    return {"intent": "doc"}


# ------------------------------------------------------------------------------------ handlers

def n_authorised(s: State):
    """Someone the policyholder authorised in writing gets the status and the payable amount only (Manual 9.5)."""
    c, user, q, letter = s["claim"], U(s), s["question"], s["letter"]
    if re.search(r"how much|pay|amount|owe", q, re.I):
        out = desk.h_payable(c, user, q)
        out["sources"].insert(0, f"{letter['file']}, {letter['locator']}")
        return {"out": out}
    if re.search(r"status|where|progress|update", q, re.I):
        return {"out": desk.h_status(c, user, letter)}
    return {"out": reply("The written authorisation on file lets me share only this claim's status and payable "
                         "amount with you (Manual 9.5).", None, [f"{letter['file']}, {letter['locator']}"], True)}


def n_complaint(s: State):
    """A complaint deadline is a date sum (call date + clause R2), answered without a model. If there is no
    complaint on file, the question goes on to the claim handler it would otherwise match."""
    out = desk.h_complaint(s["claim"], U(s))
    return {"out": out} if out else {"intent": claim_intent(s["question"])}


# Claim handlers: each calls the matching desk.py function, which works the answer out from the database
# and the rules in code (engine.py, rules.py). claim_file is the only one that asks the LLM, over the claim's files.
# Staff answers from the record (approver, payable, intimation, status) also say where the record disagrees
# with the rules (desk.with_notes).
def n_claim_file(s): return {"out": desk.claim_file_question(s["question"], s["claim"], U(s))}
def n_contact(s): return {"out": desk.h_contact(s["claim"], U(s), s["question"])}
def n_remarks(s): return {"out": desk.h_remarks(s["claim"], U(s))}
def n_approver(s): return {"out": desk.with_notes(desk.h_approver(s["claim"], U(s)), s["claim"], U(s))}
def n_payable(s): return {"out": desk.with_notes(desk.h_payable(s["claim"], U(s), s["question"]), s["claim"], U(s))}
def n_intimation(s): return {"out": desk.with_notes(desk.h_intimation(s["claim"], U(s)), s["claim"], U(s))}
def n_status(s): return {"out": desk.with_notes(desk.h_status(s["claim"], U(s)), s["claim"], U(s))}


def n_policy(s: State):
    """A policy question is answered from the wording that governs that policy, picked by its start date
    (clause A2: v3 from 1 Apr 2025, v4 from 1 Oct 2026, v5 from 15 Dec 2026). The LLM writes the answer."""
    q, user, policy_no = s["question"], U(s), s["policy_no"]
    p = desk.DATABASE.policy(policy_no)
    if not p:
        return {"out": reply(f"I can't find policy {policy_no}.", "not_found", ["database: policies"])}
    if user.role == "customer" and p["customer_id"] != user.id:
        return {"out": reply("I can only discuss a policy with its policyholder.", None,
                             ["04_Claims_Desk_SOP.docx, section 2"], True)}
    w = desk.RULES.wording_for(desk.parse_date(p["start_date"]))
    facts = (f"POLICY RECORD (database: policies): policy {policy_no} started {p['start_date']}, so by clause A2 it is "
             f"governed by wording {w['version']} ({w['file']}) for its whole policy year. Add-ons: {p['addons'] or 'none'}. "
             f"Answer from {w['file']}.")
    chunks = [c for c in desk.CHUNKS if c["file"] == w["file"]]
    chunks = desk.INDEX.search(q, user.role, k=6, extra_terms=w["file"], wording_file=w["file"]) + \
        [c for c in chunks if c["locator"] in ("clause A2", "clause F1")]
    out = desk.llm_answer(q, chunks, user, facts)
    out["sources"].append("database: policies")
    return {"out": out, "mem_policy": policy_no}


def n_garage(s: State):
    """Labour rates come from the rate card in code; anything else about the garage from its record and audits."""
    gid, q = s["garage_id"], s["question"]
    if re.search(r"labour|labor|rate|painting|denting|refit|fitting|alignment|overhaul", q, re.I):
        out = desk.h_labour(gid, q)
        if out:
            return {"out": out}
    return {"out": desk.h_garage(gid, q, U(s))}


def n_count(s: State):
    """"How many..." questions for staff: the LLM writes one read-only SELECT. If that fails, go on to the photo
    limit check and then the documents, as desk.route does."""
    out = desk.count_question(s["question"], U(s))
    if out:
        return {"out": out}
    q = s["question"]
    if re.search(r"photo|physical survey", q, re.I) and re.search(r"estimate|limit|up to", q, re.I):
        return {"intent": "photo_limit"}
    return {"intent": "doc"}


def n_photo_limit(s: State):
    """The estimate up to which photos are enough instead of a physical survey. The limit has changed over time,
    so the answer gives the latest circular and the chain of earlier ones, including any withdrawn circular."""
    q = s["question"]
    cause = "flood_body" if re.search(r"flood", q, re.I) else "collision"
    lim = desk.ENGINE.photo_limit(cause)
    if not lim:
        return {"intent": "doc"}
    hist = "; ".join(f"{l['source']}: {desk.inr(l['limit'])}" + (f" from {l['from']}" if l["from"] else "")
                     for l in desk.RULES.photo_limits)
    withdrawn = [c for c in desk.CHUNKS if c["meta"].get("doc_type") == "circular" and c["meta"].get("status") == "withdrawn"]
    wtxt = "; ".join(f"circular {c['meta']['circular_no']} was withdrawn from {c['meta']['withdrawn_on']} by "
                     f"{c['meta']['withdrawn_by']}" for c in withdrawn)
    return {"out": reply(f"Today a {cause.replace('_', ' ')} claim can be assessed on photographs when the garage estimate "
                         f"is up to {desk.inr(lim['limit'])}, under {lim['source']} (the latest in the chain). The chain: {hist}"
                         + (f"; {wtxt}" if wtxt else "") + ". A night-time loss or high-use vehicle still needs a "
                         "physical survey or referral whatever the estimate (Manual 4.6, 4.7).",
                         lim["limit"], [lim["source"], "16_Motor_Claims_Manual_2026.pdf, section 4.2"])}


def n_doc(s: State):
    """Any other question: search the documents (role-aware, so staff-only files stay hidden from customers)
    and let the LLM answer only from the clauses it is given, citing each one."""
    return {"out": desk.doc_question(s["question"], U(s))}


def finish(s: State):
    """Every answer passes through here: mask Aadhaar for everyone, phone and email for everyone but managers."""
    return {"out": desk.scrub_reply(s["out"], s["user"]["role"])}   # mask phone, email, Aadhaar by role


# -------------------------------------------------------------------------------------- wiring

CLAIM_HANDLERS = {"deductions": lambda s: {"out": desk.h_deductions(s["claim"], U(s))}, "claim_file": n_claim_file, "contact": n_contact, "remarks": n_remarks, "approver": n_approver,
                  "payable": n_payable, "intimation": n_intimation, "status": n_status}
HANDLERS = {"authorised": n_authorised, "complaint": n_complaint, **CLAIM_HANDLERS,
            "policy": n_policy, "garage": n_garage, "count": n_count, "photo_limit": n_photo_limit, "doc": n_doc}


def done_or(next_node):
    """Edge rule: if a step already produced a reply (a refusal or a block), skip straight to finish."""
    return lambda s: "finish" if s.get("out") else next_node


def build():
    """Wire the steps together. MemorySaver keeps each conversation's state in memory, so a server restart
    forgets follow-ups; that is fine for the demo and avoids storing anything on disk."""
    g = StateGraph(State)
    for name, fn in [("parse", parse), ("guard", guard), ("smalltalk", smalltalk), ("pick_claim", pick_claim),
                     ("load_claim", load_claim), ("classify", classify), ("finish", finish)]:
        g.add_node(name, fn)
    for name, fn in HANDLERS.items():
        g.add_node(name, fn)
    g.add_edge(START, "parse")
    g.add_edge("parse", "guard")
    g.add_conditional_edges("guard", done_or("smalltalk"), ["finish", "smalltalk"])
    g.add_conditional_edges("smalltalk", done_or("pick_claim"), ["finish", "pick_claim"])
    g.add_conditional_edges("pick_claim", done_or("load_claim"), ["finish", "load_claim"])
    g.add_conditional_edges("load_claim", done_or("classify"), ["finish", "classify"])
    g.add_conditional_edges("classify", lambda s: s["intent"], list(HANDLERS))
    # no complaint on file -> the claim handler the question would otherwise match
    g.add_conditional_edges("complaint", lambda s: "finish" if s.get("out") else s["intent"],
                            ["finish", *CLAIM_HANDLERS])
    # no direct answer -> photo limit (from count) or the documents
    g.add_conditional_edges("count", lambda s: "finish" if s.get("out") else s["intent"],
                            ["finish", "photo_limit", "doc"])
    g.add_conditional_edges("photo_limit", done_or("doc"), ["finish", "doc"])
    for name in HANDLERS:
        if name not in ("complaint", "count", "photo_limit"):
            g.add_edge(name, "finish")
    g.add_edge("finish", END)
    return g.compile(checkpointer=MemorySaver())


GRAPH = build()
THREADS = {}
THREAD_LOCK = desk.threading.RLock()


# ------------------------------------------------------------------------------------- logging
# One JSON line per question: to stdout (Cloud Run collects it) and to logs/ask.jsonl when running locally.
# Phone numbers, emails and Aadhaar numbers are masked in what is logged, whatever the role, and the answer
# text itself is not logged. Set ASK_LOG_FILE to an empty value to turn the file off.

log = logging.getLogger("lanesure.ask")
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False
LOG_FILE = os.environ.get("ASK_LOG_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "ask.jsonl"))
_FILE_LOCK = desk.threading.Lock()


def _masked(x):
    return desk.redact(str(x), "claims_executive") if x is not None else None


def log_ask(req, out, path, intent, ms, error=None):
    """Write the audit line: who asked, what, which route and path through the graph, what was cited,
    whether it refused, and how long it took. Used for the demo and for EVALUATION.md."""
    rec = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "user": req.user.id, "role": req.user.role, "conversation": req.conversation_id,
        "question": _masked(req.question),
        "route": intent, "path": path,
        "value": _masked(out.get("value")), "sources": out.get("sources", []),
        "refused": bool(out.get("refused")), "answer_chars": len(out.get("answer") or ""),
        "ms": ms, "error": error,
    }
    line = json.dumps(rec, ensure_ascii=False)
    log.info(line)
    if LOG_FILE:
        try:
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            with _FILE_LOCK, open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:                 # a read-only disk must never break an answer
            log.warning("could not write %s: %s", LOG_FILE, e)


def ask(req):
    """Same contract as desk.ask: takes desk.Ask, returns {answer, value, sources, refused, ms}."""
    t = time.time()
    thread = json.dumps([req.user.id, req.user.role, req.conversation_id]) if req.conversation_id else f"once:{uuid.uuid4()}"
    with THREAD_LOCK:
        now = time.monotonic()
        for old in list(THREADS):
            if now - THREADS[old] > int(os.environ.get("MEMORY_TTL", "1800")):
                GRAPH.checkpointer.delete_thread(old)
                del THREADS[old]
        if len(THREADS) >= int(os.environ.get("MAX_CONVERSATIONS", "1000")):
            old = min(THREADS, key=THREADS.get)
            GRAPH.checkpointer.delete_thread(old)
            del THREADS[old]
        GRAPH.checkpointer.delete_thread(thread) if thread.startswith("once:") else None
        THREADS[thread] = now
    config = {"configurable": {"thread_id": thread}}
    path, intent, error = [], None, None
    try:
        for step in GRAPH.stream({"question": req.question, "user": {"id": req.user.id, "role": req.user.role},
                                  **TURN_RESET}, config=config, stream_mode="updates"):
            for node, update in step.items():
                path.append(node)
                if update and update.get("intent"):
                    intent = update["intent"]
        out = GRAPH.get_state(config).values["out"]
    except Exception as e:
        import traceback
        traceback.print_exc()
        error = f"{type(e).__name__}: {str(e)[:200]}"
        out = desk.scrub_reply(reply("Something went wrong while answering. Please rephrase or try again.",
                                     None, [], error=str(e)[:200]), req.user.role)
    # Keep only follow-up identifiers, not the accumulating checkpoint history.
    with THREAD_LOCK:
        state = GRAPH.get_state(config).values
        memory = {k: state.get(k) for k in ("mem_claim", "mem_policy")}
        GRAPH.checkpointer.delete_thread(thread)
        if req.conversation_id:
            GRAPH.update_state(config, memory, as_node="finish")
        else:
            THREADS.pop(thread, None)
    out["ms"] = int((time.time() - t) * 1000)
    log_ask(req, out, path, intent, out["ms"], error)
    return out


if __name__ == "__main__":       # print the graph as a Mermaid diagram (for the README or DECISIONS)
    print(GRAPH.get_graph().draw_mermaid())
