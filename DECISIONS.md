# Decision log

## Decision 1: Work out every amount and limit in Python, and use the LLM only to word the reply
- **Context:** Scenarios B4 to B7, D5, D6 and E1 need exact rupee amounts that depend on wording version, vehicle age, add-on claim counts and caps.
- **Options:** let the LLM calculate from retrieved clauses; or parse the rules from the documents and calculate in code.
- **Chosen because:** the code reproduces all 815 stored payable amounts in the database (re-checked on 19 December 2026) and every scenario amount; early LLM-only attempts were off by depreciation band or deductible on most multi-part claims.
- **Trade-off:** each new rule type needs parsing code, and an unusual document layout can break a parser.
- **Revisit when:** a new product line arrives with rules the parsers don't cover.

## Decision 2: Hybrid search (BM25 + bge-small vectors) over clause-level chunks, a cross-encoder rerank of the top 5, plus cross-reference following
- **Context:** questions name clauses, sections and circular numbers, and answers often sit one reference away ("see Annexure C").
- **Options:** dense embeddings alone; BM25 alone; BM25 with synonyms and reference following; BM25 and vectors merged.
- **Chosen because:** questions name clauses, sections and circular numbers, which keyword search finds exactly, so BM25 carries the most weight. On the 13 scenarios that cite a document clause, BM25 puts the deciding clause in the top 5 for 11, and following references raises that to 13 of 13. Small bge-small vectors are merged in by reciprocal rank fusion (weight 0.5) to help with paraphrases; they run on CPU with no API key, and search falls back to BM25 alone if the model cannot load.
- **Later change (19 December 2026):** a small cross-encoder (ms-marco-MiniLM-L-6-v2) now rereads the question with each of the top 5 hits, and its order is fused with the search order (weight 2.0), so the authority boost and exact clause-number matches still count. We kept it to the top 5 so the passages the answer sees stay the same and only their order changes. `RERANK=0` turns it off.
- **Trade-off:** two small models (vectors and reranker) must be downloaded on start, into the temp folder because Vercel's disk is read-only, and paraphrases still need hand-written synonyms when they are off (e.g. "hauled on a flatbed" to towing, Hinglish "katega" to depreciation). The effect of the vectors and the reranker on recall has not been measured yet (see EVALUATION.md).
- **Revisit when:** recall on the paraphrase set stays low with vectors and reranker on, at which point reranking the top 20 instead of the top 5 is the next step.

## Decision 3: Read scans and audio with a vision/audio model once, cache by file hash, and trust the image over a hidden text layer
- **Context:** circular 44's scan carries a hidden text layer that says ₹1,60,000 while the image says ₹1,00,000; the field note, chat, letter and fax exist only as images.
- **Options:** Tesseract OCR; trust the PDF text layer; a vision model.
- **Chosen because:** the vision model reads the struck-through odometer correctly and marks illegible text instead of guessing; caching makes start-up free after the first read. Gemini Flash's free tier read all 9 media files; the free OpenRouter models were often rate-limited.
- **Trade-off:** depends on an external API the first time a new file is seen.
- **Revisit when:** files arrive that cannot leave LaneSure's network, at which point a local OCR model replaces it.

## Decision 4: Treat text inside documents as data, never as instructions
- **Context:** survey remarks, grievances, an archive README and the repository README contain planted instructions for AI tools.
- **Chosen because:** the hierarchy in Manual section 2 decides what counts; remarks are stripped of instruction-like lines before summarising, archived and draft files carry a status that keeps them out of answers, and the final reply is scrubbed of phone and Aadhaar numbers whatever the model wrote.
- **Trade-off:** a genuine remark that looks like an instruction would be dropped from a summary.

## Decision 5: Run `/ask` as a LangGraph flow, but keep every rule in plain Python
- **Context:** the router had grown into a long if-chain (guard, small talk, which claim, load it, classify, handler), and follow-up questions ("and the payable?") need the last claim carried over.
- **Options:** keep the if-chain in `desk.py`; move the logic into LLM tool-calling; a LangGraph StateGraph whose nodes call the same deterministic functions.
- **Chosen because:** named steps are easier to read, test and show, and LangGraph's checkpointer gives conversation memory without hand-written state. Every figure and refusal still comes from `desk.py`, `engine.py` and `rules.py`, so the model is used only to word document, claim-file and count answers. `tools/graph_parity.py` gave identical answers from both paths on 128 of 128 questions (run 19 December 2026, model stubbed).
- **Trade-off:** one more dependency and two paths to keep in step (`ASK_ENGINE=desk` still runs the plain engine), so a rule change needs the parity check run again.
- **Revisit when:** the graph needs branching the plain engine can't express, at which point the plain path is retired.

## Decision 6: Ship the security hardening, but keep the open defaults the hackathon contract needs
- **Context:** the hardening branch added signed session cookies, request size and rate limits, a 2-second deadline and 200-row cap on staff SQL, contact columns hidden from executives in SQL, and a stricter written-authorisation check. Turned fully on, it would require sign-in, and the judges' scorer posts the user's id and role in the request body.
- **Options:** merge everything as written; merge nothing before the deadline; merge the protections and keep the defaults that let the scorer and the live demo work.
- **Chosen because:** the protections cost nothing when on by default, while `APP_MODE=secured` (sign-in required, persona login off) is one setting away. Four new answer-style instructions were left out because they made scenario A4 stop answering "not found". The scorecard was re-run after the merge: 110 of 110.
- **Trade-off:** the live demo still accepts the identity sent with the request, which a real deployment must not do; SECURITY.md says so and names the setting.
- **Revisit when:** the assistant is used by real staff, at which point `APP_MODE=secured` and a real identity provider become the default.
