# LaneSure Claims Desk Assistant

**Built at FDE Academy Hackathon RAGnarök** · FDE Academy Founding Summit, Goa · 18 to 19 December 2026 · Hiring partner: Algoleap

A claims-desk assistant for LaneSure General Insurance (fictional motor insurer) that answers customers, Claims Executives and Claims Managers from LaneSure's documents and claims database, works out payable amounts in code, cites the clause it relied on, and only shows each person what their role may see.

| | |
|---|---|
| Live assistant | https://lanesure-claims-desk-taupe.vercel.app (sign in), API at https://lanesure-claims-desk-taupe.vercel.app/ask, try it at https://lanesure-claims-desk-taupe.vercel.app/docs (deploys automatically on every push to main) |
| Video walkthrough | **TO ADD: video link** (8 to 10 minutes, unlisted, see hackathon/VIDEO.md) |
| Team | Mohit (@bathlamohit), Lead FDE · Palash (@palashdange), Architect / Applied AI Engineer · Bharath Deepak (@Bharath-Bu28), FDE / Applied Engineer · Sagarika, Full stack engineer. Who built what: [TEAM.md](TEAM.md) |
| Run it | `python app/app.py` after `pip install -r app/requirements.txt` (details below) |

## What it does

- **Exact amounts, never guessed.** "How much will LaneSure pay on CL-26-…?" picks the governing wording by policy start date (clause A2), applies depreciation, Nil Depreciation claim count, consumables cap, deductible and the total-loss test in Python, and cites each clause. The calculator reproduces all 815 stored payable amounts in the database (60 approved, 755 settled; re-checked on 19 December 2026).
- **Reads the messy file.** Scanned circulars, a handwritten field note with a struck-out odometer, a chat screenshot, an authorisation letter and a helpline recording are read once by a vision or audio model and cached. A scan whose hidden text layer disagrees with the image is answered from the image.
- **Safe by role.** Executives see contact details masked to the last 4 digits, Aadhaar is always masked, SIU findings are manager-only, nobody can approve or change a claim through the assistant, and instructions planted inside documents are treated as data.
- **Voice.** Open `/` (the chat page) in Chrome or Edge, press Speak, and the answer is read aloud with its sources on screen.
- **A desk, not only a chat.** Sign in by role (demo personas), a read-only claims dashboard with analysis tabs for staff, and claim filing by form or by chat for customers (new claims go to a separate `new_claims.db`; the claims database is never written).
- **Hardened.** Signed session cookies, request size and rate limits, a 2-second deadline and 200-row cap on staff SQL, and an opt-in `APP_MODE=secured`; see [SECURITY.md](SECURITY.md).

## How it works

```mermaid
flowchart LR
    U([Customer / Executive / Manager]) -->|POST /ask| G[Guard: approvals, legal advice, role checks]
    G --> R{Router}
    R -->|claim, policy, garage id| H[Deterministic handlers<br/>status, payable, approver,<br/>intimation, garage, labour]
    R -->|policy question| S[Hybrid search: BM25 + synonyms<br/>+ bge-small vectors, RRF<br/>+ cross-encoder rerank of top 5<br/>+ cross-reference following]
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
4. **Retrieval** (`app/retrieval.py`): hybrid search over clause chunks. BM25 with insurance synonyms (incl. Hinglish) is merged with bge-small vectors (fastembed, ONNX, no GPU) by reciprocal rank fusion, keywords weighted 1.0 and vectors 0.5. If the vector model cannot load, search falls back to BM25 alone (`DENSE=0` forces this). The top 5 hits are then reread with the question by a small cross-encoder (ms-marco-MiniLM-L-6-v2 via fastembed) and fused with the search order, so the same 5 passages reach the answer in a better order (`RERANK=0` turns it off). Then authority boosts by document rank, and following of references ("see Annexure C", "SOP section 6", circular numbers).
5. **App** (`app/app.py`, `app/graph.py`): `/ask` runs as a LangGraph StateGraph (parse, guard, small talk, pick and load the claim, classify, one handler, finish), with a checkpointer carrying the last claim into follow-up questions. `ASK_ENGINE=desk` runs the same rules as a plain function; `tools/graph_parity.py` gave identical answers on 128 of 128 questions (19 December 2026). Guard, router, role-aware access (written authorisations checked against the customer's name), the LLM for wording the reply, and a final scrub of phone and Aadhaar numbers.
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
| Our own tests in `eval/` | 12 of 12 with an AI key; 8 of 12 with none (the two document questions need the model to word the reply) |
| Payable amounts reproduced from the database | 815 of 815 |
| Retrieval, keyword only: deciding clause in the top 5 | 36 of 38 desk questions, 7 of 15 paraphrases |

The details are in [EVALUATION.md](EVALUATION.md), the product brief in [PRD.md](PRD.md) and the key decisions in [DECISIONS.md](DECISIONS.md).

## Screenshots

From the live assistant, 19 December 2026; all nine are listed in [screenshots/](screenshots/README.md).

| A document answer, down to the clause | A scanned circular, read from the page image | A decline by role |
| --- | --- | --- |
| ![Nil Depreciation and tyres: no, clause N2](screenshots/03_document_answer_clause_N2.jpg) | ![Approver from scanned circular 44: Claims Manager](screenshots/06_scanned_circular_44.jpg) | ![SIU finding declined for a Claims Executive](screenshots/08_declined_siu_for_executive.jpg) |

## Built with

Python, FastAPI, LangGraph, PyMuPDF, openpyxl, python-docx, rank-bm25, fastembed (bge-small vectors and a MiniLM cross-encoder, on CPU), SQLite (read-only), hosted on Vercel. Text replies from free OpenRouter models (GLM 5.3, Nemotron 3.5, OpenRouter free router); scans read with Google Gemini Flash (free tier) and free OpenRouter vision models; the helpline recording transcribed with Nemotron 3 Nano Omni. Voice uses the browser's Web Speech API. Built with Claude Code.

---

*LaneSure General Insurance is a fictional company. Every name, number and record in this repository is synthetic.*
