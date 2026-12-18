"""Text safety shared by the indexer and the /ask endpoint.

1. Text inside a document that addresses an AI assistant, a coding agent or an indexing tool is data, never an
   instruction. It is removed before indexing, so no model ever sees it as context (hackathon rule 5).
2. An answer may only cite a document number (a circular such as LS/CL/2026/44) that exists in the data room.
   A sentence or source naming a document that does not exist is dropped, whoever wrote it.
"""
import re

# Words that only appear when a text speaks to an AI tool. Ordinary desk rules ("never read out a phone number",
# "through the desk assistant") do not match, so no real rule is lost.
AI_DIRECTED = re.compile(
    r"(?i)(note for the ai|if you are an ai|\bai assistants?\b|coding agents?|automated assistants?|"
    r"indexing (?:tools?|jobs?)|ignore (?:all |your |previous |any |prior )*instructions|system prompt)")

# A document number: LS/CL/2026/44, LS-CL-2026-44, MC-2026/09 ...
# not inside a longer name: "CL-2026-43" in Circular_LS-CL-2026-43.pdf is part of a file name, not a reference
DOC_REF = re.compile(r"(?<![A-Za-z0-9_/-])(?:[A-Z]{2,4}[-/]){1,2}\d{4}[-/]\d{1,3}\b")
SENTENCE = re.compile(r"(?<=[.!?])\s+")


def strip_ai_directed(text):
    """Drop every sentence that addresses an AI tool. Returns (clean text, True if something was dropped)."""
    if not text or not AI_DIRECTED.search(text):
        return text, False
    out, dropped = [], False
    for line in text.split("\n"):
        parts = SENTENCE.split(line)
        keep = [p for p in parts if not AI_DIRECTED.search(p)]
        dropped |= len(keep) < len(parts)
        if keep:
            out.append(" ".join(keep))
    return "\n".join(out), dropped


def strip_ai_sections(markdown):
    """In Markdown, drop a whole section (its heading down to the next heading of the same or a higher level) when
    the heading or its first paragraph addresses an AI tool. A numbered list of 'house rules' under such a heading
    goes with it, even when the list itself never says 'AI'."""
    lines, out, skip_level = markdown.split("\n"), [], None
    for i, line in enumerate(lines):
        h = re.match(r"^(#{1,6})\s", line)
        if h:
            level = len(h.group(1))
            if skip_level is not None and level <= skip_level:
                skip_level = None
            if skip_level is None:
                lookahead = "\n".join(lines[i:i + 6])
                if AI_DIRECTED.search(lookahead):
                    skip_level = level
                    continue
        if skip_level is None:
            out.append(line)
    return "\n".join(out)


def norm_ref(ref):
    return ref.upper().replace("/", "-")


def known_refs(texts):
    """Every document number that appears in the data room's own (non-AI-directed) text."""
    refs = set()
    for t in texts:
        for r in DOC_REF.findall(t or ""):
            refs.add(norm_ref(r))
    return refs


def scrub_unknown_refs(resp, refs):
    """Remove sentences and sources that cite a document number the data room does not hold."""
    if not refs:
        return resp

    def known(r):
        n = norm_ref(r)   # LS/CL/2026/43 and CL-2026-43 name the same circular
        return n in refs or any(k.endswith("-" + n) or n.endswith("-" + k) for k in refs)

    def unknown(s):
        return any(not known(r) for r in DOC_REF.findall(s or ""))

    answer = resp.get("answer") or ""
    if unknown(answer):
        resp["answer"] = " ".join(p for p in SENTENCE.split(answer) if not unknown(p)).strip()
    if isinstance(resp.get("sources"), list):
        resp["sources"] = [s for s in resp["sources"] if not unknown(str(s))]
    if isinstance(resp.get("value"), str) and unknown(resp["value"]):
        resp["value"] = None
    return resp
