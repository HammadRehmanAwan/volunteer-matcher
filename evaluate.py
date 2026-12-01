#!/usr/bin/env python3
"""
Runs every comparison automatically and writes results/evaluation.md.

  1. Scoreboard: 6 inputs (Case A, Case B, 4 rewordings of Case A) x 4 methods
       - rules, word list only          (match.py as submitted)
       - rules + embedding fallback     (only if fastembed is installed)
       - keyword search                 (word overlap with the statement)
       - availability only              (day/time fits, listing order)
     scored on: right top role, and top-3 lists containing a role that breaks a
     recorded hard constraint (time, mode or distance).
  2. Sensitivity: reruns every input with the strong-fit cut-off at 60/75/90%.

Run:  python evaluate.py            (add --no-embeddings to skip the model)
"""
import argparse
import copy
import sys
from pathlib import Path

import match as m

THRESHOLDS = [0.60, 0.75, 0.90]
OUT = m.HERE / "results" / "evaluation.md"


def load_inputs():
    spec = m.load_json(m.HERE / "cases" / "evaluation_set.json")["inputs"]
    out = []
    for item in spec:
        vol = copy.deepcopy(m.load_case(item["base"]))
        vol["name"] = item["id"]
        for key in ("wants", "statement"):
            if key in item:
                vol[key] = item[key]
        out.append((item, vol))
    return out


def breakers(vol, roles, lexicon):
    """Roles whose recorded facts fail a hard constraint for this volunteer."""
    plain = copy.deepcopy(vol)
    plain["wants"] = []                      # judge constraints only
    res = m.run(plain, roles, lexicon)
    return {e.title for e in res["all"] if e.tier == m.EXCLUDED}


def scoreboard(inputs, roles, lexicon, fallback):
    """Each method returns its top 3 as [(title, tier_or_None)]."""
    rules = lambda fb: (lambda v: [(e.title, e.tier) for e in
                                   m.run(v, roles, lexicon, fallback=fb)["shortlist"]])
    methods = {}
    if fallback is not None:
        methods["Rules + embedding fallback"] = rules(fallback)
    methods["Rules, word list only"] = rules(None)
    methods["Keyword search"] = lambda v: [(b["title"], None) for b in m.keyword_baseline(v["statement"], roles)]
    methods["Availability only"] = lambda v: [(b["title"], None) for b in m.availability_baseline(v, roles)]

    rows = []
    totals = {name: {"right": 0, "broken": 0, "same_as_a": 0, "random_order": None} for name in methods}
    case_a = {name: fn(inputs[0][1]) for name, fn in methods.items()}   # first input is Case A
    expected_random = 0.0
    for item, vol in inputs:
        bad = breakers(vol, roles, lexicon)
        avail = vol["requirements"]["availability"]
        fitting = {r["title"] for r in roles if r["day"] in avail["days"] and r["time"] in avail["times"]}
        expected_random += len(fitting & set(item["expected_top"])) / len(fitting)
        for name, fn in methods.items():
            top3 = fn(vol)
            titles = [t for t, _ in top3]
            right = bool(titles) and titles[0] in item["expected_top"]
            broken = [t for t in titles if t in bad]
            totals[name]["right"] += right
            totals[name]["broken"] += bool(broken)
            if item["id"].startswith("A-reworded") and top3 == case_a[name]:
                totals[name]["same_as_a"] += 1
            rows.append((item["id"], name, top3, right, broken))
    # availability-only depends on listing order: expected score if roles were listed randomly
    totals["Availability only"]["random_order"] = expected_random
    return methods, rows, totals


def sensitivity(inputs, roles, lexicon, fallback):
    """Rerun every input at each cut-off and compare with 75%.

    Reports three kinds of difference separately: ranking order, shown tiers,
    and the 'tier if confirmed' label on Unconfirmed roles."""
    lines = []
    summary = {"order_same": 0, "tier_changes": [], "label_changes": []}
    for item, vol in inputs:
        runs = {t: m.run(vol, roles, lexicon, t, fallback) for t in THRESHOLDS}
        def view(r):
            return ([e.title for e in r["shortlist"]],
                    {e.title: e.tier for e in r["shortlist"]},
                    {e.title: e.tier_if_confirmed for e in r["all"] if e.tier_if_confirmed})
        b_order, b_tiers, b_labels = view(runs[0.75])
        cells, order_same = [], True
        for t in THRESHOLDS:
            order, tiers, labels = view(runs[t])
            diffs = []
            if order != b_order:
                order_same = False
                diffs.append("ORDER: " + " > ".join(order))
            for k in tiers:
                if b_tiers.get(k) != tiers[k]:
                    diffs.append(f"TIER {k}: {b_tiers.get(k)} -> {tiers[k]}")
                    summary["tier_changes"].append(f"{item['id']} at {t:.0%}: {k} {b_tiers.get(k)} -> {tiers[k]}")
            for k in labels:
                if b_labels.get(k) != labels[k]:
                    diffs.append(f"if-confirmed {k}: {b_labels.get(k)} -> {labels[k]}")
                    summary["label_changes"].append(f"{item['id']} at {t:.0%}: {k}")
            cells.append("same" if not diffs else "; ".join(diffs))
        summary["order_same"] += order_same
        base = [(tl, b_tiers[tl]) for tl in b_order]
        lines.append((item["id"], base, cells))
    return lines, summary


def short(title):
    return title.replace(" volunteer", "").replace("Digital ", "Dig. ")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-embeddings", action="store_true")
    a = ap.parse_args()
    roles = m.load_json(m.HERE / "data" / "roles.json")["roles"]
    lexicon = m.load_json(m.HERE / "data" / "lexicon.json")
    fallback, note = None, ""
    if not a.no_embeddings:
        try:
            import fastembed  # noqa: F401
            from embeddings import EmbeddingFallback
            fallback = EmbeddingFallback(lexicon)
        except ImportError:
            note = "_Embedding fallback not run: `pip install fastembed` to include it._\n\n"

    inputs = load_inputs()
    methods, rows, totals = scoreboard(inputs, roles, lexicon, fallback)
    n = len(inputs)
    n_rew = sum(i["id"].startswith("A-reworded") for i, _ in inputs)
    md = ["# Evaluation results", "", "Generated by `python evaluate.py`. Inputs: `cases/evaluation_set.json`.", "",
          note + "## Scoreboard", "",
          f"| Method | Right top role (of {n}) | Top 3 includes a role breaking a recorded constraint (of {n}) "
          f"| Rewordings with the same shortlist and tiers as Case A (of {n_rew}) |",
          "|---|---|---|---|"]
    for name in methods:
        t = totals[name]
        right = f"{t['right']}"
        if t["random_order"] is not None:
            right += f" (only from listing order; expected {t['random_order']:.1f} if roles were listed randomly)"
        same = f"{t['same_as_a']}" if name.startswith("Rules") else "n/a (ignores wording)" \
            if name == "Availability only" else f"{t['same_as_a']}"
        md.append(f"| {name} | {right} | {t['broken']} | {same} |")
    md += ["", "## Every run", "", "| Input | Method | Top 3 | Right top? | Breaks a constraint |", "|---|---|---|---|---|"]
    for iid, name, top3, right, broken in rows:
        shown = " > ".join(f"{t} [{tr}]" if tr else t for t, tr in top3) or "(none)"
        md.append(f"| {iid} | {name} | {shown} | {'yes' if right else 'NO'} | "
                  f"{', '.join(broken) or '-'} |")

    md += ["", "## How each want was interpreted", "", "| Input | Want | Word list | With embedding fallback |", "|---|---|---|---|"]
    for item, vol in inputs:
        plain = m.interpret_wants(vol, lexicon)
        emb = m.interpret_wants(vol, lexicon, fallback) if fallback else plain
        for p, e in zip(plain, emb):
            pw = ", ".join(p["concepts"]) or f"none (literal words {p['literal']})"
            if fallback is None:
                ew = "not run"
            elif e["via"] == "similarity":
                ew = f"{e['similarity']['concept']} (similarity {e['similarity']['similarity']:.2f})"
            else:
                ew = pw if e["concepts"] else "none"
            md.append(f"| {item['id']} | {p['text']} | {pw} | {ew} |")

    md += ["", "## Sensitivity of the strong-fit cut-off", "",
           "Each input rerun at 60% and 90% and compared with 75%. Order, shown tiers and "
           "'if confirmed' labels are reported separately."]
    configs = [("Rules, word list only", None)] + ([("Rules + embedding fallback", fallback)] if fallback else [])
    for label, fb in configs:
        sens, summ = sensitivity(inputs, roles, lexicon, fb)
        md += ["", f"### {label}", "",
               f"**Summary:** order identical at 60/75/90% in {summ['order_same']} of {n} inputs; "
               f"shown tiers changed {len(summ['tier_changes'])} time(s)"
               + (f" ({'; '.join(summ['tier_changes'])})" if summ["tier_changes"] else "")
               + f"; 'if confirmed' labels changed {len(summ['label_changes'])} time(s)"
               + (f" ({'; '.join(summ['label_changes'])})" if summ["label_changes"] else "") + ".", "",
               "| Input | Shortlist at 75% | 60% | 90% |", "|---|---|---|---|"]
        for iid, base, cells in sens:
            sl = " > ".join(f"{t} [{tr}]" for t, tr in base)
            md.append(f"| {iid} | {sl} | {cells[0]} | {cells[2]} |")
    text = "\n".join(md) + "\n"
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(text)
    print(f"Written to {OUT.relative_to(m.HERE)}")


if __name__ == "__main__":
    main()
