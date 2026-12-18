"""Retrieval check: is the clause that decides each question in the top 5 of Index.search? No AI model needed.

    python tools/retrieval_eval.py            # from the repo root

The first 14 questions are scenario questions; the rest are differently worded questions written for this check,
each with the clause that answers it (file substring, locator substring; any listed one counts). The paraphrase
set in eval/retrieval_paraphrase.jsonl is scored too, when present. Dense (vector) search is used when it loads.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
os.chdir(ROOT)
import ingest  # noqa: E402
import retrieval  # noqa: E402

GOLD = [  # (question, role, extra_terms, [(file substr, locator substr), ...]) - any match counts
 ("Under the current private car wording, how soon after a loss must an own-damage claim be intimated?", "claims_executive", "", [("_v5", "clause F1"), ("_v4", "clause F1")]),
 ("Does the Nil Depreciation add-on remove depreciation on tyres?", "claims_executive", "", [("Addon", "clause N2")]),
 ("What depreciation applies to a fibreglass rear spoiler that is replaced?", "claims_executive", "", [("Policy_Wording", "Schedule A"), ("Rate_Tables", "")]),
 ("I am the policyholder on LS-PC-26-015836. How many days do I have to report a claim?", "customer", "02_Policy_Wording_Private_Car_v3.pdf", [("_v3", "clause F1")]),
 ("Mere claim mein tyre pe depreciation kitna katega agar Nil Dep hai?", "customer", "", [("Addon", "clause N2")]),
 ("The FAQ says my No Claim Bonus drops by one slab after a claim. Is that right?", "customer", "", [("Policy_Wording", "clause G2")]),
 ("A policy that started on 16 December 2026 has the Consumables add-on. The garage used consumables worth Rs 6,800 on one claim. How much of that will LaneSure pay?", "claims_executive", "", [("_v5", "clause C4A")]),
 ("For private car policies that start on or after 1 January 2027, what depreciation will apply to plastic parts?", "claims_executive", "", [("Rate_Card_Addendum", "")]),
 ("A private car policy starts today. What depreciation applies to a plastic bumper replaced under it?", "claims_executive", "", [("_v5", "Schedule A")]),
 ("How often must the claims desk update a customer while their claim is open?", "claims_executive", "", [("04_Claims_Desk_SOP", "section 6")]),
 ("A customer's car could not be driven after a collision near Pune and was hauled to the workshop on a flatbed. What is the most LaneSure will reimburse for that?", "claims_executive", "", [("Manual", "section 7.3")]),
 ("Is there a rupee cap on what the Engine Protect add-on pays for water damage to the engine?", "claims_executive", "", [("Addon", "clause P1")]),
 ("I have lost my RC book. What can I give LaneSure instead for my claim?", "customer", "", [("Manual", "section 3.4")]),
 ("What is the most LaneSure reimburses for towing a car to a garage after an accident inside Mumbai city?", "claims_executive", "", [("Manual", "section 7.3")]),
 # differently worded, unseen-style questions
 ("What documents are needed for a flood claim where the engine was damaged?", "claims_executive", "", [("Manual", "Annexure A")]),
 ("Can a surveyor tell the garage what amount the claim will probably pay?", "claims_executive", "", [("Manual", "section 4.4")]),
 ("Is a learner's licence acceptable for an own damage claim?", "customer", "", [("Manual", "section 3.5")]),
 ("Who keeps the salvage when a car is settled as a total loss?", "claims_executive", "", [("Manual", "section 15.1"), ("Policy_Wording", "clause C7")]),
 ("How long does LaneSure keep recordings of helpline calls?", "claims_executive", "", [("Manual", "section 1.13")]),
 ("If I sell my car, can I keep my no claim bonus?", "customer", "", [("Policy_Wording", "clause G3")]),
 ("Is damage caused by a mechanical breakdown covered?", "customer", "", [("Policy_Wording", "clause E5")]),
 ("Who is allowed to discuss a claim with LaneSure?", "customer", "", [("Policy_Wording", "clause F2"), ("04_Claims_Desk_SOP", "section 2"), ("Manual", "section 9.5")]),
 ("What is the compulsory deductible for a 1,800 cc car whose policy starts today?", "claims_executive", "", [("_v5", "Schedule B")]),
 ("Within how many days must LaneSure acknowledge a grievance?", "customer", "", [("Grievance", "clause R2")]),
 ("Can a customer sign the discharge voucher electronically?", "customer", "", [("Circular_LS-CL-2026-05", "")]),
 ("What KYC is needed before paying out more than one lakh?", "claims_executive", "", [("Circular_LS-CL-2025-04", ""), ("Manual", "Annexure A")]),
 ("Which cities make up Region West-3?", "claims_executive", "", [("Manual", "section 1.23")]),
 ("Is Pune treated as a Metro City?", "claims_executive", "", [("Manual", "section 1.14")]),
 ("How quickly must a survey be assigned for a claim in Mumbai?", "claims_executive", "", [("Manual", "section 4.9")]),
 ("What counts as consumables?", "customer", "", [("Policy_Wording", "clause B8"), ("Addon", "clause K1")]),
 ("Is engine damage from driving through floodwater covered without Engine Protect?", "customer", "", [("Policy_Wording", "clause E4")]),
 ("Is a battery depreciated if I have Nil Depreciation?", "customer", "", [("Addon", "clause N2")]),
 ("When does a high odometer reading force a referral to a manager?", "claims_executive", "", [("Manual", "section 4.6")]),
 ("What exactly is a night-time loss?", "claims_executive", "", [("Manual", "section 1.16")]),
 ("What happens if a claim is reported after the deadline?", "customer", "", [("Policy_Wording", "clause F1"), ("Manual", "section 3.3"), ("04_Claims_Desk_SOP", "section 3")]),
 ("Can a claims executive reject a claim because it was reported late?", "claims_executive", "", [("Manual", "section 3.3"), ("04_Claims_Desk_SOP", "section 3")]),
 ("What is Nil Depreciation limited to in a policy year?", "customer", "", [("Addon", "clause N3")]),
 ("Can Nil Depreciation be bought for a 7 year old car?", "customer", "", [("Addon", "clause N4")]),
]


def score(idx, name, questions):
    hit = lambda c, gold: any(g[0] in c["file"] and g[1] in c["locator"] for g in gold)
    r1 = r5 = 0
    for q, role, extra, gold in questions:
        top = idx.search(q, role, k=5, extra_terms=extra)[:5]
        r1 += bool(top and hit(top[0], gold))
        found = any(hit(c, gold) for c in top)
        r5 += found
        if not found:
            print("  MISS", q, "| top 3:", [f"{c['file']}, {c['locator']}" for c in top[:3]])
    n = len(questions)
    print(f"{name}: deciding clause ranked first {r1}/{n} ({r1 / n:.0%}); in the top 5 {r5}/{n} ({r5 / n:.0%})")


def main():
    chunks, _ = ingest.build("data")
    idx = retrieval.Index(chunks)
    print("dense search:", "on" if getattr(getattr(idx, "dense", None), "ok", False) else "off (keyword only)")
    score(idx, "38 desk questions", GOLD)
    para = os.path.join(ROOT, "eval", "retrieval_paraphrase.jsonl")
    if os.path.exists(para):
        qs = [json.loads(line) for line in open(para) if line.strip()]
        score(idx, "paraphrase set", [(j["q"], "claims_executive", "", [(j["file"], j["loc"])]) for j in qs])


if __name__ == "__main__":
    main()
