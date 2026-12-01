# Volunteer matcher prototype

This prototype takes one volunteer's input and returns up to 3 ranked roles. Each role gets a short reason, a fit tier, and the checks the coordinator still has to make. The core runs on Python 3.9+ with only the standard library: nothing to install, no live data. An optional similarity fallback uses a small free embedding model that runs on your own machine (no API key).

```bash
python match.py --case A --baseline     # Case A, plus a plain keyword search for comparison
python match.py --case B --baseline     # Case B (in person only)
python match.py --case A --trace        # every check for every role
python match.py --serve                 # web form at http://localhost:8000
python evaluate.py                      # scoreboard + cut-off sensitivity -> results/evaluation.md
python -m unittest -v                   # 30 checks (3 skip unless fastembed is installed)
```

## Things to try (change the input, see the result change)

| Try | Command | What changes |
|---|---|---|
| Coordinator confirms Form-filling is 2 miles away | `python match.py --case B --role-fact R6:distance_miles=2` | Unconfirmed becomes **Strong fit** and moves to #1 |
| …or that it is 4 miles away | `python match.py --case B --role-fact R6:distance_miles=4` | Excluded (beyond the 3-mile limit) |
| Clearance gets verified | `python match.py --case B --clearance verified` | Youth reading mentor moves from Unconfirmed to Workable |
| Volunteer has no clearance | `python match.py --case B --clearance not_held` | Youth reading mentor is excluded |
| One to one becomes a requirement, not a preference | `python match.py --case A --want '!3:help one to one' --want '2:digital support'` | Group and team roles are filtered out before ranking |
| Different wording | `python match.py --case A --want "3:be a buddy for one person" --want "2:show people how to use the internet"` | Same concepts are found, so the shortlist stays the same |
| Travel limit unknown | `python match.py --case B --max-miles -1` | Every in-person role becomes Unconfirmed |
| Other availability | `python match.py --case A --days Sat,Sun --times daytime` | No roles, with an explanation |

You can also edit `cases/case_a.json`, or pass your own file with `--volunteer my.json`. Add `--json` for machine-readable output, or `--strong-threshold 0.6` to move the strong-fit cut-off.

## Optional: similarity fallback for the word list

```bash
pip install fastembed          # one-off, ~65 MB model downloaded on first run, then offline
python match.py --case A --embeddings --want "3:support one person at a time" --want "2:teach older people to use tablets"
```

Neither want contains a word-list term. With `--embeddings`, a local model (BAAI/bge-small-en-v1.5 via ONNX) maps them to `one_to_one` (similarity 0.85) and `digital_support` (0.77). The result is the same shortlist and tiers as Case A. The rules are strict on purpose (`embeddings.py`):
- The fallback runs only for wants the word list could not map.
- It picks at most one concept: the nearest term must score ≥ 0.75 and lead the next concept by ≥ 0.07. Otherwise it declines (e.g. "work with animals") and the want falls back to its literal words.
- Every mapping is printed as `[derived] … similarity …` and listed under **Suggested word-list additions** for a coordinator to approve. Role-side tags and all hard constraints are unchanged.

## Evaluation (`python evaluate.py`)

This script runs 6 inputs: Case A, Case B, and 4 rewordings of Case A in `cases/evaluation_set.json`, with the expected top role written down before running. It compares four methods: rules with the word list, rules with the embedding fallback, keyword search, and availability-only (listing order). It also reruns everything with the strong-fit cut-off at 60%, 75% and 90%. The latest output is in `results/evaluation.md`.

## Files

| File | What it holds |
|---|---|
| `match.py` | All the matching logic, in pipeline order: interpret → derive → filter → rank → tier |
| `data/roles.json` | The 7 role records **exactly as listed**. A field the listing doesn't state is `null` |
| `data/lexicon.json` | The shared vocabulary (different words for the same concept). Edit it to change matching |
| `cases/case_a.json`, `case_b.json` | The two volunteer inputs |
| `embeddings.py` | Optional similarity fallback (only with `--embeddings`) |
| `evaluate.py`, `cases/evaluation_set.json` | Scoreboard and cut-off sensitivity; writes `results/evaluation.md` |
| `test_match.py` | Tests for the behaviours below |

## The model

**Volunteer**
- `requirements` (hard): availability (days × times), modes accepted (online / in_person), max travel miles.
- `facts`: `safeguarding_clearance` is one of `verified`, `self_reported`, `unsure`, `not_held`. **Only `verified` confirms eligibility.**
- `wants` (soft): free text with a weight. Prefix `!` (or set `"essential": true`) to turn a want into a hard constraint.

**Role**
- Recorded fields: day, time, mode, distance_miles, requirements_listed. These are the only reliable facts and the only things hard constraints are checked against.
- `[derived]` tags come from matching the title and description against the vocabulary. Each tag keeps the phrase that produced it (e.g. `digital_support <- 'get online'`). Derived tags are used for ranking. They can only satisfy an *essential* want when the listing contains an explicit matching phrase. They never fill in a missing recorded fact.
- `[assumption]`: if mode isn't recorded but a distance is, the role is treated as in person. This is printed as an assumption every time it is used.
- `[coordinator-confirmed]`: facts added with `--role-fact` are marked as supplied at run time and are never written back to the record.

**Pipeline**
1. Hard constraints run first. Each one returns **PASS**, **FAIL** or **UNKNOWN**. A missing fact gives UNKNOWN, never a guess.
2. Any FAIL means **Excluded**, and the reason is shown.
3. Roles with no FAIL are scored: share of preference weight met (one to one = 3, digital support = 2). For Case A and B a score can only be 0, 40, 60 or 100%; wants matched by literal words can earn partial credit, giving other values.
4. Tiers:
   - **Strong fit**: all checks PASS and score ≥ 75%. Here that means the most important want alone (60%) is not enough. Across the six evaluation inputs, ranking order is identical at 60%, 75% and 90%. With the word list alone, one shown tier changes at 60%: in A-reworded-2 the literal word "one" gives Digital access buddy partial credit, so it scores exactly 60%. Some "if confirmed" labels also change at 60%; `results/evaluation.md` lists every change.
   - **Workable**: all checks PASS and score > 0.
   - **Unconfirmed**: at least one UNKNOWN. The output says what the role *would* be once confirmed.
   - **Eligible, low match**: passes every check but meets none of the wants. Shown, not recommended.
5. Ordering: tier, then score, then fewer unknowns. Top 3 are returned. If there are fewer than 3, or no strong fit, a note says why.

Every reason is assembled from those check results and nothing else, so the explanation can't say something the logic didn't do.
