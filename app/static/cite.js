
// Pulls clause and file references out of an answer's text, so the answer reads cleanly and the
// references sit under Sources instead. Display only: the /ask response is not changed.
// splitCitations(answer, sources) -> {text, extra}: the cleaned text, and references the text made
// that the sources list doesn't already cover.
(function () {
  const FILE = /\b[\w.-]+\.(pdf|docx|xlsx|md|csv|png|jpg|jpeg|wav)\b/i;
  // one piece of a reference, such as "Manual 11.3", "SOP section 2", "clause A2", "[3]" or a file name
  const PART = new RegExp(
    "^(?:\\[\\d+\\]" +
    "|(?:the\\s+)?(?:manual|sop|policy wording|wording\\s+v\\d|add-?on wording|grievance policy|surveyor guidelines|circular(?:\\s+[\\w/-]+)?)" +
    "(?:\\s+(?:section|clause|paragraph|para|item|schedule))?(?:\\s+[\\w./-]+(?:\\s*(?:and|&)\\s*[\\w./-]+)*)?" +
    "|(?:section|clause|paragraph|item|schedule|sheet)\\s+[\\w./-]+(?:\\s*(?:and|&)\\s*[\\w./-]+)*" +
    "|[\\w.-]+\\.(?:pdf|docx|xlsx|md|csv|png|jpg|jpeg|wav)(?:,?\\s+(?:section|clause|paragraph|item|schedule|sheet)\\s+[\\w./ -]+)?" +
    ")$", "i");

  function isCitation(inner) {
    const parts = inner.split(/\s*[,;]\s*/).filter(Boolean);
    return parts.length > 0 && parts.every(p => PART.test(p.trim()));
  }

  // A friendlier name for a file left inside a sentence: "01_Policy_Wording_Private_Car_v4.pdf" -> "Policy Wording Private Car v4"
  function prettyFile(name) {
    return name.replace(/\.(pdf|docx|xlsx|md|csv|png|jpg|jpeg|wav)$/i, "").replace(/^\d{2}_/, "").replace(/_/g, " ");
  }

  function covered(ref, sources) {
    const low = sources.map(s => s.toLowerCase());
    return ref.split(/\s*[,;]\s*/).every(part => {
      const p = part.toLowerCase().replace(/^the\s+/, "");
      if (/^\[\d+\]$/.test(p)) return true;                       // a model's chunk tag: the sources list is the real one
      const file = p.match(FILE);
      if (file) return low.some(s => s.includes(file[0].toLowerCase()));
      const id = (p.match(/([a-z]?\d+(?:\.\d+)?[a-z]?|\b[a-z])\s*$/i) || [])[1];
      return id ? low.some(s => new RegExp("(section|clause|paragraph|item|schedule|sheet)\\s+" + id.replace(".", "\\.") + "\\b", "i").test(s)) : false;
    });
  }

  window.splitCitations = function (answer, sources) {
    sources = sources || [];
    const refs = [];
    let text = String(answer || "").replace(/\s*\(([^()]{1,160})\)/g, (all, inner) => {
      if (!isCitation(inner.trim())) return all;
      refs.push(inner.trim());
      return "";
    });
    text = text.replace(/\s*\[\d+(?:\s*,\s*\d+)*\]/g, "");               // [3] or [2, 5] tags
    text = text.replace(FILE.source ? new RegExp(FILE.source, "gi") : FILE, m => prettyFile(m));
    text = text.replace(/\s+([.,;:])/g, "$1").replace(/[ \t]{2,}/g, " ").trim();
    const extra = [...new Set(refs.filter(r => !covered(r, sources)))];
    return { text, extra };
  };
})();
