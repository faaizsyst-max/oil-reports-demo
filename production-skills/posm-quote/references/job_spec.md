# job.json format

```json
{
  "project": "اسم المشروع",
  "client": "اسم الزبون",
  "currency": "IQD",
  "qty": 50,                       // number of finished units
  "parts": [ ... ],                // materials, per ONE unit
  "processes": [ ... ],            // labour / machine / services
  "overhead_pct": 10,              // added on direct cost
  "charge_full_sheets": false,     // true = charge whole sheets, not just used area
  "sell_basis": {"w_mm": 640, "h_mm": 2100, "length_mm": 640},
  "pricing": {"mode": "cost_plus", "markup_pct": 30,
              "target_margin_pct": 25, "min_margin_pct": 15, "discount_pct": 0}
}
```

## parts (per one finished unit)
Each part points to a `material` code from materials.csv. Usage is worked out from what you give:

| You give | Usage | Use for |
|---|---|---|
| `w_mm` + `h_mm` (+ `count`) | m² | MDF, plastic, acrylic, sheet panels |
| `length_mm` (+ `count`) | linear m | edge band, aluminium profile, LED strip, return coil |
| only `count` | pieces | hinges, screws, LED modules, PSU, castors |
| `qty` (+ `count`) | that number in the material's own unit | print m² for a non-rectangular shape, kg of paint, anything measured from the design file |

Optional per part: `waste_pct` (overrides the material's default).

## processes
| Field | Meaning |
|---|---|
| `unit` | `m2`, `lm`, `piece`, `hour`, or `job` (one-off for the whole order, divided by qty) |
| `rate` | price per that unit |
| `qty` | quantity per finished unit (or per job for `job`) |
| `auto` | `"area"`: sum of rectangular part areas, `"perimeter"`: sum of their perimeters (cutting length) |

Typical processes: CNC cutting (lm), laser (lm or hour), painting/spraying (m²), print (m², if not entered as a material), lamination (m²), assembly (piece), packing (piece), design (job), sample/prototype (job), transport (job), installation (piece or job).

## pricing modes
- `cost_plus` + `markup_pct`
- `per_m2` + `rate` (area = `sell_basis` or summed part area)
- `per_lm` + `rate` (length = `sell_basis.lm` or `sell_basis.length_mm`, required)
- `per_piece` + `rate`

The report always adds a table with the equivalent per-piece / per-m² / per-lm rate of
this price, the break-even rate, and the rate that gives `target_margin_pct`.
