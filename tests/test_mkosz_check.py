"""A mkosz_check.py (MKOSZ-összevetés) és az export jelöléseinek tesztjei.

  python3 -m unittest discover -s tests -v

Hálózat nélkül: az MKOSZ meccsoldalát a page() rakja össze, az oldal szerkezetével
(két box score-tábla „Pont/háromp.” és „Büntető” oszloppal, az „Összesen” sor
fejléccellákban), kitalált nevekkel és licencszámokkal.
"""

import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import export_stats  # noqa: E402
import mkosz_check as mc  # noqa: E402

KG = "KÖZGÁZ SC ÉS DSK/B"
OPP = "ELLENFÉL SE"
PATTERN = "%KÖZGÁZ%DSK/B%"

# (licencszám, név, pont, tripla, bedobott büntető, büntető-kísérlet)
KG_PLAYERS = [
    ("900001", "Első Játékos", 12, 0, 0, 0),
    ("900002", "Második Játékos", 6, 0, 2, 2),
    ("900003", "Harmadik Játékos", 0, 0, 0, 0),
]
OPP_PLAYERS = [("800001", "Vendég Egy", 15, 1, 2, 3)]


def _row(lic, name, team, pts, fg3, ftm, fta):
    return (f'<tr><td style="width:10px;"></td><td>'
            f'<a href="https://mkosz.hu/jatekos/x2627/hun3k/{lic}/slug" title="{name}">'
            f'<div class="main-chart-name">{name}</div><div class="main-chart-detail">{team}</div></a></td>'
            f"<td>{pts}/{3 * fg3}</td><td>{ftm}/{fta}</td></tr>")


def _table(team, players):
    pts = sum(p[2] for p in players)
    p3 = sum(3 * p[3] for p in players)
    ftm = sum(p[4] for p in players)
    fta = sum(p[5] for p in players)
    return ("<table><thead><tr><th></th><th></th><th>Pont/háromp.</th><th>Büntető</th></tr>"
            f"<tr><th></th><th>Összesen</th><th>{pts}/{p3}</th><th>{ftm}/{fta}</th></tr></thead><tbody>"
            + "".join(_row(*p[:2], team, *p[2:]) for p in players) + "</tbody></table>")


def page(kg=KG_PLAYERS, opp=OPP_PLAYERS, kg_team="Közgáz SC és DSK/B"):
    return ("<html><body><h2>A mérkőzés jegyzőkönyve</h2>" + _table("Ellenfél SE", opp)
            + _table(kg_team, kg) + "<table><tr><th>Legnagyobb vezetés</th></tr></table></body></html>")


def make_db(official=18):
    """Egy meccs, a Közgáz a vendég (B). A jegyzőkönyv szerint az 1. játékos 13 pont
    (egy nem létező tripla), a 2. 5 pont (1/1 büntető) — mint 2026-11-20-án."""
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE matches (gamecode TEXT PRIMARY KEY, comp_code TEXT, season TEXT, match_date TEXT,
            team_a_name TEXT, team_b_name TEXT, score_a INTEGER, score_b INTEGER,
            has_scoresheet INTEGER, scoresheet_match_id TEXT);
        CREATE TABLE player_game_stats (gamecode TEXT, playercode TEXT, team TEXT, player_name TEXT,
            license_number TEXT, jersey_number INTEGER, is_starter INTEGER, entry_quarter INTEGER,
            points INTEGER, fg2_made INTEGER, fg3_made INTEGER, ft_made INTEGER, ft_attempted INTEGER,
            personal_fouls INTEGER, source TEXT, PRIMARY KEY (gamecode, team, player_name));
    """)
    conn.execute("INSERT INTO matches VALUES ('g1','hun3k','x2627','2026-11-20',?,?,15,?,1,'g1')",
                 (OPP, KG, official))
    rows = [("ELSŐ JÁTÉKOS", "900001", 22, 13, 5, 1, 0, 0),
            ("MÁSODIK JÁTÉKOS", "900002", 5, 5, 2, 0, 1, 1),
            ("HARMADIK JÁTÉKOS", "900003", 9, 0, 0, 0, 0, 0)]
    for name, lic, jersey, pts, f2, f3, ftm, fta in rows:
        conn.execute("INSERT INTO player_game_stats VALUES ('g1',NULL,'B',?,?,?,1,1,?,?,?,?,?,1,'scoresheet')",
                     (name, lic, jersey, pts, f2, f3, ftm, fta))
    conn.execute("INSERT INTO player_game_stats VALUES ('g1',NULL,'A','VENDÉG EGY','800001',4,1,1,15,5,1,2,3,0,"
                 "'scoresheet')")
    return conn


class FakePages:
    """A PageSource helyett: oldal gamecode szerint, vagy PageError."""

    def __init__(self, pages):
        self.pages = pages
        self.requests = 0
        self.cache_hits = 0
        self.dropped = []

    def get(self, m):
        page = self.pages.get(m["gamecode"])
        if isinstance(page, Exception):
            raise page
        self.requests += 1
        return page, "mkosz"

    def drop(self, gamecode):
        self.dropped.append(gamecode)


def b_rows(conn):
    return conn.execute("SELECT player_name, points, fg2_made, fg3_made, ft_made, ft_attempted "
                        "FROM player_game_stats WHERE gamecode='g1' AND team='B' ORDER BY jersey_number").fetchall()


class ParseTest(unittest.TestCase):
    def test_both_tables_and_the_kozgaz_one(self):
        tables = mc.parse_box_scores(page())
        self.assertEqual([t["team"] for t in tables], ["Ellenfél SE", "Közgáz SC és DSK/B"])
        box = mc.kozgaz_box(page(), PATTERN)
        self.assertEqual(box["total"], {"points": 18, "fg3_made": 0, "ft_made": 2, "ft_attempted": 2})
        self.assertEqual(box["players"][1], {"license": "900002", "name": "Második Játékos", "points": 6,
                                             "fg3_made": 0, "ft_made": 2, "ft_attempted": 2})

    def test_three_point_points_are_turned_into_threes(self):
        box = mc.kozgaz_box(page(kg=[("900001", "Első Játékos", 18, 6, 0, 0)]), PATTERN)
        self.assertEqual(box["players"][0]["fg3_made"], 6)

    def test_page_without_box_score(self):
        with self.assertRaises(mc.PageError):
            mc.parse_box_scores("<html><table><tr><th>Legnagyobb vezetés</th></tr></table></html>")

    def test_players_not_adding_up_to_the_total(self):
        broken = page().replace("<th>18/0</th>", "<th>20/0</th>")
        with self.assertRaises(mc.PageError):
            mc.parse_box_scores(broken)

    def test_impossible_rows(self):
        with self.assertRaises(mc.PageError):  # a hárompontosból szerzett pont nem osztható 3-mal
            mc.parse_box_scores(page().replace("<td>12/0</td>", "<td>12/4</td>"))
        with self.assertRaises(mc.PageError):  # több bedobott büntető, mint kísérlet
            mc.parse_box_scores(page().replace("<td>2/2</td>", "<td>3/2</td>"))

    def test_kozgaz_table_must_be_found(self):
        with self.assertRaises(mc.PageError):
            mc.kozgaz_box(page(kg_team="Közgáz SC és DSK/A"), PATTERN)


class CheckTest(unittest.TestCase):
    def run_check(self, conn, pages):
        logs = []
        summary = mc.check(conn, FakePages(pages), lambda *a: logs.append(a), team_pattern=PATTERN)
        return {s["gamecode"]: s for s in summary}, logs

    def db(self, **kw):
        conn = make_db(**kw)
        self.addCleanup(conn.close)
        return conn

    def test_players_are_corrected_to_mkosz(self):
        conn = self.db()
        summary, logs = self.run_check(conn, {"g1": page()})
        self.assertEqual(b_rows(conn), [
            ("MÁSODIK JÁTÉKOS", 6, 2, 0, 2, 2),   # 5 → 6 pont, 1/1 → 2/2 büntető
            ("HARMADIK JÁTÉKOS", 0, 0, 0, 0, 0),
            ("ELSŐ JÁTÉKOS", 12, 6, 0, 0, 0),     # 13 → 12 pont, a tripla nélkül 6 kétpontos
        ])
        self.assertEqual(summary["g1"]["status"], "corrected")
        self.assertEqual(conn.execute("SELECT status FROM mkosz_checks").fetchall(), [("corrected",)])
        self.assertEqual(sorted(conn.execute(
            "SELECT license_number, points, fg2_made, fg3_made, ft_made, ft_attempted FROM mkosz_corrections")),
            [("900001", 13, 5, 1, 0, 0), ("900002", 5, 2, 0, 1, 1)])
        warnings = [msg for level, title, msg in logs if level == "warning" and "Javítva az MKOSZ szerint" in title]
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("13 pont, 1 tripla" in w and "12 pont, 0 tripla" in w for w in warnings))
        # A licencszám nem kerül a naplóba.
        self.assertFalse(any("900001" in str(entry) for entry in logs))

    def test_matching_page_changes_nothing(self):
        conn = self.db()
        self.run_check(conn, {"g1": page()})
        before = b_rows(conn)
        summary, logs = self.run_check(conn, {"g1": page()})
        self.assertEqual(b_rows(conn), before)
        self.assertEqual(summary["g1"]["status"], "match")
        self.assertFalse(logs)
        # Az első futás javítás előtti értékei megmaradnak.
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM mkosz_corrections").fetchone()[0], 2)

    def test_unreadable_page_keeps_the_data_and_warns(self):
        conn = self.db()
        before = b_rows(conn)
        pages = FakePages({"g1": mc.PageError("az oldal nem tölthető le (timeout)")})
        logs = []
        summary = mc.check(conn, pages, lambda *a: logs.append(a), team_pattern=PATTERN)
        self.assertEqual(b_rows(conn), before)
        self.assertEqual(summary[0]["status"], "unreadable")
        self.assertEqual(pages.dropped, ["g1"])
        self.assertTrue(any(level == "warning" and "nem olvasható" in title for level, title, _ in logs))

    def test_page_without_box_score_is_unreadable(self):
        conn = self.db()
        summary, logs = self.run_check(conn, {"g1": "<html>Legnagyobb vezetés</html>"})
        self.assertEqual(summary["g1"]["status"], "unreadable")
        self.assertEqual(b_rows(conn), make_db().execute(
            "SELECT player_name, points, fg2_made, fg3_made, ft_made, ft_attempted FROM player_game_stats "
            "WHERE gamecode='g1' AND team='B' ORDER BY jersey_number").fetchall())

    def test_no_correction_when_mkosz_total_is_not_the_official_score(self):
        conn = self.db(official=20)
        before = b_rows(conn)
        summary, logs = self.run_check(conn, {"g1": page()})
        self.assertEqual(b_rows(conn), before)
        self.assertEqual(summary["g1"]["status"], "mismatch")
        self.assertEqual(summary["g1"]["detail"], "az MKOSZ-oldal Közgáz-összege 18, a hivatalos eredmény 20")

    def test_no_correction_when_an_mkosz_scorer_is_not_in_the_database(self):
        conn = self.db(official=20)
        before = b_rows(conn)
        summary, _ = self.run_check(conn, {"g1": page(kg=KG_PLAYERS + [("900009", "Negyedik Játékos", 2, 0, 0, 0)])})
        self.assertEqual(b_rows(conn), before)
        self.assertEqual(summary["g1"]["status"], "mismatch")
        self.assertEqual(summary["g1"]["detail"], "Negyedik Játékos (2 pont) az MKOSZ-oldalon van, az adatbázisban nincs")

    def test_no_correction_when_a_database_scorer_is_not_on_the_page(self):
        conn = self.db(official=20)
        conn.execute("UPDATE player_game_stats SET points = 2, fg2_made = 1 WHERE player_name = 'HARMADIK JÁTÉKOS'")
        before = b_rows(conn)
        summary, _ = self.run_check(conn, {"g1": page(kg=[("900001", "Első Játékos", 14, 0, 0, 0),
                                                         ("900002", "Második Játékos", 6, 0, 2, 2)])})
        self.assertEqual(b_rows(conn), before)
        self.assertEqual(summary["g1"]["status"], "mismatch")
        self.assertEqual(summary["g1"]["detail"], "#9 HARMADIK JÁTÉKOS (2 pont) nincs az MKOSZ-oldalon")

    def test_player_found_by_name_when_the_license_differs(self):
        conn = self.db()
        summary, _ = self.run_check(conn, {"g1": page().replace("900001", "900008")})
        self.assertEqual(summary["g1"]["status"], "corrected")
        self.assertEqual(b_rows(conn)[2], ("ELSŐ JÁTÉKOS", 12, 6, 0, 0, 0))

    def test_zero_point_players_need_not_be_on_both_sides(self):
        conn = self.db()
        summary, _ = self.run_check(conn, {"g1": page(kg=KG_PLAYERS[:2] + [("900007", "Pad Ember", 0, 0, 0, 0)])})
        self.assertEqual(summary["g1"]["status"], "corrected")

    def test_no_correction_when_two_pointers_would_not_be_whole(self):
        conn = self.db()
        before = b_rows(conn)
        # 12 pont, 0 tripla, 1 büntető: (12 − 1) / 2 nem egész
        odd = [("900001", "Első Játékos", 12, 0, 1, 1), ("900002", "Második Játékos", 6, 0, 1, 1),
               ("900003", "Harmadik Játékos", 0, 0, 0, 0)]
        summary, logs = self.run_check(conn, {"g1": page(kg=odd)})
        self.assertEqual(summary["g1"]["status"], "mismatch")
        self.assertEqual(b_rows(conn), before)

    def test_failed_write_is_rolled_back(self):
        conn = self.db()
        before = b_rows(conn)
        conn.execute(mc.CORRECTIONS_SCHEMA)
        conn.execute("CREATE TRIGGER no_second BEFORE INSERT ON mkosz_corrections "
                     "WHEN NEW.license_number = '900002' BEGIN SELECT RAISE(ABORT, 'teszt'); END")
        summary, logs = self.run_check(conn, {"g1": page()})
        self.assertEqual(b_rows(conn), before)
        self.assertEqual(summary["g1"]["status"], "mismatch")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM mkosz_corrections").fetchone()[0], 0)


class PageSourceTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.calls = []

    def source(self, **kw):
        def fetch(url):
            self.calls.append(url)
            return page()
        return mc.PageSource(self.dir, fetch=fetch, sleep=lambda s: self.calls.append(("sleep", s)), **kw)

    def m(self, gc="g1"):
        return {"gamecode": gc, "season": "x2627", "comp": "hun3k"}

    def test_one_request_then_from_the_cache(self):
        src = self.source()
        self.assertEqual(src.get(self.m())[1], "mkosz")
        self.assertEqual(self.calls, ["https://mkosz.hu/merkozes/x2627/hun3k/g1"])
        again = self.source()
        self.assertEqual(again.get(self.m())[1], "cache")
        self.assertEqual(len(self.calls), 1)

    def test_pause_between_requests(self):
        src = self.source()
        src.get(self.m("g1"))
        src.get(self.m("g2"))
        self.assertEqual(self.calls[1], ("sleep", mc.FETCH_PAUSE))

    def test_dropped_page_is_fetched_again(self):
        src = self.source()
        src.get(self.m())
        src.drop("g1")
        self.assertEqual(self.source().get(self.m())[1], "mkosz")

    def test_no_fetch(self):
        with self.assertRaises(mc.PageError):
            self.source(allow_fetch=False).get(self.m())
        self.assertEqual(self.calls, [])

    def test_network_error_is_a_page_error(self):
        def fail(url):
            raise OSError("hálózati hiba")
        with self.assertRaises(mc.PageError):
            mc.PageSource(self.dir, fetch=fail).get(self.m())

    def test_incomplete_page_leaves_the_cache(self):
        conn = make_db(official=20)
        self.addCleanup(conn.close)
        src = self.source()
        mc.check(conn, src, lambda *a: None, team_pattern=PATTERN)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "g1.html")))
        conn2 = make_db()
        self.addCleanup(conn2.close)
        mc.check(conn2, self.source(), lambda *a: None, team_pattern=PATTERN)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "g1.html")))


class ExportTest(unittest.TestCase):
    def test_load_corrections_and_checks(self):
        conn = make_db()
        self.addCleanup(conn.close)
        self.assertEqual(export_stats.load_mkosz_corrections(conn), {})
        self.assertEqual(export_stats.load_mkosz_checks(conn), {})
        mc.check(conn, FakePages({"g1": page()}), lambda *a: None, team_pattern=PATTERN)
        self.assertEqual(export_stats.load_mkosz_corrections(conn)[("g1", "B", "900001")],
                         {"points": 13, "fg2_made": 5, "fg3_made": 1, "ft_made": 0, "ft_att": 0})
        self.assertEqual(export_stats.load_mkosz_checks(conn), {"g1": {"status": "corrected", "detail": None}})


if __name__ == "__main__":
    unittest.main()
