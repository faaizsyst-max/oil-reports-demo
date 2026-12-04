#!/usr/bin/env python3
"""POSM / display-stand costing and quotation.

Usage:
    python3 quote.py --materials materials.csv --job job.json [--xlsx out.xlsx] [--json]

Reads the user's materials list and one job spec, computes the bill of
materials, process costs, total cost per unit and for the whole order, then
prices the job by the selling basis the job asks for (cost_plus, per_m2,
per_lm, per_piece) and always shows the equivalent rate on every basis.
"""
import argparse
import csv
import json
import math
import sys


# ---------------------------------------------------------------- materials
def load_materials(path):
    mats = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            code = (row.get("code") or "").strip()
            if not code:
                continue
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            row["cost"] = num(row.get("cost"))
            row["waste_pct"] = num(row.get("waste_pct"))
            row["sheet_w_mm"] = num(row.get("sheet_w_mm"))
            row["sheet_l_mm"] = num(row.get("sheet_l_mm"))
            row["buy_unit"] = (row.get("buy_unit") or "piece").lower()
            mats[code.upper()] = row
    return mats


def num(v, default=0.0):
    try:
        return float(str(v).replace(",", "")) if str(v).strip() != "" else default
    except ValueError:
        return default


def unit_cost(mat):
    """Cost per usage unit: m2 for sheet/m2, m for lm, 1 for piece/other."""
    bu = mat["buy_unit"]
    if bu == "sheet":
        area = mat["sheet_w_mm"] * mat["sheet_l_mm"] / 1e6
        if area <= 0:
            raise ValueError(f"{mat['code']}: sheet size missing")
        return mat["cost"] / area, "m2"
    if bu == "m2":
        return mat["cost"], "m2"
    if bu in ("lm", "m"):
        return mat["cost"], "lm"
    return mat["cost"], bu  # piece, kg, roll, liter ... used as-is


# ---------------------------------------------------------------- costing
def part_usage(p):
    """Usage of one part, per one finished unit, in its natural unit."""
    count = num(p.get("count"), 1)
    if "qty" in p:  # explicit quantity in the material's own unit
        return num(p["qty"]) * count, None
    if p.get("w_mm") and p.get("h_mm"):
        return num(p["w_mm"]) * num(p["h_mm"]) / 1e6 * count, "m2"
    if p.get("length_mm"):
        return num(p["length_mm"]) / 1000 * count, "lm"
    return count, "piece"


def cost_job(job, mats):
    qty = num(job.get("qty"), 1)
    lines, warnings = [], []
    sheet_area_by_mat = {}
    total_area = total_perim = 0.0

    for p in job.get("parts", []):
        code = str(p.get("material", "")).upper()
        mat = mats.get(code)
        if not mat:
            warnings.append(f"Material '{code}' not in materials list (part '{p.get('name')}')")
            continue
        uc, unit = unit_cost(mat)
        use, kind = part_usage(p)
        if kind and kind != unit and not (kind == "piece" and unit not in ("m2", "lm")):
            warnings.append(f"Part '{p.get('name')}' measured as {kind} but {code} is priced per {unit}")
        waste = num(p.get("waste_pct"), mat["waste_pct"]) / 100
        gross = use * (1 + waste)
        if mat["cost"] == 0:
            warnings.append(f"{code} has cost 0 in the materials list")
        lines.append({
            "type": "material", "name": p.get("name", code), "code": code,
            "material": mat.get("name", code), "unit": unit,
            "net_per_unit": use, "waste_pct": waste * 100,
            "gross_per_unit": gross, "unit_cost": uc,
            "cost_per_unit": gross * uc,
        })
        if unit == "m2":
            sheet_area_by_mat[code] = sheet_area_by_mat.get(code, 0) + gross
            if p.get("w_mm") and p.get("h_mm"):
                c = num(p.get("count"), 1)
                total_area += num(p["w_mm"]) * num(p["h_mm"]) / 1e6 * c
                total_perim += 2 * (num(p["w_mm"]) + num(p["h_mm"])) / 1000 * c

    for pr in job.get("processes", []):
        unit = pr.get("unit", "job")
        if "qty" in pr:
            q = num(pr["qty"])
        elif pr.get("auto") == "area":
            q = total_area
        elif pr.get("auto") == "perimeter":
            q = total_perim
        else:
            q = 1
        per_order = unit == "job"  # one-off cost spread over the whole order
        cost = num(pr.get("rate")) * q
        lines.append({
            "type": "process", "name": pr.get("name", "process"), "code": "",
            "material": "", "unit": unit, "net_per_unit": q, "waste_pct": 0,
            "gross_per_unit": q, "unit_cost": num(pr.get("rate")),
            "cost_per_unit": cost / qty if per_order else cost,
            "one_off": per_order,
        })

    # full-sheet check: what if offcuts can't be reused
    sheets = []
    for code, area in sheet_area_by_mat.items():
        m = mats[code]
        if m["buy_unit"] != "sheet":
            continue
        sa = m["sheet_w_mm"] * m["sheet_l_mm"] / 1e6
        n = math.ceil(area * qty / sa - 1e-9)
        sheets.append({"code": code, "area_m2": area * qty, "sheets": n,
                       "full_sheet_cost": n * m["cost"],
                       "area_cost": area * qty * m["cost"] / sa})

    direct = sum(l["cost_per_unit"] for l in lines)
    overhead_pct = num(job.get("overhead_pct"), 0)
    overhead = direct * overhead_pct / 100
    unit_total = direct + overhead

    if job.get("charge_full_sheets"):
        extra = sum(s["full_sheet_cost"] - s["area_cost"] for s in sheets) / qty
        unit_total += extra
    return {
        "qty": qty, "lines": lines, "sheets": sheets, "warnings": warnings,
        "direct_per_unit": direct, "overhead_pct": overhead_pct,
        "overhead_per_unit": overhead, "cost_per_unit": unit_total,
        "cost_total": unit_total * qty,
        "face_area_m2": total_area, "perimeter_m": total_perim,
    }


# ---------------------------------------------------------------- pricing
def price_job(job, c):
    pr = job.get("pricing", {})
    mode = pr.get("mode", "cost_plus")
    qty = c["qty"]
    sell = job.get("sell_basis", {})
    sell_m2 = num(sell.get("m2")) or (num(sell.get("w_mm")) * num(sell.get("h_mm")) / 1e6) or c["face_area_m2"]
    sell_lm = num(sell.get("lm")) or num(sell.get("length_mm")) / 1000 or None

    if mode == "cost_plus":
        unit_price = c["cost_per_unit"] * (1 + num(pr.get("markup_pct"), 30) / 100)
    elif mode == "per_m2":
        unit_price = num(pr["rate"]) * sell_m2
    elif mode == "per_lm":
        if not sell_lm:
            raise ValueError("per_lm pricing needs sell_basis.lm or sell_basis.length_mm")
        unit_price = num(pr["rate"]) * sell_lm
    elif mode == "per_piece":
        unit_price = num(pr["rate"])
    else:
        raise ValueError(f"unknown pricing mode {mode}")

    disc = num(pr.get("discount_pct"), 0)
    unit_price *= 1 - disc / 100
    profit = unit_price - c["cost_per_unit"]
    margin_on_price = profit / unit_price * 100 if unit_price else 0
    markup_on_cost = profit / c["cost_per_unit"] * 100 if c["cost_per_unit"] else 0
    out = {
        "mode": mode, "discount_pct": disc, "unit_price": unit_price,
        "total_price": unit_price * qty, "profit_total": profit * qty,
        "margin_on_price_pct": margin_on_price, "markup_on_cost_pct": markup_on_cost,
        "sell_m2_per_unit": sell_m2, "sell_lm_per_unit": sell_lm,
        "equivalent": {
            "per_piece": unit_price,
            "per_m2": unit_price / sell_m2 if sell_m2 else None,
            "per_lm": unit_price / sell_lm if sell_lm else None,
        },
        "warnings": [],
    }
    mn = num(pr.get("min_margin_pct"), 15)
    if margin_on_price < mn:
        out["warnings"].append(f"Margin {margin_on_price:.1f}% is below the minimum {mn:.0f}%")
    # break-even rates (zero profit) and target-margin rates
    tgt = num(pr.get("target_margin_pct"), 25)
    target_unit = c["cost_per_unit"] / (1 - tgt / 100) if tgt < 100 else None
    out["break_even"] = rates(c["cost_per_unit"], sell_m2, sell_lm)
    out["target"] = {"margin_on_price_pct": tgt, **rates(target_unit, sell_m2, sell_lm)} if target_unit else None
    return out


def rates(unit, m2, lm):
    return {"per_piece": unit, "per_m2": unit / m2 if m2 else None, "per_lm": unit / lm if lm else None}


# ---------------------------------------------------------------- output
def f(v, d=0):
    return "-" if v is None else f"{v:,.{d}f}"


def report(job, c, p, cur):
    L = []
    L.append(f"# {job.get('project', 'Job')}  —  {job.get('client', '')}")
    L.append(f"Quantity: {f(c['qty'])} units   Currency: {cur}\n")
    L.append("| Item | Material/Unit | Net/unit | Waste% | Gross/unit | Rate | Cost/unit |")
    L.append("|---|---|---|---|---|---|---|")
    for l in c["lines"]:
        tag = " (one-off ÷ qty)" if l.get("one_off") else ""
        L.append(f"| {l['name']}{tag} | {l['material'] or l['type']} / {l['unit']} | {f(l['net_per_unit'],3)} | "
                 f"{f(l['waste_pct'])} | {f(l['gross_per_unit'],3)} | {f(l['unit_cost'])} | {f(l['cost_per_unit'])} |")
    L.append(f"\nDirect cost / unit: **{f(c['direct_per_unit'])}**  ")
    L.append(f"Overhead {f(c['overhead_pct'])}%: {f(c['overhead_per_unit'])}  ")
    L.append(f"**Total cost / unit: {f(c['cost_per_unit'])}**   Order cost: {f(c['cost_total'])}\n")
    if c["sheets"]:
        L.append("Sheets to buy for the whole order:")
        for s in c["sheets"]:
            L.append(f"- {s['code']}: {f(s['area_m2'],2)} m² → {s['sheets']} sheets "
                     f"(full-sheet cost {f(s['full_sheet_cost'])} vs area cost {f(s['area_cost'])})")
        L.append("")
    L.append(f"## Price ({p['mode']})")
    L.append(f"Unit price: **{f(p['unit_price'])}**   Order total: **{f(p['total_price'])}**  ")
    L.append(f"Profit: {f(p['profit_total'])}   Margin on price: {f(p['margin_on_price_pct'],1)}%   "
             f"Markup on cost: {f(p['markup_on_cost_pct'],1)}%\n")
    L.append(f"Selling basis per unit: {f(p['sell_m2_per_unit'],3)} m², {f(p['sell_lm_per_unit'],3)} lm "
             f"| Target margin row = {f((p['target'] or {}).get('margin_on_price_pct'))}% margin on price\n")
    L.append("| Basis | This price | Break-even | Target margin |")
    L.append("|---|---|---|---|")
    t = p["target"] or {}
    for k, name in (("per_piece", "per piece"), ("per_m2", "per m²"), ("per_lm", "per linear m")):
        L.append(f"| {name} | {f(p['equivalent'][k])} | {f(p['break_even'][k])} | {f(t.get(k))} |")
    w = c["warnings"] + p["warnings"]
    if w:
        L.append("\n**Warnings:**")
        L += [f"- {x}" for x in w]
    return "\n".join(L)


def write_xlsx(path, job, c, p, cur):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "BOM"
    ws.append([job.get("project", ""), job.get("client", ""), f"Qty {c['qty']:g}", cur])
    ws.append([])
    hdr = ["Item", "Type", "Material", "Unit", "Net/unit", "Waste %", "Gross/unit", "Rate", "Cost/unit"]
    ws.append(hdr)
    for cell in ws[3]:
        cell.font = Font(bold=True)
    for l in c["lines"]:
        ws.append([l["name"], l["type"], l["material"], l["unit"], round(l["net_per_unit"], 4),
                   round(l["waste_pct"], 1), round(l["gross_per_unit"], 4), round(l["unit_cost"], 2),
                   round(l["cost_per_unit"], 2)])
    ws.append([])
    for k, v in (("Direct cost / unit", c["direct_per_unit"]), ("Overhead / unit", c["overhead_per_unit"]),
                 ("Total cost / unit", c["cost_per_unit"]), ("Order cost", c["cost_total"]),
                 ("Unit price", p["unit_price"]), ("Order price", p["total_price"]),
                 ("Profit", p["profit_total"]), ("Margin on price %", p["margin_on_price_pct"])):
        ws.append([k, round(v, 2)])
        ws.cell(ws.max_row, 1).font = Font(bold=True)
    r = wb.create_sheet("Rates")
    r.append(["Basis", "This price", "Break-even", "Target margin"])
    t = p["target"] or {}
    for k in ("per_piece", "per_m2", "per_lm"):
        r.append([k, p["equivalent"][k], p["break_even"][k], t.get(k)])
    if c["sheets"]:
        s = wb.create_sheet("Sheets")
        s.append(["Material", "Area m2 (order)", "Sheets", "Full-sheet cost", "Area cost"])
        for x in c["sheets"]:
            s.append([x["code"], round(x["area_m2"], 3), x["sheets"], x["full_sheet_cost"], round(x["area_cost"], 2)])
    for sh in wb.worksheets:
        for col in sh.columns:
            sh.column_dimensions[col[0].column_letter].width = max(12, max(len(str(x.value or "")) for x in col) + 2)
    wb.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--materials", required=True)
    ap.add_argument("--job", required=True)
    ap.add_argument("--xlsx")
    ap.add_argument("--json", action="store_true", help="print raw JSON instead of the report")
    a = ap.parse_args()
    mats = load_materials(a.materials)
    with open(a.job, encoding="utf-8") as fh:
        job = json.load(fh)
    cur = job.get("currency", "IQD")
    c = cost_job(job, mats)
    p = price_job(job, c)
    if a.json:
        json.dump({"cost": c, "price": p}, sys.stdout, ensure_ascii=False, indent=2)
    else:
        print(report(job, c, p, cur))
    if a.xlsx:
        write_xlsx(a.xlsx, job, c, p, cur)
        print(f"\nSaved {a.xlsx}", file=sys.stderr)


if __name__ == "__main__":
    main()
