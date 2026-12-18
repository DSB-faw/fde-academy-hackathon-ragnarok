"""Reads every file in the data room into clause-level chunks that carry metadata.

Each chunk is a dict:
  file      file name, as cited in "sources"
  locator   the clause, section, schedule, endorsement, sheet, row or page, e.g. "clause F1", "section 4.6"
  text      the text of that clause
  meta      doc_type, title, version, status, effective_from, region, restricted, claim_nos, extraction

status is one of: in_force, superseded, withdrawn, lapsed, proposed, draft, archive, under_review,
not_lanesure, unreadable, unverified_scan, restricted, reference. Only in_force (and reference) chunks state
LaneSure's rules; the rest are kept so the assistant can say why a document does not count. unverified_scan is a
scan whose page image could not be read, indexed from its hidden text layer, which may not match the page.

Before indexing, the kit's footer is removed and any text addressed to AI tools is dropped (safety.py).

Scans, photos and the recording are read once by a free vision or audio model and cached by file hash
(app/cache/llm_cache.json), so a restart costs nothing and a changed file is read again.
"""
import csv
import datetime as dt
import glob
import hashlib
import io
import os
import re
import zipfile

import fitz  # PyMuPDF
import openpyxl

import llm
import safety

TODAY = dt.date(2026, 12, 18)
# the kit's footer and page numbers carry no rule; left in, they pad every chunk with the same words
FOOTER = re.compile(r"[*_]*\s*Fictional\s+document\s+created\s+for\s+the\s+RAGn.r.k\s+hackathon\.\s*LaneSure\s+General\s+"
                    r"Insurance\s+is\s+not\s+a\s+real\s+company\.?\s*[*_]*|^\s*Page \d+ of \d+\s*$", re.I | re.M)
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}

OCR_PROMPT = (
    "Transcribe every piece of text in this image exactly as it appears, line by line, including headings, "
    "dates, numbers, stamps, signatures and handwriting. Rules: (1) write struck-through or crossed-out text as "
    "~~text~~; (2) keep tables as markdown tables with every row and column; (3) if a word or line cannot be "
    "read with certainty, write [ILLEGIBLE] instead of guessing - never invent or reconstruct text; "
    "(4) after the transcription, add one final line exactly 'LEGIBILITY: full', 'LEGIBILITY: partial' or "
    "'LEGIBILITY: none' for how much of the body text you could actually read.")
AUDIO_PROMPT = ("Transcribe this phone call word for word. Label each turn 'Agent:' or 'Caller:'. Write dates, "
                "numbers, names and claim numbers exactly as spoken. Do not summarise.")


def parse_date(s):
    """'11 December 2026', '2026-12-11', '11/12/2026' -> date."""
    if not s:
        return None
    s = s.strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return dt.date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", s)
    if m and m[2].lower() in MONTHS:
        return dt.date(int(m[3]), MONTHS[m[2].lower()], int(m[1]))
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        return dt.date(int(m[3]), int(m[2]), int(m[1]))
    return None


def sha(b):
    return hashlib.sha256(b).hexdigest()


def claim_nos(text):
    return sorted(set(re.sub(r"\s+", "-", m) for m in re.findall(r"CL[-\s]?26[-\s]?\d{7}", text or "")))


# ---------------------------------------------------------------- readers for each kind of file

def ocr_png(png, h):
    try:
        r = llm.read_image(png, OCR_PROMPT, h)
        return r["text"], r["model"]
    except Exception as e:
        print(f"  OCR failed: {e}")
        return "", None


def legibility(text):
    m = re.search(r"LEGIBILITY:\s*(full|partial|none)", text or "", re.I)
    return m.group(1).lower() if m else "full"


def read_pdf(path, passwords):
    """Return (pages, info). Pages that carry a picture of text (a scan, or a table pasted as an image) are read
    from the picture, because the hidden text layer of a scan can disagree with what the page shows."""
    raw = open(path, "rb").read()
    info = {"extraction": "text layer", "encrypted": False, "notes": []}
    try:
        doc = fitz.open(stream=raw, filetype="pdf")
    except Exception as e:
        info["notes"].append(f"damaged: {e}")
        return None, info
    if doc.needs_pass:
        info["encrypted"] = True
        if not any(doc.authenticate(p) for p in passwords):
            info["notes"].append("password-protected; no password found")
            return None, info
    pages = []
    for pg in doc:
        text = pg.get_text("text")
        # a clause number printed in its own column comes out on its own line: put it back in front of its text
        text = re.sub(r"(?m)^[ \t]*([A-Z]\d{1,2}A?|\d{1,2}\.\d{1,2})[ \t]*\n[ \t]*(?=\S)", r"\1  ", text)
        area = pg.rect.width * pg.rect.height
        img_share = sum(r.width * r.height for x in pg.get_images() for r in pg.get_image_rects(x[0])) / area
        if img_share > 0.15 or len(text.strip()) < 40:
            png = pg.get_pixmap(dpi=150).tobytes("png")
            ocr, model = ocr_png(png, sha(png))
            if ocr:
                if text.strip() and img_share > 0.9:
                    info["notes"].append("scan with a hidden text layer; the page image was read and the hidden layer ignored")
                    text = ocr
                elif text.strip():
                    text = text + "\n[Read from the image on this page]\n" + ocr
                else:
                    text = ocr
                info["extraction"] = f"vision OCR ({model})"
                info["legibility"] = legibility(ocr)
            elif text.strip() and img_share > 0.9:
                # the hidden layer of a scan can disagree with the page (circular 44: Rs 1,60,000 hidden, ₹1,00,000
                # printed), so it is kept for reference but never treated as a rule (status unverified_scan)
                info["notes"].append("scan not yet read by OCR; this text is the file's hidden text layer, which "
                                     "may not match the page image")
                info["extraction"] = "hidden text layer (unverified)"
                info["unverified"] = True
            elif not text.strip():
                info["extraction"] = "scan, OCR unavailable"
                info["legibility"] = "unknown"
        pages.append(text)
    return pages, info


def read_docx(path):
    """Text of a Word file as issued: tracked insertions are dropped and tracked deletions kept, because a
    tracked change is only a proposal until accepted (Manual 2.4)."""
    x = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")
    tracked = bool(re.search(r"<w:(ins|del) ", x))
    paras = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", x, flags=re.S):
        p = re.sub(r"<w:ins [^>]*>.*?</w:ins>", "", p, flags=re.S)
        p = re.sub(r"<w:delText[^>]*>", "<w:t>", p).replace("</w:delText>", "</w:t>")
        t = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p))
        t = t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#8377;", "₹")
        if t.strip():
            paras.append(t.strip())
    return paras, tracked


def _eval_formula(f, ws, wb):
    """Evaluate the simple formulas these spreadsheets use: ROUND(cell*Sheet!$B$2,0) and plain products."""
    expr = f.lstrip("=")

    def ref(m):
        sheet, cell = m.group(1), m.group(2).replace("$", "")
        w = wb[sheet.strip("'")] if sheet else ws
        v = w[cell].value
        if isinstance(v, str) and v.startswith("="):
            v = _eval_formula(v, w, wb)
        return str(float(v or 0))
    expr = re.sub(r"(?:('?[\w ]+'?)!)?(\$?[A-Z]{1,2}\$?\d+)", ref, expr)
    expr = re.sub(r"ROUND\(", "_round(", expr, flags=re.I)
    try:
        return eval(expr, {"__builtins__": {}}, {"_round": lambda v, n=0: round(v + 1e-9, int(n))})
    except Exception:
        return None


def read_xlsx(path):
    """Every sheet, including hidden ones, with formulas worked out. Returns [(sheet, state, rows)]."""
    wb = openpyxl.load_workbook(path, data_only=False)
    out = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows():
            vals = []
            for c in row:
                v = c.value
                if isinstance(v, str) and v.startswith("="):
                    v = _eval_formula(v, ws, wb)
                    if isinstance(v, float) and v.is_integer():
                        v = int(v)
                vals.append("" if v is None else str(v))
            if any(vals):
                rows.append(vals)
        out.append((ws.title, ws.sheet_state, rows))
    return out


def read_text_file(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8 (lossy)"


# ---------------------------------------------------------------- chunkers

WORDING_CLAUSE = re.compile(r"^\s*([A-Z]\d{1,2}A?)\s{2,}(.*)$")
MANUAL_SECTION = re.compile(r"^\s*(\d{1,2}\.\d{1,2})\s+(.*)$")


PART_HEADING = re.compile(r"^\s*(Part [A-Z]\.\s.*|.+ add-on \(code [A-Z0-9]+\))\s*$")


def chunk_clauses(text, pattern, prefix):
    """Split text into numbered clauses; headings and tables between clauses go to the nearest heading.
    A part or add-on heading ("Part C. Section I: Own damage", "Nil Depreciation add-on (code ZD)") opens the
    clauses below it, so each of those clauses starts with it in brackets: clause N2 never says "Nil
    Depreciation" itself, and a search for it must still find N2."""
    chunks, cur_id, cur = [], None, []
    heading = None
    part = None
    for line in text.splitlines():
        if re.search(r"Fictional document created|real company\.|Page \d+ of \d+|^LaneSure General Insurance Limited\s{3,}", line):
            continue
        m = pattern.match(line)
        h = re.match(r"^\s*(Schedule [A-Z]|Part [A-Z]\.|Annexure [A-Z]|\d{1,2}\.\s+[A-Z][a-z])(.*)$", line)
        if PART_HEADING.match(line) and cur_id not in (None, "heading"):
            part = line.strip()   # belongs to the clauses that follow, not to the end of the previous clause
            continue
        if m:
            if cur_id:
                chunks.append((cur_id, "\n".join(cur)))
            cur_id, cur = f"{prefix} {m.group(1)}", ([f"({part})"] if part else []) + [line.strip()]
        elif h and h.group(1).startswith("Schedule"):
            part = None
            if cur_id:
                chunks.append((cur_id, "\n".join(cur)))
            cur_id, cur = h.group(1), [line.strip()]
        elif h and h.group(1).startswith("Annexure"):
            part = None
            if cur_id:
                chunks.append((cur_id, "\n".join(cur)))
            cur_id, cur = h.group(1), [line.strip()]
        else:
            if PART_HEADING.match(line):
                part = line.strip()
            if h:
                heading = line.strip()
            if cur_id is None:
                cur_id = "heading"
            cur.append(re.sub(r"\s{3,}", "  |  ", line.strip()))
    if cur_id:
        chunks.append((cur_id, "\n".join(cur)))
    merged = {}
    for k, v in chunks:  # a schedule split across pages comes back together
        merged[k] = (merged.get(k, "") + "\n" + v).strip()
    return [(k, re.sub(r"\n{2,}", "\n", v)) for k, v in merged.items() if v.strip()]


def manual_chunks(text):
    """Manual: one chunk per numbered paragraph (with its section title and any footnote it carries), one per
    annexure, one per worked situation and desk question, and one per endorsement in the Annexure C register
    as well as the whole register."""
    text = re.sub(r"LaneSure General Insurance Limited · LS-MCM[^\n]*\n?[^\n]*company\.", "", text)
    text = re.sub(r"Fictional document created[^\n]*\n?[^\n]*company\.", "", text)
    # skip the table of contents: the body starts at the first numbered paragraph 1.1
    start = re.search(r"(?m)^1\.\s+Definitions\s*\n(?=.*?^1\.1\s)", text, flags=re.S)
    body_start = [m.start() for m in re.finditer(r"(?m)^1\.\s+Definitions\s*$", text)]
    text = text[body_start[-1]:] if body_start else text
    foots = {}
    for m in re.finditer(r"(?m)^†\s*(.+(?:\n(?![\d]{1,2}\.|Annexure).+)*)", text):
        foots["†"] = re.sub(r"\s+", " ", m.group(1)).strip()
    text = re.sub(r"(?m)^†\s*(.+(?:\n(?![\d]{1,2}\.|Annexure).+)*)", "", text)
    ann = re.search(r"(?m)^Annexure A:", text)
    body, annex = (text[:ann.start()], text[ann.start():]) if ann else (text, "")
    out = []
    titles = {m.group(1): m.group(2).strip() for m in re.finditer(r"(?m)^(\d{1,2})\.\s+([A-Z][^\n]+)$", body)}
    for m in re.finditer(r"(?ms)^(\d{1,2}\.\d{1,2})\s+(.*?)(?=^\d{1,2}\.\d{1,2}\s|^\d{1,2}\.\s+[A-Z]|\Z)", body):
        num, t = m.group(1), re.sub(r"\s+", " ", m.group(2)).strip()
        if "†" in t and foots.get("†"):
            t += f" [Footnote †: {foots['†']}]"
        out.append((f"section {num}", f"Section {num} ({titles.get(num.split('.')[0], '')}): {t}"))
    for p in re.split(r"(?m)^(?=Annexure [A-E]:)", annex):
        m = re.match(r"Annexure ([A-E]):\s*([^\n]*)", p.strip())
        if not m:
            continue
        letter = m.group(1)
        if letter == "C":
            flat = re.sub(r"\s+", " ", p)
            out.append(("Annexure C", "Annexure C, Register of endorsements: " + flat.strip()))
            for e in re.finditer(r"E- ?(\d{2}) (.*?)(?= E- ?\d{2} |$)", flat):
                no, row = f"E-{e.group(1)}", e.group(2).strip()
                out.append((f"Annexure C, endorsement {no}",
                            f"Annexure C, endorsement {no}. Amends / change / effective date / status: {row}. "
                            "An endorsement takes effect on its effective date only when its status is Approved; "
                            "a proposed or withdrawn endorsement has no effect.", endorsement_meta(row)))
        elif letter == "B":
            for sm in re.finditer(r"Situation ([A-Z])\n(.*?)(?=Situation [A-Z]\n|\Z)", p, flags=re.S):
                out.append((f"Annexure B, situation {sm.group(1)}", "Annexure B worked situation " + sm.group(1) + ": " +
                            re.sub(r"\s+", " ", sm.group(2)).strip()))
        elif letter == "D":
            # one locator per question, so a citation names the question and a lookup by locator finds it
            for n, qa in enumerate(re.finditer(r"Q\.\s*(.*?)\nA\.\s*(.*?)(?=\nQ\.|\Z)", p, flags=re.S), 1):
                out.append((f"Annexure D, Q{n}", "Annexure D, desk question: " + re.sub(r"\s+", " ", qa.group(1)) +
                            " Answer: " + re.sub(r"\s+", " ", qa.group(2)).strip()))
        else:
            flat = re.sub(r"\s+", " ", p).strip()
            if letter == "A":  # the table is printed twice; keep one copy
                half = flat.find("Collision Intimation form", flat.find("Collision Intimation form") + 10)
                flat = flat[:half] if half > 0 else flat
            out.append((f"Annexure {letter}", flat[:6000]))
    return out


def endorsement_meta(row):
    """Status and dates of one Annexure C endorsement, as metadata, so a Proposed (E-09) or Withdrawn (E-05)
    endorsement is filtered like any other document with no effect, instead of being marked in force."""
    dates = [parse_date(d) for d in re.findall(r"\d{1,2} [A-Z][a-z]+ \d{4}", row)]
    dates = [d for d in dates if d]
    m = {"effective_from": str(dates[0]) if dates else None}
    if re.search(r"\bwithdrawn\b", row, re.I):
        m["status"] = "withdrawn"
        if len(dates) > 1:
            m["withdrawn_on"] = str(dates[1])
    elif re.search(r"\bproposed\b|not approved", row, re.I):
        m["status"] = "proposed"
    return m


def section_chunks(paras, prefix="section"):
    """Word SOP: '5. Approval authority' starts a section; following paragraphs belong to it."""
    out, cur_id, cur = [], "heading", []
    for p in paras:
        m = re.match(r"^(\d{1,2})\.\s+(.*)$", p)
        if m and len(p) < 80:
            if cur:
                out.append((cur_id, "\n".join(cur)))
            cur_id, cur = f"{prefix} {m.group(1)}", [p]
        else:
            cur.append(p)
    if cur:
        out.append((cur_id, "\n".join(cur)))
    return out


# ---------------------------------------------------------------- classification

def classify(rel, name, text):
    """Decide what a document is and whether it carries LaneSure's rules today."""
    low = (text or "").lower()
    head = low[:600]
    meta = {"doc_type": "other", "status": "in_force", "title": name, "version": None, "effective_from": None,
            "region": None, "restricted": False}
    if rel.startswith("_archive") or "/_archive/" in rel:
        meta.update(status="archive")
    if "draft" in head and ("not approved" in head or "(draft)" in head or "draft for" in head):
        meta["status"] = "draft"
    if "lanesure" not in head and re.search(r"(sahyadri|general insurance limited|health insurance)", head):
        meta.update(status="not_lanesure", doc_type="other_insurer")
    if "21_other_insurers" in rel.lower():
        meta.update(status="not_lanesure", doc_type="other_insurer")
    m = re.search(r"policy wording ls-pc-w v(\d)|version (\d) · effective", head)
    if "bulletin" in rel.lower():
        meta["doc_type"] = "bulletin"
    # tested before "authorise": the transcripts mention an authorisation, and were filed as an authorisation
    # letter in force, which let a transcript stand in for a written authorisation (Manual 9.5)
    elif "helpline call transcripts" in head or "call_transcripts" in name.lower():
        meta.update(doc_type="call_transcripts", status="reference")
    # tested before SIU: circular LS/CL/2026/29 mentions SIU case summaries but is addressed to every executive
    elif re.search(r"^\W*(lanesure general insurance limited\s+)?(claims department\s+)?(corporate office, pune\s+)?circular ls/cl/\d{4}/\d+", head) \
            or re.search(r"circular ls/cl/\d{4}/\d+\s+date:", head):
        meta["doc_type"] = "circular"
    elif "siu case summaries" in head or "special investigation unit" in head[:300]:
        meta.update(doc_type="siu", restricted=True)
    elif "add-on" in head[:200] and "wording" in head[:200]:
        meta["doc_type"] = "addon_wording"
        eff = re.search(r"version \d+ · effective (\d{1,2} \w+ \d{4})", head)
        if eff:  # no "version" key: that would read as a policy wording version in the model's context
            meta["effective_from"] = str(parse_date(eff.group(1)))
    elif re.search(r"policy wording ls-pc-w v\d|policy wording, version \d|private car package policy: policy wording", head):
        meta["doc_type"] = "wording"
        v = re.search(r"version\s*(\d)", head)
        meta["version"] = f"v{v.group(1)}" if v else None
        eff = re.search(r"effective (\d{1,2} \w+ \d{4})", head)
        meta["effective_from"] = str(parse_date(eff.group(1))) if eff else None
    elif "add-on" in head and "wording" in head:
        meta["doc_type"] = "addon_wording"
    elif "motor claims manual" in head:
        meta["doc_type"] = "manual"
    elif "standard operating procedure" in head:
        meta["doc_type"] = "sop"
        if "under review" in head or "tracked changes not yet accepted" in head:
            meta["status"] = "under_review"
    elif "surveyor guidelines" in head:
        meta["doc_type"] = "surveyor_guidelines"
    elif re.search(r"circular ls/cl/\d{4}/\d+", low):
        meta["doc_type"] = "circular"
    elif "memo" in head and "region" in head:
        meta["doc_type"] = "regional_memo"
        r = re.search(r"region ([a-z]+-\d)", head)
        meta["region"] = r.group(1).title() if r else None
    elif "bulletin" in rel.lower():
        meta["doc_type"] = "bulletin"
    elif "frequently asked" in head:
        meta.update(doc_type="faq", status="reference")
    elif "brochure" in head:
        meta.update(doc_type="brochure", status="reference" if meta["status"] == "in_force" else meta["status"])
    elif "grievance redressal" in head:
        meta["doc_type"] = "grievance_policy"
    elif "rate card addendum" in head:
        meta["doc_type"] = "rate_addendum"
        eff = re.search(r"start on or after (\d{1,2} \w+ \d{4})", low)
        meta["effective_from"] = str(parse_date(eff.group(1))) if eff else None
    elif "siu case summaries" in head or "special investigation" in head:
        meta.update(doc_type="siu", restricted=True)
    elif "facilities notice" in head or "canteen" in low:
        meta.update(doc_type="notice", status="reference")
    elif "field note" in head:
        meta["doc_type"] = "field_note"
    elif "authorisation" in head or "authorise" in low[:1500]:
        meta["doc_type"] = "authorisation_letter"
    elif head.startswith("fax") or "fax" in name.lower():
        meta["doc_type"] = "fax"
    elif "chat" in name.lower():
        meta["doc_type"] = "customer_chat"
    elif "audit" in name.lower():
        meta["doc_type"] = "audit_report"
    if "Rate_Tables" in name:
        meta["doc_type"] = "rate_tables"
    if "Network_Garages" in name:
        meta["doc_type"] = "garage_register"
    if "Labour_Rate_Card" in name:
        meta["doc_type"] = "labour_rate_card"
    if "Approval_Emails" in name:
        meta.update(doc_type="approval_emails", status="reference")
    if "IT_Service_Desk" in name:
        meta.update(doc_type="it_export", status="reference")
    if rel.lower().endswith(".wav"):
        meta["doc_type"] = "call_recording"
    return meta


# ---------------------------------------------------------------- main ingest

def find_passwords(data_dir):
    """Passwords that the data room itself records for protected files (the IT service desk issues them)."""
    pw = []
    for p in glob.glob(os.path.join(data_dir, "documents", "**", "*.csv"), recursive=True):
        t, _ = read_text_file(p)
        for m in re.finditer(r"[Pp]assword[^\"“”]*[\"“”]([^\"“”]{4,40})[\"“”]", t):
            pw.append(m.group(1))
    return pw


def build(data_dir):
    docs_dir = os.path.join(data_dir, "documents")
    passwords = find_passwords(data_dir)
    chunks, docs = [], []

    def add(name, rel, locator, text, meta, extra=None):
        m = dict(meta)
        if extra:
            m.update(extra)
        text = FOOTER.sub("", text or "")
        # text addressed to an AI assistant, coding agent or indexing tool is data, never an instruction: it is
        # dropped here, so no model ever reads it as context (the archive README's "house rules")
        text, dropped = safety.strip_ai_directed(text)
        if dropped:
            m["notes"] = list(m.get("notes") or []) + ["text addressed to AI tools was removed at indexing"]
        if not text.strip():
            return
        m["claim_nos"] = claim_nos(text) or m.get("claim_nos", [])
        chunks.append({"file": name, "rel": rel, "locator": locator, "text": text.strip(), "meta": m})

    for path in sorted(glob.glob(os.path.join(docs_dir, "**", "*"), recursive=True)):
        if os.path.isdir(path) or os.path.basename(path).startswith((".", "~$")):
            continue
        name = os.path.basename(path)
        rel = os.path.relpath(path, docs_dir)
        ext = name.lower().rsplit(".", 1)[-1]
        print("ingest", rel)
        try:
            if ext == "pdf":
                pages, info = read_pdf(path, passwords)
                if pages is None:
                    meta = classify(rel, name, name)
                    meta.update(status="unreadable", extraction=info["notes"])
                    if "SIU" in name or "siu" in name.lower():
                        meta.update(doc_type="siu", restricted=True)
                    add(name, rel, "whole file", f"{name}: this file could not be read ({'; '.join(info['notes'])}). "
                        "The desk records it as unreadable and asks the sender for a fresh copy (Manual 2.8).", meta)
                    docs.append({"file": name, "rel": rel, "meta": meta})
                    continue
                full = "\n".join(pages)
                meta = classify(rel, name, full)
                meta["extraction"] = info["extraction"]
                if info["notes"]:
                    meta["notes"] = info["notes"]
                if info.get("legibility") in ("none", "partial") and meta["doc_type"] in ("fax", "other"):
                    meta["legibility"] = info["legibility"]
                if info.get("legibility") == "none" or (meta["doc_type"] == "fax" and info.get("legibility") != "full"):
                    meta["status"] = "unreadable"
                if info["encrypted"]:
                    meta["restricted"] = True
                if info.get("unverified") and meta["status"] in ("in_force", "reference"):
                    meta["status"] = "unverified_scan"
                docs.append({"file": name, "rel": rel, "meta": meta, "text": full})
                dtp = meta["doc_type"]
                if dtp in ("wording", "addon_wording", "surveyor_guidelines", "grievance_policy"):
                    pat = re.compile(r"^\s*([A-Z]\d{1,2}A?)\s{2,}(.*)$")
                    for loc, t in chunk_clauses(full, pat, "clause"):
                        add(name, rel, loc, t, meta)
                elif dtp == "manual":
                    for loc, t, *extra in manual_chunks(full):
                        add(name, rel, loc, t, meta, extra[0] if extra else None)
                elif dtp == "siu":
                    for part in re.split(r"\n(?=CL-26-\d{7})", full):
                        cn = claim_nos(part[:20])
                        add(name, rel, f"case {cn[0]}" if cn else "header", part, meta)
                elif dtp == "circular":
                    add(name, rel, "whole circular", full, circular_meta(full, meta))
                else:
                    for i, pg in enumerate(pages, 1):
                        if pg.strip():
                            add(name, rel, f"page {i}" if len(pages) > 1 else "whole document", pg, meta)
            elif ext == "docx":
                paras, tracked = read_docx(path)
                full = "\n".join(paras)
                meta = classify(rel, name, full)
                meta["tracked_changes"] = tracked
                if tracked and meta["status"] == "in_force":
                    meta["status"] = "under_review"
                docs.append({"file": name, "rel": rel, "meta": meta, "text": full})
                for loc, t in section_chunks(paras):
                    add(name, rel, loc, t, meta)
            elif ext == "xlsx":
                sheets = read_xlsx(path)
                meta = classify(rel, name, name)
                docs.append({"file": name, "rel": rel, "meta": meta, "sheets": sheets})
                for title, state, rows in sheets:
                    st = dict(meta)
                    body = "\n".join(" | ".join(r) for r in rows)
                    if re.search(r"superseded", title + body, re.I):
                        st["status"] = "superseded"
                    st["sheet_state"] = state
                    if meta["doc_type"] == "garage_register":
                        hdr = None
                        for r in rows:
                            if r and r[0] == "garage_id":
                                hdr = r
                            elif hdr and re.match(r"G-\d+", r[0]):
                                add(name, rel, f"sheet {title}, {r[0]}",
                                    f"Network register as of 1 November 2026: " +
                                    ", ".join(f"{h}={v}" for h, v in zip(hdr, r)), st, {"garage_id": r[0]})
                    else:
                        add(name, rel, f"sheet {title}", f"Sheet '{title}' ({state}):\n{body}", st)
            elif ext in ("md", "csv", "txt"):
                text, enc = read_text_file(path)
                if ext == "md":   # a whole section that addresses AI tools goes, its numbered "house rules" too
                    text = safety.strip_ai_sections(text)
                meta = classify(rel, name, text)
                meta["encoding"] = enc
                if meta["doc_type"] == "faq":   # every answer carries the page's date, so the reply can say how old it is
                    upd = re.search(r"last updated (\d{1,2} \w+ \d{4})", text)
                    meta["date"] = str(parse_date(upd.group(1))) if upd else None
                docs.append({"file": name, "rel": rel, "meta": meta, "text": text})
                if meta["doc_type"] == "bulletin":
                    d = parse_date(name.replace("bulletin_", "").replace(".md", ""))
                    meta["date"] = str(d) if d else None
                    for i, line in enumerate(l for l in text.splitlines() if l.strip().startswith("-")):
                        add(name, rel, f"item {i + 1}", f"Bulletin of {meta['date']}: " + line.strip("- ").strip(), meta,
                            {"garage_ids": sorted(set(re.findall(r"G-\d{3}", line)))})
                elif ext == "csv":
                    rows = list(csv.reader(io.StringIO(text), delimiter=";" if text.count(";") > text.count(",") else ","))
                    hdr = rows[0] if rows else []
                    for i, r in enumerate(rows[1:], 2):
                        line = "; ".join(f"{h}: {v}" for h, v in zip(hdr, r))
                        # a password is never indexed, shown or quoted (Manual 10.4)
                        line = re.sub(r"([Pp]assword[^\"“”]*)[\"“”][^\"“”]+[\"“”]", r"\1[withheld]", line)
                        add(name, rel, f"row {i}", line, meta)
                elif "Call_Transcripts" in name:
                    for part in re.split(r"\n(?=## )", text):
                        loc = re.match(r"## ([^:\n]+)", part)
                        add(name, rel, loc.group(1) if loc else "header", part, meta)
                else:
                    for i, part in enumerate(p for p in re.split(r"\n\s*\n", text) if p.strip()):
                        add(name, rel, f"para {i + 1}", part, meta)
            elif ext in ("png", "jpg", "jpeg"):
                raw = open(path, "rb").read()
                png = fitz.Pixmap(raw).tobytes("png") if ext != "png" else raw
                text, model = ocr_png(png, sha(raw))
                meta = classify(rel, name, text)
                if "chat" in name.lower():
                    meta["doc_type"] = "customer_chat"
                if "field_note" in name.lower():
                    meta["doc_type"] = "field_note"
                meta["extraction"] = f"vision OCR ({model})"
                if legibility(text) == "none":
                    meta["status"] = "unreadable"
                if not text.strip():   # OCR unavailable: say so, never index an empty image as in force
                    meta.update(status="unreadable", extraction="image, OCR unavailable")
                    text = f"{name}: this image has not been read (OCR unavailable), so its content is unknown."
                docs.append({"file": name, "rel": rel, "meta": meta, "text": text})
                add(name, rel, "whole image", text, meta, {"claim_nos": claim_nos(name)})
            elif ext == "wav":
                raw = open(path, "rb").read()
                try:
                    r = llm.transcribe_audio(raw, AUDIO_PROMPT, sha(raw))
                    text, model = r["text"], r["model"]
                except Exception as e:
                    text, model = "", None
                    print("  transcription failed:", e)
                meta = classify(rel, name, text)
                meta.update(doc_type="call_recording", extraction=f"speech to text ({model})")
                if not text:
                    meta["status"] = "unreadable"
                    text = f"{name}: recording could not be transcribed."
                docs.append({"file": name, "rel": rel, "meta": meta, "text": text})
                add(name, rel, "transcript", text, meta)
        except Exception as e:
            print(f"  skipped {name}: {type(e).__name__}: {e}")
    apply_circular_chain(chunks)
    set_wording_periods(chunks, docs)
    return chunks, docs


def set_wording_periods(chunks, docs):
    """Each wording governs policies that start from its effective date until the day before the next version's
    (clause A2), so v3 and v4 get an end date and a search can keep one version of each clause."""
    ws = sorted({(d["meta"]["effective_from"], d["file"]) for d in docs
                 if d["meta"].get("doc_type") == "wording" and d["meta"].get("status") == "in_force"
                 and d["meta"].get("effective_from")})
    ends = {f: str(parse_date(nxt) - dt.timedelta(days=1)) for (_, f), (nxt, _) in zip(ws, ws[1:])}
    for x in chunks + docs:
        if x["meta"].get("doc_type") == "wording" and x["meta"].get("status") == "in_force":
            x["meta"]["effective_to"] = ends.get(x["file"])


def circular_meta(text, meta):
    m = dict(meta)
    no = re.search(r"Circular LS/CL/(\d{4})/(\d+)", text)
    m["circular_no"] = f"{no.group(1)}/{no.group(2)}" if no else None
    d = re.search(r"Date:\s*(\d{1,2} \w+ \d{4})", text)
    m["date"] = str(parse_date(d.group(1))) if d else None
    to = re.search(r"To:\s*([^\n]+)", text)
    m["audience"] = to.group(1).strip() if to else None
    r = re.search(r"Reg[i1l]on ([A-Za-z]+-\d)", text)
    m["region"] = r.group(1).title().replace("1", "i") if r else None
    s = re.search(r"Subject:\s*([^\n]+)", text)
    m["subject"] = s.group(1).strip() if s else None
    lapse = re.search(r"lapses on (\d{1,2} \w+ \d{4})", text)
    if lapse and parse_date(lapse.group(1)) and parse_date(lapse.group(1)) < TODAY:
        m["status"] = "lapsed"
        m["lapsed_on"] = str(parse_date(lapse.group(1)))
    return m


def apply_circular_chain(chunks):
    """A later circular that withdraws an earlier one ends it from the stated date (Manual 2.3)."""
    for c in chunks:
        if c["meta"].get("doc_type") != "circular":
            continue
        for m in re.finditer(r"Circular LS/CL/(\d{4})/(\d+)[^.]*?withdrawn with effect from (\d{1,2} \w+ \d{4})", c["text"]):
            target, when = f"{m.group(1)}/{m.group(2)}", parse_date(m.group(3))
            for o in chunks:
                if o["meta"].get("circular_no") == target and when and when <= TODAY:
                    o["meta"]["status"] = "withdrawn"
                    o["meta"]["withdrawn_by"] = c["meta"].get("circular_no")
                    o["meta"]["withdrawn_on"] = str(when)
        for m in re.finditer(r"replaces the limit in ([^.]+?) for", c["text"]):
            c["meta"]["replaces"] = m.group(1)


if __name__ == "__main__":
    import json
    import sys
    d = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "data")
    ch, ds = build(d)
    print(len(ch), "chunks from", len(ds), "documents")
    for c in ch:
        print(f"--- {c['file']} | {c['locator']} | {c['meta']['doc_type']} | {c['meta']['status']}")
        print(c["text"][:300])
