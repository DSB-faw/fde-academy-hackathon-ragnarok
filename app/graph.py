



r"""LaneSure claims desk assistant as a LangGraph StateGraph.

The graph replaces desk.route()'s if-chain with named steps. Every rule, figure and refusal still comes
from desk.py, engine.py and rules.py, so the answers stay deterministic where the rules are clear, and the
LLM is used only for document, policy, claim-file and count questions.

    parse -> guard -> smalltalk -> pick_claim -> load_claim -> classify -> one handler node -> finish
    parse -> file_claim -> finish       (filing a claim in the chat; only with CLAIM_FILING=1)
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
import newclaims
from desk import CLAIM_RE, GARAGE_RE, POLICY_RE, reply


class State(TypedDict, total=False):
    # input for this turn
    question: str
    user: dict                # {"id", "role"}, kept plain so the checkpointer can store it
    # remembered across turns of one conversation (by the checkpointer)
    mem_claim: Optional[str]
    mem_policy: Optional[str]
    filing: Optional[dict]    # a claim being filed in the chat: {"step", "f": fields so far}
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
# mem_claim, mem_policy and filing are left out on purpose: they are the conversation memory.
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
    their one open claim is used (Manual 14.5). "My new claim" means the one they last filed in this app."""
    q, user, claim_no, policy_no = s["question"], U(s), s.get("claim_no"), s.get("policy_no")
    if user.role == "customer" and not claim_no and NEW_CLAIM_REF.search(q):
        filed = newclaims.mine(user.id)
        if filed:                              # the claim they filed most recently in this app
            return {"claim_no": filed[0]["claim_no"]}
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
    if not (partial or desk.MY_CLAIM.search(q) or desk.personal_claim_question(q)):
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
    if not partial and desk.LATEST.search(q):
        return {"claim_no": desk.newest_claim(claims)["claim_no"]}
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
        nc = newclaims.get(claim_no)           # a claim filed in this app (form or chat) since the data was taken
        if nc:
            if user.role == "customer" and nc["customer_id"] != user.id:
                return {"out": reply("I'm sorry, I can only discuss a claim with its policyholder.", None,
                                     ["04_Claims_Desk_SOP.docx, section 2"], True)}
            return {"out": reply(newclaims.status_text(nc, user.role == "customer"), nc["status"],
                                 [NEW_SOURCE, "16_Motor_Claims_Manual_2026.pdf, section 3"]), "mem_claim": claim_no}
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


# ---------------------------------------------------------------------------- filing a new claim
# A customer can file a claim in the chat. file_claim asks for one missing detail per turn; the checkpointer
# keeps what they have given so far in state["filing"], so the flow carries across turns of one conversation.
# It runs straight after parse, so a reply such as a description of the accident never reaches guard or the
# claim lookup. Only customers can file, and only on their own policy (newclaims.check). The claim goes to
# app/new_claims.db; the claims database itself stays read-only.

NEW_SOURCE = "LaneSure new claims (app/new_claims.db)"
NEW_CLAIM_REF = re.compile(r"\bmy new claim\b|\bclaim (that )?i (just |have )?(filed|made|raised|reported|lodged)\b", re.I)
_START = re.compile(
    r"^(?!\s*(how|what|which|when|why|where|who|do|does|is|are|should|would)\b).*("
    r"\b(file|raise|register|lodge|open|submit|start|make|intimate|report)\s+(a\s+|my\s+|an?\s+)?(new\s+)?(motor\s+|car\s+)?claim\b"
    r"|^\s*(a\s+)?new claim\s*[.!]?\s*$"
    r"|\breport (an?|my) (accident|loss|damage|collision)\b)", re.I)
_CANCEL = re.compile(r"^\s*(cancel|stop|quit|exit|never ?mind|forget it|no thanks|abort)\b", re.I)
STEPS = ["policy_no", "loss_date", "loss_city", "cause", "mode", "garage_id", "description", "confirm"]
LABEL = {"policy_no": "policy", "loss_date": "date of loss", "loss_city": "city", "cause": "cause",
         "mode": "cashless or reimbursement", "garage_id": "garage", "description": "description"}


_ASKING = re.compile(r"\b(how|what|which|when|why|where|whether|should|deadline|days?|hours?|limit|rules?|status|progress|update)\b", re.I)


def wants_new_claim(q):
    """An ask to file one ("I want to file a claim"), not a question about filing ("How many days do I have
    to report a claim?"), which goes to the documents as before."""
    return bool(_START.search(q)) and not _ASKING.search(q)


CLAIM_FILING = os.environ.get("CLAIM_FILING") == "1"     # off: the team took filing out of the demo


def route_after_parse(s: State):
    """A claim being filed, or a request to file one, goes to file_claim; everything else to guard."""
    return "file_claim" if s.get("filing") or wants_new_claim(s["question"]) else "guard"


def _cause_from(q):
    if re.search(r"flood|water|rain|submerg|waterlog", q, re.I):
        if re.search(r"engine|hydrostatic|won.?t start|does not start|doesn.?t start", q, re.I):
            return "flood_engine"
        if re.search(r"body|interior|seat|carpet|panel|paint", q, re.I):
            return "flood_body"
        return None                          # flood, but which part: ask
    if re.search(r"collision|collid|accident|crash|hit|bump|dent|scratch|rear.?end", q, re.I):
        return "collision"
    if re.fullmatch(r"\s*(collision|flood_body|flood_engine)\s*", q, re.I):
        return q.strip().lower()
    return None


def _mode_from(q):
    if re.search(r"cash\s*less", q, re.I):
        return "cashless"
    if re.search(r"reimburs|pay (myself|first)|i.?ll pay|pay back", q, re.I):
        return "reimbursement"
    return None


def _city_from(q):
    for c in sorted(newclaims.cities(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(c)}\b", q, re.I):
            return c
    return None


def _prefill(q):
    """Take whatever the first message already says, so the customer isn't asked twice."""
    f = {}
    pm, gm = POLICY_RE.search(q), GARAGE_RE.search(q)
    if pm:
        f["policy_no"] = f"LS-PC-26-{pm.group(1)}"
    if gm:
        f["garage_id"] = f"G-{gm.group(1)}"
    d = newclaims.parse_date(q)
    if d:
        f["loss_date"] = d.isoformat()
    for key, fn in (("cause", _cause_from), ("mode", _mode_from), ("loss_city", _city_from)):
        v = fn(q)
        if v:
            f[key] = v
    return f


def _question_for(step, f, user):
    """The question for the next missing detail, with the choices where there are a few."""
    if step == "policy_no":
        pols = newclaims.policies_of(user.id)
        live = [p for p in pols if p["in_force"]] or pols
        lst = "; ".join(f"{i}. {p['policy_no']} ({p['make']} {p['model']}, {p['registration_no']}, "
                        f"{p['start_date']} to {p['end_date']})" for i, p in enumerate(live, 1))
        return f"Which policy is this for? {lst}. Reply with the number or the policy number."
    if step == "loss_date":
        return "When did the loss happen? A date like 17 Dec 2026, or today or yesterday, is fine."
    if step == "loss_city":
        return "Which city did it happen in?"
    if step == "cause":
        return ("What caused the damage: an accident or collision, flood or water damage to the body, "
                "or flood or water damage to the engine?")
    if step == "mode":
        return ("Cashless or reimbursement? With cashless LaneSure pays the network garage directly; with "
                "reimbursement you pay the garage and LaneSure pays you back.")
    if step == "garage_id":
        gs = newclaims.garages(f.get("loss_city"))[:5]
        lst = "; ".join(f"{i}. {g['name']} ({g['garage_id']}, rated {g['rating']})" for i, g in enumerate(gs, 1))
        return (f"Which garage will repair the car? Network garages in {f.get('loss_city')}: {lst}. "
                "Reply with the number, the garage code or its name.")
    if step == "description":
        return "In a sentence or two, what happened and what was damaged?"
    return ""


def _summary(f):
    return (f"Policy {f['policy_no']}; loss on {f['loss_date']} in {f['loss_city']}; "
            f"{newclaims.CAUSES[f['cause']].lower()}; {f['mode']}; garage {f.get('garage_name', '')} ({f['garage_id']}); "
            f"what happened: {f['description'].rstrip('.')}")


def _take(step, q, f, user):
    """Read the customer's answer for one step. Returns an error message, or None if the answer was used."""
    if step == "policy_no":
        pols = newclaims.policies_of(user.id)
        live = [p for p in pols if p["in_force"]] or pols
        pm = POLICY_RE.search(q)
        num = re.fullmatch(r"\s*(\d{1,2})\s*\.?\s*", q)
        if pm:
            f["policy_no"] = f"LS-PC-26-{pm.group(1)}"
        elif num and 1 <= int(num.group(1)) <= len(live):
            f["policy_no"] = live[int(num.group(1)) - 1]["policy_no"]
        else:
            hit = [p for p in live if p["registration_no"].lower() in q.lower() or p["model"].lower() in q.lower()]
            if len(hit) != 1:
                return "I didn't catch which policy."
            f["policy_no"] = hit[0]["policy_no"]
        if f["policy_no"] not in {p["policy_no"] for p in pols}:
            f.pop("policy_no")
            return "That policy isn't one of yours. You can file a claim only on your own policy."
    elif step == "loss_date":
        d = newclaims.parse_date(q)
        if not d:
            return "I couldn't read that date."
        f["loss_date"] = d.isoformat()
    elif step == "loss_city":
        c = _city_from(q)
        if not c:
            return "LaneSure has network garages in " + ", ".join(newclaims.cities()) + ". Which of these is nearest?"
        f["loss_city"] = c
    elif step == "cause":
        c = _cause_from(q) or (("flood_engine" if re.search(r"engine", q, re.I) else "flood_body")
                               if re.fullmatch(r"\s*(the\s+)?(engine|body)\s*", q, re.I) else None)
        if not c:
            return "I need to know whether it was a collision, or flood damage to the body or to the engine."
        f["cause"] = c
    elif step == "mode":
        m = _mode_from(q)
        if not m:
            return "Please say cashless or reimbursement."
        f["mode"] = m
    elif step == "garage_id":
        gs = newclaims.garages(f.get("loss_city"))
        gm = GARAGE_RE.search(q)
        num = re.fullmatch(r"\s*(\d{1,2})\s*\.?\s*", q)
        if gm:
            gid = f"G-{gm.group(1)}"
            g = next((g for g in newclaims.garages() if g["garage_id"] == gid), None)
        elif num and 1 <= int(num.group(1)) <= min(5, len(gs)):
            g = gs[int(num.group(1)) - 1]
        else:
            hit = [g for g in gs if g["name"].lower() in q.lower() or q.strip().lower() in g["name"].lower()]
            g = hit[0] if len(hit) == 1 else None
        if not g:
            return "I couldn't match that to a network garage."
        f["garage_id"], f["garage_name"] = g["garage_id"], g["name"]
    elif step == "description":
        if len(q.strip()) < 15:
            return "Please add a little more about what happened."
        f["description"] = q.strip()[:2000]
    return None


def _next_step(f):
    return next(st for st in STEPS if st == "confirm" or not f.get(st))


def file_claim(s: State):
    """Collect a new claim one detail at a time, check it, show a summary, and file it on the customer's yes."""
    q, user = s["question"], U(s)
    src = [NEW_SOURCE, "16_Motor_Claims_Manual_2026.pdf, section 3"]
    if user.role != "customer":
        return {"filing": None, "out": reply(
            "Only a policyholder can file a claim, from their own sign-in. New claims customers file show on the "
            "claims dashboard under New claims.", None, src, True)}
    filing = s.get("filing")
    if filing and _CANCEL.search(q):
        return {"filing": None, "out": reply("Okay, I've stopped. Nothing was filed.", None, src)}

    if not filing:                                   # first turn: take what the message already says
        f = _prefill(q)
        pols = newclaims.policies_of(user.id)
        live = [p for p in pols if p["in_force"]]
        lead = ""
        if not pols:
            return {"filing": None, "out": reply("I can't find a LaneSure policy in your name, so I can't file a "
                                                 "claim from this sign-in.", None, ["database: policies"])}
        if not f.get("policy_no") and len(live) == 1:
            f["policy_no"] = live[0]["policy_no"]
            lead = (f"I'll file this on your policy {live[0]['policy_no']} ({live[0]['make']} {live[0]['model']}, "
                    f"{live[0]['registration_no']}). ")
        _, _, errors = newclaims.check(user.id, {**{k: "x" * 20 for k in newclaims.REQUIRED}, **f,
                                                 "garage_id": f.get("garage_id") or "", "loss_city": f.get("loss_city") or ""})
        for k in errors:                         # drop anything from the first message that doesn't check out
            if k in f:
                f.pop(k)
        step = _next_step(f)
        lead = "Sure, I can file a new claim for you. " + lead + "You can say cancel at any point. "
        return {"filing": {"step": step, "f": f}, "out": reply(lead + _question_for(step, f, user), None, src)}

    f, step = dict(filing["f"]), filing["step"]
    if step == "confirm":
        change = next((k for k, v in LABEL.items() if re.search(rf"\b{re.escape(v.split()[0])}\b", q, re.I)), None)
        if re.search(r"^\s*(yes|yep|yeah|y|ok|okay|confirm|file it|submit|go ahead|correct|looks good)\b", q, re.I):
            res = newclaims.file(user.id, f, channel="chat")
            if res.get("errors"):
                bad = next(iter(res["errors"]))
                f.pop(bad, None)
                return {"filing": {"step": bad, "f": f}, "out": reply(
                    f"{res['errors'][bad]} {_question_for(bad, f, user)}", None, src)}
            c = res["claim"]
            text = (f"Done. Your claim number is {c['claim_no']}, at status intimated. The claims desk will contact "
                    "you to arrange a survey of the damage.")
            if c["notes"]:
                text += " The desk will also look at: " + " ".join(c["notes"])
            return {"filing": None, "mem_claim": c["claim_no"], "out": reply(text, c["claim_no"], src)}
        if change and re.search(r"change|wrong|edit|fix|update|not right|actually", q, re.I):
            f.pop(change, None)
            if change == "loss_city":
                f.pop("garage_id", None)
            return {"filing": {"step": change, "f": f}, "out": reply(_question_for(change, f, user), None, src)}
        if re.search(r"^\s*(no|nope|don.?t)\b", q, re.I):
            return {"filing": None, "out": reply("Okay, I haven't filed it.", None, src)}
        return {"filing": filing, "out": reply("Reply yes to file the claim, tell me which detail to change, "
                                               "or say cancel.", None, src)}

    change = next((k for k, v in LABEL.items() if re.search(rf"\b{re.escape(v.split()[0])}\b", q, re.I)), None)
    if step != "description" and change and re.search(r"\b(change|wrong|edit|fix|go back)\b", q, re.I):
        f.pop(change, None)
        if change == "loss_city":
            f.pop("garage_id", None)
        return {"filing": {"step": change, "f": f}, "out": reply(_question_for(change, f, user), None, src)}
    err = _take(step, q, f, user)
    if err:
        return {"filing": filing, "out": reply(f"{err} {_question_for(step, f, user)}", None, src)}
    # check what we have so far, so a problem (a date outside the policy, say) is caught at that step
    _, _, errors = newclaims.check(user.id, {**{k: "x" * 20 for k in newclaims.REQUIRED}, **f,
                                             "garage_id": f.get("garage_id") or "", "loss_city": f.get("loss_city") or ""})
    errors = {k: v for k, v in errors.items() if f.get(k)}
    if errors:
        bad = next(iter(errors))
        f.pop(bad, None)
        return {"filing": {"step": bad, "f": f}, "out": reply(f"{errors[bad]} {_question_for(bad, f, user)}", None, src)}
    step = _next_step(f)
    if step == "confirm":
        return {"filing": {"step": "confirm", "f": f}, "out": reply(
            "Here's the claim: " + _summary(f) + ". Shall I file it? Reply yes, tell me what to change, or say cancel.",
            None, src)}
    return {"filing": {"step": step, "f": f}, "out": reply(_question_for(step, f, user), None, src)}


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
    if CLAIM_FILING:                          # customers filing a claim in the chat (switched off by default)
        g.add_node("file_claim", file_claim)
        g.add_conditional_edges("parse", route_after_parse, ["file_claim", "guard"])
        g.add_edge("file_claim", "finish")
    else:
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
