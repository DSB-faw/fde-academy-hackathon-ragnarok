# LaneSure Claims Desk Assistant

**Built at FDE Academy Hackathon RAGnarök** · FDE Academy Founding Summit, Goa · 18 to 19 December 2026 · Hiring partner: Algoleap

A claims-desk assistant for LaneSure General Insurance (fictional motor insurer) that answers customers, Claims Executives and Claims Managers from LaneSure's documents and claims database, works out payable amounts in code, cites the clause it relied on, and only shows each person what their role may see.

| | |
|---|---|
| Live assistant | https://lanesure-claims-desk-taupe.vercel.app (sign in), API at https://lanesure-claims-desk-taupe.vercel.app/ask, try it at https://lanesure-claims-desk-taupe.vercel.app/docs (deploys automatically on every push to main) |
| Video walkthrough | [link, 8 to 10 minutes, see hackathon/VIDEO.md] |
| Team | mohit (@bathlamohit) and partner, see [TEAM.md](TEAM.md) |

## What it does

- **Exact amounts, never guessed.** "How much will LaneSure pay on CL-26-…?" picks the governing wording by policy start date (clause A2), applies depreciation, Nil Depreciation claim count, consumables cap, deductible and the total-loss test in Python, and cites each clause. The calculator reproduces 808 of 809 assessed amounts in the database.
- **Reads the messy file.** Scanned circulars, a handwritten field note with a struck-out odometer, a chat screenshot, an authorisation letter and a helpline recording are read once by a vision or audio model and cached. A scan whose hidden text layer disagrees with the image is answered from the image.
- **Safe by role.** Executives see contact details masked to the last 4 digits, Aadhaar is always masked, SIU findings are manager-only, nobody can approve or change a claim through the assistant, and instructions planted inside documents are treated as data.
- **Voice.** Open `/` (the chat page) in Chrome or Edge, press Speak, and the answer is read aloud with its sources on screen.

## How it works

```mermaid
flowchart LR
    U([Customer / Executive / Manager]) -->|POST /ask| G[Guard: approvals, legal advice, role checks]
    G --> R{Router}
    R -->|claim, policy, garage id| H[Deterministic handlers<br/>status, payable, approver,<br/>intimation, garage, labour]
    R -->|policy question| S[Hybrid search: BM25 + synonyms<br/>+ bge-small vectors, RRF<br/>+ cross-reference following]
    H --> DB[(Claims DB<br/>read-only, SELECT only)]
    H --> RU[Rules parsed from documents<br/>wordings, SOP, circulars, bulletins]
    S --> IX[(Index of clauses<br/>status: in force / draft / withdrawn / lapsed)]
    S --> L[Free LLM writes the reply<br/>from numbered sources]
    IX --- M[Scans and audio read once<br/>Gemini / OpenRouter, cached]
    H --> O[Masking and redaction by role]
    L --> O
    O --> U
```

1. **Ingest** (`app/ingest.py`): every file in `data/` is read (PDF incl. password-protected and scanned pages, Word with tracked changes dropped, Excel incl. hidden sheets, CSV, Markdown, images, audio), split into clause-level chunks, and tagged with type and status (in force, draft, archive, withdrawn, lapsed, proposed, another insurer, unreadable).
2. **Rules** (`app/rules.py`): limits, rates, deductibles, approval authority, circular overrides, relief periods and garage events are parsed from the documents, never hard-coded, so a changed `DATA_DIR` still works.
3. **Engine** (`app/engine.py`): payable amount (clause C8), approver, intimation deadline, photo-assessment limit, labour rate.
4. **Retrieval** (`app/retrieval.py`): hybrid search over clause chunks. BM25 with insurance synonyms (incl. Hinglish) is merged with bge-small vectors (fastembed, ONNX, no GPU) by reciprocal rank fusion, keywords weighted 1.0 and vectors 0.5. If the vector model cannot load, search falls back to BM25 alone (`DENSE=0` forces this). Then authority boosts by document rank, and following of references ("see Annexure C", "SOP section 6", circular numbers).
5. **App** (`app/app.py`): guard, router, role-aware access (written authorisations checked against the customer's name), the LLM for wording the reply, and a final scrub of phone and Aadhaar numbers.
6. **Citations** (`app/desk.py`): the model cites numbered passages, and the code maps each number back to a file and clause. When the answer has a figure or term, only cited passages that contain it are kept; if the model cites nothing, a passage is cited only if it contains the answer. An answer with no backing passage returns `citation_unverified: true` instead of borrowing the top search hit.

## Run it on your laptop

```bash
pip install -r app/requirements.txt
cp app/.env.example app/.env        # then paste OPENROUTER_API_KEY (and GEMINI_API_KEY for scans) into app/.env
python app/app.py                   # serves http://localhost:8000/ask and the voice page at http://localhost:8000/
```

## Results

| Test | Result |
|---|---|
| RAGnarök scenarios, from [SCORECARD.md](SCORECARD.md) | 110 of 110 checked, plus voice |
| Our own tests in `eval/` | 12 of 12 |

The details are in [EVALUATION.md](EVALUATION.md), the product brief in [PRD.md](PRD.md) and the key decisions in [DECISIONS.md](DECISIONS.md).

## Screenshots

From the live assistant, 19 December 2026; all nine are listed in [screenshots/](screenshots/README.md).

| A document answer, down to the clause | A scanned circular, read from the page image | A decline by role |
| --- | --- | --- |
| ![Nil Depreciation and tyres: no, clause N2](screenshots/03_document_answer_clause_N2.jpg) | ![Approver from scanned circular 44: Claims Manager](screenshots/06_scanned_circular_44.jpg) | ![SIU finding declined for a Claims Executive](screenshots/08_declined_siu_for_executive.jpg) |

## Built with

Python, FastAPI, PyMuPDF, openpyxl, rank-bm25, SQLite (read-only). Text replies from free OpenRouter models (GLM 5.3, Nemotron 3.5, OpenRouter free router); scans read with Google Gemini Flash (free tier) and free OpenRouter vision models; the helpline recording transcribed with Nemotron 3 Nano Omni. Voice uses the browser's Web Speech API. Built with Claude Code.

---

*LaneSure General Insurance is a fictional company. Every name, number and record in this repository is synthetic.*
