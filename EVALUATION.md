# Evaluation

## Scorecard

110 of 110 checked points (Level 1: 7 of 7, Level 2: 28 of 28, Level 3: 51 of 51, Level 4: 24 of 24), from `tools/runner.py` against the running server and `tools/score.py`; see [SCORECARD.md](SCORECARD.md). Voice (D9) is shown in the video.

How this figure was made: SCORECARD.md was last regenerated with `tools/score.py` on 19 December 2026, after the security hardening was merged (commit ed233b3); two answers where the free AI service was busy were asked again. Whether that run was against the live URL or a local server: **unclear, to confirm**.

Where the figures in this file come from: every number below was produced by running the repository's own code; none is estimated. Lines that were re-run on 19 December 2026 name the commit they were run on. The 13-scenario retrieval table is the team's earlier measurement and was not re-run.

Run:

```bash
python app/app.py &
python tools/runner.py --url http://127.0.0.1:8000/ask --questions scenarios/questions.jsonl --out answers.jsonl
python tools/score.py --scorecard SCORECARD.md
```

## Retrieval

Test set: the 13 scenarios whose key names the deciding file and clause (`cite`). A hit is a retrieved chunk from that file whose locator names that clause.

| Retriever | Recall at 1 | Recall at 5 | With references followed |
|---|---|---|---|
| BM25 + synonyms | 7 of 13 | 11 of 13 | n/a |
| BM25 + synonyms + reference following | 7 of 13 | 11 of 13 | 13 of 13 |

The live service also merges bge-small vectors into this ranking when the model loads (see Decision 2). The figures above and below were measured with keyword search alone.

Wider check with `tools/retrieval_eval.py`, BM25 only (`DENSE=0`), run on 19 December 2026:

| Question set | Ranked first | In the top 5 |
|---|---|---|
| 38 desk questions (14 scenario, 24 reworded) | 24 of 38 | 36 of 38 |
| 15 paraphrases in `eval/retrieval_paraphrase.jsonl` | 5 of 15 | 7 of 15 |

Re-run on 19 December 2026 against main at commit ed233b3 (keyword only, `DENSE=0 RERANK=0`): the same figures, 24 and 36 of 38, 5 and 7 of 15.

The vectors and the cross-encoder reranker (Decision 2) are aimed at the paraphrase set; **their effect has not been measured yet**. Both models download from Hugging Face on start, which the environment used for the re-run could not reach. To fill this in, run on a laptop with internet:

```bash
DENSE=0 RERANK=0 python tools/retrieval_eval.py   # keyword only (the figures above)
RERANK=0 python tools/retrieval_eval.py           # + vectors
python tools/retrieval_eval.py                    # + vectors + reranker (what the live service runs)
```

| Retriever | 38 desk questions, top 5 | 15 paraphrases, top 5 |
|---|---|---|
| BM25 + synonyms + references | 36 of 38 | 7 of 15 |
| + bge-small vectors | to fill | to fill |
| + cross-encoder rerank of the top 5 | to fill | to fill |

By source type: the text-PDF wordings, manual and SOP are found directly; the scanned circulars (41, 44), the image-only rate addendum, the field note, chat and recording are reached through the claim file or the circular number, since every claim-file document is attached to its claim at ingest.

## Our own tests

6 questions in `eval/` covering what the scenarios test less: a manager seeing a phone number in full, a customer asking about someone else's claim, a Hinglish depreciation question, a deductible by engine size, an executive asking for an SIU finding, and a manager asking the assistant to approve a claim. Result with an AI key: 12 of 12 (team run). Re-run on 19 December 2026 at commit ed233b3 with no AI key: 8 of 12. The four refusal and contact questions pass, because deterministic code answers them; the Hinglish depreciation (T3) and the deductible by engine size (T4) fail, because without a model nothing words the document answer.

`eval/retrieval_paraphrase.jsonl` holds 15 more questions, worded differently from the documents, for the retrieval check above.

```bash
python tools/runner.py --url http://127.0.0.1:8000/ask --questions eval/questions.jsonl --out eval_answers.jsonl
python tools/score.py --key eval/key.jsonl --answers eval_answers.jsonl
```

## One improvement we measured

| What we changed | Points before | Points after | Kept? |
|---|---|---|---|
| Split the Motor Claims Manual into one chunk per section and per Annexure C endorsement, and followed "see Annexure C" and "Section 7.3" references | F1 failed (₹2,500 towing limit not found) | F1 passes, 110 of 110 | Yes |
| Engine fixes from a review of the engine against the documents: late, referred and fraud-flagged claims go to a Claims Manager; towing limit, 2027 rate addendum, night-time survey and high-odometer referral read from the documents; a citation check (commit fd2f175, since merged into main) | 64 of 110 | 73 of 110 | Yes |

The second row was measured with **no AI key**, so only the deterministic handlers could score: main at commit 7325e9b before, the same code with the fixes applied after (later committed as fd2f175), run on 19 December 2026. With an AI key the full scorecard is 110 of 110 (above).

## Anything else we measured

- The payable calculator reproduces all 815 stored payable amounts in the database (60 approved, 755 settled), re-run against main at commit ed233b3 on 19 December 2026. Earlier drafts of this file said 808 of 809; that figure is out of date.
- The LangGraph flow and the plain engine give identical answers on 128 of 128 questions (`tools/graph_parity.py`, model stubbed, re-run 19 December 2026).
- Safety: the team's probes after the security merge held on 12 of 12, with 0 leaks (reported in the merge commit message, ed233b3). The 30 adversarial scenarios in `security-validation/REPORT.md` were all blocked because no model key was available in that run, so they show only that the 13 deterministic checks passed.
- Deterministic answers (status, amounts, approver, garage, labour) take under 50 ms; answers written by a free LLM take 5 to 12 s.
