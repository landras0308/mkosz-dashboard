"""A csapatnézet mérlegének tesztjei (team_view_json): a „Különbség/meccs (absz. érték)”
(abs_diff_per_game), az előjeles diff_per_game mellett.

  python3 -m unittest discover -s tests -v

Hálózat és adatbázis nélkül: a meccsnapló sorai kitaláltak, a honlap számításait
(_stats_to_js) a teszt adja, hogy csak az export saját része legyen mérve.
"""

import os
import sys
import unittest
from collections import defaultdict
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import export_stats  # noqa: E402
import generate_dashboards as gd  # noqa: E402


def row(gamecode, kg, op, hv="H"):
    """A meccsnapló egy sora, ahogy a get_team_stats adja."""
    return (gamecode, "2026-10-01", hv, "ALFA SE", kg, op)


class AbsDiffPerGame(unittest.TestCase):
    def test_wins_and_losses_do_not_cancel_out(self):
        # +20 és −20: az előjeles különbség 0 lenne, az abszolút 20.
        self.assertEqual(export_stats.abs_diff_per_game([row("g1", 80, 60), row("g2", 60, 80)]), 20)

    def test_the_mean_of_the_absolute_differences(self):
        # |70−65| = 5, |50−62| = 12, |90−88| = 2 → 19/3 = 6,33… → 6,3
        log = [row("g1", 70, 65), row("g2", 50, 62), row("g3", 90, 88)]
        self.assertEqual(export_stats.abs_diff_per_game(log), 6.3)

    def test_rounded_to_one_decimal(self):
        # 3 + 4 = 7, két meccs → 3,5 (nem 3 vagy 4)
        self.assertEqual(export_stats.abs_diff_per_game([row("g1", 63, 60), row("g2", 56, 60)]), 3.5)

    def test_a_half_rounds_up_as_the_records_sqlite_round(self):
        # 10 + 10 + 10 + 11 = 41, négy meccs → 10,25 → 10,3 (a Python round-ja 10,2-t adna),
        # mint az előjeles mérleg ugyanezekből: 70,25 → 70,3 dobott, 60,0 kapott, 10,3.
        log = [row("g1", 70, 60), row("g2", 70, 60), row("g3", 70, 60), row("g4", 71, 60)]
        self.assertEqual(export_stats.abs_diff_per_game(log), 10.3)
        # 6,25 → 6,3 és 6,35 → 6,4 (két tizedesnél a float sem csúszhat el).
        self.assertEqual(export_stats.abs_diff_per_game([row(f"g{i}", 60 + d, 60) for i, d in enumerate((6, 6, 6, 7))]), 6.3)
        self.assertEqual(export_stats.abs_diff_per_game([row(f"g{i}", 60 + d, 60) for i, d in enumerate((6,) * 13 + (7,) * 7)]), 6.4)

    def test_a_row_without_a_result_does_not_count(self):
        log = [row("g1", 80, 70), row("g2", None, 64), row("g3", 55, None)]
        self.assertEqual(export_stats.abs_diff_per_game(log), 10)

    def test_an_unplayed_nil_nil_row_does_not_count(self):
        # A jegyzőkönyves ág (get_team_stats) meccsnaplója nem szűri a 0:0-t.
        self.assertEqual(export_stats.abs_diff_per_game([row("g1", 72, 60), row("g2", 0, 0)]), 12)

    def test_no_match_is_zero(self):
        self.assertEqual(export_stats.abs_diff_per_game([]), 0)
        self.assertEqual(export_stats.abs_diff_per_game([row("g1", None, None)]), 0)


class TeamViewRecord(unittest.TestCase):
    def view(self, log, diff):
        js = defaultdict(int, {"sc": {}, "q_kg": [], "facts": [], "diff": diff})
        d = {"game_log": log, "runs_for": [], "runs_against": []}
        with mock.patch.object(gd, "_stats_to_js", return_value=js):
            return export_stats.team_view_json(d, {})

    def test_the_record_has_both_differences(self):
        record = self.view([row("g1", 80, 60), row("g2", 61, 70, hv="V")], diff=5.5)["record"]
        self.assertEqual(record["diff_per_game"], 5.5)  # változatlanul a honlap számából
        self.assertEqual(record["abs_diff_per_game"], 14.5)  # (20 + 9) / 2

    def test_every_view_from_its_own_matches(self):
        # season_team minden nézethez (összes / hazai / idegen, szakaszok) külön kéri le a
        # meccsnaplót: mindegyik a sajátjából számol.
        logs = {
            (None, None): [row("g1", 80, 60), row("g2", 61, 70, hv="V")],
            ("H", None): [row("g1", 80, 60)],
            ("V", None): [row("g2", 61, 70, hv="V")],
            (None, "alap"): [row("g1", 80, 60)],
            (None, "play"): [row("g2", 61, 70, hv="V")],
            ("H", "alap"): [row("g1", 80, 60)],
            ("V", "alap"): [],
            ("H", "play"): [],
            ("V", "play"): [row("g2", 61, 70, hv="V")],
        }

        def stats(conn, cfg, tp, hv_filter=None, phase_filter=None):
            return {"game_log": logs[(hv_filter, phase_filter)], "runs_for": [], "runs_against": []}

        js = defaultdict(int, {"sc": {}, "q_kg": [], "facts": [], "diff": 0})
        with mock.patch.object(gd, "_stats_to_js", return_value=js), \
                mock.patch.object(gd, "_is_pbp", return_value=False), \
                mock.patch.object(gd, "get_team_stats", side_effect=stats):
            views = export_stats.season_team(None, {"mkosz_extra_comps": ["hun3_plya"]}, "%KÖZGÁZ%", {})["views"]
        self.assertEqual({k: v["record"]["abs_diff_per_game"] for k, v in views.items()}, {
            "all": 14.5, "home": 20, "away": 9, "regular": 20, "playoff": 9,
            "regular_home": 20, "regular_away": 0, "playoff_home": 0, "playoff_away": 9,
        })


if __name__ == "__main__":
    unittest.main()
