#!/usr/bin/env python3
"""Channel letters (raised / 3D letters) costing and pricing.

Usage:
    python3 letters.py --materials materials.csv --job letters.json [--xlsx out.xlsx] [--factors font_factors.json]

For each text line works out letters count, face area, perimeter (= return length),
bounding box; then materials (face, back, return, trim, vinyl), LED modules,
power and PSUs, processes, cost, price and the equivalent rate on every basis
(per letter, per cm of height per letter, per m2 of bounding box, per linear m of width).
"""
import argparse
import csv
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FACTORS = os.path.join(HERE, "..", "references", "font_factors.json")

# modules per m2 of letter face, by return depth (mm) - editable via job "led_density_per_m2"
LED_DENSITY = [(60, 160), (100, 100), (150, 70), (10**6, 50)]


def num(v, d=0.0):
    try:
        return float(str(v).replace(",", "")) if str(v).strip() != "" else d
    except ValueError:
        return d


def load_materials(path):
    mats = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if not row.get("code"):
                continue
            for k in ("cost", "waste_pct", "sheet_w_mm", "sheet_l_mm"):
                row[k] = num(row.get(k))
            row["buy_unit"] = (row.get("buy_unit") or "piece").lower()
            m = re.search(r"watts?\s*=\s*([\d.]+)", row.get("notes", ""))
            row["watts"] = float(m.group(1)) if m else 0.0
            mats[row["code"].upper()] = row
    return mats


def unit_cost(mat):
    if mat["buy_unit"] == "sheet":
        a = mat["sheet_w_mm"] * mat["sheet_l_mm"] / 1e6
        if a <= 0:
            raise ValueError(f"{mat['code']}: sheet size missing")
        return mat["cost"] / a, "m2"
    if mat["buy_unit"] == "m2":
        return mat["cost"], "m2"
    if mat["buy_unit"] in ("lm", "m"):
        return mat["cost"], "lm"
    return mat["cost"], mat["buy_unit"]


def is_arabic(ch):
    return "؀" <= ch <= "ۿ" or "ݐ" <= ch <= "ݿ" or "ﭐ" <= ch <= "﻿"


def measure_line(line, factors):
    h = num(line["height_mm"])
    m = line.get("measured") or {}
    text = line.get("text", "")
    letters = int(num(m.get("letters"))) or sum(1 for ch in text if not ch.isspace())
    est = {"perimeter_m": 0.0, "face_area_m2": 0.0, "width_mm": 0.0}
    for ch in text:
        if ch.isspace():
            fk = "space"
        else:
            fk = line.get("font") or ("arabic" if is_arabic(ch) else "block")
        f = factors[fk]
        est["width_mm"] += f["width"] * h
        est["perimeter_m"] += f["perimeter"] * h / 1000
        est["face_area_m2"] += f["width"] * h * h * f["fill"] / 1e6
    out = {
        "text": text, "height_mm": h, "letters": letters,
        "perimeter_m": num(m.get("perimeter_m")) or est["perimeter_m"],
        "face_area_m2": num(m.get("face_area_m2")) or est["face_area_m2"],
        "width_mm": num(m.get("width_mm")) or num(line.get("width_mm")) or est["width_mm"],
        "estimated": [k for k in ("perimeter_m", "face_area_m2", "width_mm")
                      if not num(m.get(k)) and not (k == "width_mm" and num(line.get("width_mm")))],
    }
    out["bbox_m2"] = out["width_mm"] * h / 1e6
    return out


def led_density(job):
    if job.get("led_density_per_m2"):
        return num(job["led_density_per_m2"])
    d = num(job.get("return_depth_mm"), 80)
    dens = next(v for lim, v in LED_DENSITY if d <= lim)
    if job.get("type") == "back_lit":
        dens *= 0.7
    return dens


def cost_job(job, mats, factors):
    sets = num(job.get("qty"), 1)
    lines = [measure_line(l, factors) for l in job["lines"]]
    T = {k: sum(l[k] for l in lines) for k in ("letters", "perimeter_m", "face_area_m2", "bbox_m2", "width_mm")}
    letter_cm = sum(l["letters"] * l["height_mm"] / 10 for l in lines)
    depth = num(job.get("return_depth_mm"), 80)
    typ = job.get("type", "face_lit")
    M = {k: str(v).upper() for k, v in (job.get("materials") or {}).items() if v}
    warnings, bom = [], []

    def add(role, code, qty_unit_hint, q_m2=None, q_lm=None, q_pc=None):
        mat = mats.get(code)
        if not mat:
            warnings.append(f"{role}: material '{code}' not in materials list")
            return
        uc, unit = unit_cost(mat)
        if unit == "m2":
            q = q_m2 if q_m2 is not None else (q_lm * depth / 1000 if q_lm is not None else None)
        elif unit == "lm":
            q = q_lm
        else:
            q = q_pc
        if q is None:
            warnings.append(f"{role}: {code} is sold per {unit}, can't use it as {qty_unit_hint}")
            return
        if mat["cost"] == 0:
            warnings.append(f"{code} has cost 0 in the materials list")
        w = mat["waste_pct"] / 100
        bom.append({"type": "material", "name": role, "material": mat.get("name", code), "unit": unit,
                    "net": q, "waste_pct": w * 100, "gross": q * (1 + w), "rate": uc,
                    "cost": q * (1 + w) * uc})

    if "face" in M:
        add("Face", M["face"], "area", q_m2=T["face_area_m2"])
    if "back" in M:
        add("Back", M["back"], "area", q_m2=T["face_area_m2"])
    if "return" in M:  # lm coil, or sheet strips = perimeter x depth
        add(f"Return {depth:g}mm", M["return"], "perimeter", q_lm=T["perimeter_m"])
    if "trim" in M:
        add("Trim cap", M["trim"], "perimeter", q_lm=T["perimeter_m"])
    if "vinyl" in M:
        add("Face vinyl/print", M["vinyl"], "area", q_m2=T["face_area_m2"])
    for extra in job.get("extras", []):  # e.g. spacers, screws, mounting rail
        code = str(extra["material"]).upper()
        add(extra.get("name", code), code, "given qty",
            q_m2=num(extra.get("qty")), q_lm=num(extra.get("qty")), q_pc=num(extra.get("qty")))

    led = {}
    if typ != "non_lit" and "led" in M:
        dens = led_density(job)
        n = max(math.ceil(T["face_area_m2"] * dens), 2 * T["letters"])
        led_mat = mats.get(M["led"], {})
        watts = n * led_mat.get("watts", 0)
        led = {"modules": n, "density_per_m2": dens, "watts": watts}
        add("LED modules", M["led"], "pieces", q_pc=n)
        if "psu" in M:
            psu = mats.get(M["psu"], {})
            if psu.get("watts") and watts:
                k = math.ceil(watts * 1.2 / psu["watts"])
                led["psu"] = k
                add("Power supply", M["psu"], "pieces", q_pc=k)
            else:
                warnings.append("LED or PSU watts missing (put watts=.. in notes)")
    elif typ != "non_lit":
        warnings.append("Lit letters but no LED material given")

    basis = {"area": T["face_area_m2"], "perimeter": T["perimeter_m"], "letters": T["letters"],
             "letter_cm": letter_cm, "bbox": T["bbox_m2"]}
    for pr in job.get("processes", []):
        unit = pr.get("unit", "job")
        q = num(pr["qty"]) if "qty" in pr else basis.get(pr.get("auto"), 1)
        bom.append({"type": "process", "name": pr.get("name", "process"), "material": "", "unit": unit,
                    "net": q, "waste_pct": 0, "gross": q, "rate": num(pr.get("rate")),
                    "cost": num(pr.get("rate")) * q / (sets if unit == "job" else 1),
                    "one_off": unit == "job"})

    direct = sum(b["cost"] for b in bom)
    oh = direct * num(job.get("overhead_pct")) / 100
    est = sorted({k for l in lines for k in l["estimated"]})
    if est:
        warnings.append("Estimated from font factors (not measured): " + ", ".join(est))
    return {"sets": sets, "lines": lines, "totals": T, "letter_cm": letter_cm, "led": led, "bom": bom,
            "direct": direct, "overhead": oh, "cost_per_set": direct + oh,
            "cost_total": (direct + oh) * sets, "warnings": warnings, "type": typ, "depth": depth}


def price(job, c):
    pr = job.get("pricing", {})
    mode = pr.get("mode", "cost_plus")
    T = c["totals"]
    bases = {"per_letter": T["letters"], "per_cm_height": c["letter_cm"],
             "per_m2": T["bbox_m2"], "per_lm": T["width_mm"] / 1000}
    if mode == "cost_plus":
        p = c["cost_per_set"] * (1 + num(pr.get("markup_pct"), 30) / 100)
    elif mode in bases:
        p = num(pr["rate"]) * bases[mode]
    else:
        raise ValueError(f"unknown pricing mode {mode}")
    p *= 1 - num(pr.get("discount_pct")) / 100
    profit = p - c["cost_per_set"]
    mrg = profit / p * 100 if p else 0
    tgt = num(pr.get("target_margin_pct"), 25)
    tgt_p = c["cost_per_set"] / (1 - tgt / 100)
    eq = lambda v: {k: (v / b if b else None) for k, b in bases.items()} | {"per_set": v}
    w = []
    if mrg < num(pr.get("min_margin_pct"), 15):
        w.append(f"Margin {mrg:.1f}% is below the minimum {num(pr.get('min_margin_pct'), 15):.0f}%")
    return {"mode": mode, "price_per_set": p, "price_total": p * c["sets"], "profit_total": profit * c["sets"],
            "margin_pct": mrg, "markup_pct": profit / c["cost_per_set"] * 100 if c["cost_per_set"] else 0,
            "this": eq(p), "break_even": eq(c["cost_per_set"]), "target": eq(tgt_p), "target_margin_pct": tgt,
            "warnings": w}


def f(v, d=0):
    return "-" if v is None else f"{v:,.{d}f}"


def report(job, c, p):
    cur = job.get("currency", "IQD")
    L = [f"# {job.get('project', 'Channel letters')}  —  {job.get('client', '')}",
         f"Type: {c['type']}   Return depth: {c['depth']:g} mm   Sets: {c['sets']:g}   Currency: {cur}\n",
         "| Text | Height mm | Letters | Width mm | Face m² | Perimeter m | Estimated |", "|---|---|---|---|---|---|---|"]
    for l in c["lines"]:
        L.append(f"| {l['text']} | {f(l['height_mm'])} | {l['letters']} | {f(l['width_mm'])} | {f(l['face_area_m2'],3)} | "
                 f"{f(l['perimeter_m'],2)} | {', '.join(l['estimated']) or 'no'} |")
    T = c["totals"]
    L.append(f"\nTotals: {T['letters']} letters, face {f(T['face_area_m2'],3)} m², return/perimeter {f(T['perimeter_m'],2)} m, "
             f"bounding box {f(T['bbox_m2'],3)} m²")
    if c["led"]:
        d = c["led"]
        L.append(f"LED: {d['modules']} modules (@{f(d['density_per_m2'])}/m²), {f(d['watts'],1)} W, PSU: {d.get('psu','-')}")
    L += ["", "| Item | Material | Unit | Net | Waste% | Gross | Rate | Cost/set |", "|---|---|---|---|---|---|---|---|"]
    for b in c["bom"]:
        tag = " (one-off ÷ sets)" if b.get("one_off") else ""
        L.append(f"| {b['name']}{tag} | {b['material'] or b['type']} | {b['unit']} | {f(b['net'],3)} | {f(b['waste_pct'])} | "
                 f"{f(b['gross'],3)} | {f(b['rate'])} | {f(b['cost'])} |")
    L.append(f"\nDirect: {f(c['direct'])}   Overhead: {f(c['overhead'])}   **Cost / set: {f(c['cost_per_set'])}**   "
             f"Order cost: {f(c['cost_total'])}\n")
    L.append(f"## Price ({p['mode']})")
    L.append(f"Price / set: **{f(p['price_per_set'])}**   Order: **{f(p['price_total'])}**   Profit: {f(p['profit_total'])}   "
             f"Margin: {f(p['margin_pct'],1)}%   Markup: {f(p['markup_pct'],1)}%\n")
    L += [f"| Basis | This price | Break-even | {f(p['target_margin_pct'])}% margin |", "|---|---|---|---|"]
    for k, n in (("per_set", "per set"), ("per_letter", "per letter"), ("per_cm_height", "per cm height per letter"),
                 ("per_m2", "per m² (bounding box)"), ("per_lm", "per linear m (text width)")):
        L.append(f"| {n} | {f(p['this'][k])} | {f(p['break_even'][k])} | {f(p['target'][k])} |")
    w = c["warnings"] + p["warnings"]
    if w:
        L += ["\n**Warnings:**"] + [f"- {x}" for x in w]
    return "\n".join(L)


def write_xlsx(path, job, c, p):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Letters"
    ws.append(["Text", "Height mm", "Letters", "Width mm", "Face m2", "Perimeter m", "Estimated"])
    for l in c["lines"]:
        ws.append([l["text"], l["height_mm"], l["letters"], round(l["width_mm"]), round(l["face_area_m2"], 4),
                   round(l["perimeter_m"], 3), ", ".join(l["estimated"])])
    b = wb.create_sheet("BOM")
    b.append(["Item", "Material", "Unit", "Net", "Waste %", "Gross", "Rate", "Cost/set"])
    for x in c["bom"]:
        b.append([x["name"], x["material"], x["unit"], round(x["net"], 3), x["waste_pct"], round(x["gross"], 3),
                  round(x["rate"], 2), round(x["cost"], 2)])
    b.append([])
    for k, v in (("Cost / set", c["cost_per_set"]), ("Price / set", p["price_per_set"]),
                 ("Order price", p["price_total"]), ("Margin %", p["margin_pct"])):
        b.append([k, round(v, 2)])
    r = wb.create_sheet("Rates")
    r.append(["Basis", "This price", "Break-even", "Target"])
    for k in p["this"]:
        r.append([k, p["this"][k], p["break_even"][k], p["target"][k]])
    wb.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--materials", required=True)
    ap.add_argument("--job", required=True)
    ap.add_argument("--factors", default=DEFAULT_FACTORS)
    ap.add_argument("--xlsx")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    with open(a.factors, encoding="utf-8") as fh:
        factors = json.load(fh)
    with open(a.job, encoding="utf-8") as fh:
        job = json.load(fh)
    c = cost_job(job, load_materials(a.materials), factors)
    p = price(job, c)
    if a.json:
        json.dump({"cost": c, "price": p}, sys.stdout, ensure_ascii=False, indent=2)
    else:
        print(report(job, c, p))
    if a.xlsx:
        write_xlsx(a.xlsx, job, c, p)


if __name__ == "__main__":
    main()
