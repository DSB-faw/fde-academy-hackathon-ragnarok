# Decision log

## Decision 1: Work out every amount and limit in Python, and use the LLM only to word the reply
- **Context:** Scenarios B4 to B7, D5, D6 and E1 need exact rupee amounts that depend on wording version, vehicle age, add-on claim counts and caps.
- **Options:** let the LLM calculate from retrieved clauses; or parse the rules from the documents and calculate in code.
- **Chosen because:** the code reproduces 808 of 809 assessed amounts in the database and every scenario amount; early LLM-only attempts were off by depreciation band or deductible on most multi-part claims.
- **Trade-off:** each new rule type needs parsing code, and an unusual document layout can break a parser.
- **Revisit when:** a new product line arrives with rules the parsers don't cover.

## Decision 2: Hybrid search (BM25 + bge-small vectors) over clause-level chunks, plus cross-reference following
- **Context:** questions name clauses, sections and circular numbers, and answers often sit one reference away ("see Annexure C").
- **Options:** dense embeddings alone; BM25 alone; BM25 with synonyms and reference following; BM25 and vectors merged.
- **Chosen because:** questions name clauses, sections and circular numbers, which keyword search finds exactly, so BM25 carries the most weight. On the 13 scenarios that cite a document clause, BM25 puts the deciding clause in the top 5 for 11, and following references raises that to 13 of 13. Small bge-small vectors are merged in by reciprocal rank fusion (weight 0.5) to help with paraphrases; they run on CPU with no API key, and search falls back to BM25 alone if the model cannot load.
- **Trade-off:** the vector model must be downloaded on first start, and paraphrases still need hand-written synonyms when vectors are off (e.g. "hauled on a flatbed" to towing, Hinglish "katega" to depreciation).
- **Revisit when:** recall on paraphrased questions stays low, at which point a cross-encoder reranker over the top 20 is the next step.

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
