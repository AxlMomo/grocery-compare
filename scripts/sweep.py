#!/usr/bin/env python3
"""Sweep: every saved list in every store in several amounts, each first way checked against the files.

Run it after `collect.py update`, on the same data folder, on any day:
    python3 scripts/sweep.py [--data DIR] [--amounts 1 3 kg u10 u40 large default] [--json]

For each line, store and amount it runs `basket` (one basket per amount, every list in it) and checks
the cheapest way against the files themselves:
  below half   the way's price per kilo, litre, item or pack is below half the lowest shelf price per unit
               of the products it uses (a deal that deep is rare: often a misread deal or count)
  above shelf  the way costs more per unit than the dearest shelf price per unit it uses
  store apart  a store's cost for the same line and amount is under 1/2.5 or over 2.5 times the median store
  file price   a product in the way whose file states its own unit price differently from shelf price / size
               (a store that does so for half the products or more gets one line: its format)
  count apart  a counted product's price per item is under 1/4 or over 4 times the line's median per item
  arithmetic   the parts of the way (n × price) do not add up to its cost, for shelf prices
  cheaper product  a fitting product whose shelf price alone, for the amount (kilos, litres or items; its size from
               the file or the name, grams and millilitres alike), is below the first way
  no way       a store with fitting products and no way, and no line that says why
It also counts the deals each basket left out of the ways, by reason ("the text and the fields disagree"
first). Every finding is printed with its line, store, amount and way; nothing is ranked or dropped.
Exit 0 always (a finding is for a person to read); 2 for a wrong option.
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import collect as C  # noqa: E402

AMOUNTS = ("1", "3", "kg", "u10", "u40", "large", "default")


def amount_for(kind, L):
    if kind == "kg":
        cs = L.get("common_size") or ""
        return "2l" if re.search(r"\d\s*(ml|l)$", cs) else "1.5kg"
    if kind.startswith("u"):
        return kind[1:] + "u"
    return {"default": ""}.get(kind, kind)


def run_basket(kind, doc, data, extra_env):
    specs = []
    for lid, L in doc["lists"].items():
        a = amount_for(kind, L)
        specs.append(f"{lid}={lid}:{a}" if a else f"{lid}={lid}")
    env = dict(os.environ, **extra_env)
    if data:
        env["GROCERY_COMPARE_WORK"] = data
    p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "collect.py"), "basket", f"sweep_{kind}", *specs, "--json"],
                       capture_output=True, text=True, env=env, timeout=1800)
    if p.returncode != 0:
        sys.exit(f"basket for amount {kind} failed: exit {p.returncode}\n{p.stderr[-2000:]}")
    return json.loads(p.stdout)


def unit_of(r, kind_text):
    """the measure a way is counted in, and this product's shelf price per that measure (None: unknown)."""
    if r["sold_by_weight"]:
        return "kg", r["shelf_price"]
    if kind_text in ("kg", "l"):
        sb, b = C.size_in_basis(r)
        return (b, r["shelf_price"] / sb) if sb and b == kind_text else (kind_text, None)
    if kind_text == "items":
        return "items", r["shelf_price"] / (C.count_of(r) or 1)     # basket counts a pack of unknown count as one item
    return "packs", r["shelf_price"]


WAY_RE = re.compile(r"^(?:MIX )?(?P<calc>.*?) = (?P<q>[\d.]+) (?P<unit>packs|items|kg|l)\b.*?\| (?P<who>.*)$")
KG_RE = re.compile(r"^(?P<kg>[\d.]+) kg × [\d.]+(?: \(deal[^)]*\))?(?: \+ (?P<kg2>[\d.]+) kg × [\d.]+)?"
                   r"(?: \[[A-Z]{2}\d+\])? (?P<code>\d+) ")


NAME_SIZE = re.compile(r'(?:(\d+)\s*[*xX×]\s*)?(\d+(?:\.\d+)?)\s*(ק"ג|קג|קילו|גרם|גר|ג|מ"ל|מל|ליטר|ליט|ל)(?![א-ת])')


def own_size(r):
    """this sweep's own reading of a pack's kilos or litres, apart from collect.py's: the file's size when it is a
    weight or volume, else the name's ("1 ק"ג", "8*150 גרם"); grams and millilitres alike."""
    sb, b = C.size_in_basis(r)
    named = None
    for t in (r.get("name"), r.get("description")):
        m = NAME_SIZE.search((t or "").replace("'", '"').replace("״", '"'))
        if m:
            v = float(m.group(2)) * (int(m.group(1)) if m.group(1) else 1)
            named = v if m.group(3) in ('ק"ג', "קג", "קילו", "ליטר", "ליט", "ל") else v / 1000
            break
    if b in ("kg", "l"):
        return named if named and named * 100 <= sb else sb     # "200 גרם" filed as 200 kilos: the name; a carton's "12*375" is not the pack
    return named


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sweep.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", metavar="DIR", help="the data folder of the last update (default: collect.py's own)")
    ap.add_argument("--amounts", nargs="+", choices=AMOUNTS, default=list(AMOUNTS), metavar="KIND",
                    help="amount kinds: 1 and 3 (packs, or N x the estimate for loose produce), kg (1.5 kg or 2 l), "
                         "u10 and u40 (items), large, default (no amount)")
    ap.add_argument("--json", action="store_true", help="the findings as JSON")
    args = ap.parse_args(argv)
    paths = C.Paths(type("A", (), {"data": args.data})())
    w = C.World(paths, list(C.DEFAULT_IDS))
    doc = C.load_products()
    short_to_sid = {v: k for k, v in C.SHORT.items()}
    findings, combos, ways_checked, left_out = [], 0, 0, Counter()
    file_rows, checked_rows = defaultdict(dict), defaultdict(set)
    explained = [0]                                  # stores with no way where a line says why (other sizes, not comparable)
    item_med = {}
    for lid, L in doc["lists"].items():               # count apart: per item, across every store
        per = []
        for it in L["items"]:
            for sid in it["stores"]:
                r = w.c.get(sid, {}).get("products", {}).get(it["code"])
                if r and not r["sold_by_weight"] and r["shelf_price"]:
                    n = C.count_of(r)
                    if n:
                        per.append((r["shelf_price"] / n, sid, r))
        if len(per) >= 5 and re.match(r"^\d+ items$", L.get("common_size") or ""):
            med = statistics.median(x[0] for x in per)
            item_med[lid] = med
            for x, sid, r in per:
                if x < med / 4 or x > med * 4:
                    findings.append(dict(kind="count apart", line=lid, store=C.SHORT[sid], amount="-",
                                         detail=f"{r['barcode']} {r['name']}: {x:.2f} per item, line median {med:.2f} "
                                                f"(count {C.count_of(r)}, file {r['quantity']} {r['unit']}, pack {r['units_in_package']})"))
    for kind in args.amounts:
        j = run_basket(kind, doc, args.data, {})
        for ln in j["lines"]:
            lid, amt = ln["line"], ln["amount"]
            for S, why in ((S, d["reason"]) for S, v in ln["deals_not_in_ways"].items() for d in v):
                left_out[re.sub(r" \(.*", "", why)[:60]] += 1
            costs = {}
            for S in j["stores"]:
                combos += 1
                ways = ln["ways"].get(S) or []
                if not ways:
                    continue
                cost, text = ways[0]
                ways_checked += 1
                sid = short_to_sid[S]
                prods = w.c[sid]["products"]
                m = KG_RE.match(text)
                if m:                                   # a product sold by weight
                    r = prods.get(m.group("code"))
                    kg = float(m.group("kg")) + float(m.group("kg2") or 0)
                    costs[S] = (cost, cost / kg)
                    if r and r["shelf_price"]:
                        ratio = (cost / kg) / r["shelf_price"]
                        if ratio < 0.5:
                            findings.append(dict(kind="below half", line=lid, store=S, amount=amt,
                                                 detail=f"{cost / kg:.2f} per kg against the shelf price {r['shelf_price']:.2f}: {text}"))
                        if cost > r["shelf_price"] * kg + 0.006:         # a cent of rounding is not a finding
                            findings.append(dict(kind="above shelf", line=lid, store=S, amount=amt, detail=text))
                    continue
                m = WAY_RE.match(text)
                if not m:
                    findings.append(dict(kind="unread way", line=lid, store=S, amount=amt, detail=text))
                    continue
                q, unit = float(m.group("q")), m.group("unit")
                costs[S] = (cost, cost / q if q else None)
                codes = [c.split()[0].split("+") for c in m.group("who").split(" ; ")]
                rows = [prods.get(c) for cc in codes for c in cc if prods.get(c)]
                pus = [unit_of(r, unit)[1] for r in rows]
                pus = [x for x in pus if x]
                if pus and q:
                    lo, hi = min(pus), max(pus)
                    if cost / q < 0.5 * lo - 1e-9:
                        findings.append(dict(kind="below half", line=lid, store=S, amount=amt,
                                             detail=f"{cost / q:.2f} per {unit.rstrip('s')} against the lowest shelf price {lo:.2f}: {text}"))
                    if cost > hi * q + 0.006 * max(1, len(rows)):
                        findings.append(dict(kind="above shelf", line=lid, store=S, amount=amt,
                                             detail=f"{cost / q:.2f} per {unit.rstrip('s')} against the dearest shelf price {hi:.2f}: {text}"))
                for r in rows:
                    checked_rows[S].add(r["barcode"])
                    if "file_unit_price_differs" in (r.get("unit_flags") or []) and r.get("price_per") and r.get("file_unit_price_as_basis"):
                        file_rows[S][r["barcode"]] = (lid, amt, r, r["file_unit_price_as_basis"] / r["price_per"])
                parts = re.findall(r"(\d+) × (\d+\.\d\d)(?= |$)", m.group("calc"))
                if parts and "[" not in m.group("calc") and abs(sum(int(n) * float(p) for n, p in parts) - cost) > 0.011:
                    findings.append(dict(kind="arithmetic", line=lid, store=S, amount=amt, detail=text))
            # every fitting product, at its shelf price, against the chosen way; and stores with products but no way
            kind, value = ln.get("amount_kind"), ln.get("amount_value") or 0
            if not kind:                                 # an older collect.py: read the amount's text
                m_ = re.search(r"(?:^|= )≈?([\d.]+) (kg|l|items)\b", amt)
                kind, value = ({"items": "units"}.get(m_.group(2), m_.group(2)), float(m_.group(1))) if m_ else (None, 0)
            for S in j["stores"]:
                sid = short_to_sid[S]
                prods = w.c[sid]["products"]
                fitting = [row for row in ln["rows"] if S in row["cells"] and not row["cells"][S].get("unsure")]
                ways = ln["ways"].get(S) or []
                if not ways:
                    if fitting:
                        why = [k for k, v in (("other sizes", ln["other_sizes"]), ("not comparable", ln.get("not_comparable", {})),
                                              ("count unknown", ln["count_unknown"])) if v.get(S)]
                        if why:
                            explained[0] += 1
                        else:
                            findings.append(dict(kind="no way", line=lid, store=S, amount=amt,
                                                 detail=f"{len(fitting)} fitting products and no way, no line says why: "
                                                        + " ; ".join(f"{x['code']} {x['name']}" for x in fitting[:5])))
                    continue
                best = ways[0][0]
                for row in fitting:
                    r = prods.get(row["code"])
                    if not r or not r["shelf_price"]:
                        continue
                    c = None
                    if r["sold_by_weight"]:
                        c = r["shelf_price"] * value if kind == "kg" else None
                    elif kind in ("kg", "l") and value:
                        sz = own_size(r)
                        c = -(-round(value / sz, 6) // 1) * r["shelf_price"] if sz else None
                    elif kind == "units" and value and C.count_of(r):    # an unknown count is listed by basket, not guessed here
                        c = -(-value // C.count_of(r)) * r["shelf_price"]
                    if c is not None and c < best - 0.01:
                        findings.append(dict(kind="cheaper product", line=lid, store=S, amount=amt,
                                             detail=f"{row['code']} {row['name']} costs {c:.2f} at its shelf price, the first way "
                                                    f"{best:.2f}: {ways[0][1][:120]}"))
            vals = [v[0] for v in costs.values()]
            if len(vals) >= 3:
                med = statistics.median(vals)
                for S, (c, _) in costs.items():
                    if med and (c < med / 2.5 or c > med * 2.5):
                        findings.append(dict(kind="store apart", line=lid, store=S, amount=amt,
                                             detail=f"{c:.2f} against the median store {med:.2f}: {ln['ways'][S][0][1]}"))
    for S, rows_ in file_rows.items():             # a store whose file states most unit prices its own way: one line
        if len(rows_) >= 0.5 * len(checked_rows[S]):
            findings.append(dict(kind="file price", line="-", store=S, amount="-",
                                 detail=f"{len(rows_)} of {len(checked_rows[S])} products used in the ways: the file's own unit price does not "
                                        f"follow shelf price / size (the store's format; the ways use shelf price / size)"))
            continue
        for code, (lid, amt, r, x) in rows_.items():
            findings.append(dict(kind="file price", line=lid, store=S, amount=amt,
                                 detail=f"{code} {r['name']}: shelf {r['shelf_price']} / {r['quantity']} {r['unit']} = "
                                        f"{r['price_per']:g} {r['price_per_basis']}, the file says {r['file_unit_price_as_basis']:g}: the size may be wrong"))
    by_kind = Counter(f["kind"] for f in findings)
    summary = dict(combinations=combos, ways_checked=ways_checked, findings=len(findings), by_kind=dict(by_kind),
                   no_way_explained=explained[0],
                   deals_left_out_by_reason=dict(left_out.most_common()), amounts=args.amounts, lists=len(doc["lists"]))
    if args.json:
        print(json.dumps(dict(summary, items=findings), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(summary, ensure_ascii=False))
        for f in findings:
            print(f"{f['kind']} | {f['line']} | {f['store']} | {f['amount']} | {f['detail']}")
    print(f"count: {combos} line, store and amount combinations, {ways_checked} ways checked, {len(findings)} findings "
          f"({', '.join(f'{k} {v}' for k, v in by_kind.items()) or 'none'})", file=sys.stderr)


if __name__ == "__main__":
    main()
