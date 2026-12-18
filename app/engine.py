"""Works out amounts and decisions in code, from the rules parsed out of the documents and the database.

An AI model never does arithmetic here. Each function returns the result, a step-by-step working a person
can check, and the sources (file and clause) that decide it.
"""
import datetime as dt

from ingest import TODAY


def d(s):
    return dt.date.fromisoformat(s) if isinstance(s, str) else s


def completed_months(first, last):
    first, last = d(first), d(last)
    m = (last.year - first.year) * 12 + last.month - first.month
    if last.day < first.day:
        m -= 1
    return m


def inr(x):
    """Indian digit grouping: 274000 -> ₹2,74,000."""
    neg = x < 0
    s = str(int(round(abs(x))))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-₹" if neg else "₹") + s


class Engine:
    def __init__(self, rules, db):
        self.r, self.db = rules, db

    # ---------------------------------------------------------------- payable amount (clause C8)
    def payable(self, claim_no):
        c = self.db.claim(claim_no)
        if not c:
            return None
        p = self.db.policy(c["policy_no"])
        w = self.r.wording_for(d(p["start_date"]))
        if not w:
            return {"error": "no wording found for the policy start date"}
        wf = w["file"]
        addons = [a for a in (p["addons"] or "").split(",") if a]
        items = self.db.items(claim_no)
        age = completed_months(p["registration_date"], c["loss_date"])
        steps, sources = [], [f"{wf}, clause C8", f"{wf}, clause A2", f"{wf}, Schedule A", f"{wf}, Schedule B",
                              "database: claims, claim_items, policies"]
        steps.append(f"Policy {p['policy_no']} started on {p['start_date']}, so wording {w['version']} applies "
                     f"(clause A2). Car first registered {p['registration_date']}, loss on {c['loss_date']}: "
                     f"{age} completed months old (clause B5).")
        # Nil Depreciation: first N non-rejected claims in the policy year, in order of intimation (N3)
        zd = "ZD" in addons
        ad = self.r.addon
        if zd:
            others = [x for x in self.db.policy_claims(p["policy_no"])
                      if x["claim_no"] != claim_no and (x["status"] != "rejected" or not ad.get("zd_rejected_not_counted", True))]
            earlier = [x for x in others if (x["intimation_date"], x["claim_no"]) < (c["intimation_date"], c["claim_no"])]
            limit = ad.get("zd_claims", 2)
            position = len(earlier) + 1
            sources += [f"{ad.get('file', '03_Addon_Covers_Wording.pdf')}, clause N1",
                        f"{ad.get('file', '03_Addon_Covers_Wording.pdf')}, clause N2",
                        f"{ad.get('file', '03_Addon_Covers_Wording.pdf')}, clause N3"]
            if position > limit:
                steps.append(f"The policy has Nil Depreciation, but this is claim number {position} in the policy year "
                             f"(earlier: {', '.join(x['claim_no'] for x in earlier)}). Clause N3 covers only the first "
                             f"{limit}, so Schedule A depreciation applies in full.")
                zd = False
            else:
                steps.append(f"Nil Depreciation applies: this is claim {position} of the {limit} the add-on covers in a "
                             f"policy year (clause N3). Tyres, tubes and batteries are still depreciated (clause N2).")
        gross = sum(i["part_cost"] + i["labour_cost"] for i in items)
        # constructive total loss (C7), tested before depreciation and deductibles
        cd = w["cd_small"] if p["engine_cc"] <= w["cc_limit"] else w["cd_large"]
        vd = p["voluntary_deductible"] or 0
        if gross > p["idv"] * w["ctl_pct"] / 100:
            amount = max(0, p["idv"] - cd - vd)
            steps.append(f"Repair cost before depreciation is {inr(gross)}, more than {w['ctl_pct']}% of the IDV "
                         f"{inr(p['idv'])} ({inr(p['idv'] * w['ctl_pct'] / 100)}), so it is a constructive total loss "
                         f"(clause C7): IDV {inr(p['idv'])} less compulsory deductible {inr(cd)} less voluntary "
                         f"deductible {inr(vd)} = {inr(amount)}. Every total loss is approved by the Head of Claims.")
            sources.insert(0, f"{wf}, clause C7")
            return {"amount": amount, "steps": steps, "sources": sources, "wording": w, "total_loss": True,
                    "claim": c, "policy": p}
        parts_net = labour = cons = 0.0
        lines = []
        for i in items:
            labour += i["labour_cost"]
            mat = i["material"]
            if mat == "consumable":
                if "CON" in addons:
                    cons += i["part_cost"]
                    lines.append(f"{i['part_name']}: consumable {inr(i['part_cost'])}, paid under the Consumables add-on")
                else:
                    lines.append(f"{i['part_name']}: consumable {inr(i['part_cost'])}, not payable without the "
                                 f"Consumables add-on (clause C4)")
                continue
            if c["cause"] == "flood_engine" and i["category"] == "engine" and "EP" not in addons:
                lines.append(f"{i['part_name']}: water damage to the engine is excluded without Engine Protect "
                             f"(exception E4), not paid")
                labour -= i["labour_cost"]
                continue
            rate = self.r.metal_rate(w, age) if mat == "metal" else w["rates"].get(mat, 0)
            if zd and mat not in ("tyre", "battery"):
                rate = 0
            net = i["part_cost"] * (100 - rate) / 100
            parts_net += net
            lines.append(f"{i['part_name']} ({mat}): {inr(i['part_cost'])} less {rate}% = {inr(net)}; labour {inr(i['labour_cost'])}")
        if cons and w.get("consumables_cap") and cons > w["consumables_cap"]:
            lines.append(f"Consumables capped at {inr(w['consumables_cap'])} under clause C4A")
            cons = w["consumables_cap"]
            sources.append(f"{wf}, clause C4A")
        total = parts_net + labour + cons
        amount = max(0, round(total - cd - vd))
        steps += lines
        steps.append(f"Parts after depreciation {inr(parts_net)} + labour {inr(labour)} (never depreciated, clause C3)"
                     + (f" + consumables {inr(cons)}" if cons else "") + f" = {inr(total)}; less compulsory "
                     f"deductible {inr(cd)} for {p['engine_cc']} cc (Schedule B) and voluntary deductible {inr(vd)} "
                     f"(clause C6) = {inr(amount)}.")
        return {"amount": amount, "steps": steps, "sources": sources, "wording": w, "total_loss": False,
                "claim": c, "policy": p, "zd": zd}

    # ---------------------------------------------------------------- who approves (SOP 5 + circulars)
    def approver(self, claim_no):
        pay = self.payable(claim_no)
        c = pay["claim"]
        amount = pay["amount"]
        a = self.r.approval
        sop = f"{a.get('file', '04_Claims_Desk_SOP.docx')}, section 5"
        if pay["total_loss"]:
            return {"role": "Head of Claims", "amount": amount, "sources": [sop, f"{self.r.manual_file}, section 8.3"],
                    "why": "every constructive total loss goes to the Head of Claims (SOP section 5, Manual 8.3)", "pay": pay}
        exec_limit, why_src = a["executive"], [sop]
        note = f"SOP section 5 lets a Claims Executive approve up to {inr(exec_limit)}"
        city = c["loss_city"]
        g = self.db.garage(c["garage_id"]) if c["garage_id"] else None
        region = self.r.region_of(city) or (self.r.region_of(g["city"]) if g else None)
        for o in self.r.approval_overrides:
            if o["region"] and region and o["region"].lower().replace("region ", "") != region.lower().replace("region ", ""):
                continue
            if o["region"] and not region:
                continue
            if o["causes"] and c["cause"] not in o["causes"]:
                continue
            if o["from"] and d(c["intimation_date"]) < o["from"]:
                continue
            if o["to"] and d(c["intimation_date"]) >= o["to"]:
                continue
            exec_limit = o["executive"]
            why_src = [o["source"], sop]
            note = (f"{o['file']} sets the Claims Executive limit at {inr(o['executive'])} for {c['cause'].replace('_', ' ')} "
                    f"claims intimated from {o['from']} handled in {o['region']} ({city})")
        if amount <= exec_limit:
            role = "Claims Executive"
        elif amount <= a["manager"]:
            role = "Claims Manager"
        else:
            role = "Head of Claims"
        return {"role": role, "amount": amount, "sources": why_src + pay["sources"][:2], "pay": pay,
                "why": f"the payable amount is {inr(amount)}; {note}; above that a Claims Manager approves up to "
                       f"{inr(a['manager'])} (authority is decided by the payable amount, Manual 8.2)"}

    # ---------------------------------------------------------------- was it intimated on time (F1 + relief)
    def intimation(self, claim_no):
        c = self.db.claim(claim_no)
        p = self.db.policy(c["policy_no"])
        w = self.r.wording_for(d(p["start_date"]))
        delay = (d(c["intimation_date"]) - d(c["loss_date"])).days
        n, unit = w["intimation"].split()
        limit_days = int(n) / 24 if unit.startswith("hour") else int(n)
        res = {"claim": c, "wording": w, "delay_days": delay, "limit": w["intimation"],
               "sources": [f"{w['file']}, clause F1", f"{w['file']}, clause A2", "database: claims, policies"]}
        on_time = delay <= limit_days
        why = f"loss on {c['loss_date']}, intimated on {c['intimation_date']} ({delay} days later); wording " \
              f"{w['version']} clause F1 allows {w['intimation']}"
        for r in self.r.relief:
            if r["cities"] and c["loss_city"] not in r["cities"]:
                continue
            if r["flood_only"] and not c["cause"].startswith("flood"):
                continue
            if r["from"] and not (r["from"] <= d(c["loss_date"]) <= r["to"]):
                continue
            if delay <= r["days"]:
                on_time = True
            why += f"; but circular {r['no']} gives {r['days']} days for {c['cause'].replace('_', ' ')} losses in " \
                   f"{', '.join(r['cities'])} between {r['from']} and {r['to']}"
            res["sources"].insert(0, r["source"])
        res.update(on_time=on_time, why=why)
        return res

    # ---------------------------------------------------------------- photo assessment limit today
    def photo_limit(self, cause="collision", on=TODAY):
        best = None
        for l in self.r.photo_limits:
            if cause not in l["causes"]:
                continue
            if l["from"] and l["from"] > on:
                continue
            if best is None or (l["from"] or dt.date.min) > (best["from"] or dt.date.min):
                best = l
        return best

    # ---------------------------------------------------------------- labour rate at a garage
    def labour_rate(self, operation, gid):
        g = self.db.garage(gid)
        op = None
        for k, v in self.r.labour.items():
            if operation.lower() in k:
                op = (k, v)
        if not g or not op:
            return None
        k, v = op
        tier = int(g["city_tier"])
        mult = getattr(self.r, "multipliers", {}).get(tier)
        rate = round(v["base"] * mult) if mult else float(v["tier"][tier])
        return {"rate": rate, "op": k, "unit": v["unit"], "base": v["base"], "tier": tier, "mult": mult, "garage": g,
                "sources": [v["source"], getattr(self.r, "multiplier_source", v["source"]), "database: garages"]}
