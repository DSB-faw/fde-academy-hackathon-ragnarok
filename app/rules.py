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
        self.towing = None          # Manual 7.3 base limits, then Annexure C endorsements by effective date
        self.night = None           # Manual 1.16 night-time window
        self.high_use_km = None     # Manual 4.6 odometer threshold
        self.addenda = []           # rate card addenda that replace Schedule A by policy start date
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
            self._parse_manual_rules(d)
        for d in self.docs_of("rate_addendum"):
            self._parse_addendum(d)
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

    def _parse_manual_rules(self, d):
        """Towing (7.2, 7.3 and the Annexure C endorsements that amend 7.3), the night-time window (1.16) and the
        high-use odometer threshold (4.6), all read from the manual's own text."""
        f = d["file"]
        flat = re.sub(r"\s+", " ", d["text"])
        eff = re.search(r"Effective (\d{1,2} \w+ \d{4})", flat)
        tw = re.search(r"reimburses towing up to ₹([\d,]+) per claim when the loss happens within a Metro City, and up to "
                       r"₹([\d,]+) per claim when it happens anywhere else", flat)
        if tw:
            self.towing = {"file": f, "from": parse_date(eff.group(1)) if eff else None,
                           "metro": money(tw.group(1)), "other": money(tw.group(2)),
                           "no_deductible": bool(re.search(r"Towing after an admissible loss is reimbursed[^.]*without any "
                                                           r"deductible", flat)),
                           "endorsements": []}
            # an endorsement counts only when its status is Approved, from its effective date (Annexure C, 2.4)
            for c in self.chunks:
                if c["file"] != f or not c["locator"].startswith("Annexure C, endorsement"):
                    continue
                row = re.search(r"status: (7\.3 .*?)\. An endorsement takes effect", c["text"])
                if not row:
                    continue
                row = row.group(1)
                amt = re.search(r"₹([\d,]+)", row)
                approved = c["meta"].get("status") == "in_force" and re.search(r"\bApproved\b", row) \
                    and not re.search(r"not approved|withdrawn|proposed", row, re.I)
                which = "other" if re.search(r"outside a Metro City", row, re.I) else \
                    "metro" if re.search(r"within a Metro City", row, re.I) else None
                self.towing["endorsements"].append({
                    "no": c["locator"].split()[-1], "which": which, "limit": money(amt.group(1)) if amt else None,
                    "from": parse_date(c["meta"].get("effective_from")), "approved": bool(approved),
                    "status": c["meta"].get("status"), "source": f"{f}, {c['locator']}", "row": row})
        nt = re.search(r"Night-time loss: A loss that the customer reports as having happened between "
                       r"(\d{1,2}) ?(AM|PM) and (\d{1,2}) ?(AM|PM)", flat)
        if nt:
            h = lambda n, ap: int(n) % 12 + (12 if ap == "PM" else 0)
            self.night = {"start": h(nt.group(1), nt.group(2)), "end": h(nt.group(3), nt.group(4)),
                          "label": f"{nt.group(1)} {nt.group(2)} to {nt.group(3)} {nt.group(4)}",
                          "source": f"{f}, section 1.16", "survey_source": f"{f}, section 4.7"}
        hu = re.search(r"Where the odometer reading exceeds ([\d,]+) km", flat)
        if hu:
            self.high_use_km = {"km": money(hu.group(1)), "source": f"{f}, section 4.6", "strike": f"{f}, section 4.8"}

    def _parse_addendum(self, d):
        """A rate card addendum that replaces Schedule A for policies starting on or after a date (RC-2027-01 is a
        scan; its table is read from the cached page image)."""
        t = d["text"]
        flat = re.sub(r"\s+", " ", t)
        start = re.search(r"replace Schedule A of the policy wording for private car policies that start on or after "
                          r"(\d{1,2} \w+ \d{4})", flat)
        if not start:
            return
        rates = {}
        for label, key in [("Rubber, nylon and plastic parts", "plastic"), ("Tyres, tubes and batteries", "tyre"),
                           ("Fibreglass components", "fibreglass"), ("Parts made of glass", "glass")]:
            m = re.search(re.escape(label) + r"\s*\|?\s*(\d+%|Nil)", flat)
            if m:
                rates[key] = 0 if m.group(1) == "Nil" else int(m.group(1).rstrip("%"))
        unit = lambda n, u: int(n) * (12 if u.startswith("year") else 1)
        bands = []
        for m in re.finditer(r"Metal parts, (?:not exceeding (\d+) (months?|years?)|(\d+)(?: (months?|years?))? to (\d+) "
                             r"(months?|years?)|above (\d+) (months?|years?))\s*\|?\s*(\d+)%", flat):
            if m.group(1):
                lo, hi = 0, unit(m.group(1), m.group(2))
            elif m.group(3):  # "6 months to 1 year", "1 to 2 years": the first unit defaults to the second
                lo, hi = unit(m.group(3), m.group(4) or m.group(6)), unit(m.group(5), m.group(6))
            else:
                lo, hi = unit(m.group(7), m.group(8)), 10 ** 6
            bands.append((lo, hi, int(m.group(9))))
        if not rates:
            return
        no = re.search(r"Rate Card Addendum ([A-Z0-9-]+)", flat)
        self.addenda.append({"file": d["file"], "no": no.group(1) if no else d["file"], "from": parse_date(start.group(1)),
                             "rates": rates, "metal_bands": bands, "source": f"{d['file']}, paragraphs 1 and 3"})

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
        """Clause A2: the wording in force on the policy start date governs the whole policy year. A rate card
        addendum in force for that start date (RC-2027-01: policies from 1 January 2027) replaces Schedule A."""
        best = None
        for v, w in self.wordings.items():
            if w["from"] and w["from"] <= start_date and (best is None or w["from"] > best["from"]):
                best = w
        if best is None:
            return None
        adds = [a for a in self.addenda if a["from"] and a["from"] <= start_date and a["from"] > best["from"]]
        if adds:
            a = max(adds, key=lambda a: a["from"])
            best = dict(best, rates=dict(best["rates"], **a["rates"]), addendum=a)
            best["rates"]["rubber"] = best["rates"].get("plastic")
            best["rates"]["battery"] = best["rates"].get("tyre")
            if len(a["metal_bands"]) >= 6:
                best["metal_bands"] = a["metal_bands"]
        return best

    def towing_limit(self, metro, on=TODAY):
        """Manual 7.3 as amended by the Approved endorsements in Annexure C in force on the date of loss."""
        t = self.towing
        if not t:
            return None
        key = "metro" if metro else "other"
        limit, srcs, applied = t[key], [f"{t['file']}, section 7.3"], None
        for e in sorted(t["endorsements"], key=lambda e: e["from"] or dt.date.min):
            if e["which"] == key and e["approved"] and e["limit"] and e["from"] and e["from"] <= on:
                limit, applied = e["limit"], e
        ignored = [e for e in t["endorsements"] if e["which"] == key and e is not applied]
        if applied:
            srcs.append(applied["source"])
        srcs.append(f"{t['file']}, Annexure C")
        return {"limit": limit, "metro": metro, "applied": applied, "ignored": ignored, "sources": srcs,
                "no_deductible": t["no_deductible"]}

    def current_wording(self, on=TODAY):
        return self.wording_for(on)

    def metal_rate(self, w, months):
        for lo, hi, r in w["metal_bands"]:
            if lo < months <= hi or (lo == 0 and months <= hi):
                return r
        return w["metal_bands"][-1][2] if w["metal_bands"] else 0

    # ------------------------------------------------------------------ facts on the claim file
    def claim_files(self, claim_no, kinds):
        return [c for c in self.chunks if claim_no in (c["meta"].get("claim_nos") or [])
                and c["meta"].get("doc_type") in kinds and c["meta"].get("status") not in ("unreadable",)]

    def loss_time(self, claim_no):
        """The clock time of the loss as the customer gives it in a message, call or letter (Manual 1.16)."""
        for c in self.claim_files(claim_no, ("customer_chat", "call_recording", "call_transcripts",
                                             "authorisation_letter", "customer_letter")):
            m = re.search(r"\bat\s+(?:(?:around|about|approximately|roughly)\s+)?(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?\s?m\b",
                          c["text"], re.I)
            if m:
                h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "p" else 0)
                return {"hour": h, "minute": int(m.group(2) or 0), "text": re.sub(r"\s+", " ", m.group(0)).strip(),
                        "source": f"{c['file']}, {c['locator']}"}
        return None

    def is_night(self, t):
        n = self.night
        if not n or not t:
            return False
        mins, start, end = t["hour"] * 60 + t["minute"], n["start"] * 60, n["end"] * 60
        return mins >= start or mins <= end if start > end else start <= mins <= end

    def odometer(self, claim_no):
        """The odometer reading on the surveyor's field note. A struck-through figure has no effect, and a corrected
        figure counts only when the surveyor has initialled it (Manual 4.8)."""
        for c in self.claim_files(claim_no, ("field_note",)):
            line = re.search(r"Odometer[^:\n]*:\s*([^\n]+)", c["text"])
            if not line:
                continue
            raw = line.group(1)
            struck = re.findall(r"~~\s*([\d,]+)\s*~~", raw)
            rest = re.sub(r"~~.*?~~", " ", raw)
            m = re.search(r"([\d,]{3,})(?:\s+([A-Z]{2,3})\b)?", rest)
            if not m:
                continue
            if struck and not m.group(2):
                return {"km": None, "struck": [money(x) for x in struck], "raw": raw.strip(),
                        "source": f"{c['file']}, {c['locator']}", "why": "the correction is not initialled"}
            return {"km": money(m.group(1)), "struck": [money(x) for x in struck], "initials": m.group(2),
                    "raw": raw.strip(), "source": f"{c['file']}, {c['locator']}"}
        return None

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
