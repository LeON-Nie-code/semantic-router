"""Contracts for the compaction study's offline report."""

import csv
import unittest
from pathlib import Path

from src.training.model_selection.restart_switch import restart_switch as study


class PrefixTest(unittest.TestCase):
    def test_drop_is_retrospective_and_resets_the_reference(self):
        a, b, c = [1] * 300, [2] * 100, [3] * 90
        rows = [{"hash_ids": h} for h in [a, b, [*b, 4], c, [*c, 5]]]
        report = study.history([{"requests": rows}])
        self.assertEqual(report["rolling"]["turns"], 1)
        self.assertEqual(report["peak"]["turns"], 2)
        self.assertEqual(report["overlap"], 1)
        self.assertEqual(report["breaks"], 2)
        self.assertEqual(study.history([{"requests": rows[:2]}])["rolling"]["turns"], 0)

    def test_skip_children_and_model_changes(self):
        trace = {
            "requests": [
                {"model": "a", "hash_ids": [1] * 160},
                {"type": "subagent", "hash_ids": [2] * 70},
                {"model": "b", "hash_ids": [2] * 70},
                {"model": "b", "hash_ids": [2] * 70 + [3]},
            ]
        }
        report = study.history([trace])
        self.assertEqual(report["turns"], 3)
        self.assertEqual(report["rolling"]["turns"], 0)
        self.assertEqual(report["ordinary"]["median_cached"], 70 * 64)


def pair():
    return [
        {
            "task": "t",
            "cohort": "pilot",
            "origin": "plus",
            "phase": phase,
            "model": model,
            "calls": "1",
            "max_prompt": "1000",
            "prompt": "1000",
            "read": "200",
            "write": "400",
            "output": "50",
            "first_read": "200",
            "solved": ok,
            "limit": "0" if ok else "",
        }
        for phase, model, ok in [
            ("shared", "plus", ""),
            ("stay", "plus", "1"),
            ("switch", "flash", "0"),
        ]
    ]


class OutcomeTest(unittest.TestCase):
    def test_cost_includes_the_shared_phase_in_both_strategies(self):
        rows = pair()
        data = study.report(rows)["plus"]
        self.assertAlmostEqual(data["stay_mean"], 0.00448)
        self.assertAlmostEqual(data["switch_mean"], 0.002464)
        self.assertEqual(data["stay_only"], 1)
        self.assertIsNone(data["switch_per_solve"])

    def test_resume_adds_to_the_capped_arm_only(self):
        rows = pair()
        rows[2]["limit"] = "1"
        with self.assertRaises(ValueError):
            study.report(rows, resume=True)
        rows.append(dict(rows[2], phase="resume_switch", solved="1", limit="0"))
        self.assertEqual(study.report(rows)["plus"]["stay_only"], 1)
        extended = study.report(rows, resume=True)["plus"]
        self.assertEqual(extended["both"], 1)
        self.assertAlmostEqual(extended["switch_mean"], 0.002688)

    def test_later_compaction_is_billed_to_its_arm_on_the_origin(self):
        rows = [dict(r, cohort="auto") for r in pair()]
        rows.append(dict(rows[0], phase="summary_switch"))
        result = study.report(rows)["plus"]
        self.assertAlmostEqual(result["stay_mean"], 0.00448)
        self.assertAlmostEqual(result["switch_mean"], 0.004704)

    def test_flash_tier_is_per_call(self):
        # A 1k and a 40k request share a phase. Only the second costs 3x.
        row = dict(
            pair()[2],
            calls="2",
            prompt="41000",
            max_prompt="40000",
            read="10200",
            write="400",
            output="150",
            high_prompt="40000",
            high_read="10000",
            high_write="0",
            high_output="100",
        )
        self.assertAlmostEqual(study.fee(row), 0.000224 + 0.01884)

    def test_same_task_in_two_cohorts_is_not_pooled(self):
        rows = [dict(r, cohort="auto") for r in pair()]
        other = [dict(r, cohort="manual") for r in pair()]
        other[-1]["solved"] = "1"
        result = study.summarize(rows + other)
        self.assertEqual(result["auto"]["plus"]["stay_only"], 1)
        self.assertEqual(result["manual"]["plus"]["both"], 1)

    def test_same_tasks_in_both_directions_and_trigger_groups(self):
        with (Path(study.__file__).with_name("pairs.csv")).open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        tasks = {}
        for row in rows:
            tasks.setdefault((row["cohort"], row["origin"]), set()).add(row["task"])
        result = study.summarize(rows)
        for c, count in (("pilot", 10), ("manual", 24), ("auto", 24), ("long", 6)):
            self.assertEqual(len(tasks[c, "plus"]), count)
            self.assertEqual(tasks[c, "flash"], tasks[c, "plus"])
            self.assertEqual(result[c]["plus"]["pairs"], len(tasks[c, "plus"]))
        self.assertEqual(tasks["manual", "plus"], tasks["auto", "plus"])
        self.assertLess(tasks["long", "plus"], tasks["auto", "plus"])
        self.assertTrue(tasks["pilot", "plus"].isdisjoint(tasks["auto", "plus"]))

    def test_no_observed_losses_still_allows_harm(self):
        rows = pair()
        rows[2]["solved"] = "1"
        lo, hi = study.report(rows)["plus"]["success_delta_ci"]
        self.assertLess(lo, 0)
        self.assertGreater(hi, 0)

    def test_incomplete_duplicate_or_unserved_pair(self):
        for bad in (
            pair()[:-1],
            pair() * 2,
            [*pair(), dict(pair()[0], phase="full_stay")],
        ):
            with self.assertRaises(ValueError):
                study.report(bad)
        for change in (
            {"model": "plus"},
            {"output": ""},
            {"read": "601"},
            {"prompt": "nan"},
            {"prompt": "33000", "max_prompt": "33000"},
            {"solved": "true"},
        ):
            rows = pair()
            rows[-1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                study.report(rows)
