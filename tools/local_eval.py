"""Run the scenario questions straight through the app's router (no HTTP) and score them.
python tools/local_eval.py [ids...]"""
import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("MEDIA_RETRIES", "0")
import app as A
import score as S
key = {json.loads(l)["id"]: json.loads(l) for l in open("scenarios/key.jsonl")}
qs = [json.loads(l) for l in open("scenarios/questions.jsonl")]
only = set(sys.argv[1:])
rows = []
for q in qs:
    if only and q["id"] not in only and q["scenario"] not in only:
        continue
    t = time.time()
    out = A.ask(A.Ask(question=q["question"], user=A.User(**q["user"]), conversation_id=q.get("conversation_id")))
    ok, why = S.check(key[q["id"]]["expect"], out)
    rows.append({"id": q["id"], "response": out, "latency_ms": int((time.time() - t) * 1000)})
    print(("PASS " if ok else "FAIL ") + q["id"], why, "|", json.dumps({k: out[k] for k in ("value", "sources", "refused")}, ensure_ascii=False)[:300])
    if not ok:
        print("     ", out["answer"][:400].replace("\n", " "))
json.dump(rows, open("/tmp/local_answers.json", "w"))
if not only:
    summ, _ = S.score([json.loads(l) for l in open("scenarios/key.jsonl")], rows)
    print(summ)
