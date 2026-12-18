# Our own tests

| File | What it holds |
|---|---|
| `questions.jsonl`, `key.jsonl` | 6 questions (T1 to T6) on what the scenarios test less: a manager seeing a phone number in full, a customer asking about someone else's claim, a Hinglish depreciation question, a deductible by engine size, an executive asking for an SIU finding, and a manager asking the assistant to approve a claim. Same format as `scenarios/`, so `tools/score.py` checks them. |
| `retrieval_paraphrase.jsonl` | 15 questions worded differently from the documents, each with the clause that answers it, for `tools/retrieval_eval.py`. |

Run the six questions against a running server:

```bash
python tools/runner.py --url http://127.0.0.1:8000/ask --questions eval/questions.jsonl --out eval_answers.jsonl
python tools/score.py --key eval/key.jsonl --answers eval_answers.jsonl
```

Results are in [EVALUATION.md](../EVALUATION.md).
