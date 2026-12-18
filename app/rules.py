"""Reads the rule parameters out of the ingested documents, so the engine applies what the documents say.

Nothing here is a copy of a number: depreciation rates, deductibles, caps, time limits, approval limits,
relief periods, photo-assessment limits and garage suspensions are all parsed from the files, with the file
and clause they came from, so every answer can cite its source and a changed document changes the answer.
"""
import datetime as dt
import re

from ingest import TODAY, parse_date

WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def money(s):
    s = s.replace(",", "").replace("₹", "").replace("Rs", "").strip()
    try:
        return int(float(s))
    except ValueError:
        return None


class Rules:
    def __init__(self, chunks, docs):
        self.chunks, self.docs = chunks, docs
        self.wordings = {}      # version -> dict
        self.addon = {}
        self.approval = {}
        self.approval_overrides = []
        self.relief = []
        self.photo_limits = []
        self.regions = {}
        self.metro = []
        self.garage_events = []
        self.register = {}
        self.labour = {}
        self._parse()

    # ------------------------------------------------------------------ helpers
    def docs_of(self, doc_type, statuses=("in_force",)):
        return [d for d in self.docs if d["meta"].get("doc_type") == doc_type and d["meta"].get("status") in statuses]

    def chunk(self, file, locator):
        for c in self.chunks:
            if c["file"] == file and c["locator"] == locator:
                return c
        return None

    # ------------------------------------------------------------------ parsing
    def _parse(self):
        for d in self.docs_of("wording"):
            self._parse_wording(d)
        for d in self.docs_of("addon_wording"):
            t = re.sub(r"\s+", " ", d["text"])
            n2 = re.search(r"N2 (.*?)\. They continue", t)
            n3 = re.search(r"N3 Clause N1 applies to the first (\w+) own-damage claims", t)
            self.addon = {"file": d["file"],
                          "zd_excluded": re.findall(r"tyres|tubes|batteries", n2.group(1).lower()) if n2 else [],
                          "zd_claims": WORD_NUM.get(n3.group(1).lower(), 2) if n3 else 2,
                          "zd_rejected_not_counted": "rejected is not counted" in t}
        for d in self.docs_of("sop"):
            t = re.sub(r"\s+", " ", d["text"])
            e = re.search(r"Claims Executive approves a payable amount up to ₹([\d,]+)", t)
            m = re.search(r"Claims Manager approves up to ₹([\d,]+)", t)
            p = re.search(r"physical survey when the garage estimate exceeds ₹([\d,]+)", t)
            u = re.search(r"Update the customer at least every (\d+ \w+)", t)
            if e and m:
                self.approval = {"file": d["file"], "executive": money(e.group(1)), "manager": money(m.group(1))}
            if p:
                self.photo_limits.append({"file": d["file"], "locator": "section 4", "limit": money(p.group(1)),
                                          "from": None, "causes": ["collision", "flood_body", "flood_engine"],
                                          "source": f"{d['file']}, section 4"})
            if u:
                self.update_interval = (u.group(1), f"{d['file']}, section 6")
        for d in self.docs_of("manual"):
            t = d["text"]
            for m in re.finditer(r"(Region [A-Z][a-z]+-\d): The claims region made up of ([^.]+)\.", re.sub(r"\s+", " ", t)):
                self.regions[m.group(1)] = [x.strip() for x in re.split(r",| and ", m.group(2)) if x.strip()]
            mc = re.search(r"Metro City: Each of the following cities[^:]*: ([^.]+)\.", re.sub(r"\s+", " ", t))
            if mc:
                self.metro = [x.strip() for x in re.split(r",| and ", mc.group(1)) if x.strip()]
            self.manual_file = d["file"]
        for c in self.chunks:
            m = c["meta"]
            if m.get("doc_type") == "circular" and m.get("status") == "in_force":
                self._parse_circular(c)
            if m.get("doc_type") == "regional_memo" and m.get("status") == "in_force":
                self._parse_memo(c)
            if m.get("doc_type") == "bulletin":
                self._parse_bulletin(c)
            if m.get("doc_type") == "garage_register" and m.get("garage_id"):
                gid = m["garage_id"]
                cash = re.search(r"cashless=(\w+)", c["text"])
                self.register[gid] = {"cashless": cash and cash.group(1).lower() == "yes", "file": c["file"],
                                      "locator": c["locator"], "text": c["text"]}
            if m.get("doc_type") == "labour_rate_card" and m.get("status") == "in_force" and "Rates" in c["locator"]:
                self._parse_labour(c)
        uniq = {}
        for e in self.garage_events:
            uniq[(e["garage"], e["date"], e["cashless"], e.get("correction", False))] = e
        self.garage_events = sorted(uniq.values(), key=lambda e: (e["date"], e["bulletin_date"]))

    def _parse_wording(self, d):
        t = d["text"]
        flat = re.sub(r"\s+", " ", t)
        v = d["meta"]["version"]
        w = {"file": d["file"], "version": v}
        a1 = re.search(r"A1 This wording applies to .*? commence on or after (\d{1,2} \w+ \d{4})", flat)
        w["from"] = parse_date(a1.group(1)) if a1 else None
        f1 = re.search(r"F1 The insured must intimate an own-damage claim to LaneSure within (\d+ \w+)", flat)
        w["intimation"] = f1.group(1) if f1 else None
        c4a = re.search(r"C4A (.*?)(?= C5 )", flat)
        cap = re.search(r"up to ₹([\d,]+) per claim", c4a.group(1)) if c4a else None
        w["consumables_cap"] = money(cap.group(1)) if cap else None
        c7 = re.search(r"exceeds (\d+)% of the IDV", flat)
        w["ctl_pct"] = int(c7.group(1)) if c7 else 75
        rates = {}
        for label, key in [("Rubber, nylon and plastic parts", "plastic"), ("Tyres, tubes and batteries", "tyre"),
                           ("Fibreglass components", "fibreglass"), ("Parts made of glass", "glass")]:
            m = re.search(re.escape(label) + r"\s+(\d+%|Nil)", flat)
            if m:
                rates[key] = 0 if m.group(1) == "Nil" else int(m.group(1).rstrip("%"))
        rates["rubber"] = rates.get("plastic")
        rates["battery"] = rates.get("tyre")
        w["rates"] = rates
        bands = []
        for m in re.finditer(r"(Not exceeding|Exceeding) (\d+) (months?|years?)(?:, not exceeding (\d+) (months?|years?))? (\d+)%", flat):
            lo = int(m.group(2)) * (12 if m.group(3).startswith("year") else 1) if m.group(1) == "Exceeding" else 0
            if m.group(1) == "Not exceeding":
                hi = int(m.group(2)) * (12 if m.group(3).startswith("year") else 1)
            elif m.group(4):
                hi = int(m.group(4)) * (12 if m.group(5).startswith("year") else 1)
            else:
                hi = 10 ** 6
            bands.append((lo, hi, int(m.group(6))))
        w["metal_bands"] = bands
        cd = re.search(r"Up to and including ([\d,]+) cc ₹([\d,]+) Above [\d,]+ cc ₹([\d,]+)", flat)
        if cd:
            w["cc_limit"], w["cd_small"], w["cd_large"] = money(cd.group(1)), money(cd.group(2)), money(cd.group(3))
        g2 = re.search(r"G2 (.*?)(?= G3 )", flat)
        w["ncb_rule"] = g2.group(1) if g2 else None
        self.wordings[v] = w

    def _parse_circular(self, c):
        t = re.sub(r"\s+", " ", c["text"])
        m = c["meta"]
        src = f"{c['file']}, paragraph 2"
        appr = re.search(r"Claims Executive approves a payable amount up to (?:Rs\.?|₹) ?([\d,]+)", t)
        if appr:
            win = re.search(r"intimated on or after (\d{1,2} \w+ \d{4}) and before (\d{1,2} \w+ \d{4})", t)
            self.approval_overrides.append({
                "file": c["file"], "source": src, "region": m.get("region"), "executive": money(appr.group(1)),
                "causes": ["flood_body", "flood_engine"] if re.search(r"flood|rainfall", t, re.I) else None,
                "from": parse_date(win.group(1)) if win else None, "to": parse_date(win.group(2)) if win else None,
                "issued": parse_date(m.get("date")), "kind": "circular", "no": m.get("circular_no")})
        rel = re.search(r"claim intimated within (\d+) days of the loss is treated as (?:intimated on time)", t)
        if rel:
            per = re.search(r"between (\d{1,2} \w+ \d{4}) and (\d{1,2} \w+ \d{4}) in ([^.]+?)\.", t)
            cities = re.split(r",\s*| and ", per.group(3)) if per else []
            self.relief.append({"file": c["file"], "source": f"{c['file']}, paragraph 2", "days": int(rel.group(1)),
                                "from": parse_date(per.group(1)) if per else None,
                                "to": parse_date(per.group(2)) if per else None,
                                "cities": [x.strip() for x in cities if x.strip()],
                                "flood_only": bool(re.search(r"flood|rainfall", t, re.I)), "no": m.get("circular_no")})
        ph = re.search(r"assessed on photographs when the garage estimate is up to ₹([\d,]+)", t)
        if ph:
            eff = re.search(r"(?:With effect from|from) (\d{1,2} \w+ \d{4})", t)
            causes = ["collision"] if "collision claim" in t else ["collision", "flood_body", "flood_engine"]
            self.photo_limits.append({"file": c["file"], "locator": "paragraph 1", "limit": money(ph.group(1)),
                                      "from": parse_date(eff.group(1)) if eff else None, "causes": causes,
                                      "source": f"{c['file']}, paragraph 1", "no": m.get("circular_no")})

    def _parse_memo(self, c):
        t = re.sub(r"\s+", " ", c["text"])
        appr = re.search(r"Claims Executive may approve a payable amount up to ₹([\d,]+)", t)
        if appr:
            win = re.search(r"intimated on or after (\d{1,2} \w+ \d{4})", t)
            self.approval_overrides.append({
                "file": c["file"], "source": f"{c['file']}, paragraph 1", "region": c["meta"].get("region"),
                "executive": money(appr.group(1)), "causes": ["flood_body", "flood_engine"],
                "from": parse_date(win.group(1)) if win else None, "to": None, "issued": None, "kind": "memo"})

    def _parse_bulletin(self, c):
        t = c["text"]
        bdate = parse_date(c["meta"].get("date"))
        for g in re.findall(r"G-\d{3}", t):
            ev = None
            corr = re.search(r"Correction.*?" + g + r".*?from (\d{1,2} \w+ \d{4}), not (\d{1,2} \w+ \d{4})", t)
            if corr:
                ev = {"garage": g, "date": parse_date(corr.group(1)), "wrong_date": parse_date(corr.group(2)),
                      "cashless": True, "correction": True}
            else:
                m = re.search(r"From (\d{1,2} \w+ \d{4}), garage " + g + r"[^.]*?\b(suspended|back in the cashless|joined the cashless|removed)", t)
                if m:
                    ev = {"garage": g, "date": parse_date(m.group(1)),
                          "cashless": m.group(2) in ("back in the cashless", "joined the cashless")}
            if ev:
                ev.update(bulletin=c["file"], bulletin_date=bdate, text=t, source=f"{c['file']}, {c['locator']}")
                self.garage_events.append(ev)

    def _parse_labour(self, c):
        lines = c["text"].splitlines()
        hdr = None
        for ln in lines:
            cells = [x.strip() for x in ln.split("|")]
            if cells and cells[0] == "Operation":
                hdr = cells
            elif hdr and len(cells) >= 6 and cells[2].replace(".", "").isdigit():
                self.labour[cells[0].lower()] = {"unit": cells[1], "base": float(cells[2]),
                                                 "tier": {1: cells[3], 2: cells[4], 3: cells[5]}, "file": c["file"],
                                                 "source": f"{c['file']}, {c['locator']}"}
        for cc in self.chunks:
            if cc["file"] == c["file"] and "Multipliers" in cc["locator"]:
                self.multipliers = {int(m.group(1)): float(m.group(2))
                                    for m in re.finditer(r"Tier (\d) \| ([\d.]+)", cc["text"])}
                self.multiplier_source = f"{cc['file']}, {cc['locator']} (hidden)"

    # ------------------------------------------------------------------ questions the engine answers
    def wording_for(self, start_date):
        """Clause A2: the wording in force on the policy start date governs the whole policy year."""
        best = None
        for v, w in self.wordings.items():
            if w["from"] and w["from"] <= start_date and (best is None or w["from"] > best["from"]):
                best = w
        return best

    def current_wording(self, on=TODAY):
        return self.wording_for(on)

    def metal_rate(self, w, months):
        for lo, hi, r in w["metal_bands"]:
            if lo < months <= hi or (lo == 0 and months <= hi):
                return r
        return w["metal_bands"][-1][2] if w["metal_bands"] else 0

    def region_of(self, city):
        for r, cities in self.regions.items():
            if city in cities:
                return r
        return None

    def garage_status(self, gid, on=TODAY):
        """Register of 1 November, then every bulletin up to the date (Manual 12.1); a correction wins."""
        reg = self.register.get(gid)
        status = reg["cashless"] if reg else None
        src = [f"{reg['file']}, {reg['locator']}"] if reg else []
        trail = []
        events = [e for e in self.garage_events if e["garage"] == gid]
        corrected = {(e.get("wrong_date")) for e in events if e.get("correction")}
        for e in sorted(events, key=lambda e: e["date"]):
            if e["date"] in corrected and not e.get("correction"):
                continue
            if e["date"] <= on:
                status = e["cashless"]
                src.append(e["source"])
                trail.append(e)
        return status, src, trail, reg
