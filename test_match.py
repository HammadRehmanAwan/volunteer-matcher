"""Checks for the behaviours the brief asks for. Run:  python -m unittest -v"""
import copy
import unittest

import match as m

ROLES = m.load_json(m.HERE / "data" / "roles.json")["roles"]
LEX = m.load_json(m.HERE / "data" / "lexicon.json")


def run_case(case, roles=ROLES, **changes):
    vol = copy.deepcopy(m.load_case(case))
    for path, value in changes.items():
        target = vol
        *parents, leaf = path.split("__")
        for p in parents:
            target = target[p]
        target[leaf] = value
    return m.run(vol, roles, LEX)


def tiers(result):
    return {e.title: e.tier for e in result["all"]}


class CaseA(unittest.TestCase):
    def setUp(self):
        self.r = run_case("A")

    def test_shortlist_order_and_tiers(self):
        got = [(e.title, e.tier) for e in self.r["shortlist"]]
        self.assertEqual(got, [("Digital access buddy", m.STRONG),
                               ("Digital skills facilitator", m.WORKABLE),
                               ("Form-filling volunteer", m.UNCONFIRMED)])

    def test_hard_constraints_exclude(self):
        t = tiers(self.r)
        self.assertEqual(t["Community cafe host"], m.EXCLUDED)      # daytime
        self.assertEqual(t["Conversation partner"], m.EXCLUDED)     # 5 miles

    def test_unknown_clearance_is_unconfirmed_not_excluded(self):
        e = next(e for e in self.r["all"] if e.title == "Youth reading mentor")
        self.assertEqual(e.tier, m.UNCONFIRMED)
        self.assertTrue(any("safeguarding" in c for c in e.coordinator_checks))

    def test_missing_distance_is_unconfirmed_with_check(self):
        e = next(e for e in self.r["shortlist"] if e.title == "Form-filling volunteer")
        self.assertEqual(e.tier_if_confirmed, m.STRONG)
        self.assertIn("within 3 miles", e.coordinator_checks[0])


class CaseB(unittest.TestCase):
    def setUp(self):
        self.r = run_case("B")

    def test_online_role_drops_out(self):
        self.assertEqual(tiers(self.r)["Digital access buddy"], m.EXCLUDED)

    def test_no_strong_fit_is_explained(self):
        self.assertNotIn(m.STRONG, [e.tier for e in self.r["shortlist"]])
        self.assertTrue(any("No strong fit" in n for n in self.r["notes"]))

    def test_shortlist(self):
        self.assertEqual([e.title for e in self.r["shortlist"]],
                         ["Digital skills facilitator", "Form-filling volunteer",
                          "Youth reading mentor"])


class Vocabulary(unittest.TestCase):
    def test_different_words_same_concept(self):
        # volunteer says "digital support"; listings say "get online",
        # "online forms" and "smartphone"
        r = run_case("A")
        ev = {e.title: e.derived_tags for e in r["all"]}
        self.assertEqual(ev["Digital access buddy"]["digital_support"]["evidence"], "get online")
        self.assertEqual(ev["Form-filling volunteer"]["digital_support"]["evidence"], "online forms")
        self.assertEqual(ev["Digital skills facilitator"]["digital_support"]["evidence"], "smartphone")

    def test_paraphrased_wants(self):
        r = run_case("A", wants=[{"text": "show people how to use the internet", "weight": 2},
                                 {"text": "work with one person at a time individually", "weight": 3}])
        concepts = [list(w["concepts"]) for w in r["interpreted_wants"]]
        self.assertEqual(concepts, [["digital_support"], ["one_to_one"]])
        self.assertEqual(r["shortlist"][0].title, "Digital access buddy")

    def test_mode_word_online_is_not_a_skill(self):
        self.assertNotIn("digital_support", m.detect_concepts("delivered online", LEX))


class NoInventedFacts(unittest.TestCase):
    def test_role_records_untouched(self):
        before = copy.deepcopy(ROLES)
        run_case("A")
        self.assertEqual(ROLES, before)

    def test_derived_tags_kept_apart_from_record(self):
        e = run_case("A")["all"][0]
        self.assertNotIn("derived_tags", e.record)
        for t in e.derived_tags.values():
            self.assertTrue(t["source"].startswith("derived"))

    def test_assumed_mode_is_flagged(self):
        e = next(e for e in run_case("A")["all"] if e.title == "Digital skills facilitator")
        self.assertTrue(any("assumption" in a for a in e.assumptions))
        self.assertIsNone(e.record["mode"])

    def test_missing_fact_never_passes(self):
        e = next(e for e in run_case("A")["all"] if e.title == "Form-filling volunteer")
        travel = next(c for c in e.checks if c.name == "travel")
        self.assertEqual(travel.status, m.UNKNOWN)

    def test_coordinator_fact_is_marked(self):
        roles = m.apply_role_facts(ROLES, ["R6:distance_miles=2"])
        e = next(e for e in run_case("B", roles=roles)["all"] if e.title == "Form-filling volunteer")
        self.assertEqual(e.tier, m.STRONG)
        self.assertTrue(any("coordinator-confirmed" in a for a in e.assumptions))


class InputChanges(unittest.TestCase):
    def test_verified_clearance_confirms_mentor(self):
        r = run_case("B", facts={"safeguarding_clearance": "verified"})
        self.assertEqual(tiers(r)["Youth reading mentor"], m.WORKABLE)

    def test_not_held_clearance_excludes_mentor(self):
        r = run_case("B", facts={"safeguarding_clearance": "not_held"})
        self.assertEqual(tiers(r)["Youth reading mentor"], m.EXCLUDED)

    def test_essential_want_filters_before_ranking(self):
        r = run_case("A", wants=[{"text": "help one to one", "weight": 3, "essential": True}])
        t = tiers(r)
        self.assertEqual(t["Digital skills facilitator"], m.EXCLUDED)
        self.assertEqual(t["Food parcel packer"], m.EXCLUDED)

    def test_never_more_than_three(self):
        r = run_case("A", requirements__availability={"days": m.ALL_DAYS,
                                                      "times": ["daytime", "evening"]},
                     requirements__max_travel_miles=10, facts={"safeguarding_clearance": "verified"})
        self.assertLessEqual(len(r["shortlist"]), 3)

    def test_nothing_fits_explains_why(self):
        r = run_case("A", requirements__availability={"days": ["Sat"], "times": ["evening"]})
        self.assertEqual(r["shortlist"], [])
        self.assertTrue(any("Only 0" in n for n in r["notes"]))


class Baseline(unittest.TestCase):
    def test_keyword_search_ignores_constraints(self):
        vol = m.load_case("A")
        top = m.keyword_baseline(vol["statement"], ROLES)[0]["title"]
        self.assertEqual(top, "Youth reading mentor")   # ranks a role needing clearance first


class Baselines(unittest.TestCase):
    def test_availability_only_keeps_listing_order(self):
        top = [b["title"] for b in m.availability_baseline(m.load_case("B"), ROLES)]
        self.assertEqual(top[0], "Digital access buddy")   # ignores that B is in person only


class CutOffSensitivity(unittest.TestCase):
    def test_shortlist_stable_from_60_to_90(self):
        for case in ("A", "B"):
            base = [(e.title, e.tier) for e in run_case(case)["shortlist"]]
            for t in (0.60, 0.90):
                vol = m.load_case(case)
                got = [(e.title, e.tier) for e in m.run(vol, ROLES, LEX, strong_threshold=t)["shortlist"]]
                self.assertEqual(got, base, f"case {case} at {t}")

    def test_evaluation_set_order_stable_one_tier_changes(self):
        # the claim in the note: order identical 60-90% on all six inputs; one tier changes at 60%
        import evaluate
        _, summary = evaluate.sensitivity(evaluate.load_inputs(), ROLES, LEX, None)
        self.assertEqual(summary["order_same"], 6)
        self.assertEqual(len(summary["tier_changes"]), 1)
        self.assertIn("A-reworded-2 at 60%: Digital access buddy", summary["tier_changes"][0])

    def test_60_percent_lets_top_want_alone_count_as_strong(self):
        r = m.run(m.load_case("A"), ROLES, LEX, strong_threshold=0.60)
        mentor = next(e for e in r["all"] if e.title == "Youth reading mentor")
        self.assertEqual(mentor.tier_if_confirmed, m.STRONG)   # one to one only = 3/5 = 60%


class FakeFallback:
    """Stands in for the embedding model so the hook is tested without installs."""
    model_name = "fake"

    def __init__(self):
        self.calls = []

    def best_concept(self, text):
        self.calls.append(text)
        if "one person" in text:
            return {"concept": "one_to_one", "similarity": 0.85, "nearest_term": "individual support",
                    "runner_up": "hospitality", "margin": 0.17}
        return None


class SimilarityFallbackHook(unittest.TestCase):
    def test_only_used_when_word_list_misses_and_is_marked(self):
        fb = FakeFallback()
        r = run_case("A", wants=[{"text": "support one person at a time", "weight": 3},
                                 {"text": "ideally using digital support skills", "weight": 2}])
        self.assertEqual(r["interpreted_wants"][0]["via"], "literal words")   # no fallback given
        vol = copy.deepcopy(r["volunteer"])
        r2 = m.run(vol, ROLES, LEX, fallback=fb)
        self.assertEqual(fb.calls, ["support one person at a time"])        # word list hit not re-checked
        self.assertEqual(r2["interpreted_wants"][0]["via"], "similarity")
        self.assertEqual(r2["suggested_terms"][0]["concept"], "one_to_one")
        self.assertEqual([e.title for e in r2["shortlist"]],
                         [e.title for e in run_case("A")["shortlist"]])

    def test_no_confident_match_falls_back_to_literal_words(self):
        r = m.run({**m.load_case("A"), "wants": [{"text": "work with animals", "weight": 1}]},
                  ROLES, LEX, fallback=FakeFallback())
        self.assertEqual(r["interpreted_wants"][0]["via"], "literal words")
        self.assertEqual(r["suggested_terms"], [])


class Evaluation(unittest.TestCase):
    def test_scoreboard_without_embeddings(self):
        import evaluate
        _, _, totals = evaluate.scoreboard(evaluate.load_inputs(), ROLES, LEX, None)
        self.assertEqual(totals["Rules, word list only"]["broken"], 0)
        self.assertEqual(totals["Rules, word list only"]["right"], 5)
        self.assertEqual(totals["Keyword search"]["right"], 0)


try:
    import fastembed  # noqa: F401
    HAVE_MODEL = True
except ImportError:
    HAVE_MODEL = False


@unittest.skipUnless(HAVE_MODEL, "optional: pip install fastembed")
class RealEmbeddingModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from embeddings import EmbeddingFallback
        cls.fb = EmbeddingFallback(LEX)

    def test_reworded_wants_map_to_concepts(self):
        self.assertEqual(self.fb.best_concept("support one person at a time")["concept"], "one_to_one")
        self.assertEqual(self.fb.best_concept("teach older people to use tablets")["concept"], "digital_support")

    def test_declines_to_guess(self):
        self.assertIsNone(self.fb.best_concept("work with animals"))
        self.assertIsNone(self.fb.best_concept("something outdoors"))

    def test_reworded_case_a_gives_same_shortlist(self):
        r = run_case("A", wants=[{"text": "support one person at a time", "weight": 3},
                                 {"text": "teach older people to use tablets", "weight": 2}])
        r2 = m.run(r["volunteer"], ROLES, LEX, fallback=self.fb)
        same = [(e.title, e.tier) for e in run_case("A")["shortlist"]]
        self.assertEqual([(e.title, e.tier) for e in r2["shortlist"]], same)


if __name__ == "__main__":
    unittest.main()
