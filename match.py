#!/usr/bin/env python3
"""
Volunteer role matcher - working prototype (Python 3 standard library only).

The pipeline, in the order the code runs it:

  1. INTERPRET  the volunteer's wants: free text -> concepts, using a shared
                vocabulary (data/lexicon.json), so "digital support skills"
                and "get online" land on the same concept.
  2. DERIVE     tags for each role from its title/description with the same
                vocabulary. Every derived tag carries the phrase that produced
                it and is printed as [derived], apart from the recorded fields.
  3. FILTER     on hard constraints BEFORE any ranking. Each check returns
                PASS, FAIL or UNKNOWN. Checks use recorded facts only; a missing
                fact gives UNKNOWN, never a guess.
  4. RANK       the roles that did not FAIL by preference weight.
  5. TIER       Strong fit / Workable / Unconfirmed / Eligible-low-match /
                Excluded, and return up to 3 recommendations, each with a
                reason built from the checks above and the coordinator's
                outstanding checks.

Run:  python match.py --case A            (see README.md for every option)
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field, asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"]
ALL_DAYS = WEEKDAYS + ["Sat", "Sun"]

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"

STRONG = "Strong fit"
WORKABLE = "Workable"
UNCONFIRMED = "Unconfirmed"
LOW = "Eligible, low match"
EXCLUDED = "Excluded"
TIER_ORDER = [STRONG, WORKABLE, UNCONFIRMED, LOW, EXCLUDED]
RECOMMENDABLE = {STRONG, WORKABLE, UNCONFIRMED}

STRONG_THRESHOLD = 0.75   # share of preference weight a role must meet to be "strong"
MAX_RESULTS = 3

# Requirement rules: which volunteer fact satisfies a listed requirement.
# Only a coordinator-verified value counts as confirmed; a volunteer's own
# belief ("self_reported") or doubt ("unsure") leaves eligibility UNKNOWN.
REQUIREMENT_RULES = {
    "verified_safeguarding_clearance": {
        "label": "verified safeguarding clearance",
        "fact": "safeguarding_clearance",
        "confirmed_by": {"verified"},
        "ruled_out_by": {"not_held"},
        "check": "Verify whether the volunteer's existing safeguarding clearance "
                 "is valid for this role, or start a new check before placement.",
    },
}
CLEARANCE_VALUES = ["verified", "self_reported", "unsure", "not_held"]


# --------------------------------------------------------------------------
# Text handling and vocabulary
# --------------------------------------------------------------------------
def norm(text: str) -> str:
    """Lower-case, strip accents, treat hyphens as spaces, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("-", " ")
    return re.sub(r"\s+", " ", text).strip()


def has_phrase(phrase: str, text: str) -> bool:
    """Whole-word / whole-phrase match on normalised text."""
    return re.search(r"(?<![a-z0-9])" + re.escape(norm(phrase)) + r"(?![a-z0-9])",
                     norm(text)) is not None


def detect_concepts(text: str, lexicon: dict) -> dict[str, str]:
    """Return {concept_id: evidence_phrase} for every concept found in text."""
    found = {}
    for cid, concept in lexicon["concepts"].items():
        for term in sorted(concept["terms"], key=len, reverse=True):  # longest first
            if has_phrase(term, text):
                found[cid] = term
                break
    return found


STOPWORDS = set("""a an and the to of in on for with my me i im i'm is are be am
it at as by or if so up can do don't dont not no only fine ideally using use want
would like help helping free know whether""".split())


def content_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", norm(text)) if w not in STOPWORDS]


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------
@dataclass
class Check:
    name: str
    status: str          # PASS / FAIL / UNKNOWN
    detail: str          # full explanation (trace)
    coordinator_check: str = ""
    short: str = ""      # compact phrase used in the one-line reason


@dataclass
class WantResult:
    text: str
    weight: float
    essential: bool
    status: str          # met / partly met / conflict / not stated
    points: float
    detail: str
    short: str = ""


@dataclass
class Evaluation:
    role_id: str
    title: str
    record: dict
    derived_tags: dict
    assumptions: list
    checks: list = field(default_factory=list)
    wants: list = field(default_factory=list)
    score: float = 0.0
    tier: str = ""
    tier_if_confirmed: str = ""
    reason: str = ""
    coordinator_checks: list = field(default_factory=list)


def load_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def interpret_wants(volunteer: dict, lexicon: dict, fallback=None) -> list[dict]:
    """Map each free-text want to vocabulary concepts (step 1).

    Order of preference: (a) word-list terms; (b) only if (a) finds nothing and
    the optional embedding fallback is switched on, the single closest concept
    above its similarity threshold; (c) otherwise the want's literal words.
    """
    out = []
    for w in volunteer.get("wants", []):
        concepts, via, similarity = detect_concepts(w["text"], lexicon), "word list", None
        if not concepts and fallback is not None:
            similarity = fallback.best_concept(w["text"])
            if similarity:
                concepts, via = {similarity["concept"]: similarity["nearest_term"]}, "similarity"
        out.append({
            "text": w["text"],
            "weight": float(w.get("weight", 1)),
            "essential": bool(w.get("essential", False)),
            "concepts": concepts,
            "via": via if concepts else "literal words",
            "similarity": similarity,
            # if nothing above maps the want, fall back to its literal words
            "literal": [] if concepts else content_words(w["text"]),
        })
    return out


# --------------------------------------------------------------------------
# Step 3: hard constraints (PASS / FAIL / UNKNOWN)
# --------------------------------------------------------------------------
def describe_availability(avail: dict) -> str:
    days, times = avail.get("days", []), avail.get("times", [])
    d = "weekday" if sorted(days, key=ALL_DAYS.index) == WEEKDAYS else "/".join(days)
    return f"{d} {'/'.join(times)}s".strip()


def effective_mode(role: dict) -> tuple[str | None, str | None]:
    """Delivery mode from the record. Returns (mode, assumption_or_None)."""
    if role.get("mode"):
        return role["mode"], None
    if role.get("distance_miles") is not None:
        return "in_person", ("Mode not recorded; treated as in person because the "
                             "listing records a distance (assumption, not a recorded fact).")
    return None, None


def check_availability(role, vol) -> Check:
    avail = vol["requirements"].get("availability")
    day, time = role.get("day"), role.get("time")
    if not day or not time:
        return Check("availability", UNKNOWN, "role day/time not recorded",
                     "Confirm when this role takes place.", short="day/time not recorded")
    if not avail:
        return Check("availability", UNKNOWN, "volunteer availability not given",
                     "Ask the volunteer when they are free.", short="volunteer availability unknown")
    ok = day in avail.get("days", []) and time in avail.get("times", [])
    where = "within" if ok else "outside"
    return Check("availability", PASS if ok else FAIL,
                 f"{day} {time} is {where} availability ({describe_availability(avail)})",
                 short=f"{day} {time}" + ("" if ok else f" is outside {describe_availability(avail)}"))


def check_mode(role, vol, mode, assumed=False) -> Check:
    accepted = vol["requirements"].get("modes")
    if mode is None:
        return Check("mode", UNKNOWN, "delivery mode not recorded",
                     "Confirm whether the role is online or in person.", short="mode not recorded")
    if not accepted:
        return Check("mode", UNKNOWN, "volunteer has not said online or in person",
                     "Ask the volunteer whether online, in person or both suit them.",
                     short="volunteer's mode unknown")
    label = mode.replace("_", " ") + (" (assumed: listing records a distance)" if assumed else "")
    if mode in accepted:
        return Check("mode", PASS, f"{label}, which the volunteer accepts", short=label)
    only = " or ".join(m.replace("_", " ") for m in accepted)
    return Check("mode", FAIL, f"role is {label}; volunteer accepts {only} only",
                 short=f"role is {label}, volunteer is {only} only")


def check_travel(role, vol, mode) -> Check:
    if mode == "online":
        return Check("travel", PASS, "online, so no travel", short="no travel")
    if mode is None:
        return Check("travel", UNKNOWN, "cannot tell whether travel is needed",
                     "Confirm the role's location.", short="location unknown")
    limit = vol["requirements"].get("max_travel_miles")
    dist = role.get("distance_miles")
    if limit is None:
        also = " and the listing has no distance" if dist is None else ""
        return Check("travel", UNKNOWN, f"volunteer's travel limit not given{also}",
                     "Ask the volunteer how far they can travel"
                     + (", and confirm the role's location." if dist is None else "."),
                     short="travel limit unknown" + (", distance not recorded" if dist is None else ""))
    if dist is None:
        return Check("travel", UNKNOWN, "distance not recorded in the listing",
                     f"Confirm the role's location is within {limit:g} miles of the volunteer.",
                     short="distance not recorded")
    ok = dist <= limit
    miles = f"{dist:g} mile{'' if dist == 1 else 's'}"
    return Check("travel", PASS if ok else FAIL,
                 f"{miles} is {'within' if ok else 'beyond'} the {limit:g}-mile limit",
                 short=f"{miles} away" if ok else f"{miles} is beyond the {limit:g}-mile limit")


def check_requirements(role, vol) -> list[Check]:
    checks = []
    for req in role.get("requirements_listed", []):
        rule = REQUIREMENT_RULES.get(req)
        if rule is None:
            checks.append(Check(f"requirement: {req}", UNKNOWN,
                                f"listing requires '{req}', which the matcher does not understand",
                                f"Check the volunteer meets '{req}'.", short=f"'{req}' not understood"))
            continue
        value = vol.get("facts", {}).get(rule["fact"], "not given")
        if value in rule["confirmed_by"]:
            checks.append(Check(f"requirement: {rule['label']}", PASS,
                                f"{rule['label']}: confirmed ({value})", short=f"{rule['label']} confirmed"))
        elif value in rule["ruled_out_by"]:
            checks.append(Check(f"requirement: {rule['label']}", FAIL,
                                f"needs {rule['label']}; volunteer does not hold it",
                                short=f"needs {rule['label']}, volunteer does not hold it"))
        else:
            checks.append(Check(f"requirement: {rule['label']}", UNKNOWN,
                                f"needs {rule['label']}; volunteer's status is '{value}', "
                                "so eligibility cannot be confirmed", rule["check"],
                                short=f"needs {rule['label']}; volunteer is '{value}'"))
    if not checks:
        checks.append(Check("requirements", PASS, "no requirement listed",
                            short="no requirement listed"))
    return checks


# --------------------------------------------------------------------------
# Step 4: preferences (and essential wants, which act as hard constraints)
# --------------------------------------------------------------------------
def score_want(want: dict, role_text: str, tags: dict, lexicon: dict) -> WantResult:
    labels = lexicon["concepts"]
    if want["concepts"]:
        met, conflict, missing, short = [], [], [], []
        for cid in want["concepts"]:
            opp = lexicon.get("opposites", {}).get(cid)
            lab = labels[cid]["label"]
            if cid in tags:
                met.append(f"{lab} (listing says '{tags[cid]['evidence']}')")
                short.append(f"{lab}: yes ('{tags[cid]['evidence']}')")
            elif opp and opp in tags:
                conflict.append(f"listing says '{tags[opp]['evidence']}', not {lab}")
                short.append(f"{lab}: no ('{tags[opp]['evidence']}')")
            else:
                missing.append(f"{lab} not mentioned in listing")
                short.append(f"{lab}: not mentioned")
        share = len(met) / len(want["concepts"])
    else:  # literal fallback
        hits = [w for w in want["literal"] if has_phrase(w, role_text)]
        share = len(hits) / len(want["literal"]) if want["literal"] else 0
        met = [f"literal words {hits}"] if hits else []
        conflict, missing = [], ([] if hits else ["no matching words in listing"])
        short = [f"'{want['text']}': " + (f"words {hits}" if hits else "no matching words")]
    status = ("met" if share == 1 else "partly met" if share > 0
              else "conflict" if conflict else "not stated")
    detail = "; ".join(met + conflict + missing)
    return WantResult(want["text"], want["weight"], want["essential"], status,
                      want["weight"] * share, detail, "; ".join(short))


def essential_check(w: WantResult) -> Check:
    name = f"essential want: {w.text}"
    if w.status == "met":
        return Check(name, PASS, w.detail, short=f"essential '{w.text}' met")
    if w.status == "conflict":
        return Check(name, FAIL, w.detail, short=f"essential '{w.text}' not offered ({w.short})")
    return Check(name, UNKNOWN, f"listing does not say ({w.detail})",
                 f"Confirm with the role owner: does the role offer '{w.text}'?",
                 short=f"essential '{w.text}' not stated in listing")


# --------------------------------------------------------------------------
# Steps 2-5 for one role
# --------------------------------------------------------------------------
def evaluate_role(role: dict, vol: dict, wants: list[dict], lexicon: dict,
                  strong_threshold: float = STRONG_THRESHOLD) -> Evaluation:
    role_text = f"{role['title']}. {role.get('description', '')}"
    tags = {cid: {"evidence": ev, "source": "derived: vocabulary match on listing text"}
            for cid, ev in detect_concepts(role_text, lexicon).items()}
    mode, assumption = effective_mode(role)
    record = {k: v for k, v in role.items() if not k.startswith("_")}
    ev = Evaluation(role["id"], role["title"], record, tags,
                    [a for a in [assumption] if a] + role.get("_runtime_notes", []))

    # Step 3: hard constraints first
    ev.checks = [check_availability(role, vol), check_mode(role, vol, mode, bool(assumption)),
                 check_travel(role, vol, mode)] + check_requirements(role, vol)

    # Step 4: wants
    ev.wants = [score_want(w, role_text, tags, lexicon) for w in wants]
    ev.checks += [essential_check(w) for w in ev.wants if w.essential]
    pref = [w for w in ev.wants if not w.essential]
    total = sum(w.weight for w in pref)
    ev.score = (sum(w.points for w in pref) / total) if total else 1.0

    # Step 5: tier
    fails = [c for c in ev.checks if c.status == FAIL]
    unknowns = [c for c in ev.checks if c.status == UNKNOWN]
    pref_tier = (STRONG if ev.score >= strong_threshold else
                 WORKABLE if ev.score > 0 else LOW)
    if fails:
        ev.tier = EXCLUDED
    elif unknowns:
        ev.tier, ev.tier_if_confirmed = UNCONFIRMED, pref_tier
    else:
        ev.tier = pref_tier
    ev.coordinator_checks = [c.coordinator_check for c in unknowns if c.coordinator_check]
    ev.reason = build_reason(ev, fails, unknowns)
    return ev


def build_reason(ev: Evaluation, fails, unknowns) -> str:
    """One-line reason assembled only from the checks and want results above."""
    if fails:
        return "Excluded: " + "; ".join(c.short for c in fails) + "."
    parts = []
    if unknowns:
        parts.append("Not confirmed: " + "; ".join(c.short for c in unknowns) + ".")
    fits = [c.short for c in ev.checks if c.status == PASS and not c.name.startswith("essential")]
    if fits:
        parts.append("Fits: " + "; ".join(fits) + ".")
    if ev.wants:
        parts.append("Wants: " + "; ".join(w.short for w in ev.wants) + ".")
    if ev.tier == UNCONFIRMED:
        parts.append(f"Becomes '{ev.tier_if_confirmed}' if confirmed.")
    return " ".join(parts)


# --------------------------------------------------------------------------
# Whole run
# --------------------------------------------------------------------------
def rank_key(ev: Evaluation):
    unknowns = sum(c.status == UNKNOWN for c in ev.checks)
    return (TIER_ORDER.index(ev.tier), -ev.score, unknowns, ev.title)


def run(volunteer: dict, roles: list[dict], lexicon: dict,
        strong_threshold: float = STRONG_THRESHOLD, fallback=None) -> dict:
    wants = interpret_wants(volunteer, lexicon, fallback)
    evals = sorted((evaluate_role(r, volunteer, wants, lexicon, strong_threshold) for r in roles),
                   key=rank_key)
    recommendable = [e for e in evals if e.tier in RECOMMENDABLE]
    shortlist = recommendable[:MAX_RESULTS]
    return {
        "volunteer": volunteer,
        "interpreted_wants": wants,
        "shortlist": shortlist,
        "also_possible": recommendable[MAX_RESULTS:],
        "low_match": [e for e in evals if e.tier == LOW],
        "excluded": [e for e in evals if e.tier == EXCLUDED],
        "all": evals,
        "notes": summary_notes(shortlist, evals),
        "strong_threshold": strong_threshold,
        "similarity_model": getattr(fallback, "model_name", None),
        # new word mappings the embedding model proposed, for a coordinator to approve
        "suggested_terms": [{"phrase": w["text"], **w["similarity"]}
                            for w in wants if w["via"] == "similarity"],
    }


def summary_notes(shortlist, evals) -> list[str]:
    notes = []
    tiers = [e.tier for e in shortlist]
    if STRONG not in tiers:
        msg = "No strong fit: no role meets every confirmed requirement AND enough of the wants."
        upgradable = [e for e in evals if e.tier == UNCONFIRMED and e.tier_if_confirmed == STRONG]
        if upgradable:
            msg += " " + "; ".join(f"{e.title} becomes one if confirmed: {' / '.join(e.coordinator_checks)}"
                                  for e in upgradable)
        notes.append(msg)
    if len(shortlist) < MAX_RESULTS:
        n_ex = sum(e.tier == EXCLUDED for e in evals)
        n_low = sum(e.tier == LOW for e in evals)
        notes.append(f"Only {len(shortlist)} role(s) recommended: {n_ex} failed a hard constraint "
                     f"and {n_low} met the requirements but matched none of the wants.")
    return notes


# --------------------------------------------------------------------------
# Baseline for comparison: plain keyword overlap, no constraints
# --------------------------------------------------------------------------
def listing_text(role: dict) -> str:
    """The listing as a person would read it, including schedule/place words."""
    where = (role["mode"] or "").replace("_", " ")
    dist = f"{role['distance_miles']:g} miles" if role.get("distance_miles") is not None else ""
    reqs = " ".join(r.replace("_", " ") for r in role["requirements_listed"]) or "no requirement listed"
    return " ".join(x for x in [role["title"], role.get("description", ""), role["day"],
                                role["time"], where, dist, reqs] if x)


def availability_baseline(volunteer: dict, roles: list[dict], k: int = MAX_RESULTS) -> list[dict]:
    """Second simple alternative: keep roles whose day/time fits, in listing order."""
    avail = volunteer["requirements"].get("availability") or {}
    fits = [r for r in roles if r.get("day") in avail.get("days", [])
            and r.get("time") in avail.get("times", [])]
    return [{"title": r["title"]} for r in fits[:k]]


def keyword_baseline(statement: str, roles: list[dict], k: int = MAX_RESULTS) -> list[dict]:
    query = set(content_words(statement))
    scored = []
    for r in roles:
        overlap = sorted(query & set(content_words(listing_text(r))))
        if overlap:
            scored.append({"title": r["title"], "score": len(overlap), "matched": overlap})
    return sorted(scored, key=lambda s: (-s["score"], s["title"]))[:k]


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------
def fmt_record(rec: dict) -> str:
    def show(v):
        return "not recorded" if v is None else (v if v != "" else "(none)")
    dist = rec.get("distance_miles")
    return (f"{rec['day']} {rec['time']}, mode: {show(rec['mode'])}, "
            f"distance: {'not recorded' if dist is None else f'{dist:g} mi'}, "
            f"requirements: {', '.join(rec['requirements_listed']) or 'none listed'}")


def render_text(result: dict, trace: bool = False, baseline: list | None = None) -> str:
    vol = result["volunteer"]
    req = vol["requirements"]
    L = []
    L.append("=" * 78)
    L.append(f"VOLUNTEER: {vol.get('name', 'custom input')}")
    if vol.get("statement"):
        L.append(f"  Says: \"{vol['statement']}\"")
    L.append("  REQUIREMENTS (hard - applied before ranking):")
    avail = req.get("availability")
    L.append(f"    availability : {describe_availability(avail) if avail else 'not given'}")
    L.append(f"    modes        : {', '.join(req.get('modes') or ['not given'])}")
    mt = req.get("max_travel_miles")
    L.append(f"    max travel   : {'not given' if mt is None else f'{mt:g} miles (in-person roles)'}")
    for k, v in vol.get("facts", {}).items():
        L.append(f"    fact         : {k} = {v}")
    L.append("  WANTS (interpreted with the shared vocabulary):")
    for w in result["interpreted_wants"]:
        kind = "ESSENTIAL" if w["essential"] else f"preference, weight {w['weight']:g}"
        if w["via"] == "similarity":
            sim = w["similarity"]
            how = (f"{sim['concept']} <- similarity {sim['similarity']:.2f} to '{sim['nearest_term']}' "
                   f"(embedding fallback; no word-list term matched)")
        elif w["concepts"]:
            how = ", ".join(f"{c} <- '{e}'" for c, e in w["concepts"].items())
        else:
            how = f"no vocabulary match; literal words {w['literal']}"
        L.append(f"    \"{w['text']}\" ({kind}) -> [derived] {how}")
    if result.get("suggested_terms"):
        L.append("  SUGGESTED WORD-LIST ADDITIONS (coordinator to approve before they become rules):")
        for t in result["suggested_terms"]:
            L.append(f"    add '{t['phrase']}' to {t['concept']}?  (similarity {t['similarity']:.2f}, "
                     f"{t['margin']:.2f} ahead of {t['runner_up']})")
    if result.get("strong_threshold", STRONG_THRESHOLD) != STRONG_THRESHOLD:
        L.append(f"  Strong-fit cut-off: {result['strong_threshold']:.0%} (default {STRONG_THRESHOLD:.0%})")
    L.append("-" * 78)
    L.append(f"SHORTLIST (up to {MAX_RESULTS}, in order)")
    if not result["shortlist"]:
        L.append("  No role can be recommended.")
    for i, e in enumerate(result["shortlist"], 1):
        L.append(f"  {i}. {e.title}  [{e.tier}]  preference match {e.score:.0%}")
        L.append(f"     Why: {e.reason}")
        L.append("     Coordinator to check: " + (" / ".join(e.coordinator_checks)
                                                    or "nothing open from the record"))
    for n in result["notes"]:
        L.append(f"  NOTE: {n}")
    if result["also_possible"]:
        L.append("ALSO POSSIBLE (beyond the top 3):")
        for e in result["also_possible"]:
            L.append(f"  - {e.title} [{e.tier}]: {e.reason}")
    if result["low_match"]:
        L.append("ELIGIBLE BUT NOT RECOMMENDED (meets requirements, matches no wants):")
        for e in result["low_match"]:
            L.append(f"  - {e.title}: {e.reason}")
    if result["excluded"]:
        L.append("EXCLUDED BY HARD CONSTRAINTS:")
        for e in result["excluded"]:
            L.append(f"  - {e.title}: {e.reason[len('Excluded: '):]}")
    if baseline is not None:
        L.append("-" * 78)
        L.append("COMPARISON - plain keyword search on the volunteer's statement (no constraints):")
        for i, b in enumerate(baseline, 1):
            L.append(f"  {i}. {b['title']} (score {b['score']}: {', '.join(b['matched'])})")
    if trace:
        L.append("-" * 78)
        L.append("FULL TRACE (every role, every check)")
        for e in result["all"]:
            L.append(f"  {e.role_id} {e.title} -> {e.tier}"
                     + (f" (if confirmed: {e.tier_if_confirmed})" if e.tier_if_confirmed else ""))
            L.append(f"     record   : {fmt_record(e.record)}")
            for cid, t in e.derived_tags.items():
                L.append(f"     [derived] {cid} <- '{t['evidence']}'")
            for a in e.assumptions:
                L.append(f"     [assumption] {a}")
            for c in e.checks:
                L.append(f"     {c.status:<7} {c.name}: {c.detail}")
            for w in e.wants:
                L.append(f"     want    '{w.text}': {w.status} ({w.points:g}/{w.weight:g}) {w.detail}")
    L.append("=" * 78)
    return "\n".join(L)


def to_jsonable(result: dict) -> dict:
    out = {}
    for k, v in result.items():
        if isinstance(v, list) and v and isinstance(v[0], Evaluation):
            out[k] = [asdict(e) for e in v]
        else:
            out[k] = v
    return out


# --------------------------------------------------------------------------
# Input building (shared by CLI and web form)
# --------------------------------------------------------------------------
def parse_want(spec: str) -> dict:
    """'3:help one to one'  or  '!3:help one to one' (essential)  or  'help one to one'."""
    essential = spec.startswith("!")
    spec = spec.lstrip("!").strip()
    weight, text = 1.0, spec
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*:\s*(.+)$", spec)
    if m:
        weight, text = float(m.group(1)), m.group(2)
    return {"text": text.strip(), "weight": weight, "essential": essential}


def apply_role_facts(roles: list[dict], specs: list[str]) -> list[dict]:
    """'R6:distance_miles=2' -> adds a coordinator-supplied fact, clearly marked."""
    roles = json.loads(json.dumps(roles))
    for spec in specs or []:
        m = re.match(r"^(\w+):(\w+)=(.*)$", spec)
        if not m:
            raise SystemExit(f"Bad --role-fact '{spec}'. Use e.g. R6:distance_miles=2")
        rid, key, val = m.groups()
        role = next((r for r in roles if r["id"] == rid), None)
        if role is None or key.startswith("_") or key in ("id", "title"):
            raise SystemExit(f"Unknown role or field in '{spec}'")
        try:
            parsed = json.loads(val)
        except json.JSONDecodeError:
            parsed = val
        role[key] = parsed
        role.setdefault("_runtime_notes", []).append(
            f"{key} = {val} was supplied at run time (coordinator-confirmed), not in the original listing.")
    return roles


def load_case(case: str) -> dict:
    return load_json(HERE / "cases" / f"case_{case.lower()}.json")


# --------------------------------------------------------------------------
# Minimal web form (python match.py --serve) - same engine, no extra installs
# --------------------------------------------------------------------------
def serve(port: int, roles_path: Path, lexicon_path: Path, fallback=None):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import urlparse, parse_qs

    def form_page(q: dict) -> str:
        case = q.get("preset", ["A"])[0]
        base = load_case(case if case in ("A", "B") else "A")
        if "submitted" in q:
            vol = {
                "name": "Web form input",
                "statement": q.get("statement", [""])[0],
                "requirements": {
                    "availability": {"days": q.get("day", []), "times": q.get("time", [])},
                    "modes": q.get("mode", []),
                    "max_travel_miles": (float(q["miles"][0]) if q.get("miles", [""])[0] else None),
                },
                "wants": [parse_want(line) for line in q.get("wants", [""])[0].splitlines() if line.strip()],
                "facts": {"safeguarding_clearance": q.get("clearance", ["unsure"])[0]},
            }
        else:
            vol = base
        roles = apply_role_facts(load_json(roles_path)["roles"],
                                 [s for s in q.get("rolefacts", [""])[0].splitlines() if s.strip()])
        result = run(vol, roles, load_json(lexicon_path), fallback=fallback)
        report = render_text(result, trace="trace" in q,
                             baseline=keyword_baseline(vol.get("statement", ""), roles))
        req = vol["requirements"]
        chk = lambda cond: "checked" if cond else ""
        days = "".join(f'<label><input type="checkbox" name="day" value="{d}" '
                       f'{chk(d in req["availability"]["days"])}>{d}</label> ' for d in ALL_DAYS)
        times = "".join(f'<label><input type="checkbox" name="time" value="{t}" '
                        f'{chk(t in req["availability"]["times"])}>{t}</label> '
                        for t in ["daytime", "evening"])
        modes = "".join(f'<label><input type="checkbox" name="mode" value="{m}" '
                        f'{chk(m in req["modes"])}>{m.replace("_", " ")}</label> '
                        for m in ["online", "in_person"])
        clr = vol.get("facts", {}).get("safeguarding_clearance", "unsure")
        clearance = "".join(f'<option {"selected" if v == clr else ""}>{v}</option>'
                            for v in CLEARANCE_VALUES)
        wants = "\n".join(("!" if w.get("essential") else "") + f"{w.get('weight', 1):g}:{w['text']}"
                          for w in vol["wants"])
        miles = "" if req.get("max_travel_miles") is None else f"{req['max_travel_miles']:g}"
        e = html.escape
        return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Volunteer Matcher</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1100px;margin:16px auto;padding:0 16px;color:#1d2433}}
fieldset{{border:1px solid #ccd;border-radius:8px;margin:8px 0}}label{{margin-right:10px}}
textarea{{width:100%}}pre{{background:#f4f6fa;padding:12px;border-radius:8px;white-space:pre-wrap;font-size:13px}}
small{{color:#556}}</style></head><body>
<h1>Volunteer matcher prototype</h1>
<p>Presets: <a href="/?preset=A">Case A</a> &middot; <a href="/?preset=B">Case B</a>.
Change any field and press <b>Match</b>. Logic: <code>match.py</code>; roles: <code>data/roles.json</code>; vocabulary: <code>data/lexicon.json</code>.</p>
<form method="get"><input type="hidden" name="submitted" value="1">
<fieldset><legend>Volunteer statement (used by the keyword comparison only)</legend>
<textarea name="statement" rows="2">{e(vol.get('statement', ''))}</textarea></fieldset>
<fieldset><legend>Requirements (hard)</legend>
Days: {days}<br>Times: {times}<br>Modes accepted: {modes}<br>
Max travel (miles, blank = unknown): <input name="miles" size="4" value="{miles}"><br>
Safeguarding clearance: <select name="clearance">{clearance}</select>
<small>only "verified" confirms eligibility</small></fieldset>
<fieldset><legend>Wants (one per line: <code>weight:text</code>; prefix <code>!</code> to make it essential)</legend>
<textarea name="wants" rows="3">{e(wants)}</textarea></fieldset>
<fieldset><legend>Coordinator-confirmed role facts (optional, e.g. <code>R6:distance_miles=2</code>)</legend>
<textarea name="rolefacts" rows="2">{e(q.get('rolefacts', [''])[0])}</textarea></fieldset>
<label><input type="checkbox" name="trace" {chk('trace' in q)}> show full trace</label>
<button type="submit">Match</button></form>
<pre>{e(report)}</pre></body></html>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            try:
                body, code = form_page(q).encode("utf-8"), 200
            except Exception as exc:  # show input errors in the page, not a crash
                body, code = f"<pre>Input error: {html.escape(str(exc))}</pre>".encode(), 400
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    print(f"Open http://localhost:{port}/  (Ctrl+C to stop)")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Volunteer role matcher prototype.")
    p.add_argument("--case", choices=["A", "B", "a", "b"], help="load cases/case_a.json or case_b.json")
    p.add_argument("--volunteer", type=Path, help="path to a volunteer JSON file")
    p.add_argument("--roles", type=Path, default=HERE / "data" / "roles.json")
    p.add_argument("--lexicon", type=Path, default=HERE / "data" / "lexicon.json")
    g = p.add_argument_group("override volunteer input")
    g.add_argument("--days", help="comma list, e.g. Mon,Tue,Wed,Thu,Fri")
    g.add_argument("--times", help="comma list: daytime,evening")
    g.add_argument("--modes", help="comma list: online,in_person")
    g.add_argument("--max-miles", type=float, help="travel limit; use -1 for 'not given'")
    g.add_argument("--clearance", choices=CLEARANCE_VALUES)
    g.add_argument("--want", action="append",
                   help="replace wants; repeatable. '3:help one to one', '!3:...' = essential")
    g.add_argument("--statement", help="free-text statement (for the keyword comparison)")
    p.add_argument("--role-fact", action="append",
                   help="coordinator-confirmed role fact, e.g. R6:distance_miles=2")
    p.add_argument("--trace", action="store_true", help="show every check for every role")
    p.add_argument("--baseline", action="store_true", help="also show plain keyword search")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--embeddings", action="store_true",
                   help="optional similarity fallback for wants the word list misses "
                        "(needs: pip install fastembed; runs locally, no API key)")
    p.add_argument("--strong-threshold", type=float, default=STRONG_THRESHOLD,
                   help=f"share of preference weight for 'Strong fit' (default {STRONG_THRESHOLD})")
    p.add_argument("--serve", nargs="?", const=8000, type=int, metavar="PORT",
                   help="start the web form (default port 8000)")
    a = p.parse_args(argv)

    fallback = None
    if a.embeddings:
        from embeddings import EmbeddingFallback   # optional; core needs no installs
        fallback = EmbeddingFallback(load_json(a.lexicon))

    if a.serve:
        serve(a.serve, a.roles, a.lexicon, fallback)
        return

    vol = load_json(a.volunteer) if a.volunteer else load_case(a.case or "A")
    req = vol.setdefault("requirements", {})
    av = req.setdefault("availability", {"days": [], "times": []})
    if a.days:
        av["days"] = [d.strip().capitalize() for d in a.days.split(",")]
    if a.times:
        av["times"] = [t.strip() for t in a.times.split(",")]
    if a.modes:
        req["modes"] = [m.strip() for m in a.modes.split(",")]
    if a.max_miles is not None:
        req["max_travel_miles"] = None if a.max_miles < 0 else a.max_miles
    if a.clearance:
        vol.setdefault("facts", {})["safeguarding_clearance"] = a.clearance
    if a.want:
        vol["wants"] = [parse_want(w) for w in a.want]
    if a.statement:
        vol["statement"] = a.statement
    if any([a.days, a.times, a.modes, a.max_miles is not None, a.clearance, a.want]):
        vol["name"] = f"{vol.get('name', 'custom')} (modified)"

    roles = apply_role_facts(load_json(a.roles)["roles"], a.role_fact)
    result = run(vol, roles, load_json(a.lexicon), a.strong_threshold, fallback)
    base = keyword_baseline(vol.get("statement", ""), roles) if a.baseline else None
    if a.json:
        out = to_jsonable(result)
        if base is not None:
            out["keyword_baseline"] = base
        print(json.dumps(out, indent=2, default=str))
    else:
        print(render_text(result, trace=a.trace, baseline=base))


if __name__ == "__main__":
    main()
