"""A csoport-összehasonlítás (league_comparison[]) tesztjei: a kapott 2FG és 3FG, a 0:0-s
meccs, és a hiányos adatból készülő csapatok jelölése (incomplete_teams).

  python3 -m unittest discover -s tests -v

Hálózat nélkül, kitalált csapatokkal: a tabellát a teszt adja (games_of), vagy az
adatbázis standings táblája; az MKOSZ-oldal lekérését a teszt helyettesíti.
"""

import os
import sqlite3
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import export_stats  # noqa: E402
import generate_dashboards as gd  # noqa: E402

KG = "KÖZGÁZ SC ÉS DSK/B"
ALFA = "ALFA SE"
BETA = "BÉTA KSE"


def make_db(standings=None, standings_season="x2627"):
    """Három csapat, egy bajnokság (hun3k, x2627). Minden meccsen mindkét oldalnak két
    sora van: az egyikben a kettesek és a triplák, a másikban a büntetők (fele bement, a
    kísérlet a kétszerese), kettes nélkül (NULL); a pont ezekből. A g4 0:0-s meccsnek 0-s sorai vannak, mint az adatbázisban
    a 2026/27-es FKE–Sunshine-nak, a g5-nek egy sem."""
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE matches (gamecode TEXT PRIMARY KEY, comp_code TEXT, season TEXT,
            team_a_name TEXT, team_b_name TEXT, score_a INTEGER, score_b INTEGER);
        CREATE TABLE player_game_stats (gamecode TEXT, team TEXT, player_name TEXT, points INTEGER,
            fg2_made INTEGER, fg3_made INTEGER, ft_made INTEGER, ft_attempted INTEGER,
            PRIMARY KEY (gamecode, team, player_name));
    """)
    # (gamecode, hazai, vendég, (hazai 2FG, 3FG, FT), (vendég 2FG, 3FG, FT))
    games = [
        ("g1", KG, ALFA, (20, 5, 10), (15, 2, 6)),   # 65–42
        ("g2", BETA, KG, (10, 8, 4), (22, 3, 5)),    # 48–58
        ("g3", ALFA, BETA, (18, 6, 8), (12, 10, 2)),  # 62–56
        ("g4", BETA, ALFA, (0, 0, 0), (0, 0, 0)),    # 0:0, nem játszották le
    ]
    conn.execute("INSERT INTO matches VALUES ('g5', 'hun3k', 'x2627', ?, ?, 0, 0)", (BETA, KG))
    for gc, home, away, h, a in games:
        score = [2 * s[0] + 3 * s[1] + s[2] for s in (h, a)]
        conn.execute("INSERT INTO matches VALUES (?, 'hun3k', 'x2627', ?, ?, ?, ?)", (gc, home, away, *score))
        for side, s in (("A", h), ("B", a)):
            conn.execute("INSERT INTO player_game_stats VALUES (?, ?, 'EGY', ?, ?, ?, 0, 0)",
                         (gc, side, 2 * s[0] + 3 * s[1], s[0], s[1]))
            conn.execute("INSERT INTO player_game_stats VALUES (?, ?, 'KETTŐ', ?, NULL, 0, ?, ?)",
                         (gc, side, s[2], s[2], 2 * s[2]))
    if standings is not None:
        conn.execute("CREATE TABLE standings (comp_code TEXT, season TEXT, team_name TEXT, games_played INTEGER)")
        conn.executemany("INSERT INTO standings VALUES ('hun3k', ?, ?, ?)",
                         [(standings_season, name, games) for name, games in standings.items()])
    return conn


TABLE = {"Közgáz SC és DSK/B": 2, "Alfa SE": 2, "Béta KSE": 2}


def comparison(conn, games=TABLE, previous=None):
    [table] = export_stats.league_comparison_json(conn, ["hun3k"], False,
                                                  games_of=lambda c, comp, current: games,
                                                  previous=previous)
    return table


def metric(table, key):
    return next(m for m in table["metrics"] if m["key"] == key)


def ranking(table, key):
    return [(r["team"], r["value"]) for r in metric(table, key)["rows"]]


class AgainstTest(unittest.TestCase):
    def setUp(self):
        gd.SEASON = "x2627"
        self.conn = make_db()

    def test_conceded_twos_and_threes_come_from_the_opponents_rows(self):
        data = {d["name"]: d for d in gd.get_league_comparison(self.conn, "hun3k")}
        # A Közgáz ellen: Alfa 15 kettes és 2 tripla, Béta 10 kettes és 8 tripla.
        self.assertEqual(data[KG]["fg2_against_pg"], 12.5)
        self.assertEqual(data[KG]["fg3_against_pg"], 5.0)
        # Alfa ellen: a Közgáz 20/5, Béta 12/10 (a 0:0 nem számít).
        self.assertEqual(data[ALFA]["fg2_against_pg"], 16.0)
        self.assertEqual(data[ALFA]["fg3_against_pg"], 7.5)
        # A dobott változatlanul a saját sorokból.
        self.assertEqual(data[KG]["fg2_pg"], 21.0)
        self.assertEqual(data[KG]["fg3_pg"], 4.0)

    def test_fewer_is_better_and_the_rank_follows(self):
        table = comparison(self.conn)
        self.assertEqual(ranking(table, "fg2_against_pg"), [(KG, "12.5"), (ALFA, "16.0"), (BETA, "20.0")])
        self.assertEqual(ranking(table, "fg3_against_pg"), [(BETA, "4.5"), (KG, "5.0"), (ALFA, "7.5")])
        kg = next(r for r in metric(table, "fg3_against_pg")["rows"] if r["is_kozgaz"])
        self.assertEqual((kg["rank"], kg["games"]), (2, 2))
        self.assertTrue(metric(table, "fg2_against_pg")["lower_is_better"])
        self.assertTrue(metric(table, "oppg")["lower_is_better"])
        self.assertFalse(metric(table, "fg3_pg")["lower_is_better"])

    def test_the_pickers_order_and_labels(self):
        table = comparison(self.conn)
        self.assertEqual([(m["key"], m["label"], m["lower_is_better"]) for m in table["metrics"]], [
            ("wl", "Győzelem-vereség", False),
            ("ppg", "PPG (dobott)", False),
            ("oppg", "OPPG (kapott)", True),
            ("fg2_pg", "2FG / meccs (dobott)", False),
            ("fg2_against_pg", "2FG / meccs (kapott)", True),
            ("fg3_pg", "3FG / meccs (dobott)", False),
            ("fg3_against_pg", "3FG / meccs (kapott)", True),
            ("ftm_pg", "FT pont / meccs (dobott)", False),
            ("ftm_against_pg", "FT pont / meccs (kapott)", True),
            ("fta_pg", "FT-kísérlet / meccs (dobott)", False),
            ("fta_against_pg", "FT-kísérlet / meccs (kapott)", True),
            ("ft_pct", "FT%", False),
            ("fta_total", "FT-kísérlet / idény", False),
        ])

    def test_free_throws_conceded_and_attempted(self):
        data = {d["name"]: d for d in gd.get_league_comparison(self.conn, "hun3k")}
        # A Közgáz ellen: Alfa 6/12, Béta 4/8 büntető; a Közgáz maga 10/20 és 5/10.
        self.assertEqual((data[KG]["ftm_against_pg"], data[KG]["fta_against_pg"]), (5.0, 10.0))
        self.assertEqual((data[KG]["ftm_pg"], data[KG]["fta_pg"]), (7.5, 15.0))
        # Béta ellen: a Közgáz 5/10, Alfa 8/16 (a 0:0 nem számít).
        self.assertEqual((data[BETA]["ftm_against_pg"], data[BETA]["fta_against_pg"]), (6.5, 13.0))
        table = comparison(self.conn)
        self.assertEqual(ranking(table, "ftm_against_pg"), [(KG, "5.0"), (ALFA, "6.0"), (BETA, "6.5")])
        self.assertEqual(ranking(table, "fta_against_pg"), [(KG, "10.0"), (ALFA, "12.0"), (BETA, "13.0")])
        self.assertEqual(ranking(table, "fta_pg"), [(KG, "15.0"), (ALFA, "14.0"), (BETA, "6.0")])
        self.assertEqual(ranking(table, "ft_pct"), [(ALFA, "50.0%"), (BETA, "50.0%"), (KG, "50.0%")])
        self.assertEqual([r["rank"] for r in metric(table, "ft_pct")["rows"]], [1, 1, 1])
        self.assertEqual(ranking(table, "fta_total"), [(KG, "30"), (ALFA, "28"), (BETA, "12")])

    def test_the_site_metrics_are_left_alone(self):
        self.assertEqual([(m[0], m[1]) for m in gd.LEAGUE_METRICS], [
            ("wl", "Győzelem-vereség"), ("ppg", "PPG (dobott)"), ("oppg", "OPPG (kapott)"),
            ("ft_pct", "Büntető%"), ("fg2_pg", "2FG / meccs"), ("fg3_pg", "3FG / meccs"),
            ("fta_total", "Dobott büntető / idény"), ("ftm_pg", "Büntető pont / meccs")])

    def test_a_nil_nil_match_counts_nowhere(self):
        data = {d["name"]: d for d in gd.get_league_comparison(self.conn, "hun3k")}
        self.assertEqual((data[ALFA]["games"], data[BETA]["games"]), (2, 2))
        self.assertEqual(data[BETA]["ppg"], 52.0)
        self.assertEqual(data[BETA]["fg3_against_pg"], 4.5)
        self.assertEqual((data[BETA]["wins"], data[BETA]["losses"]), (0, 2))


class SharedRankTest(unittest.TestCase):
    """Holtversenyben közös helyezés (1, 1, 3), a megjelenített érték szerint (Andris, 2026-12-06)."""

    def setUp(self):
        gd.SEASON = "x2627"
        self.conn = make_db()

    def test_equal_values_share_a_place_and_the_next_one_skips(self):
        table = comparison(self.conn)
        # Alfa (42 + 62) és Béta (48 + 56) is 52,0 pont/meccs.
        rows = metric(table, "ppg")["rows"]
        self.assertEqual([(r["rank"], r["team"], r["value"]) for r in rows],
                         [(1, KG, "61.5"), (2, ALFA, "52.0"), (2, BETA, "52.0")])
        self.assertEqual([r["rank"] for r in metric(table, "fg3_against_pg")["rows"]], [1, 2, 3])

    def test_by_the_shown_precision_not_the_raw_value(self):
        data = [{"name": n, "x": x} for n, x in
                (("A", 8.0), ("B", 7.5), ("C", 7.34), ("D", 7.26), ("E", 7.0))]
        shown = ("x", "X", lambda d: d["x"], None, False, lambda d: f'{d["x"]:.1f}')
        self.assertEqual([(rank, t["name"]) for rank, t in export_stats.shared_ranks(data, shown)],
                         [(1, "A"), (2, "B"), (3, "C"), (3, "D"), (5, "E")])

    def test_a_three_way_tie_at_the_top(self):
        data = [{"name": n, "x": x} for n, x in (("A", 5.0), ("B", 5.0), ("C", 5.0), ("D", 6.0))]
        fewer = ("x", "X", lambda d: d["x"], None, True, lambda d: f'{d["x"]:.1f}')
        self.assertEqual([rank for rank, _t in export_stats.shared_ranks(data, fewer)], [1, 1, 1, 4])


class IncompleteTest(unittest.TestCase):
    def setUp(self):
        gd.SEASON = "x2627"
        self.conn = make_db()

    def test_complete_data_marks_nobody(self):
        # A g5 0:0-s meccsnek nincs egy sora sem: nem lejátszott meccs, nem hiányos box score.
        self.assertEqual(comparison(self.conn)["incomplete_teams"], [])

    def test_a_short_box_score_marks_both_teams(self):
        # Béta egyik kettese hiányzik a g3-on: Béta dobottja és Alfa kapottja is hiányos.
        self.conn.execute("UPDATE player_game_stats SET fg2_made = 11 WHERE gamecode = 'g3' AND team = 'B'")
        self.assertEqual(comparison(self.conn)["incomplete_teams"], [ALFA, BETA])

    def test_free_throw_attempts_missing_or_below_the_made_ones_mark_both(self):
        # Pont és dobásbontás rendben, de a kísérlet hiányzik vagy kevesebb, mint a bedobott.
        self.conn.execute("UPDATE player_game_stats SET ft_attempted = NULL "
                          "WHERE gamecode = 'g2' AND team = 'B' AND player_name = 'KETTŐ'")
        self.assertEqual(comparison(self.conn)["incomplete_teams"], [BETA, KG])
        self.conn.execute("UPDATE player_game_stats SET ft_attempted = 10 "
                          "WHERE gamecode = 'g2' AND team = 'B' AND player_name = 'KETTŐ'")
        self.assertEqual(comparison(self.conn)["incomplete_teams"], [])
        self.conn.execute("UPDATE player_game_stats SET ft_attempted = 7 "
                          "WHERE gamecode = 'g3' AND team = 'A' AND player_name = 'KETTŐ'")
        self.assertEqual(comparison(self.conn)["incomplete_teams"], [ALFA, BETA])

    def test_missing_player_points_or_rows_mark_too(self):
        one = "WHERE gamecode = 'g1' AND team = 'A' AND player_name = 'EGY'"
        self.conn.execute(f"UPDATE player_game_stats SET points = points - 15 {one}")
        self.assertEqual(comparison(self.conn)["incomplete_teams"], [ALFA, KG])
        self.conn.execute(f"UPDATE player_game_stats SET points = points + 15 {one}")
        self.conn.execute("DELETE FROM player_game_stats WHERE gamecode = 'g2' AND team = 'A'")
        self.assertEqual(comparison(self.conn)["incomplete_teams"], [BETA, KG])

    def test_a_game_count_off_the_table_marks_the_team(self):
        # A tabellán Alfa és Béta egy-egy meccsel több: az a meccs nincs az adatbázisban.
        games = {"Közgáz SC és DSK/B": 2, "Alfa SE": 3, "Béta  KSE": 3}
        self.assertEqual(comparison(self.conn, games)["incomplete_teams"], [ALFA, BETA])

    def test_a_team_off_the_table_by_name_is_not_guessed(self):
        self.assertEqual(comparison(self.conn, {"Alfa SE": 2})["incomplete_teams"], [])

    def test_an_unreadable_table_keeps_the_last_published_list(self):
        previous = [{"competition": "hun3k", "incomplete_teams": [BETA, "MÁSIK CSOPORT SE"]}]
        self.assertEqual(comparison(self.conn, None, previous)["incomplete_teams"], [BETA])
        self.assertEqual(comparison(self.conn, None)["incomplete_teams"], [])
        self.assertEqual(comparison(self.conn, TABLE, previous)["incomplete_teams"], [])


class StandingsGamesTest(unittest.TestCase):
    def setUp(self):
        gd.SEASON = "x2627"

    def test_the_database_table_comes_first_without_a_request(self):
        conn = make_db(standings={"Közgáz SC és DSK/B": 2, "Alfa SE": 3})
        with mock.patch.object(gd, "scrape_standings_tables", side_effect=AssertionError("lekérés")):
            self.assertEqual(export_stats.standings_games(conn, "hun3k", False), {KG: 2, ALFA: 3})
            self.assertEqual(export_stats.standings_games(conn, "hun3k", True), {KG: 2, ALFA: 3})

    def test_a_closed_season_without_it_every_group_of_the_mkosz_page(self):
        tables = [[{"name": "Alfa SE", "games": 6}], [{"name": "Béta KSE", "games": 5}]]
        # A tábla nincs, vagy van, de más szezonnal (mint a valódi adatbázisban 2025/26-ra).
        for conn in (make_db(), make_db(standings={"Alfa SE": 9}, standings_season="x2728")):
            with mock.patch.object(gd, "scrape_standings_tables", return_value=tables) as scrape:
                self.assertEqual(export_stats.standings_games(conn, "hun3k", False), {ALFA: 6, BETA: 5})
            scrape.assert_called_once_with("x2627", "hun3k")
        with mock.patch.object(gd, "scrape_standings_tables", return_value=None):
            self.assertIsNone(export_stats.standings_games(make_db(), "hun3k", False))

    def test_the_current_season_without_it_asks_nothing(self):
        # Az MKOSZ tabellája az importnál korábban frissül: egy aznapi meccs hiánynak látszana.
        with mock.patch.object(gd, "scrape_standings_tables", side_effect=AssertionError("lekérés")):
            self.assertIsNone(export_stats.standings_games(make_db(), "hun3k", True))

    def test_the_export_asks_it_by_default(self):
        conn = make_db(standings={"Közgáz SC és DSK/B": 2, "Alfa SE": 3, "Béta KSE": 2})
        [table] = export_stats.league_comparison_json(conn, ["hun3k"], True)
        self.assertEqual(table["incomplete_teams"], [ALFA])
        previous = [{"competition": "hun3k", "incomplete_teams": [BETA]}]
        with mock.patch.object(gd, "scrape_standings_tables", side_effect=AssertionError("lekérés")):
            [table] = export_stats.league_comparison_json(make_db(), ["hun3k"], True, previous=previous)
        self.assertEqual(table["incomplete_teams"], [BETA])


if __name__ == "__main__":
    unittest.main()
