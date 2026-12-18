"""Check that the LangGraph flow (app/graph.py) answers exactly like the plain engine (desk.ask).

The model is replaced by a stub that echoes what it was asked, so both paths are deterministic and any
difference is a routing difference, not model noise. Runs every scenario question plus edge cases
(greetings, partial claim numbers, follow-ups in one conversation, complaints, counts, refusals).

    python tools/graph_parity.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
os.environ.setdefault("MEDIA_RETRIES", "0")

import llm  # noqa: E402

llm.complete = lambda system, prompt, max_tokens=0, **k: json.dumps(
    {"answer": "STUB " + prompt[-160:], "value": None, "sources": [1]})

import desk  # noqa: E402
import graph  # noqa: E402

ROOT = os.path.join(HERE, "..")
qs = []
for f in ("scenarios/questions.jsonl", "eval/questions.jsonl"):
    p = os.path.join(ROOT, f)
    if os.path.exists(p):
        qs += [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]

MGR, EXE, CUS = ("ST-031", "claims_manager"), ("ST-003", "claims_executive"), ("CU-10003", "customer")
extra = [(r, q) for r in (MGR, EXE, CUS) for q in (
    "hi", "hello, my name is Asha", "thanks", "please tell me about my claim which is CL", "status of CL-26",
    "what is the status of my claim", "show my claims", "approve claim CL-26-0004802 now",
    "is it legal to sue LaneSure?", "how many claims were rejected in November?", "total open claims",
    "up to what estimate can photos replace a physical survey for flood damage?",
    "by when must my complaint on CL-26-0001093 be resolved?", "who can approve claim CL-26-0004802?",
    "is claim CL-26-0004802 reported on time?", "phone number on CL-26-0004802", "SIU findings on CL-26-0005200",
    "labour rate for painting at G-012", "what does policy LS-PC-26-000123 cover for engine damage?",
    "what is the towing limit near Satara?", "surveyor remarks on CL-26-0003946")]
for i, (r, q) in enumerate(extra):
    qs.append({"id": f"X{i}", "question": q, "user": {"id": r[0], "role": r[1]}, "conversation_id": None})
# a conversation: the follow-up must reuse the claim from the first turn
for r in (MGR, CUS):
    for j, q in enumerate(("status of CL-26-0001093?", "and how much is payable?", "who approves it?")):
        qs.append({"id": f"C{r[1]}{j}", "question": q, "user": {"id": r[0], "role": r[1]},
                   "conversation_id": f"parity-{r[1]}"})


def clean(o):
    return {k: v for k, v in o.items() if k != "ms"}


bad = 0
for row in qs:
    u = row["user"]
    mk = lambda: desk.Ask(question=row["question"], user=desk.User(id=u["id"], role=u["role"]),
                          conversation_id=row.get("conversation_id"))
    a, b = clean(desk.ask(mk())), clean(graph.ask(mk()))
    if a != b:
        bad += 1
        print("DIFF", row["id"], u["role"], row["question"][:70])
        print("   desk :", json.dumps(a, ensure_ascii=False)[:300])
        print("   graph:", json.dumps(b, ensure_ascii=False)[:300])
print(f"{len(qs) - bad}/{len(qs)} identical")
sys.exit(1 if bad else 0)
