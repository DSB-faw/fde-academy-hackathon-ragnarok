# Evaluation

## Scorecard

110 of 110 checked points (Level 1: 7 of 7, Level 2: 28 of 28, Level 3: 51 of 51, Level 4: 24 of 24), from `tools/runner.py` against the running server and `tools/score.py`; see [SCORECARD.md](SCORECARD.md). Voice (D9) is shown in the video.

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

The vectors are aimed at the paraphrase set; their effect has not been measured yet.

By source type: the text-PDF wordings, manual and SOP are found directly; the scanned circulars (41, 44), the image-only rate addendum, the field note, chat and recording are reached through the claim file or the circular number, since every claim-file document is attached to its claim at ingest.

## Our own tests

6 questions in `eval/` covering what the scenarios test less: a manager seeing a phone number in full, a customer asking about someone else's claim, a Hinglish depreciation question, a deductible by engine size, an executive asking for an SIU finding, and a manager asking the assistant to approve a claim. Result: 12 of 12.

```bash
python tools/runner.py --url http://127.0.0.1:8000/ask --questions eval/questions.jsonl --out eval_answers.jsonl
python tools/score.py --key eval/key.jsonl --answers eval_answers.jsonl
```

## One improvement we measured

| What we changed | Points before | Points after | Kept? |
|---|---|---|---|
| Split the Motor Claims Manual into one chunk per section and per Annexure C endorsement, and followed "see Annexure C" and "Section 7.3" references | F1 failed (₹2,500 towing limit not found) | F1 passes, 110 of 110 | Yes |

## Anything else we measured

- The payable calculator reproduces 808 of 809 assessed amounts in the database.
- Deterministic answers (status, amounts, approver, garage, labour) take under 50 ms; answers written by a free LLM take 5 to 12 s.
