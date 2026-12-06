#!/usr/bin/env python3
"""Generate individual player dashboards for any team in any NB2 group."""

import sqlite3
import os
import json
import re
import sys
import calendar as cal_module
from datetime import datetime, timedelta
import urllib.request
import urllib.error
import urllib.parse
import csv
import io

STATS_DB_PATH = os.environ.get(
    "STATS_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mkosz-stats", "mkosz_stats.sqlite"),
)
SCORESHEET_DB_PATH = os.environ.get(
    "SCORESHEET_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mkosz-scoresheet", "scoresheet.sqlite"),
)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

SEASON = "x2627"

# Competitions that have PBP event data (for scoring runs, quarter stats from events, etc.)
PBP_COMPS = {"hun2a", "hun2b", "hun_univn", "whun_univn"}

# ---- TEAM CONFIGURATIONS ----
# League definitions: label, color, border color, background tint
LEAGUES = {
    "nb2":       {"label": "NB2",        "color": "#C41E3A", "bg": "rgba(196,30,58,0.12)",  "border": "rgba(196,30,58,0.3)"},
    "budapesti": {"label": "Budapesti",   "color": "#6c5ce7", "bg": "rgba(108,92,231,0.12)", "border": "rgba(108,92,231,0.3)"},
    "mefob":     {"label": "MEFOB",      "color": "#00cec9", "bg": "rgba(0,206,201,0.12)",  "border": "rgba(0,206,201,0.3)"},
}


def _team_color_cfg(hex_color):
    """Derive color/bg/border dict from a hex color string like '#C41E3A'."""
    r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    return {
        "color": hex_color,
        "bg": f"rgba({r},{g},{b},0.12)",
        "border": f"rgba({r},{g},{b},0.3)",
    }

TEAMS = {
    "kozgaz-b": {
        "team_pattern": "%KÖZGÁZ%DSK/B%",
        "team_pattern_broad": "%KÖZGÁZ%",  # for groups where only one KÖZGÁZ team plays
        "comp_code": "hun3k",
        "team_name": "KÖZGÁZ SC ÉS DSK/B",
        "team_short": "KÖZGÁZ B",
        "group_name": "NB2 Kelet",
        "league": "nb2",
        "out_dir": "dashboards",
        "mkosz_season": "x2627",
        "mkosz_comp": "hun3k",
        "mkosz_team_id": "9239",  # 2026/27: ellenőrizni kell az MKOSZ oldalán
        "mkosz_extra_comps": [],  # rájátszás (hun3_plya) csak az alapszakasz után
        "mkosz_extra_cal_comps": [  # kizárólag naptár-scraping (nem stat-ba)
            {"comp": "huna_cup", "label": "Hepp Kupa"},
        ],
        "training_schedule": {
            # Heti edzésrend — a naptár és az ICS-be automatikusan generálódik
            "days": [1, 3],       # 0=Hétfő … 6=Vasárnap → 1=Kedd, 3=Csütörtök
            "start_time": (20, 0),  # 20:00
            "duration_min": 90,    # 1.5 óra
            "location": "Lónyay Utcai Református Gimnázium és Kollégium",
            "season_start": "2026-09-01",
            "season_end": "2027-06-30",
            "exceptions": [       # kézi kihagyások (X-ek a hivatalos schedule-en)
                "2026-09-17",     # csütörtök — nincs edzés (X a hivatalos naptárban)
                "2026-11-05",     # csütörtök — nincs edzés (X a hivatalos naptárban)
            ],
        },
        "color": "#C41E3A",  # Közgáz piros
        "publish_schedule_json": True,  # data/kozgaz-b/schedule.json → Gametime app MKOSZ-import
    },
}

# Navigation structure for the site — csak Közgáz B (2026/27 óta)
NAV_TEAMS = [
    {"key": "kozgaz-b", "label": "Közgáz SC és DSK/B", "href": "dashboards"},
]

# ---- TRAINING ATTENDANCE (Közgáz B only, fetched from Google Sheets) ----
ATTENDANCE_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "17q59OExN1s5StgqL0ab6yLP1qVpt7eko55F5LyrDWhI/export?format=csv&gid=1405052111"
)
ATTENDANCE_NAME_MAP = {
    "Fodor András": "FODOR ANDRÁS",
    "Szalay András": "SZALAY ANDRÁS",
    "Lénárt Zoli": "LÉNÁRT ZOLTÁN",
    "Dudás Gergő": "DUDÁS GERGŐ",
    "Bartus Gergely": "BARTUS GERGELY",
    "Tóth Szabi": "TÓTH SZABOLCS ÁKOS",
    "Szakács Áron": "SZAKÁCS ÁRON LÁSZLÓ",
    "Bencze Máté": "BENCZE MÁTÉ",
    "Bernacchini Dániel": "BERNACCHINI DÁNIEL",
    "Kovács Kristóf": "KOVÁCS KRISTÓF",
    "Somogyi Gyuri": "SOMOGYI GYÖRGY",
    "Kadocsa Marci": "KADOCSA MÁRTON",
    "Matskási István": "MATSKÁSI ISTVÁN",
    "Essősy Matyi": "DR. ESSŐSY MÁTYÁS MIKLÓS",
    "Osama Alfaraj": "ALFARAG OSAMA FARAJ",
    "Horváth Márton": "HORVÁTH MÁRTON",
    "Földes Dániel": "FÖLDES DÁNIEL GÁBOR",
    "Virág Barnabás": "VIRÁG BARNABÁS",
    "Pozsik Dániel": "POZSIK DÁNIEL",
}

ATTENDANCE_COACH = "POZSIK DÁNIEL"

# Idegenbeli meccsek "vidéki" távolság-jelölése (km, egyirányban).
# Az ellenfél nevében keressük case-insensitive módon.
AWAY_DISTANCES_KM = {
    "nyíregyháza": 225,
    "nyíkse": 225,
    "sunshine": 225,
    "szerencs": 185,
    "cegléd": 70,
    "cekk": 70,
}


def _away_distance_km(opp_name):
    """Ha az ellenfél neve tartalmaz egy vidéki helyszínt, visszaadja a km-t."""
    if not opp_name:
        return None
    n = opp_name.lower()
    for key, km in AWAY_DISTANCES_KM.items():
        if key in n:
            return km
    return None

def _fetch_attendance_raw():
    """Fetch raw CSV rows: [{name, ratio, pct}, ...] minden aki szerepel a spreadsheet-en.
    Ha a fetch sikertelen (pl. spreadsheet nem publikus), üres listát ad vissza.
    """
    req = urllib.request.Request(ATTENDANCE_SHEET_URL, headers={"User-Agent": MKOSZ_USER_AGENT})
    try:
        raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8")
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        print(f"  ⚠ Edzéslátogatás fetch hiba: {e}")
        return []
    # HTML-t ad vissza ha nem publikus a spreadsheet
    if raw.strip().startswith("<"):
        print(f"  ⚠ Az edzéslátogatás spreadsheet nem publikus (Google login-védett)")
        return []

    result = []
    reader = csv.reader(io.StringIO(raw))
    for i, row in enumerate(reader):
        if i < 2 or len(row) < 6:
            continue
        name = row[2].strip()
        ratio = row[4].strip()
        pct = row[5].strip()
        if not name or not ratio or "/" not in ratio:
            continue
        if name.upper() == ATTENDANCE_COACH:
            continue  # edző kihagyva
        try:
            pct_val = float(pct.replace("%", "").replace(",", "."))
        except ValueError:
            pct_val = 0.0
        try:
            attended, total = ratio.split("/")
            attended = int(attended)
            total = int(total)
        except ValueError:
            attended = total = 0
        result.append({
            "name": name,
            "ratio": ratio,
            "pct": pct_val,
            "attended": attended,
            "total": total,
        })
    return result


def fetch_training_attendance():
    """Fetch training attendance from Google Sheets CSV. Returns {DB_NAME: 'X/Y', ...}."""
    raw_rows = _fetch_attendance_raw()
    result = {}
    for row in raw_rows:
        db_name = ATTENDANCE_NAME_MAP.get(row["name"])
        if db_name:
            result[db_name] = row["ratio"]
    return result

# ---- HUNGARIAN CALENDAR CONSTANTS ----
MONTH_NAMES_HU = {
    1: "JANUÁR", 2: "FEBRUÁR", 3: "MÁRCIUS", 4: "ÁPRILIS",
    5: "MÁJUS", 6: "JÚNIUS", 7: "JÚLIUS", 8: "AUGUSZTUS",
    9: "SZEPTEMBER", 10: "OKTÓBER", 11: "NOVEMBER", 12: "DECEMBER",
}
DAY_NAMES_HU = ["HÉT", "KED", "SZE", "CSÜ", "PÉN", "SZO", "VAS"]

CALENDAR_SHORT = {
    "SUNSHINE-NYÍKSE": "NYÍKSE",
    "ÚJPEST-MT": "Újpest",
    "BLF SE": "BLF",
    "SZERENCS VSE": "Szerencs",
    "BKG-PRIMA AKADÉMIA DEBRECEN": "Debrecen",
    "BUDAPESTI BIKÁK": "Bikák",
    "BKG-VERESEGYHÁZ": "V.egyház",
    "FKE SAS": "FKE Sas",
    "KÖZGÁZ SC ÉS DSK/B": "Közgáz B",
    "KÖZGÁZ SC ÉS DSK/A": "Közgáz A",
    "VASAS AKADÉMIA BUDAPEST": "Vasas",
    "EGER KOSÁRLABDA CLUB": "Eger KC",
    "VMG DSE": "VMG DSE",
    # Női A - Cziffra Mihály bajnokság
    "BEAC SENIOR": "BEAC Sr",
    "BEAC BICS": "BEAC Bics",
    "BEAC BLSE": "BEAC BLSE",
    "BEAC BUDAFOK": "Budafok",
    "BEAC MUFF": "BEAC Muff",
    "BKG VERESEGYHÁZ": "V.egyház",
    "JÓZSEFVÁROSI KC": "JKC",
    "KÉK RÓKÁK": "Kék Rókák",
    "KÜLKERESKEDELMI SC": "Külker",
    "PARTHUS SE": "Parthus",
    "PILIS BASKET": "Pilis",
    "BKG DSE": "BKG DSE",
    "RADOBASKET TÖRÖKBÁLINT": "Rado.bálint",
    "RADOBASKET-CSEPEL": "Radobask.",
    "REGI WALDORF U23": "Waldorf",
    "SZPA - HSE": "SZPA-HSE",
    "TÖREKVÉS SE": "Törekvés",
    "VIHAROS SZENYÓRÁK": "Viharos",
    "EZÜST RÓKÁK": "Ezüst R.",
    "KÖZGÁZ": "Közgáz",
    # Regionális Kiemelt Férfi - Cziffra Mihály bajnokság
    "SZENTENDREI KSE": "Szt.endre",
    "MAFC KARDINÁLIS": "MAFC Kard.",
    "VASHÓDOK": "VasHódok",
    "MONOR SE": "Monor",
    "E5VÖS OKAPIK": "E5vös",
    "ZUGLÓI SASOK": "Zugl. Sasok",
    "CSEPEL TC": "Csepel",
    "MAFC MARTOS": "MAFC Mart.",
    "GOLDENHUSZ": "Goldenhusz",
    "LUDOVIKA SE": "Ludovika",
    "QPAC": "Qpac",
    "KÖZGÁZ LEFTOVERZ": "Leftoverz",
    # MEFOB bajnokságok (Leány + Fiú egyetemi Nyugat)
    "ELTE BEAC": "ELTE BEAC",
    "UNI Győr SZESE": "UNI Győr",
    "SzOESE": "SzOESE",
    "PTE-PEAC": "PTE-PEAC",
    "BME-MAFC": "BME-MAFC",
    "Közgáz SC és DSK": "Közgáz",
    # Fiú egyetemi Nyugat extra ellenfelek
    "Szombathelyi Egyetemi Sportegyesület": "Sz.hely",
    "SMAFC 1860 Soproni Egyetem": "SMAFC",
    "University of Pannonia Veszprém": "Pannonia",
    "Mosonmagyaróvár UNI-Győr": "M.óvár",
    "VESC": "VESC",
    "TFSE": "TFSE",
    "Ludovika Sportegyesület": "Ludovika",
}


def calendar_short_name(name):
    """Ultra-short opponent name for calendar cells."""
    n = name.strip()
    for k, v in CALENDAR_SHORT.items():
        if k in n.upper():
            return v
    parts = n.split()
    return parts[0][:10] if parts else n[:10]


def slugify(name):
    s = name.lower().strip()
    for src, dst in [("á","a"),("é","e"),("í","i"),("ó","o"),("ö","o"),("ő","o"),
                     ("ú","u"),("ü","u"),("ű","u")]:
        s = s.replace(src, dst)
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


def get_connection():
    return sqlite3.connect(STATS_DB_PATH)


def _team_like(conn, cfg):
    """Determine which LIKE pattern to use. If broad pattern matches exactly
    one team in the competition, use it (simpler queries). Otherwise use specific."""
    broad = cfg["team_pattern_broad"]
    comps = _comp_list(cfg)
    _cph = ",".join("?" * len(comps))
    rows = conn.execute(f"""
        SELECT DISTINCT team_a_name FROM matches WHERE comp_code IN ({_cph}) AND season = ? AND team_a_name LIKE ?
        UNION
        SELECT DISTINCT team_b_name FROM matches WHERE comp_code IN ({_cph}) AND season = ? AND team_b_name LIKE ?
    """, (*comps, SEASON, broad, *comps, SEASON, broad)).fetchall()
    if len(rows) == 1:
        return broad
    return cfg["team_pattern"]


def _is_pbp(cfg):
    """Check if this team's competition uses PBP event data."""
    return cfg["comp_code"] in PBP_COMPS


def _comp_list(cfg):
    """Return [primary comp_code, ...mkosz_extra_comps] — used for SQL IN clause.
    Enables combining alapszakasz + rájátszás matches into one dataset."""
    return [cfg["comp_code"]] + list(cfg.get("mkosz_extra_comps", []))


def _comps_for_phase(cfg, phase_filter):
    """Helper: a phase_filter alapján visszaadja a comps listát.
    'alap' = csak cfg.comp_code, 'play' = csak mkosz_extra_comps, None = mind."""
    if phase_filter == 'alap':
        return [cfg["comp_code"]]
    elif phase_filter == 'play':
        extras = list(cfg.get("mkosz_extra_comps", []))
        return extras if extras else [cfg["comp_code"]]
    return _comp_list(cfg)


def _hv_clause(hv_filter, tp):
    """Helper: visszaadja (sql_fragment, params_tuple) a H/V szűrőhöz.
    Az SQL fragment a 'AND ...' után jön a matches sub-querybe."""
    if hv_filter == 'H':
        return "AND m.team_a_name LIKE ?", (tp,)
    elif hv_filter == 'V':
        return "AND m.team_b_name LIKE ?", (tp,)
    else:
        return "AND (m.team_a_name LIKE ? OR m.team_b_name LIKE ?)", (tp, tp)


def get_roster(conn, cfg, tp, hv_filter=None, phase_filter=None):
    comps = _comps_for_phase(cfg, phase_filter)
    ph = ",".join("?" * len(comps))
    hv_sql, hv_params = _hv_clause(hv_filter, tp)
    return conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as kg_team
            FROM matches m WHERE m.comp_code IN ({ph}) AND m.season = ?
              {hv_sql}
        )
        SELECT COALESCE(pgs.license_number, pgs.player_name) as lic,
               pgs.player_name, MAX(pgs.jersey_number) as jersey_number,
               COUNT(*) as games,
               SUM(pgs.points) as total_pts,
               ROUND(1.0*SUM(pgs.points)/COUNT(*),1) as ppg,
               SUM(pgs.fg2_made) as fg2, SUM(pgs.fg3_made) as fg3,
               SUM(pgs.ft_made) as ft_made, SUM(pgs.ft_attempted) as ft_att,
               SUM(pgs.personal_fouls) as pf,
               MAX(pgs.points) as max_pts,
               SUM(pgs.is_starter) as starts
        FROM player_game_stats pgs
        JOIN kg ON pgs.gamecode = kg.gamecode AND pgs.team = kg.kg_team
        GROUP BY COALESCE(pgs.license_number, pgs.player_name)
        ORDER BY total_pts DESC
    """, (tp, *comps, SEASON, *hv_params)).fetchall()


def get_game_log(conn, cfg, tp, player_id, hv_filter=None, phase_filter=None):
    """Get game log for a player. player_id is license_number or player_name."""
    comps = _comps_for_phase(cfg, phase_filter)
    ph = ",".join("?" * len(comps))
    hv_sql, hv_params = _hv_clause(hv_filter, tp)
    return conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode, m.match_date,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as kg_team,
                   CASE WHEN m.team_a_name LIKE ? THEN 'H' ELSE 'V' END as hv,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opponent,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg_score,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as opp_score
            FROM matches m WHERE m.comp_code IN ({ph}) AND m.season = ?
              {hv_sql}
        )
        SELECT kg.gamecode, kg.match_date, kg.hv, kg.opponent, kg.kg_score, kg.opp_score,
               pgs.points, pgs.fg2_made, pgs.fg3_made, pgs.ft_made, pgs.ft_attempted,
               pgs.personal_fouls, pgs.is_starter
        FROM kg
        LEFT JOIN player_game_stats pgs
            ON pgs.gamecode = kg.gamecode
            AND COALESCE(pgs.license_number, pgs.player_name) = ?
            AND pgs.team = kg.kg_team
        ORDER BY kg.match_date
    """, (tp, tp, tp, tp, tp, *comps, SEASON, *hv_params, player_id)).fetchall()


def get_quarter_stats(conn, cfg, tp, player_id, hv_filter=None, phase_filter=None):
    """Get quarter stats for a player using scoring_events table."""
    comps = _comps_for_phase(cfg, phase_filter)
    ph = ",".join("?" * len(comps))
    hv_sql, hv_params = _hv_clause(hv_filter, tp)
    return conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as kg_team
            FROM matches m WHERE m.comp_code IN ({ph}) AND m.season = ?
              {hv_sql}
        )
        SELECT se.quarter,
               SUM(CASE WHEN se.made=1 THEN se.points ELSE 0 END) as pts,
               SUM(CASE WHEN se.shot_type='3FG' AND se.made=1 THEN 1 ELSE 0 END) as threes,
               SUM(CASE WHEN se.shot_type='2FG' AND se.made=1 THEN 1 ELSE 0 END) as twos,
               SUM(CASE WHEN se.shot_type='FT' AND se.made=1 THEN 1 ELSE 0 END) as fts
        FROM scoring_events se
        JOIN kg ON se.gamecode = kg.gamecode AND se.team = kg.kg_team
        WHERE se.license_number = ?
        GROUP BY se.quarter ORDER BY se.quarter
    """, (tp, *comps, SEASON, *hv_params, player_id)).fetchall()


def get_quarter_stats_pbp(conn, cfg, tp, player_id, hv_filter=None, phase_filter=None):
    """Get quarter stats for a player using pbp_events table."""
    comps = _comps_for_phase(cfg, phase_filter)
    ph = ",".join("?" * len(comps))
    hv_sql, hv_params = _hv_clause(hv_filter, tp)
    return conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as kg_team
            FROM matches m WHERE m.comp_code IN ({ph}) AND m.season = ?
              {hv_sql}
              AND m.score_a + m.score_b > 0
        )
        SELECT e.quarter,
               SUM(CASE WHEN e.is_scoring=1 THEN e.points ELSE 0 END) as pts,
               SUM(CASE WHEN e.event_type='THREE_MADE' THEN 1 ELSE 0 END) as threes,
               SUM(CASE WHEN e.event_type IN ('CLOSE_MADE','MID_MADE','DUNK_MADE') THEN 1 ELSE 0 END) as twos,
               SUM(CASE WHEN e.event_type='FT_MADE' THEN 1 ELSE 0 END) as fts
        FROM pbp_events e
        JOIN kg ON e.gamecode = kg.gamecode AND e.team = kg.kg_team
        WHERE e.player_name = (SELECT pgs.player_name FROM player_game_stats pgs
              WHERE COALESCE(pgs.license_number, pgs.player_name) = ? LIMIT 1)
        GROUP BY e.quarter ORDER BY e.quarter
    """, (tp, *comps, SEASON, *hv_params, player_id)).fetchall()


def get_opponent_ppg(conn, cfg, tp, player_id, hv_filter=None, phase_filter=None):
    comps = _comps_for_phase(cfg, phase_filter)
    ph = ",".join("?" * len(comps))
    hv_sql, hv_params = _hv_clause(hv_filter, tp)
    return conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as kg_team,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opponent
            FROM matches m WHERE m.comp_code IN ({ph}) AND m.season = ?
              {hv_sql}
        )
        SELECT kg.opponent,
               ROUND(1.0*SUM(pgs.points)/COUNT(*),1) as ppg,
               COUNT(*) as games,
               SUM(pgs.points) as total
        FROM player_game_stats pgs
        JOIN kg ON pgs.gamecode = kg.gamecode AND pgs.team = kg.kg_team
        WHERE COALESCE(pgs.license_number, pgs.player_name) = ?
        GROUP BY kg.opponent
        ORDER BY ppg DESC
    """, (tp, tp, *comps, SEASON, *hv_params, player_id)).fetchall()


def get_tech_unsport(conn, cfg, tp, player_id, hv_filter=None, phase_filter=None):
    """Get tech and unsportsmanlike foul counts for a player."""
    comps = _comps_for_phase(cfg, phase_filter)
    ph = ",".join("?" * len(comps))
    hv_sql, hv_params = _hv_clause(hv_filter, tp)
    rows = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as kg_team
            FROM matches m WHERE m.comp_code IN ({ph}) AND m.season = ?
              {hv_sql}
        ),
        player_jerseys AS (
            SELECT DISTINCT pgs.gamecode, pgs.team, pgs.jersey_number
            FROM player_game_stats pgs
            JOIN kg ON pgs.gamecode = kg.gamecode AND pgs.team = kg.kg_team
            WHERE COALESCE(pgs.license_number, pgs.player_name) = ?
        )
        SELECT
            SUM(CASE WHEN pf.foul_category='T' THEN 1 ELSE 0 END) as tech,
            SUM(CASE WHEN pf.foul_category='U' THEN 1 ELSE 0 END) as unsport
        FROM personal_fouls pf
        JOIN player_jerseys pj ON pf.gamecode = pj.gamecode AND pf.team = pj.team
            AND pf.jersey_number = pj.jersey_number
        WHERE pf.foul_category IN ('T','U')
    """, (tp, *comps, SEASON, *hv_params, player_id)).fetchone()
    if rows is None:
        return (0, 0)
    return (rows[0] or 0, rows[1] or 0)


def get_player_bundle(conn, cfg, tp, player_id, hv_filter=None, phase_filter=None):
    """Egy játékos egy nézetének (összes / hazai / idegen / alapszakasz / rájátszás)
    nyers adatai: game_log, quarter_stats, opp_stats, tech, unsport. A player-page
    és a JSON-export is ezt hívja."""
    qs_fn = get_quarter_stats_pbp if _is_pbp(cfg) else get_quarter_stats
    tech, unsport = get_tech_unsport(conn, cfg, tp, player_id, hv_filter=hv_filter, phase_filter=phase_filter)
    return {
        'game_log': get_game_log(conn, cfg, tp, player_id, hv_filter=hv_filter, phase_filter=phase_filter),
        'quarter_stats': qs_fn(conn, cfg, tp, player_id, hv_filter=hv_filter, phase_filter=phase_filter),
        'opp_stats': get_opponent_ppg(conn, cfg, tp, player_id, hv_filter=hv_filter, phase_filter=phase_filter),
        'tech': tech, 'unsport': unsport,
    }


def get_team_stats_pbp(conn, cfg, tp, hv_filter=None, phase_filter=None):
    """PBP-based team stats for competitions with pbp_events data.
    Uses pbp_events for scoring runs, shooting totals, top scorers.
    Uses quarter_scores JSON from matches for quarter averages + scenarios.
    phase_filter: None=all, 'alap'=only main comp, 'play'=only extra comps."""
    if phase_filter == 'alap':
        comps = [cfg["comp_code"]]
    elif phase_filter == 'play':
        comps = list(cfg.get("mkosz_extra_comps", []))
        if not comps:
            comps = [cfg["comp_code"]]
    else:
        comps = _comp_list(cfg)
    _cph = ",".join("?" * len(comps))
    d = {}

    # Build match filter
    if hv_filter == 'H':
        _mf = "m.team_a_name LIKE ?"
        _mp = (tp,)
    elif hv_filter == 'V':
        _mf = "m.team_b_name LIKE ?"
        _mp = (tp,)
    else:
        _mf = "(m.team_a_name LIKE ? OR m.team_b_name LIKE ?)"
        _mp = (tp, tp)

    # Basic record
    r = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode, m.match_date,
                   CASE WHEN m.team_a_name LIKE ? THEN 'H' ELSE 'V' END as hv,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as op
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
              AND m.score_a + m.score_b > 0
        )
        SELECT COUNT(*), SUM(CASE WHEN kg>op THEN 1 ELSE 0 END),
               SUM(CASE WHEN kg<op THEN 1 ELSE 0 END),
               SUM(kg), SUM(op),
               ROUND(1.0*SUM(kg)/NULLIF(COUNT(*),0),1), ROUND(1.0*SUM(op)/NULLIF(COUNT(*),0),1),
               MAX(kg), MIN(kg), MAX(op), MIN(op),
               MAX(kg-op), MIN(kg-op),
               SUM(CASE WHEN hv='H' AND kg>op THEN 1 ELSE 0 END),
               SUM(CASE WHEN hv='H' THEN 1 ELSE 0 END),
               SUM(CASE WHEN hv='V' AND kg>op THEN 1 ELSE 0 END),
               SUM(CASE WHEN hv='V' THEN 1 ELSE 0 END)
        FROM kg
    """, (tp, tp, tp, tp, *comps, SEASON, *_mp)).fetchone()
    d["games"], d["wins"], d["losses"] = r[0], r[1], r[2]
    d["scored"], d["allowed"] = r[3], r[4]
    d["ppg"], d["opp_ppg"] = r[5], r[6]
    d["best_score"], d["worst_score"] = r[7], r[8]
    d["most_allowed"], d["least_allowed"] = r[9], r[10]
    d["biggest_win"], d["biggest_loss"] = r[11], r[12]
    d["home_w"], d["home_g"] = r[13], r[14]
    d["away_w"], d["away_g"] = r[15], r[16]

    # Game log
    d["game_log"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode, m.match_date,
                   CASE WHEN m.team_a_name LIKE ? THEN 'H' ELSE 'V' END as hv,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as op
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
              AND m.score_a + m.score_b > 0
        )
        SELECT gamecode, match_date, hv, opp, kg, op FROM kg ORDER BY match_date
    """, (tp, tp, tp, tp, *comps, SEASON, *_mp)).fetchall()

    # Quarter averages — from quarter_scores JSON in matches table
    matches_qs = conn.execute(f"""
        SELECT m.quarter_scores,
               CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
        FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
          AND m.score_a + m.score_b > 0
    """, (tp, *comps, SEASON, *_mp)).fetchall()

    q_data = {str(i): {"kg": [], "op": []} for i in range(1, 5)}
    for row in matches_qs:
        qs_json = row[0]
        team_side = row[1]
        if not qs_json:
            continue
        try:
            quarters = json.loads(qs_json)
        except (json.JSONDecodeError, TypeError):
            continue
        for i, q in enumerate(quarters[:4], 1):
            if team_side == 'A':
                q_data[str(i)]["kg"].append(q[0])
                q_data[str(i)]["op"].append(q[1])
            else:
                q_data[str(i)]["kg"].append(q[1])
                q_data[str(i)]["op"].append(q[0])

    d["quarters"] = []
    for i in range(1, 5):
        qi = str(i)
        kg_vals = q_data[qi]["kg"]
        op_vals = q_data[qi]["op"]
        n = len(kg_vals) or 1
        kg_avg = round(sum(kg_vals) / n, 1) if kg_vals else 0
        op_avg = round(sum(op_vals) / n, 1) if op_vals else 0
        q_won = sum(1 for k, o in zip(kg_vals, op_vals) if k > o)
        q_lost = sum(1 for k, o in zip(kg_vals, op_vals) if k < o)
        d["quarters"].append((qi, kg_avg, op_avg, q_won, q_lost))

    # Scenario analysis — from quarter_scores JSON
    scenarios = {"HT_LEAD": [0, 0], "HT_TRAIL": [0, 0], "3Q_LEAD": [0, 0], "3Q_TRAIL": [0, 0]}
    match_finals = conn.execute(f"""
        SELECT m.quarter_scores,
               CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t,
               CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg_final,
               CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as opp_final
        FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
          AND m.score_a + m.score_b > 0
    """, (tp, tp, tp, *comps, SEASON, *_mp)).fetchall()

    for row in match_finals:
        qs_json, team_side, kg_final, opp_final = row
        if not qs_json:
            continue
        try:
            quarters = json.loads(qs_json)
        except (json.JSONDecodeError, TypeError):
            continue
        if len(quarters) < 3:
            continue
        # Halftime
        if team_side == 'A':
            kg_half = sum(q[0] for q in quarters[:2])
            opp_half = sum(q[1] for q in quarters[:2])
            kg_3q = sum(q[0] for q in quarters[:3])
            opp_3q = sum(q[1] for q in quarters[:3])
        else:
            kg_half = sum(q[1] for q in quarters[:2])
            opp_half = sum(q[0] for q in quarters[:2])
            kg_3q = sum(q[1] for q in quarters[:3])
            opp_3q = sum(q[0] for q in quarters[:3])
        win = kg_final > opp_final
        if kg_half > opp_half:
            scenarios["HT_LEAD"][0] += 1
            if win: scenarios["HT_LEAD"][1] += 1
        elif kg_half < opp_half:
            scenarios["HT_TRAIL"][0] += 1
            if win: scenarios["HT_TRAIL"][1] += 1
        if kg_3q > opp_3q:
            scenarios["3Q_LEAD"][0] += 1
            if win: scenarios["3Q_LEAD"][1] += 1
        elif kg_3q < opp_3q:
            scenarios["3Q_TRAIL"][0] += 1
            if win: scenarios["3Q_TRAIL"][1] += 1

    d["scenarios"] = [(k, v[0], v[1]) for k, v in scenarios.items()]

    # Scoring runs — from PBP events
    for label, is_team_val in [("runs_for", 1), ("runs_against", 0)]:
        opp_val = 1 - is_team_val
        rows = conn.execute(f"""
            WITH kg AS (
                SELECT m.gamecode, m.match_date,
                       CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t,
                       CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp
                FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
                  AND m.score_a + m.score_b > 0
            ),
            made AS (
                SELECT e.gamecode, e.event_seq, e.points, e.quarter,
                       kg.match_date, kg.opp,
                       CASE WHEN e.team = kg.t THEN 1 ELSE 0 END as is_team
                FROM pbp_events e JOIN kg ON e.gamecode=kg.gamecode
                WHERE e.is_scoring=1 AND e.points > 0
            ),
            with_rid AS (
                SELECT *,
                       SUM(CASE WHEN is_team={opp_val} THEN 1 ELSE 0 END) OVER (
                           PARTITION BY gamecode ORDER BY event_seq) as rid
                FROM made
            )
            SELECT match_date, opp, MIN(quarter) as sq, MAX(quarter) as eq,
                   SUM(points) as run_pts, COUNT(*) as baskets
            FROM with_rid WHERE is_team={is_team_val}
            GROUP BY gamecode, rid
            ORDER BY run_pts DESC LIMIT 5
        """, (tp, tp, *comps, SEASON, *_mp)).fetchall()
        d[label] = rows

    # Team shooting totals — from pbp_events
    r = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
              AND m.score_a + m.score_b > 0
        )
        SELECT SUM(CASE WHEN e.event_type='THREE_MADE' THEN 1 ELSE 0 END) as fg3,
               SUM(CASE WHEN e.event_type IN ('CLOSE_MADE','MID_MADE','DUNK_MADE') THEN 1 ELSE 0 END) as fg2,
               SUM(CASE WHEN e.event_type='FT_MADE' THEN 1 ELSE 0 END) as ftm,
               SUM(CASE WHEN e.event_type IN ('FT_MADE','FT_MISS') THEN 1 ELSE 0 END) as fta
        FROM pbp_events e JOIN kg ON e.gamecode=kg.gamecode AND e.team=kg.t
    """, (tp, *comps, SEASON, *_mp)).fetchone()
    d["fg3"], d["fg2"], d["ftm"], d["fta"] = r

    # Top scorers
    d["top_scorers"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
              AND m.score_a + m.score_b > 0
        ),
        per_game AS (
            SELECT e.player_name, e.gamecode,
                   SUM(CASE WHEN e.is_scoring=1 THEN e.points ELSE 0 END) as pts
            FROM pbp_events e JOIN kg ON e.gamecode=kg.gamecode AND e.team=kg.t
            WHERE e.player_name IS NOT NULL
            GROUP BY e.gamecode, e.player_name
        )
        SELECT player_name as name, SUM(pts) as tp,
               ROUND(1.0*SUM(pts)/NULLIF(COUNT(*),0),1) as ppg, COUNT(*) as gp
        FROM per_game
        GROUP BY player_name ORDER BY tp DESC LIMIT 3
    """, (tp, *comps, SEASON, *_mp)).fetchall()

    # Players used count
    d["players_used"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
              AND m.score_a + m.score_b > 0
        )
        SELECT COUNT(DISTINCT e.player_name)
        FROM pbp_events e JOIN kg ON e.gamecode=kg.gamecode AND e.team=kg.t
        WHERE e.player_name IS NOT NULL
    """, (tp, *comps, SEASON, *_mp)).fetchone()[0]

    # Closest games
    d["closest"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.match_date,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as op
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
              AND m.score_a + m.score_b > 0
        )
        SELECT match_date, opp, kg, op, ABS(kg-op) as diff
        FROM kg ORDER BY diff ASC LIMIT 3
    """, (tp, tp, tp, *comps, SEASON, *_mp)).fetchall()

    return d


def shorten_opponent(name):
    """Shorten long opponent names for charts."""
    n = name.strip()
    # Known shortenings
    replacements = {
        "BKG-PRIMA AKADÉMIA DEBRECEN": "BKG-Prima Deb.",
        "BKG-VERESEGYHÁZ": "BKG-Veresegyh.",
        "SUNSHINE-NYÍKSE": "Sunshine-NYÍKSE",
        "BUDAPESTI BIKÁK": "Bp. Bikák",
        "KÖZGÁZ SC ÉS DSK/B": "Közgáz B",
        "KÖZGÁZ SC ÉS DSK/A": "Közgáz A",
        "VASAS AKADÉMIA BUDAPEST": "Vasas Akad.",
        "EGER KOSÁRLABDA CLUB": "Eger KC",
    }
    for k, v in replacements.items():
        if k in n.upper():
            return v
    # Title case, max 20 chars
    t = n.title()
    if len(t) > 20:
        t = t[:18] + "."
    return t


def generate_insights(name, games_played, ppg, fg3, ft_made, ft_att, pf_per_game,
                       max_pts, quarter_pts, opp_data, game_log, total_pts, starts):
    strengths = []
    weaknesses = []

    ft_pct = round(100*ft_made/ft_att) if ft_att > 0 else 0

    if ft_pct >= 75 and ft_att >= 10:
        strengths.append(f'Megbízható büntetődobó ({ft_pct}%)')
    if fg3 >= 15:
        strengths.append(f'Hárompontos fenyegetés: {fg3} bedobott tripla')
    if pf_per_game <= 1.5:
        strengths.append(f'Fegyelmezett: {pf_per_game} fault/meccs')
    if ppg >= 12:
        strengths.append(f'Meghatározó pontszerző ({ppg} PPG)')
    if starts >= games_played * 0.7 and games_played >= 5:
        strengths.append(f'Stabil kezdő ({starts}/{games_played} meccs)')
    if max_pts >= 20:
        strengths.append(f'Nagy meccsekre képes (csúcs: {max_pts} pont)')

    played = [g for g in game_log if g[6] is not None]
    if len(played) >= 3:
        last3 = played[-3:]
        last3_ppg = round(sum(g[6] for g in last3) / 3, 1)
        if last3_ppg > ppg * 1.3:
            strengths.append(f'Formajavulás: utolsó 3 meccs {last3_ppg} PPG')
        elif last3_ppg < ppg * 0.6 and ppg > 3:
            weaknesses.append(f'Formaesés: utolsó 3 meccs {last3_ppg} PPG')

    pts_list = [g[6] for g in game_log if g[6] is not None]
    if len(pts_list) >= 5:
        mn, mx = min(pts_list), max(pts_list)
        if mx - mn >= 15:
            weaknesses.append(f'Inkonzisztens: {mn}-{mx} pont szórás')

    if ft_pct < 60 and ft_att >= 8:
        weaknesses.append(f'Gyenge büntető: {ft_pct}% ({ft_made}/{ft_att})')
    if pf_per_game >= 3:
        weaknesses.append(f'Faultgondok: {pf_per_game} fault/meccs')

    if opp_data:
        worst = opp_data[-1]
        if worst[1] <= ppg * 0.5 and worst[2] >= 2:
            weaknesses.append(f'{shorten_opponent(worst[0])} ellen gyenge: {worst[1]} PPG')

    q_dict = {str(q[0]): q[1] for q in quarter_pts if str(q[0]) in ('1','2','3','4')}
    if q_dict and games_played > 0:
        q_ppg = {k: round(v/games_played, 1) for k, v in q_dict.items()}
        weakest_q = min(q_ppg, key=q_ppg.get)
        strongest_q = max(q_ppg, key=q_ppg.get)
        if q_ppg[weakest_q] < q_ppg[strongest_q] * 0.5 and q_ppg[strongest_q] > 1:
            weaknesses.append(f'Q{weakest_q} a leggyengébb negyed ({q_ppg[weakest_q]} pont/meccs)')

    dnp_count = sum(1 for g in game_log if g[6] is None)
    if dnp_count >= 3:
        weaknesses.append(f'{dnp_count} meccsen nem kapott lehetőséget (DNP)')

    if not strengths:
        strengths.append(f'{games_played} meccsen lépett pályára')
    if not weaknesses:
        weaknesses.append('Kis mintaméret — több meccs szükséges az értékeléshez')

    return strengths[:5], weaknesses[:5]


def _compute_player_view(player_tuple, bundle, with_ids=False):
    """A player_data + egy bundle (game_log, quarter_stats, opp_stats, tech, unsport)
    alapján visszaadja az összes derivált értéket dict-ként, amit a player-page használ.
    with_ids: a meccssorok a gamecode-ot, a teljes dátumot, a teljes ellenfélnevet és
    az eredményt is viszik (a JSON-exportnak; a player-page nem kéri, így nem változik)."""
    _lic, _name, _jersey, _games_orig, _total_orig, _ppg_orig, _fg2_orig, _fg3_orig, _ftm_orig, _fta_orig, _pf_orig, _max_orig, _starts_orig = player_tuple
    gl = bundle['game_log']
    qs = bundle['quarter_stats']
    op_st = bundle['opp_stats']
    # Csak a játszott meccsek
    played = [g for g in gl if g[6] is not None]
    games = len(played)
    total_pts = sum((g[6] or 0) for g in played)
    fg2 = sum((g[7] or 0) for g in played)
    fg3 = sum((g[8] or 0) for g in played)
    ft_m = sum((g[9] or 0) for g in played)
    ft_a = sum((g[10] or 0) for g in played)
    pf = sum((g[11] or 0) for g in played)
    starts = sum(1 for g in played if g[12])
    max_pts = max((g[6] or 0) for g in played) if played else 0
    ppg = round(total_pts / games, 1) if games else 0
    ft_pct = round(100 * ft_m / ft_a) if ft_a else 0
    pf_pg = round(pf / games, 1) if games else 0
    total_team_pts = sum((g[4] or 0) for g in played)
    share_pct = round(100 * total_pts / total_team_pts, 1) if total_team_pts else 0
    pts_3fg = fg3 * 3
    pts_2fg = fg2 * 2
    pts_ft = ft_m
    q_pts = {str(q[0]): q[1] for q in qs if str(q[0]) in ('1','2','3','4')}
    q_3fg = {str(q[0]): q[2] for q in qs if str(q[0]) in ('1','2','3','4')}
    q_data = [q_pts.get(str(i), 0) for i in range(1, 5)]
    q_3fg_data = [q_3fg.get(str(i), 0) for i in range(1, 5)]
    opp_labels = [shorten_opponent(o[0]) for o in op_st]
    opp_ppg_data = [o[1] for o in op_st]
    js_games = []
    for g in gl:
        match_id, date, hv, opp, kg_score, opp_score, pts, f2, f3, ftm, fta, pfg, starter = g
        # Végeredmény nélküli meccs (a jegyzőkönyv megjött, a pontszám nem):
        # kimarad, mert a tábla csak GY-t vagy V-t tud írni, és a hiányzó
        # eredményből vereség lett volna.
        if kg_score is None or opp_score is None:
            continue
        win = kg_score > opp_score
        if pts is not None:
            share = round(100*pts/kg_score, 1) if kg_score else 0
            ft_str = f"{ftm}/{fta}" if fta else "0/0"
            js_games.append({
                "date": date[5:].replace("-", "."),
                "opp": shorten_opponent(opp),
                "res": "W" if win else "L",
                "pts": pts, "fg2": f2 or 0, "fg3": f3 or 0,
                "ft": ft_str, "pf": pfg or 0,
                "share": share, "start": bool(starter),
                "hv": hv,
            })
        else:
            js_games.append({
                "date": date[5:].replace("-", "."),
                "opp": shorten_opponent(opp),
                "res": "W" if win else "L",
                "pts": None, "hv": hv,
            })
        if with_ids:
            js_games[-1].update({
                "gamecode": match_id, "iso_date": date, "opp_full": opp,
                "kg_score": kg_score, "opp_score": opp_score,
                "ft_m": ftm or 0, "ft_a": fta or 0,
            })
    return {
        "games": games, "total_pts": total_pts, "ppg": ppg,
        "fg2": fg2, "fg3": fg3, "ft_m": ft_m, "ft_a": ft_a, "ft_pct": ft_pct,
        "pf": pf, "pf_pg": pf_pg, "max_pts": max_pts, "starts": starts,
        "share_pct": share_pct, "pts_3fg": pts_3fg, "pts_2fg": pts_2fg, "pts_ft": pts_ft,
        "q_data": q_data, "q_3fg_data": q_3fg_data,
        "opp_labels": opp_labels, "opp_ppg_data": opp_ppg_data,
        "js_games": js_games,
        "tech": bundle.get('tech', 0), "unsport": bundle.get('unsport', 0),
    }


def generate_html(player_data, game_log, quarter_stats, opp_stats, tech, unsport, cfg, training_att=None, bundles=None):
    lic, name, jersey, games, total_pts, ppg, fg2, fg3, ft_m, ft_a, pf, max_pts, starts = player_data

    ft_pct = round(100*ft_m/ft_a) if ft_a > 0 else 0
    pf_pg = round(pf/games, 1)

    played_games = [g for g in game_log if g[6] is not None]
    # A csapat pontjai csak onnan, ahol ismerjük őket: egy jegyzőkönyvvel
    # beérkezett, de végeredmény nélküli meccs (score_a/score_b NULL) különben
    # az egész csapat dashboardját megdöntötte (int + None).
    total_team_pts = sum(g[4] for g in played_games if g[4] is not None)
    share_pct = round(100*total_pts/total_team_pts, 1) if total_team_pts > 0 else 0

    pts_3fg = fg3 * 3
    pts_2fg = fg2 * 2
    pts_ft = ft_m

    q_pts = {str(q[0]): q[1] for q in quarter_stats if str(q[0]) in ('1','2','3','4')}
    q_3fg = {str(q[0]): q[2] for q in quarter_stats if str(q[0]) in ('1','2','3','4')}
    q_data = [q_pts.get(str(i), 0) for i in range(1, 5)]
    q_3fg_data = [q_3fg.get(str(i), 0) for i in range(1, 5)]

    opp_labels = [shorten_opponent(o[0]) for o in opp_stats]
    opp_ppg_data = [o[1] for o in opp_stats]

    js_games = []
    for g in game_log:
        match_id, date, hv, opp, kg_score, opp_score, pts, f2, f3, ftm, fta, pfg, starter = g
        win = kg_score > opp_score if kg_score and opp_score else False
        if pts is not None:
            share = round(100*pts/kg_score, 1) if kg_score else 0
            ft_str = f"{ftm}/{fta}" if fta else "0/0"
            js_games.append({
                "date": date[5:].replace("-", "."),
                "opp": shorten_opponent(opp),
                "res": "W" if win else "L",
                "pts": pts, "fg2": f2 or 0, "fg3": f3 or 0,
                "ft": ft_str, "pf": pfg or 0,
                "share": share, "start": bool(starter)
            })
        else:
            js_games.append({
                "date": date[5:].replace("-", "."),
                "opp": shorten_opponent(opp),
                "res": "W" if win else "L",
                "pts": None
            })

    strengths, weaknesses = generate_insights(
        name, games, ppg, fg3, ft_m, ft_a, pf_pg, max_pts,
        quarter_stats, opp_stats, game_log, total_pts, starts
    )

    opp_colors_bg = []
    opp_colors_border = []
    for val in opp_ppg_data:
        if val >= ppg * 1.2:
            # Kiemelkedő ellenfél elleni átlag → pozitív
            opp_colors_bg.append("rgba(0,184,148,0.6)")
            opp_colors_border.append("#00b894")
        elif val >= ppg * 0.7:
            # Átlagos teljesítmény → semleges
            opp_colors_bg.append("rgba(139,141,160,0.5)")
            opp_colors_border.append("#8b8da0")
        else:
            # Gyenge teljesítmény → negatív
            opp_colors_bg.append("rgba(225,112,85,0.5)")
            opp_colors_border.append("#e17055")

    max_opp_ppg = max(opp_ppg_data) if opp_ppg_data else 10
    trend_pts = [g["pts"] for g in js_games if g["pts"] is not None]
    trend_max = max(trend_pts) if trend_pts else 1
    shot_max = max(pts_3fg, pts_2fg, pts_ft, 1)
    bar_3fg = round(100 * pts_3fg / shot_max)
    bar_2fg = round(100 * pts_2fg / shot_max)
    bar_ft = round(100 * pts_ft / shot_max) if pts_ft > 0 else 5

    # Bundle views (összes/hazai/idegen/alapszakasz/rájátszás) JS-be való serializáláshoz
    bundles = bundles or {'all': {
        'game_log': game_log, 'quarter_stats': quarter_stats,
        'opp_stats': opp_stats, 'tech': tech, 'unsport': unsport,
    }}
    views_js = {mode: _compute_player_view(player_data, b) for mode, b in bundles.items()}
    has_phase_player = 'alap' in views_js and 'play' in views_js
    _phase_buttons_p = (
        '<span class="view-sep"></span>'
        '<button class="view-btn" onclick="switchPlayerView(\'alap\')">Alapszakasz</button>'
        '<button class="view-btn" onclick="switchPlayerView(\'play\')">Rájátszás</button>'
        if has_phase_player else ""
    )

    tech_text = ""
    if tech > 0 or unsport > 0:
        parts = []
        if tech > 0: parts.append(f"{tech} technikai")
        if unsport > 0: parts.append(f"{unsport} sportszerűtlen")
        tech_text = f' | {", ".join(parts)} hiba'

    team_display = cfg["team_name"]
    group_display = cfg["group_name"]

    html = f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<link rel="apple-touch-icon" href="/kozgaz_logo.png">
<title>{name} — 2025/26 Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&display=swap');
  :root {{
    --bg: #0a0b0e; --card: #151518; --card-hover: #1e1e24;
    --accent: #C41E3A; --accent2: #00cec9; --accent3: #ff6b6b; --accent4: #fdcb6e;
    --text: #e8e8f0; --text-dim: #8b8da0; --green: #00b894; --red: #e17055;
    --border: rgba(255,255,255,0.06);
  }}
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  body {{ font-family:'Inter',-apple-system,sans-serif; background:var(--bg); color:var(--text); min-height:100vh; padding:24px; }}
  .dashboard {{ max-width:1200px; margin:0 auto; }}
  .header {{
    display:flex; align-items:center; gap:28px; padding:32px;
    background:linear-gradient(135deg,#151518 0%,#2a1218 100%);
    border-radius:20px; margin-bottom:20px; border:1px solid var(--border);
    position:relative; overflow:hidden;
  }}
  .header::after {{
    content:''; position:absolute; top:-60%; right:-10%;
    width:400px; height:400px;
    background:radial-gradient(circle,rgba(196,30,58,0.15),transparent 70%);
    pointer-events:none;
  }}
  .header-info {{ z-index:1; }}
  .header-info h1 {{
    font-size:2rem; font-weight:800; letter-spacing:-0.5px;
    background:linear-gradient(135deg,#fff 30%,var(--accent) 100%);
    -webkit-background-clip:text; -webkit-text-fill-color:transparent;
  }}
  .header-info .subtitle {{ font-size:0.95rem; color:var(--text-dim); margin-top:4px; }}
  .header-info .subtitle span {{ color:var(--accent2); font-weight:600; }}
  .header-stats {{ display:flex; gap:20px; margin-left:auto; z-index:1; flex-wrap:wrap; }}
  .header-stat {{
    text-align:center; padding:12px 20px; background:rgba(255,255,255,0.04);
    border-radius:14px; border:1px solid var(--border); min-width:80px;
  }}
  .header-stat .val {{ font-size:1.7rem; font-weight:800; color:#fff; }}
  .header-stat .val.accent {{ color:var(--accent); }}
  .header-stat .val.green {{ color:var(--green); }}
  .header-stat .val.pink {{ color:var(--accent3); }}
  .header-stat .label {{ font-size:0.7rem; color:var(--text-dim); text-transform:uppercase; letter-spacing:1px; margin-top:2px; }}
  .grid {{ display:grid; gap:20px; }}
  .grid-2 {{ grid-template-columns:1fr 1fr; }}
  .grid-4 {{ grid-template-columns:1fr 1fr 1fr 1fr; }}
  .card {{
    background:var(--card); border-radius:16px; padding:24px;
    border:1px solid var(--border); transition:background 0.2s;
  }}
  .card:hover {{ background:var(--card-hover); }}
  .card h3 {{ font-size:0.8rem; text-transform:uppercase; letter-spacing:1.2px; color:var(--text-dim); margin-bottom:16px; font-weight:600; }}
  .mini-stat {{ text-align:center; }}
  .mini-stat .big {{ font-size:2rem; font-weight:800; }}
  .mini-stat .desc {{ font-size:0.75rem; color:var(--text-dim); margin-top:4px; }}
  .view-toggle {{
    display:flex; gap:4px; justify-content:center; margin-bottom:20px;
    background:var(--card); border-radius:12px; padding:4px; border:1px solid var(--border);
    width:fit-content; margin-left:auto; margin-right:auto;
  }}
  .view-btn {{
    padding:8px 20px; border-radius:10px; border:none; cursor:pointer;
    font-family:'Inter',sans-serif; font-size:0.8rem; font-weight:600;
    color:var(--text-dim); background:transparent; transition:all 0.2s;
    letter-spacing:0.5px;
  }}
  .view-btn:hover {{ color:var(--text); background:rgba(255,255,255,0.05); }}
  .view-btn.active {{ background:var(--accent); color:#fff; }}
  .view-sep {{
    display:inline-block; width:1px; align-self:stretch;
    background:var(--border); margin:4px 6px;
  }}
  @media (max-width:600px) {{
    .view-toggle {{ flex-wrap:wrap; max-width:100%; }}
    .view-btn {{ padding:6px 12px; font-size:0.72rem; }}
  }}
  .game-log-wrap {{ overflow-x:auto; -webkit-overflow-scrolling:touch; }}
  .game-log {{ width:100%; border-collapse:collapse; font-size:0.82rem; }}
  .game-log th {{ text-align:left; font-size:0.7rem; text-transform:uppercase; letter-spacing:0.8px; color:var(--text-dim); padding:8px 10px; border-bottom:1px solid var(--border); font-weight:600; white-space:nowrap; }}
  .game-log td {{ padding:8px 10px; border-bottom:1px solid var(--border); white-space:nowrap; }}
  .game-log tr:last-child td {{ border-bottom:none; }}
  .game-log tr:hover {{ background:rgba(196,30,58,0.06); }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:6px; font-size:0.7rem; font-weight:700; }}
  .badge.w {{ background:rgba(0,184,148,0.15); color:var(--green); }}
  .badge.l {{ background:rgba(225,112,85,0.15); color:var(--red); }}
  .badge.dnp {{ background:rgba(139,141,160,0.15); color:var(--text-dim); }}
  .bar-cell {{ position:relative; }}
  .bar-bg {{ position:absolute; left:0; top:50%; transform:translateY(-50%); height:22px; border-radius:4px; opacity:0.2; }}
  .bar-val {{ position:relative; z-index:1; font-weight:600; }}
  .chart-wrap {{ position:relative; width:100%; }}
  .chart-wrap.h250 {{ height:250px; }}
  .shot-row {{ display:flex; align-items:center; gap:12px; margin-bottom:12px; }}
  .shot-label {{ font-size:0.8rem; font-weight:600; width:40px; flex-shrink:0; }}
  .shot-bar-outer {{ flex:1; height:28px; background:rgba(255,255,255,0.04); border-radius:8px; overflow:hidden; }}
  .shot-bar-inner {{ height:100%; border-radius:8px; display:flex; align-items:center; padding-left:10px; font-size:0.75rem; font-weight:700; color:#fff; }}
  .shot-pct {{ font-size:0.8rem; font-weight:600; width:45px; text-align:right; flex-shrink:0; }}
  .mb20 {{ margin-bottom:20px; }}
  .back-link {{
    display:inline-block; color:var(--text-dim); text-decoration:none;
    font-size:0.82rem; font-weight:600; margin-bottom:16px; opacity:0.7;
    transition:color 0.2s, opacity 0.2s;
  }}
  .back-link:hover {{ color:var(--accent); opacity:1; }}
  @media (max-width:900px) {{
    .grid-2,.grid-4 {{ grid-template-columns:1fr; }}
    .header {{ flex-direction:column; text-align:center; }}
    .header-stats {{ margin-left:0; justify-content:center; }}
  }}
  @media (max-width:600px) {{
    body {{ padding:10px; }}
    .game-log {{ font-size:0.72rem; }}
    .game-log th {{ padding:6px 6px; font-size:0.62rem; letter-spacing:0.3px; }}
    .game-log td {{ padding:6px 6px; }}
  }}
</style>
</head>
<body>
<div class="dashboard">
  <a href="index.html" class="back-link">&larr; Csapat áttekintő</a>
  <div class="header">
    <div class="header-info">
      <h1>{name}</h1>
      <div class="subtitle">
        <span>#{jersey}</span> &nbsp;|&nbsp; {team_display} &nbsp;|&nbsp; {group_display} &nbsp;|&nbsp; 2025/26 szezon{tech_text}
      </div>
    </div>
    <div class="header-stats">
      <div class="header-stat"><div class="val" id="pPpg" style="color:var(--text-dim)">{ppg}</div><div class="label">PPG</div></div>
      <div class="header-stat"><div class="val" id="pGames" style="color:var(--text-dim)">{games}</div><div class="label">Meccs</div></div>
      <div class="header-stat"><div class="val" id="pFg3" style="color:var(--text-dim)">{fg3}</div><div class="label">3FG</div></div>
      <div class="header-stat"><div class="val" id="pMax" style="color:var(--green)">{max_pts}</div><div class="label">Csúcs</div></div>
      {"" if not training_att else (lambda r: f'<div class="header-stat"><div class="val" style="color:var(--green)">{training_att} ({round(int(r[0])/int(r[1])*100)}%)</div><div class="label">Edzés</div></div>')(training_att.split('/'))}
    </div>
  </div>

  <div class="view-toggle">
    <button class="view-btn active" onclick="switchPlayerView('all')">Összes</button>
    <button class="view-btn" onclick="switchPlayerView('home')">Hazai</button>
    <button class="view-btn" onclick="switchPlayerView('away')">Vendég</button>
    {_phase_buttons_p}
  </div>

  <div class="grid grid-4 mb20">
    <div class="card mini-stat"><div class="big" id="pTotal" style="color:var(--text-dim)">{total_pts}</div><div class="desc">Összes pont</div></div>
    <div class="card mini-stat"><div class="big" id="pFtBig" style="color:var(--text-dim)">{ft_pct}%</div><div class="desc" id="pFtDesc">FT% ({ft_m}/{ft_a})</div></div>
    <div class="card mini-stat"><div class="big" id="pPfPg" style="color:var(--red)">{pf_pg}</div><div class="desc">Fault / meccs</div></div>
    <div class="card mini-stat"><div class="big" id="pShare" style="color:var(--green)">{share_pct}%</div><div class="desc">Csapat pont részesedés</div></div>
  </div>
  <div class="grid grid-2 mb20">
    <div class="card">
      <h3>Pontszerzés meccsenként</h3>
      <div class="chart-wrap h250"><canvas id="scoringTrend"></canvas></div>
    </div>
    <div class="card">
      <h3>Dobásmegoszlás</h3>
      <div style="margin-top:20px;">
        <div class="shot-row">
          <div class="shot-label" style="color:#c0c2ce">3FG</div>
          <div class="shot-bar-outer"><div class="shot-bar-inner" style="width:{bar_3fg}%;background:#c0c2ce;color:#1a1b20;">{fg3} db</div></div>
          <div class="shot-pct" style="color:#c0c2ce">{pts_3fg} pt</div>
        </div>
        <div class="shot-row">
          <div class="shot-label" style="color:#8b8da0">2FG</div>
          <div class="shot-bar-outer"><div class="shot-bar-inner" style="width:{bar_2fg}%;background:#8b8da0;">{fg2} db</div></div>
          <div class="shot-pct" style="color:#8b8da0">{pts_2fg} pt</div>
        </div>
        <div class="shot-row">
          <div class="shot-label" style="color:#5a5c6a">FT</div>
          <div class="shot-bar-outer"><div class="shot-bar-inner" style="width:{bar_ft}%;background:#5a5c6a;">{ft_m}/{ft_a}</div></div>
          <div class="shot-pct" style="color:#5a5c6a">{pts_ft} pt</div>
        </div>
      </div>
      <div style="margin-top:20px;"><div class="chart-wrap" style="height:160px;"><canvas id="shotPie"></canvas></div></div>
    </div>
  </div>
  <div class="grid grid-2 mb20">
    <div class="card">
      <h3>Negyedenkénti teljesítmény</h3>
      <div class="chart-wrap h250"><canvas id="quarterChart"></canvas></div>
    </div>
    <div class="card">
      <h3>Ellenfél elleni átlag</h3>
      <div class="chart-wrap h250"><canvas id="opponentChart"></canvas></div>
    </div>
  </div>
  <div class="card mb20">
    <h3>Meccsenként részletezve</h3>
    <div class="game-log-wrap">
    <table class="game-log">
      <thead><tr><th>Dátum</th><th>Ellenfél</th><th></th><th>Pont</th><th>2FG</th><th>3FG</th><th>FT</th><th>PF</th><th>Csapat%</th></tr></thead>
      <tbody id="gameLogBody"></tbody>
    </table>
    </div>
  </div>
  <div class="card mb20">
    <h3>Elemzői meglátások</h3>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:20px;font-size:0.85rem;line-height:1.7;">
      <div>
        <div style="color:var(--green);font-weight:700;margin-bottom:6px;">Erősségek</div>
        <ul style="padding-left:18px;color:var(--text-dim);">
          {"".join(f'<li><span style="color:#fff;font-weight:600;">{s}</span></li>' for s in strengths)}
        </ul>
      </div>
      <div>
        <div style="color:var(--red);font-weight:700;margin-bottom:6px;">Fejlesztendő területek</div>
        <ul style="padding-left:18px;color:var(--text-dim);">
          {"".join(f'<li><span style="color:#fff;font-weight:600;">{w}</span></li>' for w in weaknesses)}
        </ul>
      </div>
    </div>
  </div>
</div>
<script>
Chart.defaults.color='#8b8da0';
Chart.defaults.borderColor='rgba(255,255,255,0.06)';
Chart.defaults.font.family="'Inter',sans-serif";

const games = {json.dumps(js_games, ensure_ascii=False)};
const maxPts = {max(trend_max, 1)};
const PVIEWS = {json.dumps(views_js, ensure_ascii=False)};
const HIGHLIGHT_PTS = {max(round(ppg*1.5), 8)};

function renderPlayerGameLog(gms) {{
  const tbody = document.getElementById('gameLogBody');
  tbody.innerHTML = '';
  gms.forEach(g => {{
    const tr = document.createElement('tr');
    if (g.pts === null) {{
      tr.innerHTML = '<td>'+g.date+'</td><td>'+g.opp+'</td><td><span class="badge dnp">DNP</span></td><td colspan="6" style="color:var(--text-dim);font-style:italic;font-size:0.78rem;">Nem lépett pályára</td>';
    }} else {{
      const barW = Math.max((g.pts/maxPts)*100, 5);
      const barColor = g.pts >= HIGHLIGHT_PTS ? 'var(--green)' : 'var(--text-dim)';
      tr.innerHTML = '<td>'+g.date+'</td><td>'+g.opp+'</td><td><span class="badge '+(g.res==='W'?'w':'l')+'">'+(g.res==='W'?'GY':'V')+'</span></td><td class="bar-cell" style="min-width:80px;"><div class="bar-bg" style="width:'+barW+'%;background:'+barColor+';"></div><span class="bar-val" style="color:'+barColor+';">'+g.pts+'</span></td><td>'+g.fg2+'</td><td style="color:var(--text);font-weight:600;">'+g.fg3+'</td><td>'+g.ft+'</td><td>'+g.pf+'</td><td style="color:var(--text-dim)">'+g.share+'%</td>';
    }}
    tbody.appendChild(tr);
  }});
}}
renderPlayerGameLog(games);

function switchPlayerView(mode) {{
  const v = PVIEWS[mode]; if (!v) return;
  document.querySelectorAll('.view-btn').forEach(b => b.classList.remove('active'));
  document.querySelector('.view-btn[onclick*="\\''+mode+'\\'"]').classList.add('active');
  document.getElementById('pPpg').textContent   = v.ppg;
  document.getElementById('pGames').textContent = v.games;
  document.getElementById('pFg3').textContent   = v.fg3;
  document.getElementById('pMax').textContent   = v.max_pts;
  document.getElementById('pTotal').textContent = v.total_pts;
  document.getElementById('pFtBig').textContent = v.ft_pct + '%';
  document.getElementById('pFtDesc').textContent = 'FT% (' + v.ft_m + '/' + v.ft_a + ')';
  document.getElementById('pPfPg').textContent  = v.pf_pg;
  document.getElementById('pShare').textContent = v.share_pct + '%';
  renderPlayerGameLog(v.js_games);
}}

const played = games.filter(g => g.pts !== null);
new Chart(document.getElementById('scoringTrend').getContext('2d'), {{
  type:'line',
  data: {{
    labels: played.map(g=>g.date),
    datasets: [{{
      label:'Pont', data:played.map(g=>g.pts),
      borderColor:'#8b8da0', backgroundColor:'rgba(139,141,160,0.08)',
      fill:true, tension:0.35,
      pointBackgroundColor:played.map(g=>g.res==='W'?'#00b894':'#e17055'),
      pointBorderColor:played.map(g=>g.res==='W'?'#00b894':'#e17055'),
      pointRadius:6, pointHoverRadius:9, borderWidth:3,
    }}, {{
      label:'Átlag ({ppg})', data:played.map(()=>{ppg}),
      borderColor:'rgba(255,255,255,0.2)', borderDash:[6,4],
      pointRadius:0, borderWidth:1, fill:false,
    }}]
  }},
  options: {{
    responsive:true, maintainAspectRatio:false,
    plugins: {{ legend:{{ display:false }},
      tooltip: {{ callbacks: {{ afterLabel: ctx => {{
        if(ctx.datasetIndex===0){{ const g=played[ctx.dataIndex]; return (g.res==='W'?'Győzelem':'Vereség')+' vs '+g.opp; }}
      }} }} }}
    }},
    scales: {{ y:{{ beginAtZero:true, max:{max(trend_max+5, 15)}, grid:{{color:'rgba(255,255,255,0.04)'}} }}, x:{{ grid:{{display:false}} }} }}
  }}
}});

new Chart(document.getElementById('shotPie').getContext('2d'), {{
  type:'doughnut',
  data: {{
    labels:['3FG ({pts_3fg} pt)','2FG ({pts_2fg} pt)','FT ({pts_ft} pt)'],
    datasets:[{{ data:[{pts_3fg},{pts_2fg},{pts_ft}], backgroundColor:['#c0c2ce','#8b8da0','#5a5c6a'], borderColor:'#151518', borderWidth:3, hoverOffset:8 }}]
  }},
  options: {{ responsive:true, maintainAspectRatio:false, cutout:'60%',
    plugins:{{ legend:{{ position:'right', labels:{{ padding:12, usePointStyle:true, font:{{size:11}} }} }} }}
  }}
}});

new Chart(document.getElementById('quarterChart').getContext('2d'), {{
  type:'bar',
  data: {{
    labels:['Q1','Q2','Q3','Q4'],
    datasets:[{{
      label:'Összes pont', data:{json.dumps(q_data)},
      backgroundColor:['rgba(139,141,160,0.6)','rgba(139,141,160,0.6)','rgba(139,141,160,0.6)','rgba(139,141,160,0.6)'],
      borderColor:'#8b8da0', borderWidth:2, borderRadius:6,
    }},{{
      label:'3FG bedobva', data:{json.dumps(q_3fg_data)},
      backgroundColor:'rgba(192,194,206,0.6)', borderColor:'#c0c2ce', borderWidth:2, borderRadius:6,
    }}]
  }},
  options: {{
    responsive:true, maintainAspectRatio:false,
    plugins: {{ legend:{{ position:'top', labels:{{ usePointStyle:true, font:{{size:11}} }} }} }},
    scales: {{ y:{{ beginAtZero:true, grid:{{color:'rgba(255,255,255,0.04)'}} }}, x:{{ grid:{{display:false}} }} }}
  }}
}});

new Chart(document.getElementById('opponentChart').getContext('2d'), {{
  type:'bar',
  data: {{
    labels:{json.dumps(opp_labels, ensure_ascii=False)},
    datasets:[{{
      label:'PPG', data:{json.dumps(opp_ppg_data)},
      backgroundColor:{json.dumps(opp_colors_bg)},
      borderColor:{json.dumps(opp_colors_border)},
      borderWidth:2, borderRadius:6,
    }}]
  }},
  options: {{
    indexAxis:'y', responsive:true, maintainAspectRatio:false,
    plugins: {{ legend:{{display:false}} }},
    scales: {{ x:{{ beginAtZero:true, max:{max(round(max_opp_ppg)+5, 10)}, grid:{{color:'rgba(255,255,255,0.04)'}} }}, y:{{ grid:{{display:false}} }} }}
  }}
}});
</script>
</body>
</html>"""
    return html


def get_team_stats(conn, cfg, tp, hv_filter=None, phase_filter=None):
    """Gather all team-level statistics for the team dashboard (scoresheet-based).
    hv_filter: None=all, 'H'=home only, 'V'=away only.
    phase_filter: None=all comps, 'alap'=only cfg.comp_code (alapszakasz),
                  'play'=only cfg.mkosz_extra_comps (rájátszás).
    """
    if phase_filter == 'alap':
        comps = [cfg["comp_code"]]
    elif phase_filter == 'play':
        comps = list(cfg.get("mkosz_extra_comps", []))
        if not comps:
            comps = [cfg["comp_code"]]  # fallback
    else:
        comps = _comp_list(cfg)
    _cph = ",".join("?" * len(comps))
    d = {}

    # Build match filter based on hv_filter
    if hv_filter == 'H':
        _mf = "m.team_a_name LIKE ?"
        _mp = (tp,)
    elif hv_filter == 'V':
        _mf = "m.team_b_name LIKE ?"
        _mp = (tp,)
    else:
        _mf = "(m.team_a_name LIKE ? OR m.team_b_name LIKE ?)"
        _mp = (tp, tp)

    # Basic record
    r = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode, m.match_date,
                   CASE WHEN m.team_a_name LIKE ? THEN 'H' ELSE 'V' END as hv,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as op
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        )
        SELECT COUNT(*), SUM(CASE WHEN kg>op THEN 1 ELSE 0 END),
               SUM(CASE WHEN kg<op THEN 1 ELSE 0 END),
               SUM(kg), SUM(op),
               ROUND(1.0*SUM(kg)/NULLIF(COUNT(*),0),1), ROUND(1.0*SUM(op)/NULLIF(COUNT(*),0),1),
               MAX(kg), MIN(kg), MAX(op), MIN(op),
               MAX(kg-op), MIN(kg-op),
               SUM(CASE WHEN hv='H' AND kg>op THEN 1 ELSE 0 END),
               SUM(CASE WHEN hv='H' THEN 1 ELSE 0 END),
               SUM(CASE WHEN hv='V' AND kg>op THEN 1 ELSE 0 END),
               SUM(CASE WHEN hv='V' THEN 1 ELSE 0 END)
        FROM kg
    """, (tp, tp, tp, tp, *comps, SEASON, *_mp)).fetchone()
    d["games"], d["wins"], d["losses"] = r[0], r[1], r[2]
    d["scored"], d["allowed"] = r[3], r[4]
    d["ppg"], d["opp_ppg"] = r[5], r[6]
    d["best_score"], d["worst_score"] = r[7], r[8]
    d["most_allowed"], d["least_allowed"] = r[9], r[10]
    d["biggest_win"], d["biggest_loss"] = r[11], r[12]
    d["home_w"], d["home_g"] = r[13], r[14]
    d["away_w"], d["away_g"] = r[15], r[16]

    # Game log
    d["game_log"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode, m.match_date,
                   CASE WHEN m.team_a_name LIKE ? THEN 'H' ELSE 'V' END as hv,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as op
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        )
        SELECT gamecode, match_date, hv, opp, kg, op FROM kg ORDER BY match_date
    """, (tp, tp, tp, tp, *comps, SEASON, *_mp)).fetchall()

    # Quarter averages
    d["quarters"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        )
        SELECT qs.quarter,
               ROUND(1.0*SUM(CASE WHEN kg.t='A' THEN qs.score_a ELSE qs.score_b END)/NULLIF(COUNT(*),0),1),
               ROUND(1.0*SUM(CASE WHEN kg.t='A' THEN qs.score_b ELSE qs.score_a END)/NULLIF(COUNT(*),0),1),
               SUM(CASE WHEN (CASE WHEN kg.t='A' THEN qs.score_a ELSE qs.score_b END) >
                             (CASE WHEN kg.t='A' THEN qs.score_b ELSE qs.score_a END) THEN 1 ELSE 0 END),
               SUM(CASE WHEN (CASE WHEN kg.t='A' THEN qs.score_a ELSE qs.score_b END) <
                             (CASE WHEN kg.t='A' THEN qs.score_b ELSE qs.score_a END) THEN 1 ELSE 0 END)
        FROM quarter_scores qs JOIN kg ON qs.gamecode=kg.gamecode
        WHERE qs.quarter IN ('1','2','3','4')
        GROUP BY qs.quarter ORDER BY qs.quarter
    """, (tp, *comps, SEASON, *_mp)).fetchall()

    # Scenario analysis: halftime lead/deficit
    d["scenarios"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg_final,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as opp_final
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        ),
        halves AS (
            SELECT kg.gamecode, kg.kg_final, kg.opp_final,
                   SUM(CASE WHEN qs.quarter IN ('1','2') THEN
                       CASE WHEN kg.t='A' THEN qs.score_a ELSE qs.score_b END ELSE 0 END) as kg_half,
                   SUM(CASE WHEN qs.quarter IN ('1','2') THEN
                       CASE WHEN kg.t='A' THEN qs.score_b ELSE qs.score_a END ELSE 0 END) as opp_half,
                   SUM(CASE WHEN qs.quarter IN ('1','2','3') THEN
                       CASE WHEN kg.t='A' THEN qs.score_a ELSE qs.score_b END ELSE 0 END) as kg_3q,
                   SUM(CASE WHEN qs.quarter IN ('1','2','3') THEN
                       CASE WHEN kg.t='A' THEN qs.score_b ELSE qs.score_a END ELSE 0 END) as opp_3q
            FROM kg JOIN quarter_scores qs ON qs.gamecode=kg.gamecode
            WHERE qs.quarter IN ('1','2','3','4')
            GROUP BY kg.gamecode
        )
        SELECT 'HT_LEAD' as scenario,
               SUM(CASE WHEN kg_half>opp_half THEN 1 ELSE 0 END) as cnt,
               SUM(CASE WHEN kg_half>opp_half AND kg_final>opp_final THEN 1 ELSE 0 END) as wins
        FROM halves
        UNION ALL
        SELECT 'HT_TRAIL',
               SUM(CASE WHEN kg_half<opp_half THEN 1 ELSE 0 END),
               SUM(CASE WHEN kg_half<opp_half AND kg_final>opp_final THEN 1 ELSE 0 END)
        FROM halves
        UNION ALL
        SELECT '3Q_LEAD',
               SUM(CASE WHEN kg_3q>opp_3q THEN 1 ELSE 0 END),
               SUM(CASE WHEN kg_3q>opp_3q AND kg_final>opp_final THEN 1 ELSE 0 END)
        FROM halves
        UNION ALL
        SELECT '3Q_TRAIL',
               SUM(CASE WHEN kg_3q<opp_3q THEN 1 ELSE 0 END),
               SUM(CASE WHEN kg_3q<opp_3q AND kg_final>opp_final THEN 1 ELSE 0 END)
        FROM halves
    """, (tp, tp, tp, *comps, SEASON, *_mp)).fetchall()

    # Top 5 scoring runs FOR and AGAINST
    for label, is_team_val in [("runs_for", 1), ("runs_against", 0)]:
        opp_val = 1 - is_team_val
        rows = conn.execute(f"""
            WITH kg AS (
                SELECT m.gamecode, m.match_date,
                       CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t,
                       CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp
                FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
            ),
            made AS (
                SELECT se.gamecode, se.event_seq, se.points, se.quarter,
                       kg.match_date, kg.opp,
                       CASE WHEN se.team = kg.t THEN 1 ELSE 0 END as is_team
                FROM scoring_events se JOIN kg ON se.gamecode=kg.gamecode WHERE se.made=1
            ),
            with_rid AS (
                SELECT *,
                       SUM(CASE WHEN is_team={opp_val} THEN 1 ELSE 0 END) OVER (
                           PARTITION BY gamecode ORDER BY event_seq) as rid
                FROM made
            )
            SELECT match_date, opp, MIN(quarter) as sq, MAX(quarter) as eq,
                   SUM(points) as run_pts, COUNT(*) as baskets
            FROM with_rid WHERE is_team={is_team_val}
            GROUP BY gamecode, rid
            ORDER BY run_pts DESC LIMIT 5
        """, (tp, tp, *comps, SEASON, *_mp)).fetchall()
        d[label] = rows

    # Team shooting totals
    r = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        )
        SELECT SUM(CASE WHEN se.made=1 AND se.points=3 THEN 1 ELSE 0 END) as fg3,
               SUM(CASE WHEN se.made=1 AND se.points=2 THEN 1 ELSE 0 END) as fg2,
               SUM(CASE WHEN se.made=1 AND se.points=1 THEN 1 ELSE 0 END) as ftm,
               SUM(CASE WHEN se.points IN (0,1) THEN 1 ELSE 0 END) as fta
        FROM scoring_events se JOIN kg ON se.gamecode=kg.gamecode AND se.team=kg.t
    """, (tp, *comps, SEASON, *_mp)).fetchone()
    d["fg3"], d["fg2"], d["ftm"], d["fta"] = r

    # Top scorers (for fun facts)
    d["top_scorers"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        )
        SELECT pgs.player_name, SUM(pgs.points) as tp,
               ROUND(1.0*SUM(pgs.points)/NULLIF(COUNT(*),0),1) as ppg, COUNT(*) as gp
        FROM player_game_stats pgs JOIN kg ON pgs.gamecode=kg.gamecode AND pgs.team=kg.t
        GROUP BY COALESCE(pgs.license_number, pgs.player_name) ORDER BY tp DESC LIMIT 3
    """, (tp, *comps, SEASON, *_mp)).fetchall()

    # Players used count
    d["players_used"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.gamecode,
                   CASE WHEN m.team_a_name LIKE ? THEN 'A' ELSE 'B' END as t
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        )
        SELECT COUNT(DISTINCT COALESCE(pgs.license_number, pgs.player_name))
        FROM player_game_stats pgs JOIN kg ON pgs.gamecode=kg.gamecode AND pgs.team=kg.t
    """, (tp, *comps, SEASON, *_mp)).fetchone()[0]

    # Closest games
    d["closest"] = conn.execute(f"""
        WITH kg AS (
            SELECT m.match_date,
                   CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opp,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as kg,
                   CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as op
            FROM matches m WHERE m.comp_code IN ({_cph}) AND m.season = ? AND {_mf}
        )
        SELECT match_date, opp, kg, op, ABS(kg-op) as diff
        FROM kg ORDER BY diff ASC LIMIT 3
    """, (tp, tp, tp, *comps, SEASON, *_mp)).fetchall()

    return d


HU_MONTHS_PARSE = {
    "január": 1, "február": 2, "március": 3, "április": 4,
    "május": 5, "június": 6, "július": 7, "augusztus": 8,
    "szeptember": 9, "október": 10, "november": 11, "december": 12,
}

MKOSZ_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _parse_hu_date(text):
    """Parse '2025. október 7.' → '2025-10-07'."""
    m = re.match(r'(\d{4})\.\s+(\w+)\s+(\d{1,2})\.?', text.strip())
    if not m:
        return None
    year, month_hu, day = m.group(1), m.group(2).lower(), m.group(3)
    month = HU_MONTHS_PARSE.get(month_hu)
    if not month:
        return None
    return f"{year}-{month:02d}-{int(day):02d}"


def _scrape_schedule_one(season, comp, team_id, team_name_upper):
    """Scrape match schedule from a single MKOSZ competition page. Returns list of dicts."""
    url = f"https://mkosz.hu/bajnoksag-musor/{season}/{comp}/phase/0/csapat/{team_id}"
    req = urllib.request.Request(url, headers={"User-Agent": MKOSZ_USER_AGENT})
    try:
        html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8")
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        print(f"  ⚠ MKOSZ scrape hiba ({comp}): {e}")
        return []

    matches = []
    trs = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.DOTALL)
    for tr in trs:
        tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.DOTALL)
        # NB bajnokság: 6 TD (hazai, vendég, dátum, idő, eredmény, helyszín)
        # Kupa (pl. Hepp): 7 TD (extra "Csarnok" oszlop az elején)
        if len(tds) == 7:
            tds = tds[1:]  # skip "Csarnok" first column
        if len(tds) != 6:
            continue

        # Team names from title attributes
        teams = re.findall(r'title="([^"]+)"', tds[0] + tds[1])
        if len(teams) != 2:
            continue

        home_team, away_team = teams[0], teams[1]

        # Date
        date_m = re.search(r'<b>(.*?)</b>', tds[2])
        if not date_m:
            continue
        date_str = _parse_hu_date(date_m.group(1))
        if not date_str:
            continue

        # Time
        time_str = tds[3].strip()

        # Score + match_id
        score_m = re.search(r'(\d+)\s*-\s*(\d+)', tds[4])
        mid_m = re.search(r'href="[^"]*?/([^/"]+)"', tds[4])

        if score_m:
            home_score = int(score_m.group(1))
            away_score = int(score_m.group(2))
            # 0-0 is impossible in basketball → treat as unplayed
            played = not (home_score == 0 and away_score == 0)
            if not played:
                home_score = None
                away_score = None
        else:
            home_score = None
            away_score = None
            played = False

        match_id = mid_m.group(1) if mid_m else None

        # Venue
        venue_m = re.search(r'title="([^"]+)"', tds[5])
        if not venue_m:
            venue_m = re.search(r'<span>(.*?)</span>', tds[5])
        venue = venue_m.group(1).strip() if venue_m else ""

        # Determine home/away for our team
        is_home = home_team.upper().startswith(team_name_upper[:10])

        matches.append({
            "date": date_str,
            "time": time_str,
            "home_team": home_team,
            "away_team": away_team,
            "home_score": home_score,
            "away_score": away_score,
            "match_id": match_id,
            "venue": venue,
            "played": played,
            "is_home": is_home,
        })

    return matches


def _parse_standings_table(tabella):
    """Egy MKOSZ `champ_tabella` tábla belseje → sorok: {rank, name, games, wins,
    losses, pts, scored, allowed, form}. A `form` az MKOSZ „Sor” oszlopa (sorozat,
    pl. GY5 / V1)."""
    results = []
    trs = re.findall(r'<tr[^>]*>(.*?)</tr>', tabella, re.DOTALL)
    for tr in trs:
        tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.DOTALL)
        if len(tds) < 10:
            continue

        def _clean(s):
            return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', s)).strip()

        rank_str = _clean(tds[0]).rstrip('.')
        try:
            rank = int(rank_str)
        except ValueError:
            continue

        # Csapatnév a title attribútumból (biztosabb) vagy a szövegből
        name_td = tds[2]
        name_m = re.search(r'title="([^"]+)"', name_td)
        name = (name_m.group(1) if name_m else _clean(name_td)).strip()

        def _int(idx):
            try:
                return int(_clean(tds[idx]))
            except (ValueError, TypeError):
                return 0

        results.append({
            "rank": rank,
            "name": name,
            "games": _int(3),
            "pts": _int(5),
            "wins": _int(6),
            "losses": _int(7),
            "scored": _int(8),
            "allowed": _int(9),
            "form": _clean(tds[10]) if len(tds) > 10 else "",
        })
    return results


def scrape_standings_tables(season, comp):
    """Az MKOSZ bajnoki oldal összes tabellája (pl. rájátszásnál csoportonként egy),
    üres táblák nélkül. Hálózati hibánál None."""
    url = f"https://mkosz.hu/bajnoksag/{season}/{comp}"
    req = urllib.request.Request(url, headers={"User-Agent": MKOSZ_USER_AGENT})
    try:
        html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8")
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        print(f"  ⚠ MKOSZ tabella scrape hiba: {e}")
        return None
    tables = re.findall(r'<table class="champ_tabella responsive">(.*?)</table>', html, re.DOTALL)
    return [rows for rows in (_parse_standings_table(t) for t in tables) if rows]


def scrape_standings(cfg):
    """Scrape the MKOSZ bajnoki tabella (standings) for a team's competition.

    Visszaad egy list-et dict-ekkel: {rank, name, games, wins, losses, pts,
    scored, allowed, form}. Ha még nincs meccs (0 sor), None. Több tabellás
    oldalon (rájátszás) az elsőt adja.
    """
    season = cfg.get("mkosz_season")
    comp = cfg.get("mkosz_comp")
    if not season or not comp:
        return None
    tables = scrape_standings_tables(season, comp)
    return tables[0] if tables else None


def scrape_schedule(cfg):
    """Scrape match schedule from MKOSZ website. Returns list of dicts."""
    season = cfg.get("mkosz_season")
    comp = cfg.get("mkosz_comp")
    team_id = cfg.get("mkosz_team_id")
    if not all([season, comp, team_id]):
        return None

    team_name_upper = cfg["team_name"].upper()
    matches = _scrape_schedule_one(season, comp, team_id, team_name_upper)

    # Also scrape extra competitions (e.g. playoffs)
    for extra_comp in cfg.get("mkosz_extra_comps", []):
        extra = _scrape_schedule_one(season, extra_comp, team_id, team_name_upper)
        if extra:
            # Deduplicate by date+home_team+away_team
            existing = {(m["date"], m["home_team"], m["away_team"]) for m in matches}
            for m in extra:
                key = (m["date"], m["home_team"], m["away_team"])
                if key not in existing:
                    matches.append(m)
                    existing.add(key)
            print(f"    + {len(extra)} rájátszás meccs ({extra_comp})")

    # Also scrape extra CALENDAR-ONLY comps (e.g. Hepp Kupa) — nem kerül a stat-okba
    for extra in cfg.get("mkosz_extra_cal_comps", []):
        ec = extra["comp"]
        label = extra.get("label", ec)
        cal = _scrape_schedule_one(season, ec, team_id, team_name_upper)
        if cal:
            # Kupa meccsek megjelölése
            for m in cal:
                m["comp_label"] = label
                m["is_cup"] = True
            existing = {(m["date"], m["home_team"], m["away_team"]) for m in matches}
            added = 0
            for m in cal:
                key = (m["date"], m["home_team"], m["away_team"])
                if key not in existing:
                    matches.append(m)
                    existing.add(key)
                    added += 1
            print(f"    + {added} {label} meccs ({ec})")

    return matches if matches else None


def scrape_schedule_county(cfg):
    """Scrape match schedule from megye.hunbasket.hu for county-level competitions.

    The county site has a different HTML structure than mkosz.hu:
    - Each match is in a 'Műsor' section with date, opponent, home/away, score
    - Dates are in format: '2025. Október 29. szerda, 18:45'
    - Home/Away: O=otthon (home), I=idegen (away)
    - Scores: 'GY, 60 - 48' or 'V, 52 - 63'
    """
    county = cfg.get("county")
    season = cfg.get("mkosz_season")
    comp = cfg.get("mkosz_comp")
    team_id = cfg.get("mkosz_team_id")
    if not all([county, season, comp, team_id]):
        return None

    # The county team schedule URL needs a slug — derive from team_name
    # Use ASCII-safe slugs only
    team_slug = slugify(cfg.get("team_name", ""))
    # Try common slug patterns (ASCII-safe)
    for slug in [team_slug, "kozgaz"]:
        url = f"https://megye.hunbasket.hu/{county}/csapat-musor/{season}/{comp}/{team_id}/{slug}"
        req = urllib.request.Request(url, headers={"User-Agent": MKOSZ_USER_AGENT})
        try:
            html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8")
            if "forduló" in html:
                break
        except (urllib.error.URLError, urllib.error.HTTPError, OSError):
            continue
    else:
        print(f"  ⚠ Megyei scrape hiba: nem sikerült elérni a csapat-műsor oldalt")
        return None

    team_name_upper = cfg["team_name"].upper()
    matches = []

    # Split by 'Műsor' sections — each match has its own section
    sections = re.split(r'Műsor\s*', html)[1:]

    for sec in sections:
        # Date + time: '- 2025. Október 29. szerda, 18:45'
        dm = re.search(r'-\s*(\d{4})\.\s*(\w+)\s*(\d{1,2})\.\s*\w+,?\s*(\d{1,2}:\d{2})', sec)
        if not dm:
            continue
        year = dm.group(1)
        month_hu = dm.group(2).lower()
        day = dm.group(3)
        time_str = dm.group(4)
        month = HU_MONTHS_PARSE.get(month_hu)
        if not month:
            continue
        date_str = f"{year}-{month:02d}-{int(day):02d}"

        # Opponent name from title attribute
        opp_m = re.search(r'title="\s*(.*?)\s*"', sec)
        if not opp_m:
            continue
        opponent = opp_m.group(1).strip()

        # Home/Away: O=otthon, I=idegen
        ha_m = re.search(r'<td width="30">(O|I)</td>', sec)
        is_home = (ha_m.group(1) == "O") if ha_m else True

        # Score: 'GY, 60 - 48' or 'V, 52 - 63'
        score_m = re.search(r'(?:GY|V),\s*(\d+)\s*-\s*(\d+)', sec)
        if score_m:
            home_score = int(score_m.group(1))
            away_score = int(score_m.group(2))
            played = True
        else:
            home_score = None
            away_score = None
            played = False

        # Match ID from merkozes link
        mid_m = re.search(r'/merkozes/[^/]+/[^/]+/(\d+)', sec)
        match_id = mid_m.group(1) if mid_m else None

        # Venue from 'Aréna: <b>...</b>'
        venue_m = re.search(r'Aréna:\s*<b>(.*?)</b>', sec, re.DOTALL)
        venue = venue_m.group(1).strip() if venue_m else ""

        # Build home/away team names
        if is_home:
            home_team = cfg["team_name"]
            away_team = opponent.upper()
        else:
            home_team = opponent.upper()
            away_team = cfg["team_name"]

        matches.append({
            "date": date_str,
            "time": time_str,
            "home_team": home_team,
            "away_team": away_team,
            "home_score": home_score,
            "away_score": away_score,
            "match_id": match_id,
            "venue": venue,
            "played": played,
            "is_home": is_home,
        })

    return matches if matches else None


def get_league_comparison(conn, comp_code):
    """Egy adott comp_code minden csapatának összesített meccsenkénti mutatói.

    Visszaad egy list-et dict-ekkel:
        {name, games, wins, losses, ppg, oppg, ft_pct, fg2_pg, fg3_pg,
         fg2_against_pg, fg3_against_pg, ftm_against_pg, fta_pg, fta_against_pg}
    Csak az adott comp_code lejátszott meccseit veszi figyelembe; a 0:0-s meccset
    nem (Andris forkja, 2026-12-06: a 2026/27-es FKE–Sunshine 0:0-ként áll az
    adatbázisban, az MKOSZ tabellája nem számolja lejátszottnak). A kapott 2FG/3FG
    (fg2_against_pg, fg3_against_pg), a kapott büntetőpont és -kísérlet
    (ftm_against_pg, fta_against_pg) ugyanazokból a box score-sorokból jön, az
    ellenfél oldaláról, a saját büntetőkísérlet (fta_pg) a saját soraiból; csak az app
    JSON-ja használja.
    """
    rows = conn.execute("""
        WITH match_teams AS (
            SELECT gamecode, team_a_name AS name, score_a AS pts, score_b AS opp_pts, 'A' AS side
            FROM matches WHERE comp_code = ? AND season = ? AND score_a IS NOT NULL
                AND score_a + score_b > 0
            UNION ALL
            SELECT gamecode, team_b_name, score_b, score_a, 'B'
            FROM matches WHERE comp_code = ? AND season = ? AND score_a IS NOT NULL
                AND score_a + score_b > 0
        ),
        pgs_agg AS (
            SELECT gamecode, team,
                SUM(fg2_made) AS fg2_made, SUM(fg3_made) AS fg3_made,
                SUM(ft_made) AS ft_made, SUM(ft_attempted) AS ft_att
            FROM player_game_stats GROUP BY gamecode, team
        )
        SELECT
            mt.name,
            COUNT(*) AS games,
            SUM(CASE WHEN mt.pts > mt.opp_pts THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN mt.pts < mt.opp_pts THEN 1 ELSE 0 END) AS losses,
            ROUND(1.0*SUM(mt.pts)/COUNT(*), 1) AS ppg,
            ROUND(1.0*SUM(mt.opp_pts)/COUNT(*), 1) AS oppg,
            COALESCE(SUM(pgs_agg.fg2_made), 0) AS fg2_total,
            COALESCE(SUM(pgs_agg.fg3_made), 0) AS fg3_total,
            COALESCE(SUM(pgs_agg.ft_made), 0) AS ftm_total,
            COALESCE(SUM(pgs_agg.ft_att), 0) AS fta_total,
            COALESCE(SUM(opp_agg.fg2_made), 0) AS fg2_against_total,
            COALESCE(SUM(opp_agg.fg3_made), 0) AS fg3_against_total,
            COALESCE(SUM(opp_agg.ft_made), 0) AS ftm_against_total,
            COALESCE(SUM(opp_agg.ft_att), 0) AS fta_against_total
        FROM match_teams mt
        LEFT JOIN pgs_agg ON pgs_agg.gamecode = mt.gamecode AND pgs_agg.team = mt.side
        LEFT JOIN pgs_agg AS opp_agg ON opp_agg.gamecode = mt.gamecode
            AND opp_agg.team = CASE mt.side WHEN 'A' THEN 'B' ELSE 'A' END
        WHERE mt.name IS NOT NULL AND mt.name != ''
        GROUP BY mt.name
        HAVING games >= 1
        ORDER BY mt.name
    """, (comp_code, SEASON, comp_code, SEASON)).fetchall()
    result = []
    for r in rows:
        (name, games, wins, losses, ppg, oppg, fg2_t, fg3_t, ftm_t, fta_t,
         fg2_a, fg3_a, ftm_a, fta_a) = r
        ft_pct = round(100 * ftm_t / fta_t, 1) if fta_t else 0.0
        fg2_pg = round(fg2_t / games, 1) if games else 0.0
        fg3_pg = round(fg3_t / games, 1) if games else 0.0
        ftm_pg = round(ftm_t / games, 1) if games else 0.0
        result.append({
            "name": name, "games": games,
            "wins": wins or 0, "losses": losses or 0,
            "ppg": ppg or 0.0, "oppg": oppg or 0.0,
            "ft_pct": ft_pct, "fg2_pg": fg2_pg, "fg3_pg": fg3_pg,
            "fta_total": fta_t or 0, "ftm_pg": ftm_pg,
            "fg2_against_pg": round(fg2_a / games, 1) if games else 0.0,
            "fg3_against_pg": round(fg3_a / games, 1) if games else 0.0,
            "ftm_against_pg": round(ftm_a / games, 1) if games else 0.0,
            "fta_pg": round(fta_t / games, 1) if games else 0.0,
            "fta_against_pg": round(fta_a / games, 1) if games else 0.0,
        })
    return result


def get_calendar_data_db(conn, cfg, tp):
    """Fallback: fetch match data from SQLite."""
    comps = _comp_list(cfg)
    _cph = ",".join("?" * len(comps))
    rows = conn.execute(f"""
        SELECT m.match_date, m.match_time,
               CASE WHEN m.team_a_name LIKE ? THEN 'H' ELSE 'A' END as home_away,
               CASE WHEN m.team_a_name LIKE ? THEN m.team_b_name ELSE m.team_a_name END as opponent,
               CASE WHEN m.team_a_name LIKE ? THEN m.score_a ELSE m.score_b END as our_score,
               CASE WHEN m.team_a_name LIKE ? THEN m.score_b ELSE m.score_a END as opp_score,
               m.gamecode
        FROM matches m
        WHERE m.comp_code IN ({_cph}) AND m.season = ?
          AND (m.team_a_name LIKE ? OR m.team_b_name LIKE ?)
        ORDER BY m.match_date
    """, (tp, tp, tp, tp, *comps, SEASON, tp, tp)).fetchall()
    # Convert to same dict format as scrape_schedule
    return [{
        "date": r[0], "time": r[1] or "",
        "home_team": cfg["team_name"] if r[2] == 'H' else r[3],
        "away_team": r[3] if r[2] == 'H' else cfg["team_name"],
        "home_score": r[4] if r[2] == 'H' else r[5],
        "away_score": r[5] if r[2] == 'H' else r[4],
        "match_id": r[6], "venue": "", "played": True,
        "is_home": r[2] == 'H',
    } for r in rows] if rows else None


def get_match_details(conn, cfg, tp, gamecode):
    """Lekéri egy konkrét meccs összes részletét: matches + quarter_scores + player_game_stats.

    A `tp` segítségével eldöntjük melyik csapat a Közgáz (team='A' vagy 'B').

    Returns:
        dict with keys: gamecode, match_date, match_time, venue, team_a_name,
        team_b_name, score_a, score_b, kg_side, kg_is_home, kg_won,
        kg_team_name, opp_team_name, quarters, kg_players, opp_players, opp_total
    """
    # Match info
    m_row = conn.execute("""
        SELECT match_date, match_time, venue, team_a_name, team_b_name, score_a, score_b
        FROM matches WHERE gamecode = ?
    """, (gamecode,)).fetchone()
    if not m_row:
        return None
    match_date, match_time, venue, team_a, team_b, score_a, score_b = m_row

    # Melyik csapat a Közgáz
    if team_a and re.match(tp.replace("%", ".*"), team_a, re.IGNORECASE):
        kg_side = "A"
    else:
        kg_side = "B"
    kg_is_home = (kg_side == "A")
    kg_score = score_a if kg_is_home else score_b
    opp_score = score_b if kg_is_home else score_a
    kg_won = (kg_score is not None and opp_score is not None and kg_score > opp_score)

    # Negyedenkénti bontás
    q_rows = conn.execute("""
        SELECT quarter, score_a, score_b FROM quarter_scores
        WHERE gamecode = ? AND quarter IN ('1','2','3','4')
        ORDER BY quarter
    """, (gamecode,)).fetchall()
    quarters = [(int(q[0]), q[1] or 0, q[2] or 0) for q in q_rows]

    # Eredmény alakulása (score progression) — scoring_events alapján
    progression_rows = conn.execute("""
        SELECT se.event_seq, se.quarter, se.score_a, se.score_b,
               se.team, se.points, se.shot_type, pgs.player_name, se.minute
        FROM scoring_events se
        LEFT JOIN player_game_stats pgs
            ON pgs.gamecode = se.gamecode
           AND pgs.team = se.team
           AND pgs.license_number = se.license_number
        WHERE se.gamecode = ? AND se.made = 1
        ORDER BY se.event_seq
    """, (gamecode,)).fetchall()
    progression = [
        {
            "seq": r[0], "quarter": r[1], "score_a": r[2], "score_b": r[3],
            "team": r[4], "points": r[5], "shot": r[6], "player": r[7],
            "minute": r[8],
        }
        for r in progression_rows
    ]

    # Player game stats — mindkét csapat.
    # FONTOS source ORDER: 'merged' > 'scoresheet' > 'pbp' — mert a merged-ben van
    # mezszám és helyes formátum, a PBP-ben gyakran upper+title duplikálódás.
    pgs_rows = conn.execute("""
        SELECT team, COALESCE(license_number, player_name) as lic,
               player_name, jersey_number, points,
               fg2_made, fg3_made, ft_made, ft_attempted,
               personal_fouls, is_starter,
               license_number, source
        FROM player_game_stats
        WHERE gamecode = ?
        ORDER BY
          CASE source WHEN 'merged' THEN 0 WHEN 'scoresheet' THEN 1 ELSE 2 END,
          points DESC, player_name
    """, (gamecode,)).fetchall()

    # Dedup: a MEFOB PBP forrás duplikálja a játékosokat (UPPERCASE + Title Case,
    # vagy rövid + hosszú név variánsok). A license_number a stabil azonosító — ha az
    # egyezik, ugyanaz a játékos. Ha license_number üres, esik vissza lower(name)-re.
    # Title Case nevet preferáljuk display-re.
    kg_players = []
    opp_players = []
    seen = {}  # (team, dedup_key) -> player dict
    for r in pgs_rows:
        team, lic, name, jersey, pts, fg2, fg3, ftm, fta, pf, starter, license_num, source = r
        if license_num:
            dedup_key = (team, "lic:" + str(license_num))
        else:
            dedup_key = (team, "n:" + (name or "").strip().lower())
        if dedup_key in seen:
            existing = seen[dedup_key]
            # Preferáljuk a nem-uppercase display nevet
            if name and name != name.upper() and existing["name"] == existing["name"].upper():
                existing["name"] = name
            # Ha az új sor van jersey-vel és a régiben nincs, vegyük át
            if jersey and not existing["jersey"]:
                existing["jersey"] = jersey
            continue
        p = {
            "license": lic, "license_number": license_num, "name": name, "jersey": jersey or "",
            "points": pts or 0, "fg2_made": fg2 or 0, "fg3_made": fg3 or 0,
            "ft_made": ftm or 0, "ft_att": fta or 0,
            "pf": pf or 0, "starter": bool(starter),
            "tech": 0, "unsport": 0,
        }
        seen[dedup_key] = p
        if team == kg_side:
            kg_players.append(p)
        else:
            opp_players.append(p)

    # Kiegészítés scoring_events-ből: a megyei jegyzőkönyv-parser néha kihagy
    # játékosokat a box score-ból, miközben az event-stream tartalmazza őket
    # (pl. hun_bud_rkfb_75 #5-ös jersey 7 pontja). Pótoljuk őket itt jersey alapján.
    se_aggr = conn.execute("""
        SELECT team, license_number, jersey_number,
               SUM(CASE WHEN shot_type='2FG' AND made=1 THEN 1 ELSE 0 END) AS fg2,
               SUM(CASE WHEN shot_type='3FG' AND made=1 THEN 1 ELSE 0 END) AS fg3,
               SUM(CASE WHEN shot_type='FT'  AND made=1 THEN 1 ELSE 0 END) AS ftm,
               SUM(CASE WHEN shot_type='FT'             THEN 1 ELSE 0 END) AS fta,
               SUM(CASE WHEN made=1 THEN points ELSE 0 END) AS pts
        FROM scoring_events
        WHERE gamecode = ?
        GROUP BY team, license_number, jersey_number
    """, (gamecode,)).fetchall()
    # Index: ki van már a kg/opp playersben (license vagy jersey alapján)
    def _find_player(plist, lic, jer):
        for p in plist:
            if lic and p.get("license") == lic:
                return p
            if jer and p.get("jersey") == jer:
                return p
        return None
    # Helper: a hiányzó játékos nevét megpróbáljuk lookup-olni a többi meccsen
    # ugyanannak a csapatnak ugyanannál a mezszámnál szereplő rögzített nevéből.
    def _lookup_name_by_jersey(team_a_or_b, jersey):
        if not jersey:
            return None
        team_name = team_a if team_a_or_b == "A" else team_b
        r = conn.execute("""
            SELECT pgs.player_name, COUNT(*) AS cnt
            FROM player_game_stats pgs
            JOIN matches m2 ON m2.gamecode = pgs.gamecode
            WHERE pgs.jersey_number = ?
              AND pgs.player_name IS NOT NULL
              AND pgs.gamecode != ?
              AND ((m2.team_a_name = ? AND pgs.team = 'A')
                OR (m2.team_b_name = ? AND pgs.team = 'B'))
            GROUP BY pgs.player_name
            ORDER BY cnt DESC
            LIMIT 1
        """, (jersey, gamecode, team_name, team_name)).fetchone()
        return r[0] if r else None
    for row in se_aggr:
        t, lic, jer, fg2, fg3, ftm, fta, pts = row
        plist = kg_players if t == kg_side else opp_players
        if _find_player(plist, lic, jer):
            continue  # already in box score
        # Új sor — a parser kihagyta. Megpróbáljuk a nevet más meccsekről felidézni.
        looked_up = _lookup_name_by_jersey(t, jer)
        name_disp = looked_up if looked_up else (f"#{jer}" if jer else "?")
        plist.append({
            "license": lic, "license_number": lic, "name": name_disp, "jersey": jer or "",
            "points": pts or 0, "fg2_made": fg2 or 0, "fg3_made": fg3 or 0,
            "ft_made": ftm or 0, "ft_att": fta or 0,
            "pf": 0, "starter": False,
            "tech": 0, "unsport": 0,
            "_reconstructed": True,
        })

    # Technikai (T) és sportszerűtlen (U) faultok játékosonként (jersey_number alapján)
    su_rows = conn.execute("""
        SELECT team, jersey_number,
               SUM(CASE WHEN foul_category='T' THEN 1 ELSE 0 END) as tech,
               SUM(CASE WHEN foul_category='U' THEN 1 ELSE 0 END) as unsport
        FROM personal_fouls
        WHERE gamecode = ? AND foul_category IN ('T','U')
        GROUP BY team, jersey_number
    """, (gamecode,)).fetchall()
    su_map = {(r[0], r[1]): {"tech": r[2] or 0, "unsport": r[3] or 0} for r in su_rows}
    for p in kg_players + opp_players:
        t_team = kg_side if p in kg_players else ("A" if kg_side == "B" else "B")
        key = (t_team, p["jersey"] if p["jersey"] != "" else None)
        if key in su_map:
            p["tech"] = su_map[key]["tech"]
            p["unsport"] = su_map[key]["unsport"]

    # Időkérések
    timeouts = conn.execute("""
        SELECT team, quarter, minute FROM timeouts
        WHERE gamecode = ? ORDER BY quarter, minute
    """, (gamecode,)).fetchall()

    # Csapat-szintű faultok (személyes faultokból aggregálva)
    team_fouls_by_quarter = conn.execute("""
        SELECT team, quarter, COUNT(*) as cnt FROM personal_fouls
        WHERE gamecode = ? AND foul_category NOT IN ('T','U') OR foul_category IS NULL
        GROUP BY team, quarter
    """, (gamecode,)).fetchall()

    # Player game log: full per-player fouls list (for foul timeline)
    foul_events = conn.execute("""
        SELECT team, jersey_number, quarter, minute FROM personal_fouls
        WHERE gamecode = ? AND jersey_number IS NOT NULL
        ORDER BY quarter, CAST(minute AS INTEGER)
    """, (gamecode,)).fetchall()

    # Jersey nélküli faultok — a parser ezeket nem tudta játékoshoz rendelni
    orphan_fouls_kg = conn.execute("""
        SELECT COUNT(*) FROM personal_fouls
        WHERE gamecode = ? AND team = ? AND jersey_number IS NULL
    """, (gamecode, kg_side)).fetchone()[0]

    # Ellenfél összesítő
    opp_total = {
        "points": opp_score or 0,
        "fg2_made": sum(p["fg2_made"] for p in opp_players),
        "fg3_made": sum(p["fg3_made"] for p in opp_players),
        "ft_made": sum(p["ft_made"] for p in opp_players),
        "ft_att": sum(p["ft_att"] for p in opp_players),
        "top_scorer": None,
    }
    if opp_players:
        ts = max(opp_players, key=lambda p: p["points"])
        if ts["points"] > 0:
            opp_total["top_scorer"] = {"name": ts["name"], "points": ts["points"]}

    return {
        "gamecode": gamecode,
        "match_date": match_date,
        "match_time": match_time,
        "venue": venue or "",
        "team_a_name": team_a,
        "team_b_name": team_b,
        "score_a": score_a,
        "score_b": score_b,
        "kg_side": kg_side,
        "kg_is_home": kg_is_home,
        "kg_won": kg_won,
        "kg_team_name": team_a if kg_is_home else team_b,
        "opp_team_name": team_b if kg_is_home else team_a,
        "kg_score": kg_score,
        "opp_score": opp_score,
        "quarters": quarters,
        "progression": progression,
        "kg_players": kg_players,
        "opp_players": opp_players,
        "opp_total": opp_total,
        "timeouts": [{"team": t, "quarter": q, "minute": m} for t, q, m in timeouts],
        "team_fouls": [{"team": t, "quarter": q, "count": c} for t, q, c in team_fouls_by_quarter],
        "foul_events": [{"team": t, "jersey": j, "quarter": q, "minute": m} for t, j, q, m in foul_events],
        "orphan_fouls_kg": orphan_fouls_kg,
    }


def _stats_to_js(d):
    """Convert a stats dict to a JSON-serializable dict for client-side rendering."""
    games = d["games"] or 0
    # Game log
    game_log = []
    for g in d["game_log"]:
        gamecode, date, hv, opp, kg, op = g
        if kg is None or op is None:
            continue  # ld. fent: eredmény nélkül nincs GY/V
        game_log.append({
            "gamecode": gamecode,
            "date": date[5:].replace("-", "."), "hv": hv,
            "opp": shorten_opponent(opp),
            "kg": kg, "op": op,
            "res": "W" if kg > op else "L"
        })
    # Quarters
    q_kg = [q[1] or 0 for q in d["quarters"]] if d["quarters"] else [0,0,0,0]
    q_op = [q[2] or 0 for q in d["quarters"]] if d["quarters"] else [0,0,0,0]
    q_won = [q[3] or 0 for q in d["quarters"]] if d["quarters"] else [0,0,0,0]
    q_lost = [q[4] or 0 for q in d["quarters"]] if d["quarters"] else [0,0,0,0]
    # Scenarios
    sc = {s[0]: [s[1] or 0, s[2] or 0] for s in d["scenarios"]}
    # Shooting
    fg3 = d["fg3"] or 0; fg2 = d["fg2"] or 0; ftm = d["ftm"] or 0; fta = d["fta"] or 0
    pts3 = fg3 * 3; pts2 = fg2 * 2; tot = pts3 + pts2 + ftm
    # Runs
    def run_list(runs):
        return [{"date": r[0][5:].replace("-","."), "opp": shorten_opponent(r[1]),
                 "sq": r[2], "eq": r[3], "pts": r[4], "bsk": r[5]} for r in runs]
    # Fun facts
    facts = []
    if q_kg and len(q_kg) == 4:
        best_q = max(range(4), key=lambda i: q_kg[i])
        worst_q = min(range(4), key=lambda i: q_kg[i])
        facts.append(f'Legerősebb negyed: <b>Q{best_q+1}</b> ({q_kg[best_q]} pont/meccs)')
        facts.append(f'Leggyengébb negyed: <b>Q{worst_q+1}</b> ({q_kg[worst_q]} pont/meccs)')
    if d["runs_for"]:
        facts.append(f'Leghosszabb saját run: <b>{d["runs_for"][0][4]}-0</b> ({d["runs_for"][0][1][:15]} ellen)')
    if d["runs_against"]:
        facts.append(f'Leghosszabb kapott run: <b>{d["runs_against"][0][4]}-0</b> ({d["runs_against"][0][1][:15]} ellen)')
    ht_lead = sc.get("HT_LEAD", [0, 0])
    ht_trail = sc.get("HT_TRAIL", [0, 0])
    if ht_lead[0] > 0:
        facts.append(f'Félidőben vezetve: <b>{ht_lead[1]}/{ht_lead[0]} győzelem</b> ({round(100*ht_lead[1]/ht_lead[0])}%)')
    if ht_trail[0] > 0:
        facts.append(f'Félidős hátrányból: <b>{ht_trail[1]} fordítás {ht_trail[0]}-ból</b>')
    home_w = d["home_w"] or 0; home_g = d["home_g"] or 0
    away_w = d["away_w"] or 0; away_g = d["away_g"] or 0
    facts.append(f'Hazai mérleg: <b>{home_w}-{home_g-home_w}</b> | Vendég: <b>{away_w}-{away_g-away_w}</b>')
    facts.append(f'<b>{d["players_used"]}</b> játékos fordult meg a keretben')
    ft_pct = round(100 * ftm / fta) if fta > 0 else 0
    facts.append(f'FT%: <b>{ft_pct}%</b> ({ftm}/{fta})')
    ts = d["top_scorers"]
    scored = d["scored"] or 0
    if len(ts) >= 2 and scored > 0:
        top2_pts = ts[0][1] + ts[1][1]
        facts.append(f'Top 2 pontszerző ({ts[0][0].title()}, {ts[1][0].title()}) a csapat pontjainak <b>{round(100*top2_pts/scored)}%</b>-át adja')
    if d["closest"]:
        c = d["closest"][0]
        facts.append(f'Legszorosabb meccs: <b>{c[2]}-{c[3]}</b> ({shorten_opponent(c[1])}, {c[0][5:].replace("-",".")})')

    ppg = d["ppg"] or 0; opp_ppg = d["opp_ppg"] or 0
    return {
        "games": games, "wins": d["wins"] or 0, "losses": d["losses"] or 0,
        "scored": scored, "allowed": d["allowed"] or 0,
        "ppg": ppg, "opp_ppg": opp_ppg,
        "diff": round(ppg - opp_ppg, 1),
        "best_score": d["best_score"] or 0, "most_allowed": d["most_allowed"] or 0,
        "players_used": d["players_used"] or 0,
        "game_log": game_log,
        "trend_labels": [g["date"] for g in game_log],
        "trend_kg": [g["kg"] for g in game_log],
        "trend_op": [g["op"] for g in game_log],
        "trend_res": [g["res"] for g in game_log],
        "q_kg": q_kg, "q_op": q_op, "q_won": q_won, "q_lost": q_lost,
        "sc": sc,
        "pts3": pts3, "pts2": pts2, "pts_ft": ftm, "ftm": ftm, "fta": fta,
        "pct3": round(100 * pts3 / tot) if tot else 0,
        "pct2": round(100 * pts2 / tot) if tot else 0,
        "pct_ft": round(100 * ftm / tot) if tot else 0,
        "runs_for": run_list(d["runs_for"]),
        "runs_against": run_list(d["runs_against"]),
        "facts": facts,
        "home_w": home_w, "home_g": home_g, "away_w": away_w, "away_g": away_g,
    }


# A csoport-összehasonlítás mutatói: (kulcs, cím, rendezőkulcs, másodlagos kulcs,
# növekvő-e, formázás). A csoport.html és az app JSON-ja (export_stats.py) is ebből
# rangsorol, hogy ne legyen kétféle logika.
LEAGUE_METRICS = [
    ("wl", "Győzelem-vereség", lambda d: d["wins"], lambda d: -d["losses"], False,
     lambda d: f'{d["wins"]}-{d["losses"]}'),
    ("ppg", "PPG (dobott)", lambda d: d["ppg"], None, False, lambda d: f'{d["ppg"]:.1f}'),
    ("oppg", "OPPG (kapott)", lambda d: d["oppg"], None, True, lambda d: f'{d["oppg"]:.1f}'),
    ("ft_pct", "Büntető%", lambda d: d["ft_pct"], None, False, lambda d: f'{d["ft_pct"]:.1f}%'),
    ("fg2_pg", "2FG / meccs", lambda d: d["fg2_pg"], None, False, lambda d: f'{d["fg2_pg"]:.1f}'),
    ("fg3_pg", "3FG / meccs", lambda d: d["fg3_pg"], None, False, lambda d: f'{d["fg3_pg"]:.1f}'),
    ("fta_total", "Dobott büntető / idény", lambda d: d["fta_total"], None, False,
     lambda d: f'{d["fta_total"]}'),
    ("ftm_pg", "Büntető pont / meccs", lambda d: d["ftm_pg"], None, False, lambda d: f'{d["ftm_pg"]:.1f}'),
]


def league_is_kg(name, team_short, team_key):
    """Csapatnév-egyezés: a saját csapatunk-e az adott sor (csoport-összehasonlítás)."""
    return team_short.upper() in (name or "").upper() or \
           "KÖZGÁZ" in (name or "").upper() and team_key in ("kozgaz-a", "kozgaz-b") and \
           (("DSK/A" in name and team_key == "kozgaz-a") or ("DSK/B" in name and team_key == "kozgaz-b"))


def rank_league(data, metric):
    """Egy mutató rangsora: a get_league_comparison sorai a LEAGUE_METRICS szerint rendezve."""
    _key, _title, sort_key, secondary_key, ascending, _fmt = metric
    return sorted(
        data,
        key=lambda d: (sort_key(d), (secondary_key(d) if secondary_key else 0)),
        reverse=not ascending,
    )


def generate_league_comparison_page(cfg, alap_data, play_data, team_key=None):
    """Csoport-összehasonlító oldal: 2x6 mini-tábla (alapszakasz + rájátszás).

    Megjeleníti a 6 jegyzőkönyv-alapú mutatót (W-L, PPG, OPPG, FT%, 2FG/G, 3FG/G)
    minden csapatra az adott comp_code-okban. A Közgáz csapat sora minden
    rangsorban kiemelve.
    """
    team_short = cfg["team_short"]
    team_name = cfg["team_name"]
    group_name = cfg["group_name"]

    def _is_kg(name):
        return league_is_kg(name, team_short, team_key)

    def _mini_table(metric, data):
        """Egy mini-táblázat: rang, csapatnév, érték; rendezve a mutató szerint."""
        title, fmt_val = metric[1], metric[5]
        rows_html = ""
        for i, t in enumerate(rank_league(data, metric), 1):
            name = calendar_short_name(t["name"])
            is_kg = _is_kg(t["name"])
            row_class = "lg-row lg-kg" if is_kg else "lg-row"
            rows_html += (
                f'<tr class="{row_class}">'
                f'<td class="lg-rank">{i}.</td>'
                f'<td class="lg-name">{name}</td>'
                f'<td class="lg-val">{fmt_val(t)}</td>'
                f'</tr>'
            )
        return f'''<div class="card lg-card">
          <h3>{title}</h3>
          <table class="lg-tbl"><tbody>{rows_html}</tbody></table>
        </div>'''

    def _section_grid(data):
        """6 mini-tábla 2x3 grid-ben az adott data list-re."""
        if not data:
            return '<div class="empty-state">Nincs adat ehhez a csoporthoz.</div>'
        tables = [_mini_table(metric, data) for metric in LEAGUE_METRICS]
        return '<div class="lg-grid">' + "".join(tables) + '</div>'

    alap_label = group_name  # pl. "NB2 Közép B" Közgáz A-hoz
    alap_section = ""
    if alap_data:
        alap_section = f'''<div class="lg-section">
          <h2>Alapszakasz — {alap_label}</h2>
          <div class="lg-section-note">{len(alap_data)} csapat · meccsenkénti átlagok az alapszakasz meccsek alapján</div>
          {_section_grid(alap_data)}
        </div>'''

    play_section = ""
    if play_data:
        play_section = f'''<div class="lg-section">
          <h2>Rájátszás — NB2 Rájátszás (alsóház)</h2>
          <div class="lg-section-note">{len(play_data)} csapat · csak a rájátszás meccsek alapján</div>
          {_section_grid(play_data)}
        </div>'''

    return f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<link rel="apple-touch-icon" href="/kozgaz_logo.png">
<title>{team_name} — Csoport összehasonlítás</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg:#0a0b0e; --card:#151518; --card-hover:#1a1b20; --border:rgba(255,255,255,0.08);
    --accent:#C41E3A; --accent2:#00cec9; --text:#e8e8f0; --text-dim:#8b8da0;
    --green:#00b894; --red:#e17055;
  }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{ font-family:'Inter',-apple-system,sans-serif; background:var(--bg); color:var(--text); min-height:100vh; padding:24px; }}
  .container {{ max-width:1200px; margin:0 auto; }}
  .back-link {{
    display:inline-block; color:var(--text-dim); text-decoration:none;
    font-size:0.82rem; font-weight:600; margin-bottom:16px; opacity:0.7;
    transition:color 0.2s, opacity 0.2s;
  }}
  .back-link:hover {{ color:var(--accent); opacity:1; }}
  .hero {{
    background:linear-gradient(135deg,#151518 0%,#2a1218 100%);
    border:1px solid var(--border); border-radius:20px; padding:28px;
    margin-bottom:24px; text-align:center;
  }}
  .hero h1 {{ font-size:1.8rem; font-weight:900; margin-bottom:8px; }}
  .hero .sub {{ color:var(--text-dim); font-size:0.95rem; }}
  .lg-section {{ margin-bottom:32px; }}
  .lg-section h2 {{
    font-size:1.1rem; font-weight:800; margin-bottom:4px;
    text-transform:uppercase; letter-spacing:1px;
    color:var(--accent);
  }}
  .lg-section-note {{
    font-size:0.78rem; color:var(--text-dim); margin-bottom:14px; font-style:italic;
  }}
  .lg-grid {{
    display:grid; grid-template-columns:1fr 1fr 1fr; gap:14px;
  }}
  @media (max-width:900px) {{ .lg-grid {{ grid-template-columns:1fr 1fr; }} }}
  @media (max-width:600px) {{ .lg-grid {{ grid-template-columns:1fr; }} }}
  .card {{
    background:var(--card); border-radius:14px; padding:16px 18px;
    border:1px solid var(--border);
  }}
  .lg-card h3 {{
    font-size:0.72rem; text-transform:uppercase; letter-spacing:1.1px;
    color:var(--text-dim); margin-bottom:10px; font-weight:600;
  }}
  .lg-tbl {{ width:100%; border-collapse:collapse; font-size:0.82rem; }}
  .lg-row {{ transition:background 0.15s; }}
  .lg-row td {{ padding:5px 6px; border-bottom:1px solid rgba(255,255,255,0.04); }}
  .lg-row:last-child td {{ border-bottom:none; }}
  .lg-rank {{ color:var(--text-dim); width:24px; font-weight:600; font-size:0.75rem; }}
  .lg-name {{ color:var(--text); }}
  .lg-val {{ text-align:right; font-weight:700; color:var(--text); font-variant-numeric:tabular-nums; }}
  .lg-kg {{ background:rgba(196,30,58,0.18); }}
  .lg-kg td {{ color:#fff; }}
  .lg-kg .lg-rank {{ color:#fff; }}
  .lg-kg .lg-name {{ font-weight:700; }}
  .empty-state {{ color:var(--text-dim); font-style:italic; padding:20px; text-align:center; }}
  {NAV_CSS}
</style>
</head>
<body>
<div class="container">
{_nav_html(active_key=team_key, depth=1)}
<a href="csapat.html" class="back-link">&larr; Csapat dashboard</a>

<div class="hero">
  <h1>{team_name} — Csoport összehasonlítás</h1>
  <div class="sub">{group_name} &nbsp;|&nbsp; 2025/26 szezon &nbsp;|&nbsp; A pirossal kiemelt sor a saját csapat</div>
</div>

{alap_section}
{play_section}

</div>
</body>
</html>"""


def generate_team_dashboard(stats_all, cfg, team_key=None, att_data=None,
                            stats_home=None, stats_away=None, match_urls=None,
                            stats_alap=None, stats_play=None):
    """Generate team-level dashboard HTML with Home/Away/All toggle.
    Optionally Alapszakasz/Rájátszás toggle if stats_alap and stats_play given.

    match_urls: dict mapping gamecode -> relative match-page URL.
    When set, game log rows for those gamecodes become clickable.
    """
    d = stats_all
    games = d["games"]
    team_name = cfg["team_name"]
    group_name = cfg["group_name"]
    team_short = cfg["team_short"]

    # Prepare JSON data for all three views
    js_all = _stats_to_js(stats_all)
    js_home = _stats_to_js(stats_home) if stats_home else js_all
    js_away = _stats_to_js(stats_away) if stats_away else js_all
    js_alap = _stats_to_js(stats_alap) if stats_alap else None
    js_play = _stats_to_js(stats_play) if stats_play else None
    has_phase = js_alap is not None and js_play is not None
    NL = "\n"  # f-string-ben backslash nem megengedett
    _phase_stats_block = (
        f",{NL}  alap: {json.dumps(js_alap, ensure_ascii=False)},"
        f"{NL}  play: {json.dumps(js_play, ensure_ascii=False)}"
        if has_phase else ""
    )
    _phase_buttons = (
        '<span class="view-sep"></span>'
        '<button class="view-btn" onclick="switchView(\'alap\')">Alapszakasz</button>'
        '<button class="view-btn" onclick="switchView(\'play\')">Rájátszás</button>'
        if has_phase else ""
    )
    js_gamelog = js_all["game_log"]

    # Attendance chart data (Közgáz B only)
    _att_section = ""
    if att_data:
        att_items = []  # (label, attended, total, pct, is_coach)
        for name, ratio in att_data.items():
            parts = ratio.split("/")
            if len(parts) == 2:
                try:
                    attended, total = int(parts[0]), int(parts[1])
                    pct = round(100 * attended / total) if total > 0 else 0
                    is_coach = (name == ATTENDANCE_COACH)
                    # Use last name (first word of DB name, skip "DR." prefix); disambiguate duplicates
                    words = name.split()
                    last_idx = 1 if words[0].upper().rstrip(".") == "DR" and len(words) > 2 else 0
                    last = words[last_idx].title()
                    def _get_last(n):
                        w = n.split()
                        li = 1 if w[0].upper().rstrip(".") == "DR" and len(w) > 2 else 0
                        return w[li].title()
                    last_names = [_get_last(n) for n in att_data.keys() if " " in n]
                    if last_names.count(last) > 1:
                        last = f"{last} {words[-1][0].upper()}."
                    if is_coach:
                        last = f"{last} (edző)"
                    att_items.append((last, attended, total, pct, is_coach))
                except ValueError:
                    pass
        # Sort: players first (by pct desc), coach at bottom
        att_items.sort(key=lambda x: (x[4], -x[3]))
        att_labels = json.dumps([a[0] for a in att_items], ensure_ascii=False)
        att_values = json.dumps([a[3] for a in att_items])
        att_ratios = json.dumps([f"{a[1]}/{a[2]}" for a in att_items])
        def _att_color(item):
            if item[4]:  # coach
                return "rgba(253,203,110,0.7)"
            return "rgba(0,184,148,0.7)" if item[3] >= 80 else "rgba(225,112,85,0.7)"
        def _att_border(item):
            if item[4]:
                return "#fdcb6e"
            return "#00b894" if item[3] >= 80 else "#e17055"
        att_colors = json.dumps([_att_color(a) for a in att_items])
        att_borders = json.dumps([_att_border(a) for a in att_items])
        att_bar_h = max(len(att_items) * 28 + 40, 200)
        _att_section = f"""<div class="card mb20">
    <h3>Edzéslátogatás</h3>
    <div class="chart-wrap" style="height:{att_bar_h}px;"><canvas id="attChart"></canvas></div>
  </div>"""
        _att_chart_js = f"""
const attThresholdPlugin = {{
  id:'attThreshold',
  afterDraw(chart) {{
    const {{ ctx, chartArea:{{ top, bottom }}, scales:{{ x }} }} = chart;
    const xPos = x.getPixelForValue(80);
    ctx.save();
    ctx.strokeStyle='rgba(255,255,255,0.4)';
    ctx.lineWidth=2;
    ctx.setLineDash([6,4]);
    ctx.beginPath();
    ctx.moveTo(xPos, top);
    ctx.lineTo(xPos, bottom);
    ctx.stroke();
    ctx.fillStyle='rgba(255,255,255,0.5)';
    ctx.font="11px Inter,sans-serif";
    ctx.fillText('80%', xPos+4, top+12);
    ctx.restore();
  }}
}};
const attCtx = document.getElementById('attChart').getContext('2d');
new Chart(attCtx, {{
  type:'bar',
  plugins:[attThresholdPlugin],
  data: {{
    labels:{att_labels},
    datasets:[{{
      data:{att_values},
      backgroundColor:{att_colors},
      borderColor:{att_borders},
      borderWidth:2, borderRadius:4, borderSkipped:false,
    }}]
  }},
  options: {{
    indexAxis:'y', responsive:true, maintainAspectRatio:false,
    plugins: {{
      legend:{{ display:false }},
      tooltip:{{ callbacks:{{ label: function(ctx) {{
        const ratios = {att_ratios};
        return ratios[ctx.dataIndex] + ' (' + ctx.parsed.x + '%)';
      }} }} }},
    }},
    scales: {{
      x:{{ min:0, max:100, grid:{{ color:'rgba(255,255,255,0.04)' }},
        ticks:{{ callback:v=>v+'%' }} }},
      y:{{ grid:{{ display:false }}, ticks:{{ font:{{ size:11 }} }} }}
    }}
  }}
}});"""
    else:
        _att_chart_js = ""

    # (Chart data is embedded in STATS JSON, rendered via JS)

    html = f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<link rel="apple-touch-icon" href="/kozgaz_logo.png">
<title>{team_short} — Csapat Dashboard 2025/26</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&display=swap');
  :root {{
    --bg:#0a0b0e; --card:#151518; --card-hover:#1e1e24;
    --accent:#C41E3A; --accent2:#00cec9; --accent3:#ff6b6b; --accent4:#fdcb6e;
    --text:#e8e8f0; --text-dim:#8b8da0; --green:#00b894; --red:#e17055;
    --border:rgba(255,255,255,0.06);
  }}
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  body {{ font-family:'Inter',-apple-system,sans-serif; background:var(--bg); color:var(--text); min-height:100vh; padding:24px; }}
  .dashboard {{ max-width:1200px; margin:0 auto; }}
  .header {{
    display:flex; align-items:center; gap:28px; padding:32px;
    background:linear-gradient(135deg,#151518 0%,#2a1218 50%,#1a1518 100%);
    border-radius:20px; margin-bottom:20px; border:1px solid var(--border);
    position:relative; overflow:hidden;
  }}
  .header::after {{
    content:''; position:absolute; top:-60%; right:-10%;
    width:500px; height:500px;
    background:radial-gradient(circle,rgba(196,30,58,0.12),transparent 70%);
    pointer-events:none;
  }}
  .header-info {{ z-index:1; }}
  .header-info h1 {{
    font-size:2.2rem; font-weight:900; letter-spacing:-0.5px;
    background:linear-gradient(135deg,#fff 20%,var(--accent) 80%);
    -webkit-background-clip:text; -webkit-text-fill-color:transparent;
  }}
  .header-info .subtitle {{ font-size:0.95rem; color:var(--text-dim); margin-top:4px; }}
  .header-info .subtitle span {{ color:var(--accent2); font-weight:600; }}
  .header-stats {{ display:flex; gap:16px; margin-left:auto; z-index:1; flex-wrap:wrap; }}
  .header-stat {{
    text-align:center; padding:12px 18px; background:rgba(255,255,255,0.04);
    border-radius:14px; border:1px solid var(--border); min-width:75px;
  }}
  .header-stat .val {{ font-size:1.5rem; font-weight:800; color:#fff; }}
  .header-stat .label {{ font-size:0.65rem; color:var(--text-dim); text-transform:uppercase; letter-spacing:1px; margin-top:2px; }}
  .grid {{ display:grid; gap:20px; }}
  .grid-2 {{ grid-template-columns:1fr 1fr; }}
  .grid-3 {{ grid-template-columns:1fr 1fr 1fr; }}
  .grid-4 {{ grid-template-columns:1fr 1fr 1fr 1fr; }}
  .grid-5 {{ grid-template-columns:1fr 1fr 1fr 1fr 1fr; }}
  .grid-6 {{ grid-template-columns:1fr 1fr 1fr 1fr 1fr 1fr; }}
  @media (max-width:900px) {{ .grid-6 {{ grid-template-columns:1fr 1fr 1fr; }} }}
  .league-link-card {{
    display:flex; align-items:center; gap:14px;
    background:linear-gradient(135deg,#1a1518 0%,#251018 100%);
    border-radius:14px; padding:14px 20px; margin-bottom:14px;
    border:1px solid rgba(196,30,58,0.25); text-decoration:none; color:var(--text);
    transition:all 0.2s; cursor:pointer;
  }}
  .league-link-card:hover {{
    border-color:var(--accent); transform:translateY(-1px);
    box-shadow:0 6px 18px rgba(196,30,58,0.15);
  }}
  .league-link-card .ll-icon {{ font-size:1.5rem; min-width:32px; text-align:center; }}
  .league-link-card .ll-title {{ font-weight:700; font-size:0.95rem; }}
  .league-link-card .ll-desc {{ font-size:0.74rem; color:var(--text-dim); margin-top:2px; }}
  .league-link-card .ll-arrow {{
    margin-left:auto; font-size:1.2rem; color:var(--accent); opacity:0.6;
    transition:opacity 0.2s, transform 0.2s;
  }}
  .league-link-card:hover .ll-arrow {{ opacity:1; transform:translateX(3px); }}
  .card {{
    background:var(--card); border-radius:16px; padding:24px;
    border:1px solid var(--border); transition:background 0.2s;
  }}
  .card:hover {{ background:var(--card-hover); }}
  .card h3 {{ font-size:0.8rem; text-transform:uppercase; letter-spacing:1.2px; color:var(--text-dim); margin-bottom:16px; font-weight:600; }}
  .mini-stat {{ text-align:center; }}
  .mini-stat .big {{ font-size:1.8rem; font-weight:800; }}
  .mini-stat .desc {{ font-size:0.72rem; color:var(--text-dim); margin-top:4px; }}
  .chart-wrap {{ position:relative; width:100%; }}
  .chart-wrap.h250 {{ height:250px; }}
  .chart-wrap.h280 {{ height:280px; }}
  .game-log-wrap {{ overflow-x:auto; -webkit-overflow-scrolling:touch; }}
  .game-log {{ width:100%; border-collapse:collapse; font-size:0.82rem; }}
  .game-log th {{ text-align:left; font-size:0.7rem; text-transform:uppercase; letter-spacing:0.8px; color:var(--text-dim); padding:8px 10px; border-bottom:1px solid var(--border); font-weight:600; white-space:nowrap; }}
  .game-log td {{ padding:8px 10px; border-bottom:1px solid var(--border); white-space:nowrap; }}
  .game-log tr:last-child td {{ border-bottom:none; }}
  .game-log tr:hover {{ background:rgba(196,30,58,0.06); }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:6px; font-size:0.7rem; font-weight:700; }}
  .badge.w {{ background:rgba(0,184,148,0.15); color:var(--green); }}
  .badge.l {{ background:rgba(225,112,85,0.15); color:var(--red); }}
  .badge.h {{ background:rgba(143,168,200,0.15); color:#8fa8c8; }}
  .badge.v {{ background:rgba(253,203,110,0.15); color:var(--accent4); }}
  .m-hv {{ font-size:0.75rem; font-weight:700; color:var(--text); }}
  .run-tbl {{ width:100%; border-collapse:collapse; font-size:0.82rem; }}
  .run-tbl th {{ text-align:left; font-size:0.7rem; text-transform:uppercase; color:var(--text-dim); padding:6px 8px; border-bottom:1px solid var(--border); }}
  .run-tbl td {{ padding:6px 8px; border-bottom:1px solid var(--border); }}
  .run-tbl tr:last-child td {{ border-bottom:none; }}
  .fact-item {{
    padding:10px 14px; margin-bottom:8px;
    background:rgba(255,255,255,0.02); border-radius:10px;
    border-left:3px solid var(--accent); font-size:0.85rem;
    color:var(--text-dim); line-height:1.5;
  }}
  .fact-item b {{ color:#fff; }}
  .scenario-tbl {{ width:100%; border-collapse:collapse; font-size:0.82rem; }}
  .scenario-tbl td {{ padding:8px 10px; border-bottom:1px solid var(--border); }}
  .scenario-tbl tr:last-child td {{ border-bottom:none; }}
  .view-toggle {{
    display:flex; gap:4px; justify-content:center; margin-bottom:20px;
    background:var(--card); border-radius:12px; padding:4px; border:1px solid var(--border);
    width:fit-content; margin-left:auto; margin-right:auto;
  }}
  .view-btn {{
    padding:8px 20px; border-radius:10px; border:none; cursor:pointer;
    font-family:'Inter',sans-serif; font-size:0.8rem; font-weight:600;
    color:var(--text-dim); background:transparent; transition:all 0.2s;
    letter-spacing:0.5px;
  }}
  .view-btn:hover {{ color:var(--text); background:rgba(255,255,255,0.05); }}
  .view-btn.active {{ background:var(--accent); color:#fff; }}
  .view-sep {{
    display:inline-block; width:1px; align-self:stretch;
    background:var(--border); margin:4px 6px;
  }}
  @media (max-width:600px) {{
    .view-toggle {{ flex-wrap:wrap; max-width:100%; }}
    .view-btn {{ padding:6px 12px; font-size:0.72rem; }}
  }}
  {NAV_CSS}
  .mb20 {{ margin-bottom:20px; }}
  @media (max-width:900px) {{
    .grid-2,.grid-3,.grid-4,.grid-5,.grid-6 {{ grid-template-columns:1fr; }}
    .header {{ flex-direction:column; text-align:center; }}
    .header-stats {{ margin-left:0; justify-content:center; }}
  }}
  @media (max-width:600px) {{
    body {{ padding:10px; }}
    .game-log {{ font-size:0.72rem; }}
    .game-log th {{ padding:6px 6px; font-size:0.62rem; letter-spacing:0.3px; }}
    .game-log td {{ padding:6px 6px; }}
    .run-tbl {{ font-size:0.72rem; }}
    .run-tbl th {{ padding:4px 5px; }}
    .run-tbl td {{ padding:4px 5px; }}
    .scenario-tbl {{ font-size:0.72rem; }}
    .scenario-tbl td {{ padding:6px 6px; }}
  }}
</style>
</head>
<body>
<div class="dashboard">
  {_nav_html(active_key=team_key, depth=1)}
  <a href="index.html" class="back-link">&larr; Csapat áttekintő</a>
  <div class="header">
    <div class="header-info">
      <h1>{team_name}</h1>
      <div class="subtitle">
        <span>CSAPAT STATISZTIKÁK</span> &nbsp;|&nbsp; {group_name} &nbsp;|&nbsp; 2025/26 szezon
      </div>
    </div>
    <div class="header-stats" id="headerStats">
      <div class="header-stat"><div class="val" id="hWins" style="color:var(--green)">{d["wins"]}</div><div class="label">Győzelem</div></div>
      <div class="header-stat"><div class="val" id="hLosses" style="color:var(--red)">{d["losses"]}</div><div class="label">Vereség</div></div>
      <div class="header-stat"><div class="val" id="hPpg" style="color:var(--accent2)">{d["ppg"]}</div><div class="label">Dobott/m</div></div>
      <div class="header-stat"><div class="val" id="hOppPpg" style="color:var(--red)">{d["opp_ppg"]}</div><div class="label">Kapott/m</div></div>
      <div class="header-stat"><div class="val" id="hDiff" style="color:var(--{"green" if d["ppg"] >= d["opp_ppg"] else "red"})">{round(d["ppg"]-d["opp_ppg"],1)}</div><div class="label">Kül./m</div></div>
    </div>
  </div>

  {('''<a href="csoport.html" class="league-link-card">
    <div class="ll-icon">📈</div>
    <div class="ll-body"><div class="ll-title">Csoport összehasonlítás</div>
    <div class="ll-desc">A liga csapatai meccsenkénti mutatók szerint</div></div>
    <div class="ll-arrow">→</div>
  </a>''') if cfg.get("mkosz_extra_comps") else ''}

  <div class="view-toggle">
    <button class="view-btn active" onclick="switchView('all')">Összes</button>
    <button class="view-btn" onclick="switchView('home')">Hazai</button>
    <button class="view-btn" onclick="switchView('away')">Vendég</button>
    {_phase_buttons}
  </div>

  <div class="grid grid-6 mb20">
    <div class="card mini-stat"><div class="big" id="mScored" style="color:var(--accent2)">{d["scored"]}</div><div class="desc">Összes dobott</div></div>
    <div class="card mini-stat"><div class="big" id="mAllowed" style="color:var(--red)">{d["allowed"]}</div><div class="desc">Összes kapott</div></div>
    <div class="card mini-stat"><div class="big" id="mBest" style="color:var(--green)">{d["best_score"]}</div><div class="desc">Legtöbb dobott</div></div>
    <div class="card mini-stat"><div class="big" id="mWorst" style="color:var(--red)">{d["most_allowed"]}</div><div class="desc">Legtöbb kapott</div></div>
    <div class="card mini-stat"><div class="big" id="mFtPct" style="color:var(--text-dim)">{round(100*(d["ftm"] or 0)/(d["fta"] or 1)) if (d["fta"] or 0) > 0 else 0}%</div><div class="desc" id="mFtDesc">Büntető ({d["ftm"] or 0}/{d["fta"] or 0})</div></div>
    <div class="card mini-stat"><div class="big" id="mPlayers" style="color:var(--accent2)">{d["players_used"]}</div><div class="desc">Játékos a keretben</div></div>
  </div>

  <div class="grid grid-2 mb20">
    <div class="card">
      <h3>Dobott vs Kapott pontok meccsenként</h3>
      <div class="chart-wrap h280"><canvas id="trendChart"></canvas></div>
    </div>
    <div class="card">
      <h3>Negyedenkénti átlagok</h3>
      <div class="chart-wrap h280"><canvas id="quarterChart"></canvas></div>
    </div>
  </div>

  <div class="grid grid-2 mb20">
    <div class="card">
      <h3>Pontmegoszlás (dobástípus)</h3>
      <div class="chart-wrap" style="height:200px;"><canvas id="shotPie"></canvas></div>
    </div>
    <div class="card">
      <h3>Forgatókönyvek — ha félidőben...</h3>
      <div class="game-log-wrap"><table class="scenario-tbl" id="scenarioTbl"><tbody id="scenarioBody"></tbody></table></div>
    </div>
  </div>

  <div class="grid grid-2 mb20">
    <div class="card">
      <h3>Top 5 saját scoring run</h3>
      <div class="game-log-wrap"><table class="run-tbl">
        <thead><tr><th>Dátum</th><th>Ellenfél</th><th>Run</th><th>Negyed</th><th>Kosár</th></tr></thead>
        <tbody id="runsForBody"></tbody>
      </table></div>
    </div>
    <div class="card">
      <h3>Top 5 kapott scoring run</h3>
      <div class="game-log-wrap"><table class="run-tbl">
        <thead><tr><th>Dátum</th><th>Ellenfél</th><th>Run</th><th>Negyed</th><th>Kosár</th></tr></thead>
        <tbody id="runsAgnBody"></tbody>
      </table></div>
    </div>
  </div>

  {_att_section}

  <div class="card mb20">
    <h3>Meccsek</h3>
    <div class="game-log-wrap">
    <table class="game-log">
      <thead><tr><th>Dátum</th><th></th><th>Ellenfél</th><th>Eredmény</th><th></th><th>Különbség</th></tr></thead>
      <tbody id="gameLogBody"></tbody>
    </table>
    </div>
  </div>

  <div class="card mb20">
    <h3>Érdekességek &amp; Fun Facts</h3>
    <div id="factsBody"></div>
  </div>
</div>

<script>
Chart.defaults.color='#8b8da0';
Chart.defaults.borderColor='rgba(255,255,255,0.06)';
Chart.defaults.font.family="'Inter',sans-serif";

const STATS = {{
  all: {json.dumps(js_all, ensure_ascii=False)},
  home: {json.dumps(js_home, ensure_ascii=False)},
  away: {json.dumps(js_away, ensure_ascii=False)}{_phase_stats_block}
}};
const MATCH_URLS = {json.dumps(match_urls or {}, ensure_ascii=False)};

let trendChart, quarterChart, shotChart;
let currentView = 'all';

function renderGameLog(s) {{
  const tbody = document.getElementById('gameLogBody');
  tbody.innerHTML = '';
  s.game_log.forEach(g => {{
    const diff = g.kg - g.op;
    const diffStr = diff > 0 ? '+'+diff : ''+diff;
    const diffColor = diff > 0 ? 'var(--green)' : 'var(--red)';
    const tr = document.createElement('tr');
    const url = MATCH_URLS[g.gamecode];
    tr.innerHTML = '<td>'+g.date+'</td>'
      +'<td><span class="m-hv">'+(g.hv==='H'?'vs':'@')+'</span></td>'
      +'<td>'+g.opp+'</td>'
      +'<td style="font-weight:700;">'+g.kg+'-'+g.op+'</td>'
      +'<td><span class="badge '+(g.res==='W'?'w':'l')+'">'+(g.res==='W'?'GY':'V')+'</span></td>'
      +'<td style="font-weight:700;color:'+diffColor+';">'+diffStr+'</td>';
    if (url) {{
      tr.style.cursor = 'pointer';
      tr.title = 'Meccs részletei';
      tr.onclick = () => {{ window.location.href = url; }};
      tr.onmouseenter = () => tr.style.background = 'rgba(196,30,58,0.08)';
      tr.onmouseleave = () => tr.style.background = '';
    }}
    tbody.appendChild(tr);
  }});
}}

function renderRuns(runs, bodyId, color) {{
  const tbody = document.getElementById(bodyId);
  tbody.innerHTML = '';
  runs.forEach(r => {{
    const qspan = r.sq === r.eq ? 'Q'+r.sq : 'Q'+r.sq+'\u2192Q'+r.eq;
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>'+r.date+'</td><td>'+r.opp+'</td>'
      +'<td style="font-weight:800;color:var(--'+color+')">'+r.pts+'-0</td>'
      +'<td>'+qspan+'</td><td>'+r.bsk+'</td>';
    tbody.appendChild(tr);
  }});
}}

function renderScenarios(sc) {{
  const tbody = document.getElementById('scenarioBody');
  const rows = [
    ['Félidőben <b style="color:var(--green)">vezet</b>', 'HT_LEAD', 'green', 'győzelem'],
    ['Félidőben <b style="color:var(--red)">hátrányban</b>', 'HT_TRAIL', 'red', 'fordítás'],
    ['3 negyed után <b style="color:var(--green)">vezet</b>', '3Q_LEAD', 'green', 'győzelem'],
    ['3 negyed után <b style="color:var(--red)">hátrányban</b>', '3Q_TRAIL', 'red', 'fordítás'],
  ];
  tbody.innerHTML = '';
  rows.forEach(([label, key, color, word]) => {{
    const d = sc[key] || [0, 0];
    const pct = d[0] > 0 ? Math.round(100*d[1]/d[0]) : 0;
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>'+label+'</td>'
      +'<td style="font-weight:800;color:var(--'+color+')">'+d[1]+'/'+d[0]+' '+word+'</td>'
      +'<td style="color:var(--text-dim)">'+pct+'%</td>';
    tbody.appendChild(tr);
  }});
}}

function renderFacts(facts) {{
  document.getElementById('factsBody').innerHTML =
    facts.map(f => '<div class="fact-item">'+f+'</div>').join('');
}}

function buildTrendChart(s) {{
  if (trendChart) trendChart.destroy();
  const yMax = Math.max(...s.trend_kg, ...s.trend_op, 0) + 10;
  const ptColors = s.trend_res.map(r => r==='W' ? '#00b894' : '#e17055');
  trendChart = new Chart(document.getElementById('trendChart').getContext('2d'), {{
    type:'line',
    data: {{
      labels: s.trend_labels,
      datasets: [{{
        label:'Dobott', data:s.trend_kg,
        borderColor:'#00cec9', backgroundColor:'rgba(0,206,201,0.08)',
        fill:true, tension:0.3, pointRadius:5, borderWidth:3,
        pointBackgroundColor:ptColors, pointBorderColor:ptColors,
      }}, {{
        label:'Kapott', data:s.trend_op,
        borderColor:'#e17055', backgroundColor:'rgba(225,112,85,0.05)',
        fill:true, tension:0.3, pointRadius:4, borderWidth:2, borderDash:[4,3],
        pointBackgroundColor:'#e17055', pointBorderColor:'#e17055',
      }}]
    }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      plugins: {{ legend:{{ position:'top', labels:{{ usePointStyle:true, font:{{size:11}} }} }} }},
      scales: {{ y:{{ beginAtZero:true, max:yMax, grid:{{color:'rgba(255,255,255,0.04)'}} }}, x:{{ grid:{{display:false}} }} }}
    }}
  }});
}}

function buildQuarterChart(s) {{
  if (quarterChart) quarterChart.destroy();
  quarterChart = new Chart(document.getElementById('quarterChart').getContext('2d'), {{
    type:'bar',
    data: {{
      labels:['Q1','Q2','Q3','Q4'],
      datasets: [{{
        label:'Dobott', data:s.q_kg,
        backgroundColor:'rgba(0,206,201,0.6)', borderColor:'#00cec9', borderWidth:2, borderRadius:6,
      }},{{
        label:'Kapott', data:s.q_op,
        backgroundColor:'rgba(225,112,85,0.5)', borderColor:'#e17055', borderWidth:2, borderRadius:6,
      }}]
    }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      plugins: {{
        legend:{{ position:'top', labels:{{ usePointStyle:true, font:{{size:11}} }} }},
        tooltip: {{ callbacks: {{ afterBody: items => {{
          const idx = items[0].dataIndex;
          return 'Megnyert negyed: '+s.q_won[idx]+' | Elvesztett: '+s.q_lost[idx];
        }} }} }}
      }},
      scales: {{ y:{{ beginAtZero:true, grid:{{color:'rgba(255,255,255,0.04)'}} }}, x:{{ grid:{{display:false}} }} }}
    }}
  }});
}}

function buildShotChart(s) {{
  if (shotChart) shotChart.destroy();
  shotChart = new Chart(document.getElementById('shotPie').getContext('2d'), {{
    type:'doughnut',
    data: {{
      labels:['3FG ('+s.pct3+'% \u2014 '+s.pts3+' pt)','2FG ('+s.pct2+'% \u2014 '+s.pts2+' pt)','FT ('+s.pct_ft+'% \u2014 '+s.pts_ft+' pt)'],
      datasets:[{{ data:[s.pts3,s.pts2,s.pts_ft], backgroundColor:['#00cec9','#fdcb6e','#8b8da0'], borderColor:'#151518', borderWidth:3, hoverOffset:8 }}]
    }},
    options: {{ responsive:true, maintainAspectRatio:false, cutout:'55%',
      plugins:{{ legend:{{ position:'right', labels:{{ padding:14, usePointStyle:true, font:{{size:11}} }} }} }}
    }}
  }});
}}

function switchView(mode) {{
  currentView = mode;
  const s = STATS[mode];

  // Toggle buttons
  document.querySelectorAll('.view-btn').forEach(b => b.classList.remove('active'));
  document.querySelector('.view-btn[onclick*="\\\''+mode+'\\\'"]').classList.add('active');

  // Header stats
  document.getElementById('hWins').textContent = s.wins;
  document.getElementById('hLosses').textContent = s.losses;
  document.getElementById('hPpg').textContent = s.ppg;
  document.getElementById('hOppPpg').textContent = s.opp_ppg;
  document.getElementById('hDiff').textContent = s.diff;
  document.getElementById('hDiff').style.color = s.diff >= 0 ? 'var(--green)' : 'var(--red)';

  // Mini stats
  document.getElementById('mScored').textContent = s.scored;
  document.getElementById('mAllowed').textContent = s.allowed;
  document.getElementById('mBest').textContent = s.best_score;
  document.getElementById('mWorst').textContent = s.most_allowed;
  document.getElementById('mPlayers').textContent = s.players_used;
  const ftPct = s.fta > 0 ? Math.round(100 * s.ftm / s.fta) : 0;
  document.getElementById('mFtPct').textContent = ftPct + '%';
  document.getElementById('mFtDesc').textContent = 'Büntető (' + s.ftm + '/' + s.fta + ')';

  // Charts
  buildTrendChart(s);
  buildQuarterChart(s);
  buildShotChart(s);

  // Scenarios, runs, game log, facts
  renderScenarios(s.sc);
  renderRuns(s.runs_for, 'runsForBody', 'green');
  renderRuns(s.runs_against, 'runsAgnBody', 'red');
  renderGameLog(s);
  renderFacts(s.facts);
}}

// Initial render
switchView('all');
{_att_chart_js}
</script>
</body>
</html>"""
    return html


# ── Shared calendar CSS & grid builder ──────────────────────────────────

CALENDAR_CSS = """
/* Calendar shared styles */
.cal-legend {
  display:flex; gap:24px; justify-content:center; flex-wrap:wrap;
  margin-bottom:20px; font-size:.78rem; color:var(--text-dim);
}
.legend-item { display:flex; align-items:center; gap:6px; }
/* Hónap-lapozó pager (nyilak + hónap-title) */
.cal-pager {
  display:flex; align-items:center; justify-content:center; gap:14px;
  margin:6px 0 10px;
}
.cal-nav {
  background:var(--card); border:1px solid var(--border);
  color:var(--text); cursor:pointer;
  width:38px; height:38px; border-radius:10px;
  font-size:1.4rem; font-weight:700; line-height:1;
  display:inline-flex; align-items:center; justify-content:center;
  transition:all 0.15s;
}
.cal-nav:hover:not(:disabled) { background:var(--card-hover); border-color:var(--accent); color:var(--accent); }
.cal-nav:disabled { opacity:0.25; cursor:default; }
.cal-title {
  font-size:0.95rem; font-weight:800; letter-spacing:1px;
  min-width:180px; text-align:center; color:var(--accent);
  text-transform:uppercase;
}
.cal-months { position:relative; }
.cal-month {
  display:none;
  background:var(--card); border-radius:16px; padding:16px;
  border:1px solid var(--border); margin-bottom:16px;
}
.cal-month.active { display:block; }
.cal-grid {
  display:grid; grid-template-columns:repeat(7,1fr); gap:3px;
}
.cal-hd {
  text-align:center; font-size:.65rem; font-weight:700; color:var(--text-dim);
  text-transform:uppercase; letter-spacing:1px; padding:6px 0 8px;
}
.cal-day {
  min-height:80px; padding:6px 5px; border-radius:8px;
  background:rgba(255,255,255,.015); position:relative;
}
.cal-day.empty { background:transparent; min-height:0; }
.day-num { font-size:.68rem; color:var(--text-dim); font-weight:500; }
.cell-icon {
  position:absolute; top:4px; right:5px;
  font-size:.72rem; line-height:1; opacity:.85;
  pointer-events:none;
}
.cal-day.today .cell-icon { top:14px; }
.cal-km-tag {
  position:absolute; bottom:3px; right:4px;
  font-size:.5rem; font-weight:700; letter-spacing:.3px;
  padding:1px 4px; border-radius:4px;
  background:rgba(253,203,110,0.18); color:#fdcb6e;
  border:1px solid rgba(253,203,110,0.4);
  line-height:1.2; white-space:nowrap;
}
@media(max-width:600px) {
  .cell-icon { font-size:.6rem; top:3px; right:3px; }
  .cal-km-tag { font-size:.42rem; padding:0 3px; bottom:2px; right:2px; }
}
.cal-day.has-match { border:1px solid var(--border); }
/* Szín-differenciálás: hazai (piros) / idegen (kék) / kupa (lila) */
.cal-day.has-match.home {
  background:linear-gradient(180deg, var(--home-accent-bg) 0%, var(--home-accent-bg) 60%, transparent 100%);
  border-color:var(--home-accent);
  border-left:4px solid var(--home-accent);
}
.cal-day.has-match.away {
  background:linear-gradient(180deg, var(--away-accent-bg) 0%, var(--away-accent-bg) 60%, transparent 100%);
  border-color:var(--away-accent);
  border-left:4px solid var(--away-accent);
}
.cal-day.has-match.cup {
  background:linear-gradient(180deg, var(--cup-accent-bg) 0%, var(--cup-accent-bg) 60%, transparent 100%);
  border-color:var(--cup-accent);
  border-left:4px solid var(--cup-accent);
}
.cal-day.training-day {
  background:repeating-linear-gradient(45deg,rgba(253,203,110,0.06) 0 6px,rgba(253,203,110,0.02) 6px 12px);
  border:1px dashed rgba(253,203,110,0.22);
}
.training-info { margin-top:2px; display:flex; flex-direction:column; gap:1px; }
.training-label {
  font-size:.55rem; text-transform:uppercase; letter-spacing:0.5px;
  color:#fdcb6e; font-weight:700;
}
.training-time { font-size:.62rem; color:var(--text-dim); font-weight:600; }
.cal-day.past { opacity:0.35; }
.cal-day.past:hover { opacity:0.65; }
.cal-day.today { border:1.5px solid #f39c12 !important; background:rgba(243,156,18,0.08); position:relative; }
.cal-day.today .day-num { color:#f39c12; font-weight:700; }
.cal-day.today::after {
  content:'MA'; position:absolute; top:4px; right:5px;
  font-size:.45rem; font-weight:800; color:#f39c12; letter-spacing:.5px; opacity:.8;
}
.match-info { display:flex; flex-direction:column; gap:2px; margin-top:4px; }
.cal-match-sep { border-top:1px solid rgba(255,255,255,0.08); margin:2px 0; }
.cal-match {
  display:flex; align-items:center; gap:3px; flex-wrap:wrap;
}
.cal-team-tag {
  font-size:.52rem; font-weight:700; padding:1px 5px; border-radius:4px;
  border:1px solid; white-space:nowrap; line-height:1.3;
}
.match-opp { font-size:.62rem; font-weight:600; color:var(--text); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.match-time { font-size:.55rem; color:var(--text-dim); }
.match-score { font-size:.62rem; font-weight:700; }
.match-score.win { color:var(--green); }
.match-score.loss { color:var(--red); }
.match-badge {
  font-size:.5rem; font-weight:800; padding:1px 4px; border-radius:4px;
  min-width:18px; text-align:center; line-height:1.4;
}
.match-badge.w { background:rgba(0,184,148,.2); color:var(--green); }
.match-badge.l { background:rgba(225,112,85,.2); color:var(--red); }

@media(max-width:900px) {
  .cal-day { min-height:65px; padding:4px; }
  .match-opp { font-size:.55rem; }
  .cal-team-tag { font-size:.48rem; padding:1px 3px; }
}
@media(max-width:600px) {
  .cal-day { min-height:50px; padding:3px; }
  .day-num { font-size:.58rem; }
  .match-opp { font-size:.5rem; }
  .match-time { display:none; }
  .match-score { font-size:.52rem; }
  .match-badge { font-size:.45rem; padding:1px 3px; }
  .cal-team-tag { font-size:.44rem; padding:1px 2px; }
  .cal-hd { font-size:.55rem; }
}
"""


def _build_calendar_grid(matches_by_date, multi_team=False, training_dates=None):
    """Build shared calendar grid HTML + JS.

    Args:
        matches_by_date: dict keyed by (year, month, day).
            - If multi_team=False: value = single dict with keys: opp, time, score, win, home, played
            - If multi_team=True: value = list of dicts, each also having: team_short, league, lg_cfg
        multi_team: if True, show team tags and handle multiple matches per day.

    Returns:
        (months_html, calendar_js) tuple — HTML for month grids and JS for past/today/collapsible.
    """
    if not matches_by_date:
        return "", ""

    # Determine month range
    all_keys = list(matches_by_date.keys())
    min_y, min_m = min((k[0], k[1]) for k in all_keys)
    max_y, max_m = max((k[0], k[1]) for k in all_keys)

    months_to_show = []
    y, mo = min_y, min_m
    while (y, mo) <= (max_y, max_m):
        months_to_show.append((y, mo))
        mo += 1
        if mo > 12:
            mo = 1
            y += 1

    months_html = ""
    for year, month in months_to_show:
        month_name = MONTH_NAMES_HU[month]
        first_weekday, num_days = cal_module.monthrange(year, month)

        headers = "".join(f'<div class="cal-hd">{d}</div>' for d in DAY_NAMES_HU)
        cells = '<div class="cal-day empty"></div>' * first_weekday

        for day in range(1, num_days + 1):
            key = (year, month, day)
            date_str = f"{year}-{month:02d}-{day:02d}"

            if key in matches_by_date:
                if multi_team:
                    day_matches = matches_by_date[key]
                    first = day_matches[0]
                    if first.get("is_cup"):
                        color_cls = " cup"; cell_icon = "🏆"
                    elif first.get("home"):
                        color_cls = " home"; cell_icon = "🏠"
                    else:
                        color_cls = " away"; cell_icon = "✈️"
                    max_km = max((mi.get("km") or 0) for mi in day_matches)
                    km_cell_html = f'<span class="cal-km-tag" title="~{max_km} km Budapesttől">🚗 {max_km}km</span>' if max_km else ""
                    match_items = ""
                    for idx, mi in enumerate(day_matches):
                        lcfg = mi["lg_cfg"]
                        tag = f'<span class="cal-team-tag" style="color:{lcfg["color"]};background:{lcfg["bg"]};border-color:{lcfg["border"]}">{mi["team_short"]}</span>'
                        if mi["played"] and mi["win"] is not None:
                            badge_letter = "W" if mi["win"] else "L"
                            bc = "w" if mi["win"] else "l"
                            sc_cls = "win" if mi["win"] else "loss"
                            detail = f'<span class="match-opp">{mi["opp"]}</span><span class="match-score {sc_cls}">{mi["score"]}</span><span class="match-badge {bc}">{badge_letter}</span>'
                        else:
                            detail = f'<span class="match-opp">{mi["opp"]}</span><span class="match-time">{mi["time"]}</span>'
                        sep = '<div class="cal-match-sep"></div>' if idx > 0 else ''
                        match_items += f'{sep}<div class="cal-match">{tag}{detail}</div>'
                    cells += f'''<div class="cal-day has-match{color_cls}" data-date="{date_str}">
  <span class="day-num">{day}</span><span class="cell-icon">{cell_icon}</span>
  <div class="match-info">{match_items}</div>
  {km_cell_html}
</div>'''
                else:
                    mi = matches_by_date[key]
                    if mi.get("is_cup"):
                        color_cls = " cup"; cell_icon = "🏆"
                    elif mi.get("home"):
                        color_cls = " home"; cell_icon = "🏠"
                    else:
                        color_cls = " away"; cell_icon = "✈️"
                    if mi["played"] and mi["win"] is not None:
                        badge_letter = "W" if mi["win"] else "L"
                        bc = "w" if mi["win"] else "l"
                        sc_cls = "win" if mi["win"] else "loss"
                        score_line = f'<span class="match-score {sc_cls}">{mi["score"]}</span>'
                        badge_html = f'<span class="match-badge {bc}">{badge_letter}</span>'
                    else:
                        score_line = ""
                        badge_html = ""
                    km_val = mi.get("km") or 0
                    km_cell_html = f'<span class="cal-km-tag" title="~{km_val} km Budapesttől">🚗 {km_val}km</span>' if km_val else ""
                    cells += f'''<div class="cal-day has-match{color_cls}" data-date="{date_str}">
  <span class="day-num">{day}</span><span class="cell-icon">{cell_icon}</span>
  <div class="match-info">
    <div class="cal-match">
      <span class="match-opp">{mi["opp"]}</span>
      {score_line}
      {badge_html}
    </div>
    <span class="match-time">{mi["time"]}</span>
  </div>
  {km_cell_html}
</div>'''
            elif training_dates and date_str in training_dates:
                t = training_dates[date_str]
                cells += f'''<div class="cal-day training-day" data-date="{date_str}">
  <span class="day-num">{day}</span><span class="cell-icon">🏋️</span>
  <div class="training-info"><span class="training-label">Edzés</span><span class="training-time">{t}</span></div>
</div>'''
            else:
                cells += f'<div class="cal-day" data-date="{date_str}"><span class="day-num">{day}</span></div>'

        trailing = (7 - (first_weekday + num_days) % 7) % 7
        cells += '<div class="cal-day empty"></div>' * trailing

        months_html += f'''
      <div class="cal-month" data-month="{year}-{month:02d}" data-label="{month_name} {year}">
        <div class="cal-grid">
          {headers}
          {cells}
        </div>
      </div>'''

    # Csomagoljuk egy pager-wrapperbe: nyilak + hónap-title + swipe-able container
    months_html = f'''
    <div class="cal-pager">
      <button type="button" class="cal-nav cal-prev" aria-label="Előző hónap">‹</button>
      <div class="cal-title" id="calTitle">—</div>
      <button type="button" class="cal-nav cal-next" aria-label="Következő hónap">›</button>
    </div>
    <div class="cal-months">{months_html}
    </div>'''

    calendar_js = """
    <script>
    (function(){
      var today = new Date(); today.setHours(0,0,0,0);
      var todayStr = today.getFullYear()+'-'+String(today.getMonth()+1).padStart(2,'0')+'-'+String(today.getDate()).padStart(2,'0');
      var curMonth = today.getFullYear()+'-'+String(today.getMonth()+1).padStart(2,'0');
      // Múlt/mai napok jelzése
      document.querySelectorAll('.cal-day[data-date]').forEach(function(el){
        if(el.dataset.date < todayStr) el.classList.add('past');
        else if(el.dataset.date === todayStr) el.classList.add('today');
      });
      // Hónap-lapozó (pager)
      var months = Array.from(document.querySelectorAll('.cal-month[data-month]'));
      if (!months.length) return;
      var titleEl = document.getElementById('calTitle');
      // Kezdő hónap: aktuális hónap ha benne van, különben első jövőbeli
      var startIdx = months.findIndex(function(m){ return m.dataset.month === curMonth; });
      if (startIdx < 0) {
        startIdx = months.findIndex(function(m){ return m.dataset.month > curMonth; });
      }
      if (startIdx < 0) startIdx = months.length - 1;
      var idx = startIdx;
      function render(){
        months.forEach(function(m, i){
          m.classList.toggle('active', i === idx);
        });
        if (titleEl) titleEl.textContent = months[idx].dataset.label;
        // Prev/next gomb disabled state
        document.querySelectorAll('.cal-prev').forEach(function(b){ b.disabled = (idx === 0); });
        document.querySelectorAll('.cal-next').forEach(function(b){ b.disabled = (idx === months.length - 1); });
      }
      document.querySelectorAll('.cal-prev').forEach(function(b){
        b.addEventListener('click', function(){ if (idx > 0) { idx--; render(); } });
      });
      document.querySelectorAll('.cal-next').forEach(function(b){
        b.addEventListener('click', function(){ if (idx < months.length - 1) { idx++; render(); } });
      });
      // Swipe (érintőkijelzős): touchstart/touchend a cal-months-en
      var container = document.querySelector('.cal-months');
      if (container) {
        var sx = 0, sy = 0, active = false;
        container.addEventListener('touchstart', function(e){
          if (e.touches.length !== 1) return;
          sx = e.touches[0].clientX; sy = e.touches[0].clientY; active = true;
        }, {passive: true});
        container.addEventListener('touchend', function(e){
          if (!active) return; active = false;
          var t = e.changedTouches[0];
          var dx = t.clientX - sx, dy = t.clientY - sy;
          if (Math.abs(dx) > 50 && Math.abs(dy) < 40) {
            if (dx < 0 && idx < months.length - 1) { idx++; render(); }
            else if (dx > 0 && idx > 0) { idx--; render(); }
          }
        }, {passive: true});
      }
      render();
    })();
    </script>"""

    return months_html, calendar_js


def _filled_minutes(progression):
    """Az eredmény-események perce. A jegyzőkönyv csak az új percnél ír időt,
    ezért negyedenként előre kitöltjük: a perc nélküli esemény az előző ismert
    percet kapja (a negyed elején 0-t). Visszaad: [(perc, becsült-e)] eseményenként.
    A meccsoldal záró 5 perce és a JSON-export eredmény-alakulása is ezt használja."""
    out = []
    last_q = None
    last_m = 0
    for ev in progression:
        if ev["quarter"] != last_q:
            last_q = ev["quarter"]
            last_m = 0
        raw = ev.get("minute")
        try:
            m = int(raw) if raw not in (None, "") else None
        except (ValueError, TypeError):
            m = None
        if m is None:
            out.append((last_m, True))
        else:
            last_m = m
            out.append((m, False))
    return out


# Az érdekesség-csempék értékformátumai; a JSON-export ugyanezeket a kulcsokat adja tovább.
FACT_FORMATS = {
    "int": lambda v: str(v),
    "plus": lambda v: f"+{v}",
    "points": lambda v: f"{v}p",
    "run": lambda v: f"{v}-0",
}


def _calc_dist(fg2_made, fg3_made, ft_made):
    """Pontszerzés megoszlása (2PT/3PT/FT) egy csapatra."""
    p2 = fg2_made * 2
    p3 = fg3_made * 3
    pft = ft_made
    total = p2 + p3 + pft
    if total <= 0:
        return None
    return {
        "p2": p2, "p3": p3, "pft": pft, "total": total,
        "pct2": round(100 * p2 / total),
        "pct3": round(100 * p3 / total),
        "pctft": round(100 * pft / total),
    }


def _calc_lead_times(progression):
    """Vezetési idő (lead time) — becslés a scoring_events minute mezője alapján."""
    if not progression:
        return None
    # Forward-fill missing minutes within each quarter
    events = []
    for ev in progression:
        try:
            m = int(ev.get("minute")) if ev.get("minute") not in (None, "") else None
        except (ValueError, TypeError):
            m = None
        events.append({"q": ev["quarter"], "m": m, "sa": ev["score_a"], "sb": ev["score_b"]})
    # Forward fill per quarter
    for q in range(1, 5):
        last_m = 0
        for e in events:
            if e["q"] != q:
                continue
            if e["m"] is None:
                e["m"] = last_m
            else:
                last_m = e["m"]
    # Compute time t = (q-1)*10 + minute, sum lead durations
    a_min = b_min = tie_min = 0.0
    prev_t = 0.0
    prev_a = prev_b = 0
    for e in events:
        cur_t = (e["q"] - 1) * 10 + (e["m"] or 0)
        dt = max(0.0, cur_t - prev_t)
        if dt:
            if prev_a > prev_b:
                a_min += dt
            elif prev_b > prev_a:
                b_min += dt
            else:
                tie_min += dt
        prev_t = cur_t
        prev_a, prev_b = e["sa"], e["sb"]
    # Final segment to end of Q4 (40:00)
    final_t = 40.0
    dt = max(0.0, final_t - prev_t)
    if dt:
        if prev_a > prev_b:
            a_min += dt
        elif prev_b > prev_a:
            b_min += dt
        else:
            tie_min += dt
    total = a_min + b_min + tie_min
    if total <= 0:
        return None
    return {
        "a_min": a_min, "b_min": b_min, "tie_min": tie_min, "total": total,
        "pct_a": round(100 * a_min / total),
        "pct_b": round(100 * b_min / total),
        "pct_tie": round(100 * tie_min / total),
    }


def compute_match_view(details, cfg):
    """A meccsoldal minden számított értéke HTML nélkül: negyedek, box score
    összesítő, eredmény alakulása, érdekességek, negyed-MVP-k, pontszerzés
    megoszlása, faultok időrendje, vezetési idő. A generate_match_page() és a
    JSON-export (export_stats.py) is ebből dolgozik, hogy a kettő ugyanazt mutassa.

    details: dict from get_match_details()
    """
    kg_short = cfg["team_short"]
    kg_side = details["kg_side"]
    kg_is_home = details["kg_is_home"]

    # Negyedek táblázat
    # FONTOS: ha van scoring_events (progression), a Q-bontást ABBÓL deriváljuk,
    # nem a quarter_scores táblából — mert a forrásban (mkosz-scoresheet) néhány
    # megyei meccsen a Q-bontás off-by-one (pl. Q1 sor valójában Q2 adat) és Q4 NULL,
    # míg a scoring_events kumulatív végértéke mindig stimmel a matches.score_a/b-vel.
    progression = details.get("progression") or []
    if progression:
        # Negyed-végi kumulatív érték → diff = adott negyed pontja
        _q_end = {}  # quarter -> (cum_a, cum_b)
        for _ev in progression:
            _q_end[_ev["quarter"]] = (_ev["score_a"], _ev["score_b"])
        _qs = sorted(_q_end.keys())
        q_rows = []
        prev_a = prev_b = 0
        for _q in _qs:
            _ea, _eb = _q_end[_q]
            q_rows.append((_q, _ea - prev_a, _eb - prev_b))
            prev_a, prev_b = _ea, _eb
    else:
        q_rows = details["quarters"]

    # Közgáz box score + összesítő sor
    kg_players = sorted(details["kg_players"], key=lambda p: -p["points"])
    top_pts = max((p["points"] for p in kg_players), default=0)
    totals = {
        "points": sum(p["points"] for p in kg_players),
        "fg2_made": sum(p["fg2_made"] for p in kg_players),
        "fg3_made": sum(p["fg3_made"] for p in kg_players),
        "ft_made": sum(p["ft_made"] for p in kg_players),
        "ft_att": sum(p["ft_att"] for p in kg_players),
        "pf": sum(p["pf"] for p in kg_players),
        "tech": sum(p.get("tech", 0) for p in kg_players),
        "unsport": sum(p.get("unsport", 0) for p in kg_players),
    }
    # Forrás-ellentmondás: a box score játékos-pontjainak összege vs a hivatalos eredmény
    kg_official = details.get("kg_score") or 0
    box_diff = kg_official - totals["points"]
    # Jersey nélküli faultok (a parser nem tudta játékoshoz rendelni)
    orphan_fouls = details.get("orphan_fouls_kg") or 0

    # Ellenfél összesítő
    opp_t = details["opp_total"]
    opp_ft_pct = round(100 * opp_t["ft_made"] / opp_t["ft_att"]) if opp_t["ft_att"] else 0

    # Eredmény alakulása (score progression) — Chart.js step lines adatai
    kg_prog_pts = [{"x": 0, "y": 0}]
    opp_prog_pts = [{"x": 0, "y": 0}]
    # Eseményinfó tooltip-hez (seq → leíró string)
    event_info = {}
    quarter_boundaries = {}        # quarter -> first event_seq
    quarter_end_scores = {}        # quarter -> (kg_score, opp_score, end_seq)
    prev_q = None
    for ev in progression:
        seq, q, sa, sb = ev["seq"], ev["quarter"], ev["score_a"], ev["score_b"]
        kg_s = sa if kg_is_home else sb
        opp_s = sb if kg_is_home else sa
        kg_prog_pts.append({"x": seq, "y": kg_s})
        opp_prog_pts.append({"x": seq, "y": opp_s})
        if q != prev_q:
            quarter_boundaries[q] = seq
            prev_q = q
        # Az utolsó score az adott quarterben — a quarter végén marad
        quarter_end_scores[q] = (kg_s, opp_s, seq)
        # Eseményleírás
        scorer = ev["player"] or "?"
        # Csapat-fókuszú prefix
        team_lbl = kg_short if ev["team"] == kg_side else shorten_opponent(details["opp_team_name"])
        # Lövéstípus
        pts = ev["points"]
        shot = ev["shot"]
        if shot == "FT":
            shot_lbl = "büntető"
        elif pts == 3:
            shot_lbl = "tripla"
        elif pts == 2:
            shot_lbl = "kétpontos"
        elif pts == 1:
            shot_lbl = "büntető"
        else:
            shot_lbl = f"{pts}pt"
        event_info[seq] = {"team": team_lbl, "player": scorer, "pts": pts, "shot": shot_lbl, "q": q}
    max_x = progression[-1]["seq"] if progression else 0
    max_y = max((p["y"] for p in kg_prog_pts + opp_prog_pts), default=0)
    # Q-tickek: a quarter közepénél jelenjenek meg
    q_ticks = []
    sorted_q = sorted(quarter_boundaries.items())
    for i, (q_num, q_start) in enumerate(sorted_q):
        q_end = sorted_q[i + 1][1] if i + 1 < len(sorted_q) else max_x
        q_ticks.append({"x": (q_start + q_end) / 2, "label": f"Q{q_num}"})
    # Quarter-end markerek (negyed vége: x = utolsó esemény az adott quarterben).
    # Sorrend mindig: hazai–vendég (azonos a quarter táblázattal és a hero scoreline-nal).
    q_markers = []
    for q_num, (kg_s, opp_s, end_seq) in sorted(quarter_end_scores.items()):
        home_s = kg_s if kg_is_home else opp_s
        away_s = opp_s if kg_is_home else kg_s
        q_markers.append({
            "x": end_seq, "q": q_num, "home": home_s, "away": away_s,
            "label": f"Q{q_num} vége · {home_s}–{away_s}",
        })
    # Eseményenkénti perc, a becsült (előre kitöltött) percek jelölve
    minutes = _filled_minutes(progression)

    # Pontszerzés megoszlása (stacked bar per team)
    kg_fg2 = sum(p["fg2_made"] for p in details["kg_players"])
    kg_fg3 = sum(p["fg3_made"] for p in details["kg_players"])
    kg_ftm = sum(p["ft_made"] for p in details["kg_players"])
    kg_dist = _calc_dist(kg_fg2, kg_fg3, kg_ftm)
    opp_dist = _calc_dist(opp_t["fg2_made"], opp_t["fg3_made"], opp_t["ft_made"])

    # ─────────────────────────────────────────────────────────────
    # Érdekességek (fun facts)
    # ─────────────────────────────────────────────────────────────
    # Vezetés-váltások + legnagyobb vezetés mindkét félnek
    lead_changes = 0
    prev_sign = 0
    max_a = 0  # team_a (home) legjobb vezetése
    max_b = 0  # team_b (away) legjobb vezetése
    for ev in progression:
        d = ev["score_a"] - ev["score_b"]
        sign = 1 if d > 0 else (-1 if d < 0 else 0)
        if sign != 0 and sign != prev_sign and prev_sign != 0:
            lead_changes += 1
        if sign != 0:
            prev_sign = sign
        if d > max_a: max_a = d
        if -d > max_b: max_b = -d

    # Negyedek megnyerve — a derivált q_rows-ra (progression-konzisztens)
    q_won_a = q_won_b = q_tied = 0
    for q, sa, sb in q_rows:
        if sa > sb: q_won_a += 1
        elif sb > sa: q_won_b += 1
        else: q_tied += 1

    # Legnagyobb scoring run mindkét csapatnak
    def _longest_run(team_id):
        cur = mx = 0
        for ev in progression:
            if ev["team"] == team_id:
                cur += ev["points"]
            else:
                if cur > mx: mx = cur
                cur = 0
        return max(mx, cur)
    run_a = _longest_run("A")
    run_b = _longest_run("B")

    # Kezdő vs pad pontok mindkét csapatra
    def _starter_bench(players):
        s = sum(p["points"] for p in players if p.get("starter"))
        b = sum(p["points"] for p in players if not p.get("starter"))
        return s, b
    kg_starter_pts, kg_bench_pts = _starter_bench(details["kg_players"])
    opp_starter_pts, opp_bench_pts = _starter_bench(details["opp_players"])

    # Kipontozott (5+ személyes hiba)
    def _team_fouled_out(players):
        return [p for p in players if p["pf"] >= 5]
    kg_fouled_out = _team_fouled_out(details["kg_players"])
    opp_fouled_out = _team_fouled_out(details["opp_players"])

    # Csapat-fault összesítés
    kg_total_fouls = sum(p["pf"] for p in details["kg_players"])
    opp_total_fouls = sum(p["pf"] for p in details["opp_players"])

    # Időkérések száma
    home_to_count = sum(1 for t in details["timeouts"] if t["team"] == "A")
    away_to_count = sum(1 for t in details["timeouts"] if t["team"] == "B")

    # Záró 5 perc pontok (clutch) — a negyedenként előre kitöltött percekkel
    clutch_a = clutch_b = 0
    for ev, (m, _est) in zip(progression, minutes):
        if ev["quarter"] != 4:
            continue
        if m >= 5:
            if ev["team"] == "A": clutch_a += ev["points"]
            else: clutch_b += ev["points"]

    home_label = shorten_opponent(details["team_a_name"])
    away_label = shorten_opponent(details["team_b_name"])

    # 'vs' típusú összehasonlítások — két csapat között, hazai–vendég sorrendben.
    # Tuple: (label, home_value, away_value, format kulcs (FACT_FORMATS), note)
    vs_items = []
    has_progression = bool(progression)
    if has_progression:
        vs_items.append(("Legnagyobb vezetés", max_a, max_b, "plus", None))
        vs_items.append(("Leghosszabb run", run_a, run_b, "run", "válasz nélküli pont"))
    if q_rows:
        vs_items.append(("Negyedek megnyerve", q_won_a, q_won_b, "int", (f"{q_tied} döntetlen" if q_tied else None)))
    if kg_total_fouls or opp_total_fouls:
        vs_items.append(("Faultok csapatonként", kg_total_fouls if kg_is_home else opp_total_fouls,
                         opp_total_fouls if kg_is_home else kg_total_fouls, "int", "összes személyes"))
    if home_to_count or away_to_count:
        vs_items.append(("Időkérések", home_to_count, away_to_count, "int", None))
    if has_progression and (clutch_a or clutch_b):
        vs_items.append(("Záró 5 perc", clutch_a, clutch_b, "points", "utolsó 5 percben"))

    # Kipontozott csak akkor csempén ha legalább az egyik csapatnak van
    home_fo = len(kg_fouled_out) if kg_is_home else len(opp_fouled_out)
    away_fo = len(opp_fouled_out) if kg_is_home else len(kg_fouled_out)
    if home_fo or away_fo:
        vs_items.append(("Kipontozott", home_fo, away_fo, "int", None))

    # Kezdő/Pad pontok — kombinált csempe. Ha a játékos-attribúció hiányos
    # (starter+bench < hivatalos score), a hiányt is visszaadjuk.
    home_starter = kg_starter_pts if kg_is_home else opp_starter_pts
    away_starter = opp_starter_pts if kg_is_home else kg_starter_pts
    home_bench = kg_bench_pts if kg_is_home else opp_bench_pts
    away_bench = opp_bench_pts if kg_is_home else kg_bench_pts
    has_starter_info = any(p.get("starter") for p in details["kg_players"] + details["opp_players"])
    starter_bench = None
    if has_starter_info and (kg_starter_pts or kg_bench_pts or opp_starter_pts or opp_bench_pts):
        starter_bench = {
            "home_starter": home_starter, "home_bench": home_bench,
            "away_starter": away_starter, "away_bench": away_bench,
            "home_unaccounted": max(0, (details["score_a"] or 0) - home_starter - home_bench),
            "away_unaccounted": max(0, (details["score_b"] or 0) - away_starter - away_bench),
        }

    # ─────────────────────────────────────────────────────────────
    # Quarter MVP — legtöbb pontot dobó játékos negyedenként mindkét csapatban
    # ─────────────────────────────────────────────────────────────
    qmvp = {1: {}, 2: {}, 3: {}, 4: {}}  # quarter -> team -> {player: points}
    for ev in progression:
        q = ev["quarter"]
        t = ev["team"]
        p = ev["player"] or "?"
        qmvp.setdefault(q, {}).setdefault(t, {}).setdefault(p, 0)
        qmvp[q][t][p] += ev["points"]
    quarter_mvps = []
    if progression:
        for q in [1, 2, 3, 4]:
            a_team = qmvp[q].get("A", {})
            b_team = qmvp[q].get("B", {})
            a_top = max(a_team.items(), key=lambda x: x[1]) if a_team else ("—", 0)
            b_top = max(b_team.items(), key=lambda x: x[1]) if b_team else ("—", 0)
            quarter_mvps.append({"q": q, "home": a_top, "away": b_top})

    # ─────────────────────────────────────────────────────────────
    # Foul trouble timeline — Közgáz játékosok faultjai időtengelyen
    # ─────────────────────────────────────────────────────────────
    kg_jersey_name = {p["jersey"]: p["name"] for p in details["kg_players"] if p["jersey"]}
    kg_fouls_by_player = {}
    for fe in details["foul_events"]:
        if fe["team"] != kg_side:
            continue
        kg_fouls_by_player.setdefault(fe["jersey"], []).append(fe)
    # Sort players by total fouls desc
    foul_timeline = []
    for jersey, faults in sorted(kg_fouls_by_player.items(), key=lambda x: -len(x[1])):
        marks = []
        for f in faults:
            try:
                m_raw = int(f["minute"]) if f["minute"] else 0
            except (ValueError, TypeError):
                m_raw = 0
            # A parser néha duplázza a számjegyeket (pl. 88, 66, 26 helyett valódi 8/6/6).
            # Bármi >10 érték helyett az utolsó számjegyet vesszük, és [0,10]-re clamp-eljük.
            m = m_raw % 10 if m_raw > 10 else m_raw
            m = max(0, min(10, m))
            t = (f["quarter"] - 1) * 10 + m
            marks.append({"quarter": f["quarter"], "minute": m, "t": t, "left_pct": (t / 40) * 100})
        foul_timeline.append({
            "jersey": jersey,
            "name": kg_jersey_name.get(jersey, f"#{jersey}"),
            "fouls": marks,
            # Piros csak akkor, ha a játékos kipontozódott (≥5 fault)
            "fouled_out": len(faults) >= 5,
        })

    return {
        "q_rows": q_rows,
        "kg_players": kg_players, "top_pts": top_pts, "totals": totals,
        "kg_official": kg_official, "box_diff": box_diff, "orphan_fouls": orphan_fouls,
        "opp_total": opp_t, "opp_ft_pct": opp_ft_pct,
        "progression": progression, "minutes": minutes,
        "kg_prog_pts": kg_prog_pts, "opp_prog_pts": opp_prog_pts,
        "event_info": event_info, "q_ticks": q_ticks, "q_markers": q_markers,
        "max_x": max_x, "max_y": max_y,
        "kg_dist": kg_dist, "opp_dist": opp_dist,
        "home_label": home_label, "away_label": away_label,
        "vs_items": vs_items, "starter_bench": starter_bench,
        "lead_changes": lead_changes, "has_progression": has_progression,
        "quarter_mvps": quarter_mvps, "foul_timeline": foul_timeline,
        "lead": _calc_lead_times(progression),
    }


def generate_match_page(details, cfg, team_key):
    """Generate one match-detail HTML page (Közgáz focus layout).

    details: dict from get_match_details(); a számítások a compute_match_view()-ban.
    """
    v = compute_match_view(details, cfg)
    kg_won = details["kg_won"]
    kg_score = details["kg_score"]
    opp_score = details["opp_score"]
    kg_name = details["kg_team_name"]
    opp_name = details["opp_team_name"]
    kg_is_home = details["kg_is_home"]
    kg_short = cfg["team_short"]

    # Magyar dátum
    md = details["match_date"]
    try:
        dt = datetime.strptime(md, "%Y-%m-%d")
        date_hu = f"{dt.year}. {MONTH_NAMES_HU[dt.month].lower()} {dt.day}."
    except Exception:
        date_hu = md

    result_label = "GYŐZELEM" if kg_won else "VERESÉG"
    result_color = "var(--green)" if kg_won else "var(--red)"
    diff = (kg_score or 0) - (opp_score or 0)
    diff_str = f"+{diff}" if diff > 0 else str(diff)

    # Negyedek táblázat
    q_rows = v["q_rows"]
    if q_rows:
        q_html = '<table class="q-table"><thead><tr><th></th>'
        for q, _, _ in q_rows:
            q_html += f'<th>Q{q}</th>'
        q_html += '<th>Σ</th></tr></thead><tbody>'
        # Hazai sor
        q_html += f'<tr class="{"kg-row" if kg_is_home else "opp-row"}"><td class="team-cell">{shorten_opponent(details["team_a_name"]) if not kg_is_home else kg_short}</td>'
        for _, sa, _ in q_rows:
            q_html += f'<td>{sa}</td>'
        q_html += f'<td class="total">{details["score_a"] or 0}</td></tr>'
        # Vendég sor
        q_html += f'<tr class="{"kg-row" if not kg_is_home else "opp-row"}"><td class="team-cell">{shorten_opponent(details["team_b_name"]) if kg_is_home else kg_short}</td>'
        for _, _, sb in q_rows:
            q_html += f'<td>{sb}</td>'
        q_html += f'<td class="total">{details["score_b"] or 0}</td></tr>'
        q_html += '</tbody></table>'
    else:
        q_html = '<div class="empty-state">Nincs negyedenkénti adat ehhez a meccshez.</div>'

    # Közgáz box score
    kg_players = v["kg_players"]
    if kg_players:
        top_pts = v["top_pts"]
        kg_body = ""
        for p in kg_players:
            pts_style = ""
            if p["points"] == top_pts and top_pts > 0:
                pts_style = ' style="color:var(--green);font-weight:800;"'
            ft = f'{p["ft_made"]}/{p["ft_att"]}' if p["ft_att"] else "–"
            starter_mark = '<span class="starter-mark" title="Kezdőötös">×</span>' if p.get("starter") else ''
            tech_n = p.get("tech", 0)
            unsport_n = p.get("unsport", 0)
            special_badges = ''
            if tech_n:
                special_badges += f'<span class="foul-badge tech" title="Technikai hiba">T{("×" + str(tech_n)) if tech_n > 1 else ""}</span>'
            if unsport_n:
                special_badges += f'<span class="foul-badge unsport" title="Sportszerűtlen hiba">U{("×" + str(unsport_n)) if unsport_n > 1 else ""}</span>'
            kg_body += f'''<tr>
                <td class="starter-cell">{starter_mark}</td>
                <td class="pname">{p["name"]}</td>
                <td{pts_style}>{p["points"]}</td>
                <td>{p["fg2_made"]}</td>
                <td>{p["fg3_made"]}</td>
                <td>{ft}</td>
                <td>{p["pf"]}</td>
                <td class="special-cell">{special_badges}</td>
            </tr>'''
        # Összesítő (totals) sor
        tot = v["totals"]
        t_pts = tot["points"]
        t_fg2 = tot["fg2_made"]
        t_fg3 = tot["fg3_made"]
        t_ftm = tot["ft_made"]
        t_fta = tot["ft_att"]
        t_pf = tot["pf"]
        t_tech = tot["tech"]
        t_unsport = tot["unsport"]
        t_ft = (f'{t_ftm}/{t_fta} ({round(100 * t_ftm / t_fta)}%)' if t_fta else "–")
        t_special = ''
        if t_tech:
            t_special += f'<span class="foul-badge tech">T{("×" + str(t_tech)) if t_tech > 1 else ""}</span>'
        if t_unsport:
            t_special += f'<span class="foul-badge unsport">U{("×" + str(t_unsport)) if t_unsport > 1 else ""}</span>'
        kg_body += f'''<tr class="totals">
            <td class="starter-cell"></td>
            <td class="pname">Összesen</td>
            <td>{t_pts}</td>
            <td>{t_fg2}</td>
            <td>{t_fg3}</td>
            <td>{t_ft}</td>
            <td>{t_pf}</td>
            <td class="special-cell">{t_special}</td>
        </tr>'''
        # Forrás-ellentmondás figyelmeztetés: ha a box score játékos-pontok
        # összege nem egyezik a hivatalos eredménnyel
        _kg_official = v["kg_official"]
        _kg_box_total = t_pts
        _kg_diff = v["box_diff"]
        _warn_html = ''
        if _kg_box_total > 0 and _kg_diff != 0:
            _warn_html += (
                f'<div class="box-warn">'
                f'⚠ A jegyzőkönyv-adatok hiányosak: a box score-ban {_kg_box_total} pont van rendelve '
                f'játékosokhoz, a hivatalos végeredmény {_kg_official} pont ({_kg_diff:+d} eltérés).'
                f'</div>'
            )
        # Jersey nélküli faultok figyelmeztetés (parser nem tudta játékoshoz rendelni)
        _orphan = v["orphan_fouls"]
        if _orphan:
            _warn_html += (
                f'<div class="box-warn">'
                f'⚠ A jegyzőkönyv-parser {_orphan} faultot nem tudott játékoshoz rendelni '
                f'(jersey-szám felismerési hiba). A PF oszlop és a Hibák timeline ennyi faultot kihagy.'
                f'</div>'
            )
        kg_html = f'''<div class="game-log-wrap">
        <table class="box-score">
          <thead><tr><th></th><th>Játékos</th><th>Pont</th><th>2FG</th><th>3FG</th><th>FT</th><th>PF</th><th></th></tr></thead>
          <tbody>{kg_body}</tbody>
        </table>
        </div>{_warn_html}'''
    else:
        kg_html = '<div class="empty-state">Nincs játékos-adat (vsz. képes PDF).</div>'

    # Eredmény alakulása — Chart.js step lines adatai
    progression = v["progression"]
    kg_prog_pts = v["kg_prog_pts"]
    opp_prog_pts = v["opp_prog_pts"]
    event_info = v["event_info"]
    q_ticks = v["q_ticks"]
    q_markers = v["q_markers"]
    max_x = v["max_x"]
    max_y = v["max_y"]

    # Pontszerzés megoszlása (stacked bar per team)
    kg_dist = v["kg_dist"]
    opp_dist = v["opp_dist"]

    def _dist_row(label, d):
        if not d:
            return f'<div class="dist-row"><div class="dist-label">{label}</div><div class="empty-state" style="padding:6px 0;">nincs adat</div></div>'
        # Csak akkor írunk feliratot, ha elég széles (>= 10%)
        l2 = f'2PT {d["pct2"]}%' if d["pct2"] >= 10 else ''
        l3 = f'3PT {d["pct3"]}%' if d["pct3"] >= 10 else ''
        lft = f'FT {d["pctft"]}%' if d["pctft"] >= 10 else ''
        return f'''<div class="dist-row">
          <div class="dist-label">{label}</div>
          <div class="dist-bar">
            <div class="dist-seg seg-2pt" style="flex-basis:{d["pct2"]}%;" title="2 pontos: {d["p2"]} pt ({d["pct2"]}%)">{l2}</div>
            <div class="dist-seg seg-3pt" style="flex-basis:{d["pct3"]}%;" title="3 pontos: {d["p3"]} pt ({d["pct3"]}%)">{l3}</div>
            <div class="dist-seg seg-ft"  style="flex-basis:{d["pctft"]}%;" title="Büntető: {d["pft"]} pt ({d["pctft"]}%)">{lft}</div>
          </div>
        </div>'''

    if details["kg_is_home"]:
        dist_html = _dist_row(kg_short, kg_dist) + _dist_row(shorten_opponent(details["opp_team_name"]), opp_dist)
    else:
        dist_html = _dist_row(shorten_opponent(details["opp_team_name"]), opp_dist) + _dist_row(kg_short, kg_dist)

    # ─────────────────────────────────────────────────────────────
    # Érdekességek (fun facts) — egész halmaz, kis stat-tile rácsban
    # ─────────────────────────────────────────────────────────────
    home_label = v["home_label"]
    away_label = v["away_label"]

    # KG fókuszú: melyik szín lesz a "winner" — ha Közgáz van pluszban, zöld; ha az ellenfél, szürke
    def _vs_card(label, hv, av, fmt, note):
        total = (hv or 0) + (av or 0)
        if total <= 0:
            h_pct = a_pct = 50
        else:
            h_pct = round(100 * hv / total)
            a_pct = 100 - h_pct
        home_winner = hv > av
        away_winner = av > hv
        # KG zöld, ellenfél szürke; ha egyforma, mindkettő semleges
        kg_color = "#00b894"
        opp_color = "#8b8da0"
        if details["kg_is_home"]:
            h_color, a_color = kg_color, opp_color
        else:
            h_color, a_color = opp_color, kg_color
        # Highlight winner side
        h_class = "vs-side vs-winner" if home_winner else "vs-side"
        a_class = "vs-side vs-winner" if away_winner else "vs-side"
        note_html = f'<div class="vs-note">{note}</div>' if note else ''
        return f'''<div class="vs-card">
          <div class="vs-label">{label}</div>
          <div class="vs-values">
            <div class="{h_class}">
              <div class="vs-team">{home_label}</div>
              <div class="vs-val" style="color:{h_color if home_winner else 'var(--text-dim)'}">{fmt(hv)}</div>
            </div>
            <div class="{a_class}">
              <div class="vs-val" style="color:{a_color if away_winner else 'var(--text-dim)'}">{fmt(av)}</div>
              <div class="vs-team">{away_label}</div>
            </div>
          </div>
          <div class="vs-bar">
            <div class="vs-bar-fill" style="width:{h_pct}%;background:{h_color};"></div>
            <div class="vs-bar-fill" style="width:{a_pct}%;background:{a_color};"></div>
          </div>
          {note_html}
        </div>'''

    # Egy-értékű csempe (single-stat): meccs-szintű adat, nincs ellenfél-érték
    def _single_card(label, value, note=None):
        note_html = f'<div class="vs-note">{note}</div>' if note else ''
        return f'''<div class="vs-card single-stat">
          <div class="vs-label">{label}</div>
          <div class="single-val">{value}</div>
          {note_html}
        </div>'''

    # Kezdő/Pad pontok kombinált csempe (4 érték egy kártyán).
    # Ha a játékos-attribúció hiányos (starter+bench < hivatalos score), jelezzük.
    def _sb_unacc(val):
        return f' · <span style="color:var(--red);">+{val}p ?</span>' if val else ''
    def _starter_bench_card(label, sb):
        return f'''<div class="vs-card sb-card">
          <div class="vs-label">{label}</div>
          <div class="sb-rows">
            <div class="sb-row">
              <span class="sb-team">{home_label}</span>
              <span class="sb-cells">Kezdő <b>{sb["home_starter"]}p</b> · Pad <b>{sb["home_bench"]}p</b>{_sb_unacc(sb["home_unaccounted"])}</span>
            </div>
            <div class="sb-row">
              <span class="sb-team">{away_label}</span>
              <span class="sb-cells">Kezdő <b>{sb["away_starter"]}p</b> · Pad <b>{sb["away_bench"]}p</b>{_sb_unacc(sb["away_unaccounted"])}</span>
            </div>
          </div>
          {'<div class="vs-note">? = a forrásban nem azonosított pont</div>' if (sb["home_unaccounted"] or sb["away_unaccounted"]) else ''}
        </div>'''

    vs_cards_html = '<div class="vs-grid">'
    fact_card_count = 0
    for label, hv, av, fmt_key, note in v["vs_items"]:
        vs_cards_html += _vs_card(label, hv, av, FACT_FORMATS[fmt_key], note)
        fact_card_count += 1
    # Kezdő/Pad pontok csak akkor, ha van starter info és pont
    if v["starter_bench"]:
        vs_cards_html += _starter_bench_card("Kezdő / Pad pontok", v["starter_bench"])
        fact_card_count += 1
    # Vezetés-váltás csak ha van progression
    if v["has_progression"]:
        vs_cards_html += _single_card("Vezetés-váltás", v["lead_changes"], "alkalommal fordult át a meccs")
        fact_card_count += 1
    vs_cards_html += '</div>'

    facts_html = vs_cards_html
    has_facts = fact_card_count > 0

    # Quarter MVP kártyák
    qmvp_cards = ""
    for mvp in v["quarter_mvps"]:
        a_top, b_top = mvp["home"], mvp["away"]
        qmvp_cards += f'''<div class="qmvp-card">
              <div class="qmvp-q">Q{mvp["q"]}</div>
              <div class="qmvp-row"><span class="qmvp-team">{home_label}</span><span class="qmvp-player">{a_top[0]}</span><span class="qmvp-pts">{a_top[1]}p</span></div>
              <div class="qmvp-row"><span class="qmvp-team">{away_label}</span><span class="qmvp-player">{b_top[0]}</span><span class="qmvp-pts">{b_top[1]}p</span></div>
            </div>'''

    # Foul trouble timeline — Közgáz játékosok faultjai időtengelyen
    foul_rows = ""
    for row in v["foul_timeline"]:
        markers = ""
        color = "var(--red)" if row["fouled_out"] else "var(--text-dim)"
        for f in row["fouls"]:
            markers += f'<div class="foul-dot" style="left:{f["left_pct"]}%;background:{color};" title="Q{f["quarter"]} {f["minute"]}p"></div>'
        foul_rows += f'''<div class="foul-row">
          <div class="foul-pname">{row["name"]}</div>
          <div class="foul-timeline">
            <div class="foul-q-marker" style="left:25%;"></div>
            <div class="foul-q-marker" style="left:50%;"></div>
            <div class="foul-q-marker" style="left:75%;"></div>
            {markers}
            <div class="foul-count">{len(row["fouls"])}×</div>
          </div>
        </div>'''
    foul_timeline_html = ""
    if foul_rows:
        foul_timeline_html = f'''<div class="foul-tl-header">
          <span></span>
          <div class="foul-tl-quarters"><span>Q1</span><span>Q2</span><span>Q3</span><span>Q4</span></div>
        </div>
        {foul_rows}'''

    lead = v["lead"]
    if lead:
        home_name = shorten_opponent(details["team_a_name"])
        away_name = shorten_opponent(details["team_b_name"])
        home_min = round(lead["a_min"])
        away_min = round(lead["b_min"])
        tie_min = round(lead["tie_min"])
        home_color = "#00b894" if details["kg_is_home"] else "#8b8da0"
        away_color = "#8b8da0" if details["kg_is_home"] else "#00b894"
        l_home = f'{home_name} {lead["pct_a"]}%' if lead["pct_a"] >= 10 else ''
        l_away = f'{away_name} {lead["pct_b"]}%' if lead["pct_b"] >= 10 else ''
        l_tie = f'döntetlen {lead["pct_tie"]}%' if lead["pct_tie"] >= 10 else ''
        lead_html = f'''<div class="dist-bar" style="margin-top:8px;">
          <div class="dist-seg" style="background:{home_color};flex-basis:{lead["pct_a"]}%;" title="{home_name}: {home_min} perc ({lead["pct_a"]}%)">{l_home}</div>
          <div class="dist-seg" style="background:{away_color};flex-basis:{lead["pct_b"]}%;" title="{away_name}: {away_min} perc ({lead["pct_b"]}%)">{l_away}</div>
          <div class="dist-seg" style="background:#3a3c46;flex-basis:{lead["pct_tie"]}%;" title="Döntetlen: {tie_min} perc ({lead["pct_tie"]}%)">{l_tie}</div>
        </div>
        <div class="lead-note">A jegyzőkönyv perc-adatainak hiányos kitöltése miatt ez egy becslés (~5-15% pontatlanság).</div>'''
    else:
        lead_html = ""

    venue_html = f'<span> · {details["venue"]}</span>' if details["venue"] else ''
    match_time_html = f' {details["match_time"]}' if details["match_time"] else ''

    html = f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<link rel="apple-touch-icon" href="/kozgaz_logo.png">
<title>{kg_name} — {opp_name} · {md}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>
  :root {{
    --bg:#0a0b0e; --card:#151518; --card-hover:#1a1b20; --border:rgba(255,255,255,0.08);
    --accent:#C41E3A; --accent2:#00cec9; --text:#e8e8f0; --text-dim:#8b8da0;
    --green:#00b894; --red:#e17055;
  }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{ font-family:'Inter',-apple-system,sans-serif; background:var(--bg); color:var(--text); min-height:100vh; padding:24px; }}
  .container {{ max-width:1000px; margin:0 auto; }}
  .back-link {{
    display:inline-block; color:var(--text-dim); text-decoration:none;
    font-size:0.82rem; font-weight:600; margin-bottom:16px; opacity:0.7;
    transition:color 0.2s, opacity 0.2s;
  }}
  .back-link:hover {{ color:var(--accent); opacity:1; }}
  .hero {{
    background:linear-gradient(135deg,#151518 0%,#2a1218 100%);
    border:1px solid var(--border); border-radius:20px; padding:28px;
    margin-bottom:20px; position:relative; overflow:hidden;
  }}
  .hero::after {{
    content:''; position:absolute; top:-50%; right:-10%;
    width:400px; height:400px;
    background:radial-gradient(circle,rgba(196,30,58,0.18),transparent 70%);
    pointer-events:none;
  }}
  .hero-content {{ position:relative; z-index:1; text-align:center; }}
  .teams {{
    display:flex; align-items:center; justify-content:center; gap:12px;
    flex-wrap:wrap; font-size:1.1rem; font-weight:700;
    color:var(--text-dim); margin-bottom:8px;
  }}
  .teams .kg {{ color:#fff; font-size:1.25rem; }}
  .teams .sep {{ font-weight:400; }}
  .scoreline {{
    font-size:3.5rem; font-weight:900; letter-spacing:-2px;
    margin:8px 0; line-height:1;
  }}
  .scoreline .kg-score {{ color:#fff; }}
  .scoreline .opp-score {{ color:var(--text-dim); }}
  .scoreline .dash {{ color:var(--text-dim); margin:0 12px; }}
  .result-badge {{
    display:inline-block; padding:6px 18px; border-radius:8px;
    font-size:0.85rem; font-weight:800; letter-spacing:1.2px;
    background:rgba(0,184,148,0.15); color:{result_color};
    margin:8px 0;
  }}
  .meta {{ font-size:0.85rem; color:var(--text-dim); margin-top:8px; }}
  .meta .diff {{ color:{result_color}; font-weight:700; margin-left:8px; }}
  .grid-2 {{ display:grid; grid-template-columns:1fr 1fr; gap:20px; margin-bottom:20px; }}
  @media (max-width:800px) {{ .grid-2 {{ grid-template-columns:1fr; }} }}
  .card {{
    background:var(--card); border-radius:16px; padding:24px;
    border:1px solid var(--border);
  }}
  .card h3 {{
    font-size:0.78rem; text-transform:uppercase; letter-spacing:1.3px;
    color:var(--text-dim); margin-bottom:16px; font-weight:600;
  }}
  .q-table {{ width:100%; border-collapse:collapse; font-size:0.92rem; }}
  .q-table th {{
    text-align:center; padding:8px 6px; font-size:0.7rem;
    text-transform:uppercase; letter-spacing:0.6px;
    color:var(--text-dim); font-weight:600;
    border-bottom:1px solid var(--border);
  }}
  .q-table td {{
    text-align:center; padding:10px 6px;
    border-bottom:1px solid rgba(255,255,255,0.04);
  }}
  .q-table tr:last-child td {{ border-bottom:none; }}
  .q-table .team-cell {{ text-align:left; font-weight:600; }}
  .q-table .total {{ font-weight:800; color:var(--text); }}
  .q-table .kg-row .team-cell {{ color:#fff; }}
  .q-table .kg-row .total {{ color:var(--green); }}
  .q-table .opp-row {{ color:var(--text-dim); }}
  .dist-row {{
    display:grid; grid-template-columns:110px 1fr; gap:14px;
    align-items:center; margin-bottom:10px;
  }}
  @media (max-width:600px) {{ .dist-row {{ grid-template-columns:80px 1fr; gap:8px; }} }}
  .dist-label {{ color:var(--text-dim); font-weight:600; font-size:0.85rem; }}
  .dist-bar {{
    display:flex; height:34px; border-radius:8px; overflow:hidden;
    background:rgba(255,255,255,0.02);
  }}
  .dist-seg {{
    display:flex; align-items:center; justify-content:center;
    font-size:0.74rem; font-weight:700; color:#fff;
    white-space:nowrap; transition:flex-basis 0.3s;
  }}
  .dist-seg.seg-2pt {{ background:#7e6fa8; }}
  .dist-seg.seg-3pt {{ background:#c08560; }}
  .dist-seg.seg-ft  {{ background:#6b8395; }}
  .dist-legend {{
    display:flex; justify-content:center; flex-wrap:wrap; gap:14px;
    margin-top:14px;
  }}
  .dist-legend .legend-swatch.seg-2pt {{ background:#7e6fa8; }}
  .dist-legend .legend-swatch.seg-3pt {{ background:#c08560; }}
  .dist-legend .legend-swatch.seg-ft  {{ background:#6b8395; }}
  .title-note {{
    font-size:0.7rem; font-weight:500; color:var(--text-dim);
    text-transform:none; letter-spacing:0; margin-left:6px;
  }}
  .lead-note {{
    font-size:0.72rem; color:var(--text-dim); margin-top:10px;
    font-style:italic; text-align:center;
  }}
  /* Érdekességek & Fun facts — lista stílus piros bal-szegéllyel (csapat.html-lel egységes) */
  .fact-item {{
    padding:10px 14px; margin-bottom:8px;
    background:rgba(255,255,255,0.02); border-radius:10px;
    border-left:3px solid var(--accent); font-size:0.85rem;
    color:var(--text-dim); line-height:1.5;
  }}
  .fact-item b {{ color:#fff; }}
  /* VS-stílusú összehasonlítások */
  .vs-grid {{
    display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr));
    gap:10px; margin-bottom:14px;
  }}
  .vs-card {{
    background:rgba(255,255,255,0.025); border-radius:10px;
    padding:12px 14px;
  }}
  .vs-label {{
    font-size:0.65rem; color:var(--text-dim);
    text-transform:uppercase; letter-spacing:0.7px; font-weight:600;
    margin-bottom:8px;
  }}
  .vs-values {{
    display:grid; grid-template-columns:1fr 1fr; gap:8px;
    align-items:end; margin-bottom:7px;
  }}
  .vs-side {{ display:flex; flex-direction:column; gap:2px; }}
  .vs-side:nth-child(1) {{ align-items:flex-start; text-align:left; }}
  .vs-side:nth-child(2) {{ align-items:flex-end; text-align:right; }}
  .vs-team {{ font-size:0.7rem; color:var(--text-dim); font-weight:500; }}
  .vs-val {{ font-size:1.45rem; font-weight:800; line-height:1; }}
  .vs-bar {{
    display:flex; height:6px; border-radius:3px; overflow:hidden;
    background:rgba(255,255,255,0.04);
  }}
  .vs-bar-fill {{ height:100%; transition:width 0.3s; }}
  .vs-note {{
    font-size:0.68rem; color:var(--text-dim); font-style:italic;
    margin-top:6px;
  }}
  .single-val {{
    font-size:1.85rem; font-weight:800; color:var(--text);
    text-align:center; line-height:1; margin:4px 0;
  }}
  .vs-card.single-stat .vs-note {{ text-align:center; }}
  .sb-rows {{ display:flex; flex-direction:column; gap:6px; margin-top:4px; }}
  .sb-row {{
    display:flex; justify-content:space-between; align-items:baseline;
    padding:6px 8px; background:rgba(255,255,255,0.03); border-radius:6px;
  }}
  .sb-team {{ color:var(--text-dim); font-size:0.78rem; font-weight:600; }}
  .sb-cells {{ color:var(--text-dim); font-size:0.85rem; }}
  .sb-cells b {{ color:var(--text); font-weight:700; }}
  /* Negyed MVP grid */
  .qmvp-grid {{
    display:grid; grid-template-columns:repeat(auto-fit, minmax(200px, 1fr));
    gap:10px;
  }}
  .qmvp-card {{
    background:rgba(255,255,255,0.025); border-radius:10px;
    padding:12px 14px;
  }}
  .qmvp-q {{
    font-weight:800; color:var(--text-dim);
    font-size:0.72rem; letter-spacing:1px; margin-bottom:8px;
  }}
  .qmvp-row {{
    display:grid; grid-template-columns:auto 1fr auto; gap:8px;
    font-size:0.8rem; padding:2px 0;
  }}
  .qmvp-team {{ color:var(--text-dim); font-size:0.72rem; min-width:60px; }}
  .qmvp-player {{ color:var(--text); font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
  .qmvp-pts {{ color:var(--green); font-weight:700; }}
  .qmvp-row:nth-child(3) .qmvp-pts {{ color:var(--text-dim); }}
  /* Foul timeline */
  .foul-tl-header {{
    display:grid; grid-template-columns:170px 1fr; gap:10px;
    font-size:0.7rem; color:var(--text-dim); margin-bottom:6px;
    text-transform:uppercase; letter-spacing:0.6px;
  }}
  .foul-tl-quarters {{
    display:grid; grid-template-columns:repeat(4, 1fr);
    text-align:center;
  }}
  .foul-row {{
    display:grid; grid-template-columns:170px 1fr; gap:10px;
    align-items:center; padding:6px 0;
  }}
  .foul-pname {{
    font-size:0.78rem; font-weight:600; color:var(--text);
    overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  }}
  .risk-badge {{
    font-size:0.6rem; padding:1px 6px; border-radius:4px;
    background:rgba(225,112,85,0.18); color:var(--red);
    font-weight:700; letter-spacing:0.5px; text-transform:uppercase;
  }}
  .foul-timeline {{
    position:relative; height:22px; background:rgba(255,255,255,0.03);
    border-radius:5px;
  }}
  .foul-dot {{
    position:absolute; top:50%; transform:translate(-50%,-50%);
    width:10px; height:10px; border-radius:50%;
    box-shadow:0 0 0 2px var(--card);
  }}
  .foul-q-marker {{
    position:absolute; top:0; bottom:0; width:1px;
    background:rgba(255,255,255,0.07);
  }}
  .foul-count {{
    position:absolute; right:-26px; top:50%; transform:translateY(-50%);
    font-size:0.7rem; color:var(--text-dim); font-weight:600;
  }}
  @media (max-width:600px) {{
    .foul-tl-header, .foul-row {{ grid-template-columns:100px 1fr; }}
    .foul-pname {{ font-size:0.7rem; }}
  }}
  .chart-legend {{
    display:flex; justify-content:center; gap:18px;
    margin:-4px 0 12px;
  }}
  .legend-item {{
    display:inline-flex; align-items:center; gap:8px;
    padding:5px 12px; border-radius:8px;
    background:rgba(255,255,255,0.03);
    font-size:0.82rem; font-weight:600;
    color:var(--text);
    cursor:pointer; user-select:none;
    transition:opacity 0.18s, background 0.18s;
  }}
  .legend-item:hover {{ background:rgba(255,255,255,0.06); }}
  .legend-item.hidden {{ opacity:0.4; text-decoration:line-through; }}
  .legend-swatch {{
    display:inline-block; width:14px; height:14px;
    border-radius:3px;
  }}
  .game-log-wrap {{ overflow-x:auto; -webkit-overflow-scrolling:touch; }}
  .box-score {{ width:100%; border-collapse:collapse; font-size:0.85rem; }}
  .box-score th {{
    text-align:left; font-size:0.66rem; text-transform:uppercase;
    letter-spacing:0.8px; color:var(--text-dim);
    padding:8px 8px; border-bottom:1px solid var(--border); font-weight:600;
    white-space:nowrap;
  }}
  .box-score th:not(:first-child) {{ text-align:center; }}
  .box-score td {{
    padding:9px 8px; border-bottom:1px solid rgba(255,255,255,0.04);
    text-align:center; white-space:nowrap;
  }}
  .box-score td.pname {{ text-align:left; font-weight:600; }}
  .box-score td.starter-cell {{ width:20px; padding-right:0; }}
  .box-score .starter-mark {{
    display:inline-block; width:14px; height:14px; line-height:14px;
    font-weight:800; font-size:0.85rem; color:var(--green);
  }}
  .box-score td.special-cell {{ text-align:left; }}
  .box-score .foul-badge {{
    display:inline-block; padding:2px 6px; border-radius:5px;
    font-size:0.65rem; font-weight:800; letter-spacing:0.5px;
    margin-right:4px;
  }}
  .box-score .foul-badge.tech {{
    background:rgba(225,112,85,0.18); color:var(--red);
  }}
  .box-score .foul-badge.unsport {{
    background:rgba(225,112,85,0.32); color:#fff;
  }}
  .box-score tr:last-child td {{ border-bottom:none; }}
  .box-score tr:hover {{ background:rgba(196,30,58,0.05); }}
  .box-score tr.totals td {{
    font-weight:800; padding-top:12px; padding-bottom:12px;
    background:rgba(255,255,255,0.03);
    border-top:2px solid var(--border);
    border-bottom:none;
  }}
  .box-score tr.totals:hover {{ background:rgba(255,255,255,0.03); }}
  .box-score tr.totals td.pname {{
    color:var(--text-dim); text-transform:uppercase;
    font-size:0.7rem; letter-spacing:1px;
  }}
  .opp-stats {{
    display:grid; grid-template-columns:repeat(4, 1fr); gap:12px;
    margin-bottom:12px;
  }}
  .opp-stat {{
    background:rgba(255,255,255,0.02); border-radius:10px;
    padding:14px 10px; text-align:center;
  }}
  .opp-stat .lbl {{ font-size:0.65rem; color:var(--text-dim);
    text-transform:uppercase; letter-spacing:0.6px; margin-bottom:6px; }}
  .opp-stat .val {{ font-size:1.4rem; font-weight:700; }}
  .opp-top {{
    background:rgba(255,255,255,0.02); border-radius:10px;
    padding:12px 14px; font-size:0.88rem;
    border-left:3px solid var(--text-dim);
  }}
  .opp-top .lbl {{ color:var(--text-dim); font-weight:500; }}
  .opp-top .val {{ color:#fff; font-weight:700; margin-left:6px; }}
  .opp-top .pts {{ color:var(--text-dim); margin-left:8px; }}
  .empty-state {{
    color:var(--text-dim); font-size:0.85rem; font-style:italic;
    padding:16px 0; text-align:center;
  }}
  .box-warn {{
    margin-top:12px; padding:10px 14px; border-radius:8px;
    background:rgba(225,112,85,0.08); border-left:3px solid var(--red);
    color:var(--text-dim); font-size:0.78rem; line-height:1.5;
  }}
  .chart-wrap {{ position:relative; width:100%; height:200px; margin-top:12px; }}
  @media (max-width:600px) {{
    body {{ padding:12px; }}
    .scoreline {{ font-size:2.4rem; }}
    .opp-stats {{ grid-template-columns:1fr 1fr; }}
  }}
  {NAV_CSS}
</style>
</head>
<body>
<div class="container">
{_nav_html(active_key=team_key, depth=2)}
<a href="../csapat.html" class="back-link">&larr; Csapat dashboard</a>

<div class="hero">
  <div class="hero-content">
    <div class="teams">
      <span class="{'kg' if kg_is_home else ''}">{details['team_a_name']}</span>
      <span class="sep">vs</span>
      <span class="{'kg' if not kg_is_home else ''}">{details['team_b_name']}</span>
    </div>
    <div class="scoreline">
      <span class="{'kg-score' if kg_is_home else 'opp-score'}">{details['score_a'] or 0}</span>
      <span class="dash">—</span>
      <span class="{'kg-score' if not kg_is_home else 'opp-score'}">{details['score_b'] or 0}</span>
    </div>
    <div class="result-badge">{result_label}</div>
    <div class="meta">{date_hu}{match_time_html}{venue_html}<span class="diff">{diff_str}</span></div>
  </div>
</div>

{f'''<div class="card" style="margin-bottom:20px;">
  <h3>Eredmény alakulása</h3>
  <div class="chart-legend" id="chartLegend">
    <span class="legend-item" data-idx="0" title="Kattintással be/ki"><span class="legend-swatch" style="background:{"#00b894" if details["kg_is_home"] else "#8b8da0"}"></span>{shorten_opponent(details["team_a_name"])}</span>
    <span class="legend-item" data-idx="1" title="Kattintással be/ki"><span class="legend-swatch" style="background:{"#8b8da0" if details["kg_is_home"] else "#00b894"}"></span>{shorten_opponent(details["team_b_name"])}</span>
  </div>
  <div class="chart-wrap" style="height:340px;"><canvas id="progressChart"></canvas></div>
  <div style="margin-top:14px;">{q_html}</div>
</div>''' if progression else (f'''<div class="card" style="margin-bottom:20px;">
  <h3>Negyedenkénti bontás</h3>
  {q_html}
</div>''' if q_rows else '')}

{f'''<div class="card" style="margin-bottom:20px;">
  <h3>Érdekességek & Fun facts</h3>
  {facts_html}
</div>''' if has_facts else ''}

{f'''<div class="card" style="margin-bottom:20px;">
  <h3>Negyed MVP-k</h3>
  <div class="qmvp-grid">{qmvp_cards}</div>
</div>''' if qmvp_cards else ''}

{f'''<div class="card" style="margin-bottom:20px;">
  <h3>Pontszerzés megoszlása</h3>
  {dist_html}
  <div class="dist-legend">
    <span class="legend-item"><span class="legend-swatch seg-2pt"></span>2 pontos</span>
    <span class="legend-item"><span class="legend-swatch seg-3pt"></span>3 pontos</span>
    <span class="legend-item"><span class="legend-swatch seg-ft"></span>Büntető</span>
  </div>
</div>''' if (kg_dist or opp_dist) else ''}

{f'''<div class="card" style="margin-bottom:20px;">
  <h3>Vezetési idő <span class="title-note">(becslés)</span></h3>
  {lead_html}
</div>''' if lead_html else ''}

{f'''<div class="card" style="margin-bottom:20px;">
  <h3>Hibák alakulása <span class="title-note">({kg_short} játékosok)</span></h3>
  {foul_timeline_html}
</div>''' if foul_timeline_html else ''}

<div class="card">
  <h3>{kg_short} játékosok</h3>
  {kg_html}
</div>

</div>
<script>
Chart.defaults.color='#8b8da0';
Chart.defaults.borderColor='rgba(255,255,255,0.06)';
Chart.defaults.font.family="'Inter',sans-serif";
{f'''
const kgProg = {json.dumps(kg_prog_pts)};
const oppProg = {json.dumps(opp_prog_pts)};
const qTicks = {json.dumps(q_ticks)};
const qMarkers = {json.dumps(q_markers)};
const eventInfo = {json.dumps(event_info)};
const qTickValues = qTicks.map(t => t.x);
const qTickLabels = {{}};
qTicks.forEach(t => {{ qTickLabels[t.x] = t.label; }});

// Custom plugin: negyed-vég jelölők (függőleges szaggatott vonal + eredmény badge)
const quarterMarkerPlugin = {{
  id: 'quarterMarker',
  afterDatasetsDraw(chart) {{
    const {{ctx, chartArea: {{top, bottom}}, scales: {{x, y}}}} = chart;
    if (!qMarkers || !qMarkers.length) return;
    ctx.save();
    qMarkers.forEach((m, idx) => {{
      // Skip the last quarter end (it's just the final score, shown in hero)
      if (idx === qMarkers.length - 1) return;
      const px = x.getPixelForValue(m.x);
      // Függőleges szaggatott vonal
      ctx.strokeStyle = 'rgba(255,255,255,0.18)';
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(px, top);
      ctx.lineTo(px, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      // Badge tetején: "Q1 vége · 15–15" (hazai–vendég)
      const text = 'Q'+m.q+' vége · '+m.home+'–'+m.away;
      ctx.font = '600 10px Inter, sans-serif';
      const padX = 6, padY = 3;
      const tw = ctx.measureText(text).width;
      const bx = px - tw/2 - padX;
      const by = top + 4;
      // Háttér (semleges sötétszürke)
      ctx.fillStyle = 'rgba(45,47,56,0.95)';
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(bx, by, tw + padX*2, 18, 6) : ctx.rect(bx, by, tw + padX*2, 18);
      ctx.fill();
      // Szöveg
      ctx.fillStyle = '#e8e8f0';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, px - tw/2, by + 9);
    }});
    ctx.restore();
  }}
}};

const kgDs = {{label:{json.dumps(kg_short)}, data:[], borderColor:'#00b894', backgroundColor:'rgba(0,184,148,0.05)', borderWidth:2.5, pointRadius:0, pointHoverRadius:4, stepped:'after', fill:false}};
const oppDs = {{label:{json.dumps(shorten_opponent(details["opp_team_name"]))}, data:[], borderColor:'#8b8da0', backgroundColor:'rgba(139,141,160,0.05)', borderWidth:2.5, pointRadius:0, pointHoverRadius:4, stepped:'after', fill:false}};
const datasetsOrdered = {'[kgDs, oppDs]' if details["kg_is_home"] else '[oppDs, kgDs]'};

// Animáció: negyed-határok seq értékei (pause pontok)
const qBoundarySeqs = qMarkers.filter((_,i) => i < qMarkers.length - 1).map(m => m.x);
let animVisibleMarkers = 0;

const quarterMarkerAnimPlugin = {{
  id: 'quarterMarkerAnim',
  afterDatasetsDraw(chart) {{
    const {{ctx, chartArea: {{top, bottom}}, scales: {{x, y}}}} = chart;
    if (!qMarkers || !qMarkers.length) return;
    ctx.save();
    const visibleCount = Math.min(animVisibleMarkers, qMarkers.length - 1);
    for (let idx = 0; idx < visibleCount; idx++) {{
      const m = qMarkers[idx];
      const px = x.getPixelForValue(m.x);
      ctx.strokeStyle = 'rgba(255,255,255,0.18)';
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(px, top);
      ctx.lineTo(px, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      const text = 'Q'+m.q+' vége · '+m.home+'–'+m.away;
      ctx.font = '600 10px Inter, sans-serif';
      const padX = 6;
      const tw = ctx.measureText(text).width;
      const bx = px - tw/2 - padX;
      const by = top + 4;
      ctx.fillStyle = 'rgba(45,47,56,0.95)';
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(bx, by, tw + padX*2, 18, 6) : ctx.rect(bx, by, tw + padX*2, 18);
      ctx.fill();
      ctx.fillStyle = '#e8e8f0';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, px - tw/2, by + 9);
    }}
    ctx.restore();
  }}
}};

const progressChart = new Chart(document.getElementById('progressChart').getContext('2d'), {{
  type:'line',
  data:{{ datasets: datasetsOrdered }},
  plugins: [quarterMarkerAnimPlugin],
  options:{{
    animation: false,
    responsive:true, maintainAspectRatio:false,
    layout: {{padding: {{top: 22}}}},
    interaction:{{mode:'index', intersect:false}},
    plugins:{{
      legend:{{display:false}},
      tooltip:{{
        callbacks:{{
          title: ctx => {{
            const seq = ctx[0].parsed.x;
            const ev = eventInfo[seq];
            if (ev) return 'Q'+ev.q+' · '+ev.team+' · '+ev.player+' ('+ev.pts+'p '+ev.shot+')';
            return 'Esemény #'+seq;
          }}
        }}
      }}
    }},
    scales:{{
      y:{{beginAtZero:true, suggestedMax:{max_y}, grid:{{color:'rgba(255,255,255,0.04)'}}}},
      x:{{
        type:'linear', beginAtZero:true, max:{max_x},
        grid:{{color:'rgba(255,255,255,0.04)'}},
        ticks:{{
          autoSkip:false,
          callback: function(val) {{ return qTickLabels[val] || ''; }},
          font:{{size:11, weight:'600'}}
        }},
        afterBuildTicks: scale => {{ scale.ticks = qTickValues.map(v => ({{value:v}})); }}
      }}
    }}
  }}
}});

// Progresszív animáció: adatpontok megjelenítése negyed-szünetekkel
(function animateChart() {{
  const SPEED = 35;
  const Q_PAUSE = 1500;
  const kgHome = {'true' if details["kg_is_home"] else 'false'};
  const ds0 = kgHome ? kgProg : oppProg;
  const ds1 = kgHome ? oppProg : kgProg;
  let i = 0;
  let qIdx = 0;

  function addNext() {{
    if (i >= ds0.length) return;
    datasetsOrdered[0].data.push(ds0[i]);
    if (i < ds1.length) datasetsOrdered[1].data.push(ds1[i]);
    progressChart.update('none');
    i++;
    const curSeq = ds0[i-1] ? ds0[i-1].x : 0;
    if (qIdx < qBoundarySeqs.length && curSeq >= qBoundarySeqs[qIdx]) {{
      animVisibleMarkers = qIdx + 1;
      progressChart.update('none');
      qIdx++;
      setTimeout(addNext, Q_PAUSE);
    }} else {{
      setTimeout(addNext, SPEED);
    }}
  }}
  // IntersectionObserver: animáció indul amint a chart bármennyire is látható
  const el = document.getElementById('progressChart');
  let started = false;
  function startOnce() {{ if (!started) {{ started = true; addNext(); }} }}
  if (el && 'IntersectionObserver' in window) {{
    const obs = new IntersectionObserver((entries) => {{
      if (entries[0].isIntersecting) {{ obs.disconnect(); startOnce(); }}
    }}, {{threshold: 0}});
    obs.observe(el.closest('.card') || el);
  }}
  setTimeout(startOnce, 2000);
}})();

// Custom legend kattintás: csapat toggle (Chart.js default legend kikapcsolva)
document.querySelectorAll('#chartLegend .legend-item').forEach(el => {{
  el.addEventListener('click', () => {{
    const idx = parseInt(el.dataset.idx, 10);
    const meta = progressChart.getDatasetMeta(idx);
    meta.hidden = meta.hidden === null ? !progressChart.data.datasets[idx].hidden : !meta.hidden;
    el.classList.toggle('hidden', meta.hidden);
    progressChart.update();
  }});
}});
''' if progression else ''}
</script>
</body>
</html>"""
    return html


def _ics_subscribe_card(team_key):
    """Feliratkozás-kártya a naptár-oldalra. team_key → az .ics filenév."""
    ics_url_https = f"https://www.kozgazkosar.hu/{team_key}.ics"
    ics_url_webcal = f"webcal://www.kozgazkosar.hu/{team_key}.ics"
    # Google Calendar "add by URL" — a cid= értéket URL-encode-elve, webcal:// URL-lel
    # (Google Calendar így ismeri fel megbízhatóan)
    gcal_url = "https://calendar.google.com/calendar/r?cid=" + urllib.parse.quote(ics_url_webcal, safe="")
    # Outlook.com — a rru=addsubscription forma (URL-encode kell)
    outlook_url = (
        "https://outlook.live.com/owa?path=/calendar/action/compose&rru=addsubscription"
        "&url=" + urllib.parse.quote(ics_url_https, safe="") +
        "&name=" + urllib.parse.quote("Közgáz B", safe="")
    )
    return f'''
  <div class="ics-card">
    <div class="ics-title">📅 Naptár feliratkozás</div>
    <div class="ics-desc">Kösd össze a naptárad — új meccsek automatikusan felkerülnek. Egy kattintás:</div>
    <div class="ics-btns">
      <a class="ics-btn ics-apple" href="{ics_url_webcal}" title="iPhone / Mac / Apple Calendar">🍎 Apple Calendar</a>
      <a class="ics-btn ics-google" href="{gcal_url}" target="_blank" rel="noopener" title="Google Calendar">🅶 Google Calendar</a>
      <a class="ics-btn ics-outlook" href="{outlook_url}" target="_blank" rel="noopener" title="Outlook.com">🅾 Outlook</a>
    </div>
    <div class="ics-manual">
      Vagy manuális URL <span class="ics-hint">(Feliratkozás / Subscribe funkcióval)</span>:
      <div class="ics-url-row">
        <code class="ics-url" id="icsUrl">{ics_url_https}</code>
        <button class="ics-copy" onclick="navigator.clipboard.writeText('{ics_url_https}');this.textContent='✓';setTimeout(()=>this.textContent='📋',1500)" title="Másolás">📋</button>
      </div>
    </div>
  </div>
  <style>
    .ics-card {{
      background:linear-gradient(135deg,rgba(196,30,58,0.08) 0%,rgba(0,206,201,0.04) 100%);
      border:1px solid rgba(196,30,58,0.25); border-radius:14px;
      padding:18px 22px; margin:16px 0;
    }}
    .ics-title {{ font-weight:800; font-size:1.05rem; margin-bottom:4px; color:#fff; }}
    .ics-desc {{ font-size:0.85rem; color:var(--text-dim); margin-bottom:12px; }}
    .ics-btns {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px; }}
    .ics-btn {{
      display:inline-block; padding:9px 14px; border-radius:8px;
      background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.12);
      color:var(--text); text-decoration:none; font-size:0.85rem; font-weight:600;
      transition:all 0.15s;
    }}
    .ics-btn:hover {{ background:var(--accent); border-color:var(--accent); color:#fff; transform:translateY(-1px); }}
    .ics-manual {{ font-size:0.75rem; color:var(--text-dim); }}
    .ics-hint {{ opacity:0.7; font-style:italic; }}
    .ics-url-row {{
      display:flex; align-items:center; gap:6px; margin-top:6px;
      background:rgba(0,0,0,0.3); border-radius:6px; padding:6px 10px;
    }}
    .ics-url {{
      flex:1; font-family:'SF Mono',Menlo,Consolas,monospace; font-size:0.72rem;
      color:var(--accent2); overflow-x:auto; white-space:nowrap;
    }}
    .ics-copy {{
      background:transparent; border:none; cursor:pointer; font-size:1rem; padding:2px 8px;
    }}
    .ics-copy:hover {{ background:rgba(255,255,255,0.08); border-radius:4px; }}
    @media (max-width:600px) {{
      .ics-btns {{ flex-direction:column; }}
      .ics-btn {{ width:100%; text-align:center; }}
    }}
  </style>
'''


def _ics_escape(s):
    """Escape a string for iCalendar TEXT fields (RFC 5545)."""
    if s is None:
        return ""
    return (str(s).replace("\\", "\\\\")
                    .replace(";", "\\;")
                    .replace(",", "\\,")
                    .replace("\n", "\\n")
                    .replace("\r", ""))


def generate_training_dates(cfg, match_dates=None):
    """Visszaad egy list-et (date, datetime_start) tuple-ökkel az edzés-alkalmakra.

    A cfg['training_schedule']['days'] alapján (heti napok), season_start-tól season_end-ig,
    kihagyva az exceptions dátumokat ÉS azokat a napokat amikor meccs van (match_dates).
    """
    ts = cfg.get("training_schedule")
    if not ts:
        return []
    try:
        d_start = datetime.strptime(ts["season_start"], "%Y-%m-%d").date()
        d_end = datetime.strptime(ts["season_end"], "%Y-%m-%d").date()
    except (KeyError, ValueError):
        return []
    days = set(ts.get("days", []))
    start_h, start_m = ts.get("start_time", (20, 0))
    exceptions = set(ts.get("exceptions", []))
    match_dates = set(match_dates or [])

    results = []
    d = d_start
    while d <= d_end:
        if d.weekday() in days:
            date_str = d.strftime("%Y-%m-%d")
            if date_str not in exceptions and date_str not in match_dates:
                dt_start = datetime(d.year, d.month, d.day, start_h, start_m)
                results.append((d, dt_start))
        d += timedelta(days=1)
    return results


SCHEDULE_JSON_VERSION = 1


def generate_schedule_json(matches, cfg, team_key):
    """A sorsolás géppel olvasható formában (JSON) a Gametime app MKOSZ-importjához.
    Csak a mkosz.hu-ról scrape-elt adatból készül (DB fallbacknél nem írjuk,
    így a legutóbbi jó állapot marad kint). A meccs-mezők a scraper kimenetével
    egyeznek; az időpont budapesti helyi idő.
    """
    out = []
    for m in sorted(matches, key=lambda x: (x["date"], x["time"] or "")):
        mid = m.get("match_id")
        out.append({
            "match_id": mid,
            "competition": mid.rsplit("_", 1)[0] if mid else None,
            "competition_label": m.get("comp_label") or cfg.get("group_name"),
            "is_cup": bool(m.get("is_cup")),
            "date": m["date"],
            "time": m["time"] or None,
            "home_team": m["home_team"],
            "away_team": m["away_team"],
            "is_home": m["is_home"],
            "venue": m["venue"] or None,
            "played": m["played"],
            "home_score": m["home_score"],
            "away_score": m["away_score"],
        })
    return json.dumps({
        "version": SCHEDULE_JSON_VERSION,
        "team": team_key,
        "team_name": cfg["team_name"],
        "season": cfg.get("mkosz_season"),
        "timezone": "Europe/Budapest",
        "generated_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "matches": out,
    }, ensure_ascii=False, indent=2) + "\n"


def generate_ics(matches, cfg):
    """Egy .ics naptár-fájlt generál a csapat meccseiből (RFC 5545).
    A naptár-appok (Apple / Google / Outlook) automatikusan frissítik ha
    'feliratkozás'-ként adják hozzá a webcal:// URL-t.
    """
    team_short = cfg["team_short"]
    team_name = cfg["team_name"]
    now_utc = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//kozgazkosar.hu//{team_short} Naptár//HU",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(team_name)} — meccsek",
        "X-WR-TIMEZONE:Europe/Budapest",
        f"X-WR-CALDESC:{_ics_escape(team_name)} bajnoki + kupa meccsek. Napi frissítés a kozgazkosar.hu-ról.",
        # Európai időzóna definíció (Apple/Google elfogadja e nélkül is, de biztos ami biztos)
        "BEGIN:VTIMEZONE",
        "TZID:Europe/Budapest",
        "BEGIN:STANDARD",
        "DTSTART:19701025T030000",
        "TZOFFSETFROM:+0200",
        "TZOFFSETTO:+0100",
        "TZNAME:CET",
        "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10",
        "END:STANDARD",
        "BEGIN:DAYLIGHT",
        "DTSTART:19700329T020000",
        "TZOFFSETFROM:+0100",
        "TZOFFSETTO:+0200",
        "TZNAME:CEST",
        "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=3",
        "END:DAYLIGHT",
        "END:VTIMEZONE",
    ]

    for m in matches:
        date_str = m.get("date")
        if not date_str:
            continue
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            continue

        # Időpont — ha nincs, alapból 18:00
        time_str = (m.get("time") or "").strip()
        try:
            if ":" in time_str:
                hh, mm = time_str.split(":")[:2]
                start_h, start_m = int(hh), int(mm)
            else:
                start_h, start_m = 18, 0
        except (ValueError, TypeError):
            start_h, start_m = 18, 0

        dt_start = datetime(d.year, d.month, d.day, start_h, start_m)
        # 2 óra alapértelmezett hossz
        dt_end = dt_start.replace(hour=(start_h + 2) % 24)
        if start_h + 2 >= 24:
            dt_end = dt_end.replace(day=d.day + 1) if d.day < 28 else dt_start

        home_team = m.get("home_team") or ""
        away_team = m.get("away_team") or ""
        is_home = m.get("is_home", False)
        venue = m.get("venue") or ""
        played = m.get("played", False)
        hs = m.get("home_score")
        as_ = m.get("away_score")

        # SUMMARY: 🏀 team_short vs/@ opp (score if played)
        opp = away_team if is_home else home_team
        if is_home:
            matchup = f"{team_short} vs {opp}"
        else:
            matchup = f"{team_short} @ {opp}"
        summary_parts = ["🏀", matchup]
        if played and hs is not None and as_ is not None:
            summary_parts.append(f"({hs}-{as_})")
        summary = " ".join(summary_parts)

        # UID egyedi (deterministic: date + teams)
        uid_seed = f"{date_str}-{home_team[:8]}-{away_team[:8]}".replace(" ", "").replace("/", "")
        uid = f"{uid_seed}@kozgazkosar.hu"

        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{now_utc}",
            f"DTSTART;TZID=Europe/Budapest:{dt_start.strftime('%Y%m%dT%H%M%S')}",
            f"DTEND;TZID=Europe/Budapest:{dt_end.strftime('%Y%m%dT%H%M%S')}",
            f"SUMMARY:{_ics_escape(summary)}",
        ])
        if venue:
            lines.append(f"LOCATION:{_ics_escape(venue)}")
        desc = f"{home_team} vs {away_team}"
        if played and hs is not None:
            desc += f"\\nEredmény: {hs}-{as_}"
        desc += "\\nRészletek: https://www.kozgazkosar.hu/dashboards/"
        lines.append(f"DESCRIPTION:{desc}")
        lines.append("STATUS:CONFIRMED")
        lines.append("END:VEVENT")

    # --- EDZÉSEK ---
    ts = cfg.get("training_schedule")
    if ts:
        match_dates = {m.get("date") for m in matches if m.get("date")}
        dur_min = ts.get("duration_min", 90)
        loc = ts.get("location", "")
        for d, dt_start in generate_training_dates(cfg, match_dates=match_dates):
            dt_end = dt_start + timedelta(minutes=dur_min)
            uid = f"training-{d.strftime('%Y%m%d')}-{team_short.replace(' ','')}@kozgazkosar.hu"
            lines.extend([
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{now_utc}",
                f"DTSTART;TZID=Europe/Budapest:{dt_start.strftime('%Y%m%dT%H%M%S')}",
                f"DTEND;TZID=Europe/Budapest:{dt_end.strftime('%Y%m%dT%H%M%S')}",
                f"SUMMARY:🏋️ {_ics_escape(team_short)} edzés",
            ])
            if loc:
                lines.append(f"LOCATION:{_ics_escape(loc)}")
            lines.append("DESCRIPTION:Heti edzés (kedd + csütörtök).\\nMeccsnapokon automatikusan lemondva.")
            lines.append("STATUS:CONFIRMED")
            lines.append("TRANSP:OPAQUE")
            lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def generate_calendar(matches, cfg, team_key=None):
    """Generate calendar HTML page. matches = list of dicts from scrape or DB."""
    # Parse matches into dict keyed by (year, month, day)
    match_by_date = {}
    for m in matches:
        d = datetime.strptime(m["date"], "%Y-%m-%d").date()
        is_home = m["is_home"]
        opponent = m["away_team"] if is_home else m["home_team"]
        opp_short = calendar_short_name(opponent)
        display_opp = opp_short if is_home else f"@{opp_short}"

        if m["played"] and m["home_score"] is not None:
            our_score = m["home_score"] if is_home else m["away_score"]
            opp_score = m["away_score"] if is_home else m["home_score"]
            is_win = our_score > opp_score
            score_str = f"{our_score}-{opp_score}"
        else:
            is_win = None
            score_str = None

        match_by_date[(d.year, d.month, d.day)] = {
            "opp": display_opp,
            "time": m.get("time", ""),
            "score": score_str,
            "win": is_win,
            "home": is_home,
            "played": m["played"],
            "is_cup": m.get("is_cup", False),
        }

    # Edzések (kedd + csütörtök, meccsnapokon automatikusan kihagyva).
    # Csak a meccs-hónap tartományon belül jelenítjük meg, hogy ne lógjunk
    # hónapokkal a legutolsó meccs után egy üres tervezett szezon-végig.
    match_dates_set = {m["date"] for m in matches if m.get("date")}
    training_dates = {}
    ts = cfg.get("training_schedule")
    if ts and match_dates_set:
        time_str = f"{ts['start_time'][0]:02d}:{ts['start_time'][1]:02d}"
        # Az edzés-tartomány: season_start-tól az utolsó meccsig
        # (így minden edzés meglátszik a szezon elejétől, még ha az első meccs
        # csak pár héttel később van)
        season_start = ts.get("season_start", min(match_dates_set))
        max_d = max(match_dates_set)
        for d, _dt in generate_training_dates(cfg, match_dates=match_dates_set):
            ds = d.strftime("%Y-%m-%d")
            if season_start <= ds <= max_d:
                training_dates[ds] = time_str

    # Use shared calendar builder
    months_html, calendar_js = _build_calendar_grid(match_by_date, multi_team=False, training_dates=training_dates)

    # Summary stats
    played = [m for m in matches if m["played"] and m["home_score"] is not None]
    upcoming_count = len(matches) - len(played)
    total = len(matches)
    wins = sum(1 for m in played if (m["home_score"] > m["away_score"]) == m["is_home"])
    losses = len(played) - wins
    home_played = [m for m in played if m["is_home"]]
    away_played = [m for m in played if not m["is_home"]]
    home_w = sum(1 for m in home_played if m["home_score"] > m["away_score"])
    home_l = len(home_played) - home_w
    away_w = sum(1 for m in away_played if m["away_score"] > m["home_score"])
    away_l = len(away_played) - away_w
    upcoming_html = f'<div class="header-stat"><div class="val accent">{upcoming_count}</div><div class="label">Hátralévő</div></div>' if upcoming_count else ""

    return f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<link rel="apple-touch-icon" href="/kozgaz_logo.png">
<title>{cfg["team_short"]} — Menetrend 2026/27</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&display=swap');
:root {{
  --bg:#0a0b0e; --card:#151518; --card-hover:#1e1e24;
  --accent:#C41E3A; --accent2:#00cec9; --accent3:#ff6b6b; --accent4:#fdcb6e;
  --green:#00b894; --red:#e17055;
  --text:#e8e8f0; --text-dim:#8b8da0;
  --border:rgba(255,255,255,0.06);
}}
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:'Inter',-apple-system,sans-serif;background:var(--bg);color:var(--text);min-height:100vh;padding:24px}}
.dashboard{{max-width:960px;margin:0 auto}}
{NAV_CSS}

/* Header */
.header{{
  background:linear-gradient(135deg,#151518 0%,#2a1218 50%,#1a1518 100%);
  border-radius:20px;padding:32px 28px;margin-bottom:28px;
  border:1px solid var(--border);position:relative;overflow:hidden;
  display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:20px;
}}
.header::after{{
  content:'';position:absolute;top:-50%;right:-20%;width:60%;height:200%;
  background:radial-gradient(circle,rgba(196,30,58,.12) 0%,transparent 70%);pointer-events:none;
}}
.header h1{{
  font-size:2rem;font-weight:900;letter-spacing:-.5px;
  background:linear-gradient(135deg,#fff 30%,var(--accent) 100%);
  -webkit-background-clip:text;-webkit-text-fill-color:transparent;
}}
.header .subtitle{{color:var(--text-dim);font-size:.85rem;margin-top:4px}}
.header .subtitle span{{color:var(--accent2);font-weight:600}}
.header-stats{{display:flex;gap:24px;position:relative;z-index:1}}
.header-stat{{text-align:center}}
.header-stat .val{{font-size:1.8rem;font-weight:800}}
.header-stat .label{{font-size:.7rem;color:var(--text-dim);text-transform:uppercase;letter-spacing:.8px;margin-top:2px}}
.green{{color:var(--green)}} .red{{color:var(--red)}} .accent{{color:var(--accent)}}

/* Record badges */
.record-row{{
  display:flex;gap:16px;justify-content:center;flex-wrap:wrap;
  margin-bottom:28px;
}}
.record-badge{{
  background:var(--card);border:1px solid var(--border);border-radius:12px;
  padding:10px 20px;font-size:.8rem;display:flex;align-items:center;gap:8px;
}}
.record-badge .rval{{font-weight:800;font-size:1rem}}

{CALENDAR_CSS}

/* Responsive header */
@media(max-width:900px){{
  .header{{flex-direction:column;text-align:center}}
  .header-stats{{justify-content:center}}
}}
@media(max-width:600px){{
  body{{padding:12px}}
  .header h1{{font-size:1.4rem}}
  .header-stat .val{{font-size:1.3rem}}
}}
</style>
</head>
<body>
<div class="dashboard">
  {_nav_html(active_key=team_key, depth=1)}
  <a href="index.html" class="back-link">&larr; Csapat áttekintő</a>
  <div class="header">
    <div>
      <h1>Menetrend</h1>
      <div class="subtitle">{cfg["team_name"]} &nbsp;|&nbsp; <span>{cfg["group_name"]}</span> &nbsp;|&nbsp; 2026/27 szezon</div>
    </div>
    <div class="header-stats">
      <div class="header-stat"><div class="val green">{wins}</div><div class="label">Győzelem</div></div>
      <div class="header-stat"><div class="val red">{losses}</div><div class="label">Vereség</div></div>
      <div class="header-stat"><div class="val accent">{total}</div><div class="label">Meccs</div></div>
      {upcoming_html}
    </div>
  </div>
  <div class="record-row">
    <div class="record-badge">Hazai <span class="rval green">{home_w}W</span>–<span class="rval red">{home_l}L</span></div>
    <div class="record-badge">Idegen <span class="rval green">{away_w}W</span>–<span class="rval red">{away_l}L</span></div>
  </div>
  {_ics_subscribe_card(team_key or 'kozgaz-b')}
  <div class="cal-legend">
    <span class="legend-item"><span class="lgn-swatch" style="background:var(--home-accent)"></span> Hazai</span>
    <span class="legend-item"><span class="lgn-swatch" style="background:var(--away-accent)"></span> Idegen</span>
    <span class="legend-item"><span class="lgn-swatch" style="background:var(--cup-accent)"></span> Kupa</span>
    <span class="legend-item" style="color:#fdcb6e;">▨ Edzés</span>
    <span class="legend-item"><span class="match-badge w" style="font-size:.65rem">W</span> Győzelem</span>
    <span class="legend-item"><span class="match-badge l" style="font-size:.65rem">L</span> Vereség</span>
  </div>
  <style>
    .lgn-swatch {{
      display:inline-block; width:12px; height:12px; border-radius:3px;
      vertical-align:middle; margin-right:4px;
    }}
  </style>
  {months_html}
  {calendar_js}
</div>
</body>
</html>"""


def _nav_html(active_key=None, depth=0, home=False):
    """Generate navigation bar HTML.
    depth=0 root, 1=team subdir, 2=match subpage.
    home=True: single-page anchor-link mode (a homepage saját szekcióira ugrik).
    """
    prefix = "../" * depth
    items = f'<a href="{prefix}index.html" class="nav-logo">KÖZGÁZ BASKETBALL</a><div class="nav-links">'
    if home:
        # Homepage single-page navigation: anchor scroll a szekciókhoz
        anchors = [
            ("#kovetkezo", "Események"),
            ("#legutobbi", "Utolsó"),
            ("#tabella", "Tabella"),
            ("#meccsek", "Meccsek"),
            ("#naptar", "Naptár"),
            ("#edzeslatogatas", "Edzés"),
            ("#feliratkozas", "Feliratkozás"),
        ]
        for href, label in anchors:
            items += f'<a href="{href}" class="nav-anchor">{label}</a>'
    else:
        # Subpages: "Vissza a főoldalra" link (mert a nav 1 csapatra tervezve)
        items += f'<a href="{prefix}index.html">← Főoldal</a>'
    # Téma-váltó gomb (sötét/világos)
    items += (
        '<button type="button" class="theme-toggle" title="Világos / sötét mód" aria-label="Téma váltás">'
        '<span class="theme-icon-dark">🌙</span>'
        '<span class="theme-icon-light">☀️</span>'
        '</button>'
    )
    items += '</div>'
    return f'<nav class="site-nav">{items}</nav>{NAV_THEME_JS}'


NAV_CSS = """
/* ============ TÉMA VÁLTÓ (világos / sötét) ============ */
/* Alap (sötét) — a :root már definiálja a --bg, --card, --text stb.
   itt csak a HÁZI (H) / IDEGEN (A) / KUPA (C) színeket adjuk hozzá,
   plus a világos téma override-okat. */
:root {
  --home-accent: #ff3b5c;      /* hazai — élénkebb Közgáz piros */
  --home-accent-bg: rgba(255,59,92,0.28);
  --away-accent: #22d3ee;      /* idegenbeli — élénkebb ciánkék */
  --away-accent-bg: rgba(34,211,238,0.25);
  --cup-accent: #c084fc;       /* kupa — élénkebb lila */
  --cup-accent-bg: rgba(192,132,252,0.28);
}
:root[data-theme="light"] {
  --bg: #f4f5f7;
  --card: #ffffff;
  --card-hover: #f8f9fa;
  --border: rgba(0,0,0,0.08);
  --text: #1c1c1e;
  --text-dim: #5c5f6e;
  --home-accent: #C41E3A;
  --home-accent-bg: rgba(196,30,58,0.18);
  --away-accent: #0284c7;
  --away-accent-bg: rgba(2,132,199,0.15);
  --cup-accent: #8b5cf6;
  --cup-accent-bg: rgba(139,92,246,0.15);
}

/* Automatikus rendszer-preferencia (csak ha nincs kézi választás) */
@media (prefers-color-scheme: light) {
  :root:not([data-theme]) {
    --bg: #f4f5f7;
    --card: #ffffff;
    --card-hover: #f8f9fa;
    --border: rgba(0,0,0,0.08);
    --text: #1c1c1e;
    --text-dim: #5c5f6e;
    --home-accent-bg: rgba(196,30,58,0.10);
    --away-accent-bg: rgba(23,162,184,0.12);
    --cup-accent-bg: rgba(168,85,247,0.12);
  }
}

/* ============ SMOOTH SCROLL (single-page nav) ============ */
html { scroll-behavior:smooth; scroll-padding-top:80px; }
.anchor-section { scroll-margin-top:80px; }

/* ============ NAV ============ */
.site-nav {
  display:flex; align-items:center; justify-content:space-between;
  margin:0 auto 28px; padding:14px 0;
  border-bottom:1px solid var(--border);
}
.nav-anchor {
  font-size:0.75rem; font-weight:600; color:var(--text-dim);
  text-decoration:none; text-transform:uppercase; letter-spacing:0.6px;
  padding:6px 10px; border-radius:8px; transition:all .18s;
}
.nav-anchor:hover { color:var(--text); background:var(--card-hover); }
.nav-logo {
  font-weight:900; font-size:1rem; letter-spacing:1.5px;
  color:var(--accent); text-decoration:none;
  transition:opacity .2s;
}
.nav-logo:hover { opacity:0.8; }
.nav-links { display:flex; gap:24px; align-items:center; }
.nav-links a, .nav-links .nav-link {
  font-size:0.82rem; font-weight:600; color:var(--text-dim);
  text-decoration:none; text-transform:uppercase; letter-spacing:0.8px;
  transition:color .2s;
}
.nav-links a:hover { color:var(--text); }
.nav-links a.active { color:var(--accent); }
.nav-links .disabled { opacity:0.3; cursor:default; }

/* Téma-váltó gomb */
.theme-toggle {
  background:transparent; border:1px solid var(--border);
  color:var(--text-dim); cursor:pointer;
  width:36px; height:36px; border-radius:10px;
  display:inline-flex; align-items:center; justify-content:center;
  font-size:1rem; transition:all .2s;
}
.theme-toggle:hover { background:var(--card-hover); color:var(--text); }
.theme-toggle .theme-icon-light { display:none; }
.theme-toggle .theme-icon-dark { display:inline; }
:root[data-theme="light"] .theme-toggle .theme-icon-light { display:inline; }
:root[data-theme="light"] .theme-toggle .theme-icon-dark { display:none; }

@media(max-width:600px) {
  .site-nav { flex-direction:column; gap:12px; text-align:center; }
  .nav-links { gap:16px; flex-wrap:wrap; justify-content:center; }
}
"""

# JS: téma init és toggle. Minden oldalon inline egyszer.
NAV_THEME_JS = """
<script>
(function(){
  var saved = null;
  try { saved = localStorage.getItem('theme'); } catch(e) {}
  if (saved === 'light' || saved === 'dark') {
    document.documentElement.setAttribute('data-theme', saved);
  }
  function toggleTheme() {
    var cur = document.documentElement.getAttribute('data-theme');
    if (!cur) {
      // rendszer-preferencia szerint volt — ellenkezőjére állítjuk
      var prefersLight = window.matchMedia('(prefers-color-scheme: light)').matches;
      cur = prefersLight ? 'light' : 'dark';
    }
    var next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('theme', next); } catch(e) {}
  }
  document.addEventListener('DOMContentLoaded', function(){
    document.querySelectorAll('.theme-toggle').forEach(function(btn){
      btn.addEventListener('click', toggleTheme);
    });
  });
})();
</script>
"""


def get_hepp_cup_matches(team_pattern):
    """Reads MINDEN scoresheet.sqlite-ban lévő MI-vonatkozású lejátszott meccset
    (bajnoki F2KE-*, kupa FHKF-*, stb). A mkosz_stats.sqlite daily-import néha
    késik az új szezonnal — innen közvetlen fallback. Visszaad: list of dicts,
    legújabb elöl, lejátszott meccsek. Minden meccs kap egy 'is_cup' flaget."""
    if not os.path.exists(SCORESHEET_DB_PATH):
        return []
    matches = []
    try:
        conn = sqlite3.connect(SCORESHEET_DB_PATH)
        # Csak az aktuális szezon meccsei (2026/27 kezdete: 2026-08-01)
        # — a korábbi szezonok archívumban élnek külön.
        # Fallback: ha a matches.score_a/b NULL (a parser nem töltötte ki
        # a végeredményt), de van scoring_events, használjuk azok MAX-át.
        rows = conn.execute("""
            SELECT m.match_id, m.team_a, m.team_b,
                   COALESCE(m.score_a, (SELECT MAX(score_a) FROM scoring_events WHERE match_id=m.match_id)) AS score_a,
                   COALESCE(m.score_b, (SELECT MAX(score_b) FROM scoring_events WHERE match_id=m.match_id)) AS score_b,
                   m.match_date, m.match_time, m.venue
            FROM matches m
            WHERE (m.team_a LIKE ? OR m.team_b LIKE ?)
              AND m.match_date >= '2026-08-01'
            ORDER BY m.match_date DESC
        """, (team_pattern, team_pattern)).fetchall()
        # Szűrés: csak akkor vesszük fel, ha a (fallback utáni) score létezik
        rows = [r for r in rows if r[3] is not None and r[4] is not None]
        for mid, ta, tb, sa, sb, dt, tm, vn in rows:
            pat = team_pattern.replace('%', '.*')
            our_side = 'A' if re.search(pat, ta or '', re.IGNORECASE) else 'B'
            our_score, opp_score = (sa, sb) if our_side == 'A' else (sb, sa)
            is_home = (our_side == 'A')
            opp = tb if is_home else ta
            qs = conn.execute("""
                SELECT quarter, score_a, score_b FROM quarter_scores
                WHERE match_id=? AND quarter IN ('1','2','3','4') ORDER BY quarter
            """, (mid,)).fetchall()
            our_q = [(int(q[0]), (q[1] if our_side == 'A' else q[2]) or 0,
                                  (q[2] if our_side == 'A' else q[1]) or 0) for q in qs]
            pgs = conn.execute("""
                SELECT team, jersey_number, name, points, fg2_made, fg3_made,
                       ft_made, ft_attempted, personal_fouls, starter
                FROM player_game_stats WHERE match_id=?
                ORDER BY team, points DESC, jersey_number
            """, (mid,)).fetchall()
            our_players = [p[1:] for p in pgs if p[0] == our_side]
            opp_players = [p[1:] for p in pgs if p[0] != our_side]
            matches.append({
                'match_id': mid, 'date': dt, 'time': tm, 'venue': vn,
                'our_team': (ta if is_home else tb), 'opp_team': opp,
                'our_score': our_score, 'opp_score': opp_score,
                'is_home': is_home, 'won': our_score > opp_score,
                'is_cup': mid.startswith('FHKF-'),
                'quarters': our_q,
                'our_players': our_players, 'opp_players': opp_players,
            })
        conn.close()
    except sqlite3.Error as e:
        print(f"  Hepp Kupa DB hiba: {e}")
    return matches


def get_hepp_match_details(match_id, team_pattern):
    """Reads a Hepp Kupa match from scoresheet.sqlite in the same dict shape
    as get_match_details() so generate_match_page() can render it fully."""
    if not os.path.exists(SCORESHEET_DB_PATH):
        return None
    conn = sqlite3.connect(SCORESHEET_DB_PATH)
    try:
        m_row = conn.execute("""
            SELECT match_date, match_time, venue, team_a, team_b,
                   COALESCE(score_a, (SELECT MAX(score_a) FROM scoring_events WHERE match_id=?)) AS score_a,
                   COALESCE(score_b, (SELECT MAX(score_b) FROM scoring_events WHERE match_id=?)) AS score_b
            FROM matches WHERE match_id = ?
        """, (match_id, match_id, match_id)).fetchone()
        if not m_row:
            return None
        match_date, match_time, venue, team_a, team_b, score_a, score_b = m_row

        pat = team_pattern.replace('%', '.*')
        kg_side = 'A' if (team_a and re.search(pat, team_a, re.IGNORECASE)) else 'B'
        kg_is_home = (kg_side == 'A')
        opp_side = 'B' if kg_side == 'A' else 'A'
        kg_score = score_a if kg_is_home else score_b
        opp_score = score_b if kg_is_home else score_a
        kg_won = (kg_score is not None and opp_score is not None and kg_score > opp_score)

        q_rows = conn.execute("""
            SELECT quarter, score_a, score_b FROM quarter_scores
            WHERE match_id = ? AND quarter IN ('1','2','3','4') ORDER BY quarter
        """, (match_id,)).fetchall()
        quarters = [(int(q[0]), q[1] or 0, q[2] or 0) for q in q_rows]

        prog_rows = conn.execute("""
            SELECT se.event_seq, se.quarter, se.score_a, se.score_b,
                   se.team, se.points, se.shot_type,
                   pgs.name AS player_name, se.minute
            FROM scoring_events se
            LEFT JOIN player_game_stats pgs
              ON pgs.match_id = se.match_id
             AND pgs.team = se.team
             AND pgs.license_number = se.license_number
            WHERE se.match_id = ? AND se.made = 1
            ORDER BY se.event_seq
        """, (match_id,)).fetchall()
        progression = [
            {"seq": r[0], "quarter": r[1], "score_a": r[2], "score_b": r[3],
             "team": r[4], "points": r[5], "shot": r[6],
             "player": (r[7] or "").title() if r[7] else None, "minute": r[8]}
            for r in prog_rows
        ]

        pgs_rows = conn.execute("""
            SELECT team, jersey_number, license_number, name, points,
                   fg2_made, fg3_made, ft_made, ft_attempted,
                   personal_fouls, starter
            FROM player_game_stats WHERE match_id = ?
            ORDER BY team, points DESC, jersey_number
        """, (match_id,)).fetchall()
        kg_players, opp_players = [], []
        for team, jn, lic, name, pts, fg2, fg3, ftm, fta, pf, starter in pgs_rows:
            p = {
                "license": lic, "name": (name or "").title(), "jersey": jn or "",
                "points": pts or 0, "fg2_made": fg2 or 0, "fg3_made": fg3 or 0,
                "ft_made": ftm or 0, "ft_att": fta or 0,
                "pf": pf or 0, "starter": bool(starter),
                "tech": 0, "unsport": 0,
            }
            (kg_players if team == kg_side else opp_players).append(p)

        su_rows = conn.execute("""
            SELECT team, jersey_number,
                   SUM(CASE WHEN foul_category='T' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN foul_category='U' THEN 1 ELSE 0 END)
            FROM personal_fouls
            WHERE match_id = ? AND foul_category IN ('T','U')
            GROUP BY team, jersey_number
        """, (match_id,)).fetchall()
        su_map = {(r[0], r[1]): (r[2] or 0, r[3] or 0) for r in su_rows}
        for p in kg_players:
            k = (kg_side, p["jersey"] if p["jersey"] != "" else None)
            if k in su_map: p["tech"], p["unsport"] = su_map[k]
        for p in opp_players:
            k = (opp_side, p["jersey"] if p["jersey"] != "" else None)
            if k in su_map: p["tech"], p["unsport"] = su_map[k]

        timeouts = conn.execute("""
            SELECT team, quarter, minute FROM timeouts
            WHERE match_id = ? ORDER BY quarter, minute
        """, (match_id,)).fetchall()

        tf_rows = conn.execute("""
            SELECT team, quarter, COUNT(*) FROM personal_fouls
            WHERE match_id = ? AND (foul_category NOT IN ('T','U') OR foul_category IS NULL)
            GROUP BY team, quarter
        """, (match_id,)).fetchall()

        foul_events = conn.execute("""
            SELECT team, jersey_number, quarter, minute FROM personal_fouls
            WHERE match_id = ? AND jersey_number IS NOT NULL
            ORDER BY quarter, CAST(minute AS INTEGER)
        """, (match_id,)).fetchall()

        orphan_kg = conn.execute("""
            SELECT COUNT(*) FROM personal_fouls
            WHERE match_id = ? AND team = ? AND jersey_number IS NULL
        """, (match_id, kg_side)).fetchone()[0]

        opp_total = {
            "points": opp_score or 0,
            "fg2_made": sum(p["fg2_made"] for p in opp_players),
            "fg3_made": sum(p["fg3_made"] for p in opp_players),
            "ft_made": sum(p["ft_made"] for p in opp_players),
            "ft_att": sum(p["ft_att"] for p in opp_players),
            "top_scorer": None,
        }
        if opp_players:
            ts = max(opp_players, key=lambda p: p["points"])
            if ts["points"] > 0:
                opp_total["top_scorer"] = {"name": ts["name"], "points": ts["points"]}

        return {
            "gamecode": match_id, "match_date": match_date, "match_time": match_time,
            "venue": venue or "",
            "team_a_name": team_a, "team_b_name": team_b,
            "score_a": score_a, "score_b": score_b,
            "kg_side": kg_side, "kg_is_home": kg_is_home, "kg_won": kg_won,
            "kg_team_name": team_a if kg_is_home else team_b,
            "opp_team_name": team_b if kg_is_home else team_a,
            "kg_score": kg_score, "opp_score": opp_score,
            "quarters": quarters, "progression": progression,
            "kg_players": kg_players, "opp_players": opp_players,
            "opp_total": opp_total,
            "timeouts": [{"team": t, "quarter": q, "minute": m} for t, q, m in timeouts],
            "team_fouls": [{"team": t, "quarter": q, "count": c} for t, q, c in tf_rows],
            "foul_events": [{"team": t, "jersey": j, "quarter": q, "minute": m} for t, j, q, m in foul_events],
            "orphan_fouls_kg": orphan_kg,
        }
    finally:
        conn.close()


def _hepp_score_row_html(players, is_our_team):
    """Box score table rows for one team's roster."""
    tot_p = tot_fg2 = tot_fg3 = tot_ft = tot_fta = tot_pf = 0
    rows = []
    for jn, nm, pts, fg2, fg3, ft, fta, pf, starter in players:
        tot_p += pts or 0; tot_fg2 += fg2 or 0; tot_fg3 += fg3 or 0
        tot_ft += ft or 0; tot_fta += fta or 0; tot_pf += pf or 0
        ft_str = f"{ft}/{fta}" if fta else "0/0"
        star = '<span class="starter-mark">×</span>' if starter else ''
        pf_cls = " pf-5" if (pf or 0) >= 5 else ""
        rows.append(f'<tr class="{"team-us" if is_our_team else "team-opp"}"><td class="jn">{jn or ""}</td>'
                    f'<td class="pname">{star}{(nm or "").title()}</td>'
                    f'<td class="pts">{pts}</td><td>{fg2}</td><td>{fg3}</td>'
                    f'<td>{ft_str}</td><td class="pf{pf_cls}">{pf}</td></tr>')
    ft_tot = f"{tot_ft}/{tot_fta}" if tot_fta else "0/0"
    rows.append(f'<tr class="totals"><td></td><td>Összesen</td><td class="pts">{tot_p}</td>'
                f'<td>{tot_fg2}</td><td>{tot_fg3}</td><td>{ft_tot}</td><td>{tot_pf}</td></tr>')
    return "\n".join(rows)


def generate_hepp_match_page(match, cfg):
    """Renders full match detail page for a Hepp Kupa match."""
    m = match
    result_cls = "won" if m['won'] else "lost"
    result_lbl = "GYŐZELEM" if m['won'] else "VERESÉG"
    hv_lbl = "hazai" if m['is_home'] else "vendég"
    diff = m['our_score'] - m['opp_score']
    diff_str = f"+{diff}" if diff > 0 else str(diff)
    date_hu = ""
    try:
        d = datetime.strptime(m['date'], '%Y-%m-%d')
        HU_MONTHS = ['január','február','március','április','május','június',
                     'július','augusztus','szeptember','október','november','december']
        date_hu = f"{d.year}. {HU_MONTHS[d.month-1]} {d.day}."
    except Exception:
        date_hu = m['date']

    q_rows = ""
    if m['quarters']:
        q_us = [q[1] for q in m['quarters']]
        q_opp = [q[2] for q in m['quarters']]
        q_rows = f"""
    <table class="q-table">
      <thead><tr><th></th>{"".join(f"<th>Q{i+1}</th>" for i in range(len(q_us)))}<th>Σ</th></tr></thead>
      <tbody>
        <tr class="team-us"><td>Közgáz B</td>{"".join(f"<td>{v}</td>" for v in q_us)}<td class="tot">{sum(q_us)}</td></tr>
        <tr class="team-opp"><td>{m['opp_team']}</td>{"".join(f"<td>{v}</td>" for v in q_opp)}<td class="tot">{sum(q_opp)}</td></tr>
      </tbody>
    </table>"""

    us_rows = _hepp_score_row_html(m['our_players'], True)
    opp_rows = _hepp_score_row_html(m['opp_players'], False)

    top_us = sorted(m['our_players'], key=lambda p: -(p[2] or 0))[:3]
    top_opp = sorted(m['opp_players'], key=lambda p: -(p[2] or 0))[:3]

    def _tp_card(players, label):
        items = "".join(
            f'<div class="tp-row"><span class="tp-jn">#{p[0]}</span>'
            f'<span class="tp-nm">{(p[1] or "").title()}</span>'
            f'<span class="tp-pts">{p[2]}p</span></div>'
            for p in players
        )
        return f'<div class="tp-card"><div class="tp-head">{label}</div>{items}</div>'

    top_scorers_html = f'<div class="tp-grid">{_tp_card(top_us, "Közgáz B")}{_tp_card(top_opp, m["opp_team"])}</div>'

    return f"""<!DOCTYPE html>
<html lang="hu"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{m['our_team']} vs {m['opp_team']} · Hepp Kupa</title>
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<style>
{NAV_CSS}
body {{ background:var(--bg); color:var(--text); margin:0; padding:0; font-family:system-ui,sans-serif; }}
.match-container {{ max-width:900px; margin:0 auto; padding:16px; }}
.match-hero {{ background:linear-gradient(135deg, rgba(108,92,231,0.20), rgba(108,92,231,0.05));
  border:1px solid rgba(108,92,231,0.4); border-radius:14px; padding:22px 20px; margin-bottom:20px; }}
.match-hero .cup-badge {{ display:inline-block; font-size:.7rem; font-weight:700; letter-spacing:1.5px;
  color:#a29bfe; background:rgba(108,92,231,0.15); border:1px solid rgba(108,92,231,0.35);
  padding:3px 10px; border-radius:6px; margin-bottom:10px; }}
.match-hero h1 {{ margin:0 0 12px; font-size:1.5rem; }}
.match-hero .scoreline {{ font-size:2.4rem; font-weight:800; margin:8px 0; letter-spacing:1px; }}
.match-hero .scoreline .us {{ color:var(--green); }} .match-hero .scoreline.lost .us {{ color:var(--red); }}
.match-hero .scoreline .sep {{ color:var(--text-dim); margin:0 12px; font-weight:500; }}
.match-hero .meta {{ font-size:.85rem; color:var(--text-dim); margin-top:8px; }}
.result-badge {{ display:inline-block; padding:4px 12px; border-radius:6px;
  font-size:.75rem; font-weight:800; letter-spacing:1px; margin-right:8px; }}
.result-badge.won {{ background:rgba(0,184,148,0.18); color:var(--green); border:1px solid rgba(0,184,148,0.35); }}
.result-badge.lost {{ background:rgba(225,112,85,0.18); color:var(--red); border:1px solid rgba(225,112,85,0.35); }}
.diff {{ color:var(--text-dim); font-size:1.1rem; margin-left:8px; }}
h2 {{ font-size:1.05rem; margin:24px 0 12px; letter-spacing:.5px; text-transform:uppercase; color:var(--text-dim); }}
.q-table {{ width:100%; border-collapse:collapse; background:var(--card); border-radius:10px; overflow:hidden; }}
.q-table th, .q-table td {{ padding:8px 12px; text-align:center; font-size:.9rem; border-bottom:1px solid rgba(255,255,255,0.05); }}
.q-table th {{ background:rgba(255,255,255,0.03); color:var(--text-dim); font-weight:600; font-size:.75rem; letter-spacing:1px; }}
.q-table td:first-child {{ text-align:left; font-weight:600; }}
.q-table .tot {{ font-weight:800; color:var(--text); }}
.tp-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
.tp-card {{ background:var(--card); border-radius:10px; padding:14px 16px; border:1px solid var(--border); }}
.tp-head {{ font-size:.72rem; font-weight:700; letter-spacing:1px; color:var(--text-dim); text-transform:uppercase; margin-bottom:10px; }}
.tp-row {{ display:flex; align-items:center; gap:10px; padding:5px 0; font-size:.9rem; }}
.tp-jn {{ display:inline-block; width:32px; text-align:center; font-weight:700; color:var(--accent); background:rgba(196,30,58,0.12); border-radius:4px; padding:2px 0; font-size:.72rem; }}
.tp-nm {{ flex:1; }}
.tp-pts {{ font-weight:800; color:var(--green); }}
.box {{ background:var(--card); border-radius:10px; overflow:hidden; margin-bottom:14px; border:1px solid var(--border); }}
.box-head {{ padding:10px 14px; background:rgba(255,255,255,0.03); font-weight:700; font-size:.9rem; letter-spacing:.5px; }}
.box-head.us {{ color:var(--green); }} .box-head.opp {{ color:var(--text-dim); }}
.box table {{ width:100%; border-collapse:collapse; }}
.box th, .box td {{ padding:7px 8px; font-size:.82rem; text-align:center; border-bottom:1px solid rgba(255,255,255,0.04); }}
.box th {{ background:rgba(255,255,255,0.02); color:var(--text-dim); font-weight:600; font-size:.7rem; letter-spacing:.5px; }}
.box td.pname {{ text-align:left; font-weight:500; }}
.box td.jn {{ color:var(--accent); font-weight:700; width:28px; }}
.box td.pts {{ font-weight:800; }}
.box tr.totals {{ background:rgba(255,255,255,0.03); font-weight:700; }}
.box tr.totals td {{ border-top:2px solid var(--border); }}
.starter-mark {{ color:var(--green); font-weight:800; margin-right:5px; }}
.pf-5 {{ color:var(--red); font-weight:700; }}
.back-link {{ display:inline-flex; align-items:center; gap:6px; color:var(--text-dim);
  text-decoration:none; font-size:.85rem; padding:8px 12px; border-radius:6px;
  background:rgba(255,255,255,0.03); border:1px solid var(--border); margin-bottom:12px; }}
.back-link:hover {{ color:var(--text); }}
@media(max-width:600px) {{
  .tp-grid {{ grid-template-columns:1fr; }}
  .match-hero h1 {{ font-size:1.15rem; }}
  .match-hero .scoreline {{ font-size:1.9rem; }}
  .box th, .box td {{ padding:5px 4px; font-size:.72rem; }}
}}
</style>
</head><body>
<div class="match-container">
  <a href="/" class="back-link">← Vissza a főoldalra</a>
  <div class="match-hero">
    <div class="cup-badge">🏆 HEPP KUPA · {hv_lbl.upper()}</div>
    <h1>{m['our_team']} vs {m['opp_team']}</h1>
    <div class="scoreline {result_cls}"><span class="us">{m['our_score']}</span><span class="sep">–</span><span>{m['opp_score']}</span></div>
    <div><span class="result-badge {result_cls}">{result_lbl}</span><span class="diff">{diff_str}</span></div>
    <div class="meta">{date_hu} · {m['time'] or ''} · {m['venue'] or ''}</div>
  </div>

  <h2>Negyedenkénti bontás</h2>
  {q_rows}

  <h2>Top pontszerzők</h2>
  {top_scorers_html}

  <h2>Közgáz B – box score</h2>
  <div class="box">
    <div class="box-head us">Közgáz SC és DSK/B</div>
    <table><thead><tr><th></th><th>Játékos</th><th>P</th><th>2P</th><th>3P</th><th>BÜ</th><th>PF</th></tr></thead>
    <tbody>{us_rows}</tbody></table>
  </div>

  <h2>{m['opp_team']} – box score</h2>
  <div class="box">
    <div class="box-head opp">{m['opp_team']}</div>
    <table><thead><tr><th></th><th>Játékos</th><th>P</th><th>2P</th><th>3P</th><th>BÜ</th><th>PF</th></tr></thead>
    <tbody>{opp_rows}</tbody></table>
  </div>
</div>
{NAV_THEME_JS}
</body></html>"""


def _hepp_latest_card_html(match):
    """Compact 'Legutóbbi meccs' card for the homepage."""
    if not match:
        return ""
    m = match
    result_cls = "won" if m['won'] else "lost"
    result_lbl = "W" if m['won'] else "L"
    date_hu = ""
    try:
        d = datetime.strptime(m['date'], '%Y-%m-%d')
        HU_MONTHS = ['jan.','feb.','márc.','ápr.','máj.','jún.','júl.','aug.','szept.','okt.','nov.','dec.']
        date_hu = f"{d.year}. {HU_MONTHS[d.month-1]} {d.day}."
    except Exception:
        date_hu = m['date']
    top = sorted(m['our_players'], key=lambda p: -(p[2] or 0))[:3]
    top_html = "".join(
        f'<div class="lm-scorer"><span class="lm-jn">#{p[0]}</span>'
        f'<span class="lm-nm">{(p[1] or "").title()}</span>'
        f'<span class="lm-pts">{p[2]}p</span></div>'
        for p in top
    )
    is_cup = m.get('is_cup', False)
    tag_html = '🏆 HEPP KUPA' if is_cup else '🏀 BAJNOKI'
    tag_cls = 'lm-tag' + ('' if is_cup else ' lm-tag-league')
    return f"""
<div class="last-match-card {result_cls}">
  <a href="dashboards/meccs/{m['match_id']}.html" class="lm-link">
    <div class="lm-header">
      <span class="{tag_cls}">{tag_html}</span>
      <span class="lm-badge {result_cls}">{result_lbl}</span>
      <span class="lm-date">{date_hu}</span>
    </div>
    <div class="lm-title">Közgáz B <span class="lm-vs">vs</span> {m['opp_team']}</div>
    <div class="lm-score {result_cls}"><span class="lm-us">{m['our_score']}</span><span class="lm-sep">–</span><span>{m['opp_score']}</span></div>
    <div class="lm-top">{top_html}</div>
    <div class="lm-cta">Meccs részletek →</div>
  </a>
</div>"""


LAST_MATCH_CSS = """
  .last-match-card { background:var(--card); border:1px solid var(--border); border-radius:12px;
    overflow:hidden; margin:10px 0 28px; }
  .last-match-card.won { border-left:4px solid var(--green); }
  .last-match-card.lost { border-left:4px solid var(--red); }
  .lm-link { display:block; padding:14px 18px; color:inherit; text-decoration:none; }
  .lm-link:hover { background:rgba(255,255,255,0.02); }
  .lm-header { display:flex; align-items:center; gap:10px; flex-wrap:wrap; font-size:.72rem;
    color:var(--text-dim); margin-bottom:6px; }
  .lm-tag { font-weight:700; letter-spacing:1px; color:#a29bfe;
    background:rgba(108,92,231,0.15); padding:2px 8px; border-radius:4px; border:1px solid rgba(108,92,231,0.3); }
  .lm-tag.lm-tag-league { color:#ff6b85; background:rgba(255,59,92,0.14); border-color:rgba(255,59,92,0.3); }
  .lm-badge { font-weight:800; padding:2px 8px; border-radius:4px; font-size:.7rem; letter-spacing:.5px; }
  .lm-badge.won { background:rgba(0,184,148,0.2); color:var(--green); }
  .lm-badge.lost { background:rgba(225,112,85,0.2); color:var(--red); }
  .lm-title { font-size:1rem; font-weight:600; margin-bottom:4px; }
  .lm-vs { color:var(--text-dim); font-weight:400; }
  .lm-score { font-size:1.9rem; font-weight:800; letter-spacing:1px; margin:6px 0; }
  .lm-score .lm-us { color:var(--green); }
  .lm-score.lost .lm-us { color:var(--red); }
  .lm-score .lm-sep { color:var(--text-dim); margin:0 10px; font-weight:500; }
  .lm-top { display:flex; flex-wrap:wrap; gap:8px 14px; margin:8px 0 6px; font-size:.8rem; }
  .lm-scorer { display:flex; align-items:center; gap:6px; }
  .lm-jn { color:var(--accent); font-weight:700; font-size:.72rem;
    background:rgba(196,30,58,0.12); padding:1px 5px; border-radius:3px; }
  .lm-nm { color:var(--text); }
  .lm-pts { color:var(--green); font-weight:700; }
  .lm-cta { font-size:.78rem; color:var(--text-dim); margin-top:6px; font-weight:600; }
  @media(max-width:600px) {
    .lm-score { font-size:1.55rem; }
    .lm-title { font-size:.92rem; }
  }
"""


def generate_homepage(team_summaries):
    """Generate the main club homepage with team cards and upcoming matches."""
    # Group team summaries by league, preserving order
    from collections import OrderedDict
    league_order = ["nb2", "budapesti", "mefob"]
    grouped = OrderedDict()
    for lg in league_order:
        grouped[lg] = []
    for ts in team_summaries:
        lg = ts.get("league", "nb2")
        if lg not in grouped:
            grouped[lg] = []
        grouped[lg].append(ts)

    # KÖVETKEZŐ ESEMÉNYEK — 5 legközelebbi, meccs (nagy) + edzés (vékony sor)
    cards_html = ""
    weekdays = ["hétfő","kedd","szerda","csütörtök","péntek","szombat","vasárnap"]

    def _hu_date(d):
        try:
            return f'{d.year}. {MONTH_NAMES_HU[d.month].lower()} {d.day}. ({weekdays[d.weekday()]})'
        except Exception:
            return d.strftime("%Y-%m-%d")

    def _short_hu_date(d):
        return f'{MONTH_NAMES_HU[d.month].lower()} {d.day}. ({weekdays[d.weekday()]})'

    if team_summaries:
        ts = team_summaries[0]  # Közgáz B
        w = ts.get("wins", 0)
        l = ts.get("losses", 0)
        record_pill = ""
        if w or l:
            record_pill = f'<div class="record-pill"><span class="rp-w">{w}W</span><span class="rp-sep">–</span><span class="rp-l">{l}L</span></div>'

        # Meccs események
        events = []
        for nm in ts.get("upcoming", []):
            try:
                d = datetime.strptime(nm["date"], "%Y-%m-%d").date()
            except Exception:
                continue
            events.append({"date": d, "kind": "match", "data": nm})

        # Edzés események — csak a mai naptól előre
        today = datetime.now().date()
        kg_cfg = TEAMS.get("kozgaz-b")
        if kg_cfg and kg_cfg.get("training_schedule"):
            match_dates_set = {nm["date"] for nm in ts.get("upcoming", []) if nm.get("date")}
            for d, dt_start in generate_training_dates(kg_cfg, match_dates=match_dates_set):
                if d >= today:
                    events.append({"date": d, "kind": "training", "start": dt_start,
                                    "location": kg_cfg["training_schedule"].get("location", "")})

        # Rendezés dátum szerint, ma és utána, top 5
        events = [e for e in events if e["date"] >= today]
        events.sort(key=lambda e: e["date"])
        events = events[:5]

        event_html_parts = []
        for e in events:
            if e["kind"] == "match":
                nm = e["data"]
                opp = nm["away_team"] if nm["is_home"] else nm["home_team"]
                opp_short = calendar_short_name(opp)
                date_hu = _hu_date(e["date"])
                time_str = nm.get("time", "")
                venue = nm.get("venue", "")
                is_cup = nm.get("is_cup", False)
                if is_cup:
                    hv_class = "nm-cup"; hv_label = nm.get("comp_label", "KUPA").upper()
                else:
                    hv_class = "nm-home" if nm["is_home"] else "nm-away"
                    hv_label = "HAZAI" if nm["is_home"] else "IDEGENBELI"
                venue_html = f'<div class="nm-venue">📍 {venue}</div>' if venue else ""
                # Idegenbeli meccs esetén távolság-jelölés
                distance_html = ""
                if not nm["is_home"]:
                    km = _away_distance_km(opp)
                    if km:
                        distance_html = f'<span class="km-tag" title="Autós távolság Budapesttől (egyirányban)">🚗 ~{km} km</span>'
                event_html_parts.append(f'''
    <div class="next-match-card {hv_class}">
      <div class="nm-label"><span class="nm-hv">{hv_label}</span> {distance_html}</div>
      <div class="nm-date">{date_hu}</div>
      <div class="nm-matchup">
        <span class="nm-time">{time_str}</span>
        <span class="nm-vs">{"vs" if nm["is_home"] else "@"}</span>
        <span class="nm-opp">{opp_short}</span>
      </div>
      {venue_html}
    </div>''')
            else:
                # Edzés — vékony sor
                date_short = _short_hu_date(e["date"])
                time_str = e["start"].strftime("%H:%M")
                loc_short = e["location"].split(" ")[0] if e["location"] else ""
                loc_html = f'<span class="et-venue">📍 {loc_short}</span>' if loc_short else ""
                event_html_parts.append(f'''
    <div class="event-training">
      <span class="et-label">🏋️ Edzés</span>
      <span class="et-date">{date_short}</span>
      <span class="et-time">{time_str}</span>
      {loc_html}
    </div>''')

        cards_html = record_pill + "".join(event_html_parts)

    # Build ALL match rows (all teams), JS will pick the right 5+5 per filter
    all_matches = []
    for ts in team_summaries:
        lg = ts.get("league", "nb2")
        tcfg = _team_color_cfg(TEAMS.get(ts.get("team_key", ""), {}).get("color", LEAGUES.get(lg, LEAGUES["nb2"])["color"]))
        for m in ts.get("recent", []):
            is_home = m["is_home"]
            opp = m["away_team"] if is_home else m["home_team"]
            our = m["home_score"] if is_home else m["away_score"]
            their = m["away_score"] if is_home else m["home_score"]
            win = our > their
            opp_short = calendar_short_name(opp)
            if is_home:
                matchup = f'{ts["short"]} – {opp_short}'
                score_str = f"{our}-{their}"
            else:
                matchup = f'{opp_short} – {ts["short"]}'
                score_str = f"{their}-{our}"
            all_matches.append({
                "date": m["date"], "type": "played", "matchup": matchup,
                "score": score_str, "win": win, "is_home": is_home,
                "team_short": ts["short"], "league": lg, "tcfg": tcfg,
            })
        for m in ts.get("upcoming", []):
            opp = m["away_team"] if m["is_home"] else m["home_team"]
            km = None if m["is_home"] else _away_distance_km(opp)
            all_matches.append({
                "date": m["date"], "type": "upcoming",
                "time": m.get("time", ""), "opp": calendar_short_name(opp),
                "is_home": m["is_home"], "team_short": ts["short"],
                "league": lg, "tcfg": tcfg,
                "km": km,
            })
    # Sort: played desc by date, then upcoming asc — but we render all and let JS pick
    all_matches.sort(key=lambda x: (x["date"], 0 if x["type"] == "played" else 1))

    # Legutóbbi meccs (scoresheet.sqlite-ból) + date → match_id map
    # a MECCSEK sorokhoz, hogy linkelni tudjunk a meccs-oldalra.
    last_match_section = ""
    date_to_match_id = {}
    kg_b = TEAMS.get("kozgaz-b")
    hepp_matches = get_hepp_cup_matches(kg_b["team_pattern"]) if kg_b else []
    for hm in hepp_matches:
        date_to_match_id[hm['date']] = hm['match_id']
    if hepp_matches:
        latest = hepp_matches[0]
        last_match_section = f'''
    <div class="section-title">LEGUTÓBBI MECCS</div>
    {_hepp_latest_card_html(latest)}'''

    # Bajnoki tabella szekció (MKOSZ-ról scraped)
    standings_section = ""
    for ts in team_summaries:
        st = ts.get("standings")
        if not st:
            continue
        pat = (ts.get("team_pattern") or "").replace("%", "").upper()
        rows_html = ""
        for row in st:
            is_kg = pat and pat in (row["name"] or "").upper()
            # Rövidítés
            short_name = calendar_short_name(row["name"])
            row_class = "st-row st-kg" if is_kg else "st-row"
            diff = row["scored"] - row["allowed"]
            diff_str = f"+{diff}" if diff > 0 else str(diff)
            diff_color = "var(--green)" if diff > 0 else ("var(--red)" if diff < 0 else "var(--text-dim)")
            rows_html += (
                f'<tr class="{row_class}">'
                f'<td class="st-rank">{row["rank"]}.</td>'
                f'<td class="st-name">{short_name}</td>'
                f'<td class="st-num">{row["games"]}</td>'
                f'<td class="st-num st-w">{row["wins"]}</td>'
                f'<td class="st-num st-l">{row["losses"]}</td>'
                f'<td class="st-num" style="color:{diff_color};font-weight:600;">{diff_str}</td>'
                f'<td class="st-num st-pts">{row["pts"]}</td>'
                f'</tr>'
            )
        standings_section = f'''
    <div class="section-title">TABELLA — {ts["group"]}</div>
    <div class="standings-wrap">
      <table class="standings-tbl">
        <thead><tr>
          <th class="st-rank">H</th>
          <th class="st-name">Csapat</th>
          <th class="st-num" title="Meccsek száma">M</th>
          <th class="st-num st-w" title="Győzelem">Gy</th>
          <th class="st-num st-l" title="Vereség">V</th>
          <th class="st-num" title="Pont-különbség">+/-</th>
          <th class="st-num st-pts" title="Pont">Pt</th>
        </tr></thead>
        <tbody>{rows_html}</tbody>
      </table>
      <div class="st-note">Forrás: MKOSZ · napi frissítés</div>
    </div>
    <style>
      .standings-wrap {{ margin-top:12px; margin-bottom:24px; overflow-x:auto; }}
      .standings-tbl {{ width:100%; border-collapse:collapse; font-size:0.85rem; }}
      .standings-tbl th {{
        text-align:left; padding:8px 10px; font-size:0.7rem;
        text-transform:uppercase; letter-spacing:0.6px;
        color:var(--text-dim); font-weight:600;
        border-bottom:1px solid var(--border);
      }}
      .standings-tbl th.st-num, .standings-tbl td.st-num {{ text-align:right; font-variant-numeric:tabular-nums; }}
      .standings-tbl td {{ padding:6px 10px; border-bottom:1px solid rgba(255,255,255,0.04); }}
      .standings-tbl .st-row:hover {{ background:rgba(255,255,255,0.02); }}
      .standings-tbl .st-rank {{ color:var(--text-dim); font-weight:600; width:32px; }}
      .standings-tbl .st-name {{ font-weight:600; }}
      .standings-tbl .st-w {{ color:var(--green); }}
      .standings-tbl .st-l {{ color:var(--red); }}
      .standings-tbl .st-pts {{ font-weight:800; color:#fff; }}
      .standings-tbl tr.st-kg {{ background:rgba(196,30,58,0.18); }}
      .standings-tbl tr.st-kg td {{ color:#fff; }}
      .standings-tbl tr.st-kg .st-rank {{ color:#fff; }}
      .st-note {{ text-align:right; margin-top:6px; font-size:0.7rem; color:var(--text-dim); font-style:italic; }}
    </style>'''
        break  # csak az első csapat tabelláját mutatjuk (Közgáz B)

    # Collect unique team names for filter
    team_names = []
    seen_teams = set()
    for ts in team_summaries:
        if ts["short"] not in seen_teams:
            seen_teams.add(ts["short"])
            tcfg = _team_color_cfg(TEAMS.get(ts.get("team_key", ""), {}).get("color", LEAGUES.get(ts.get("league", "nb2"), LEAGUES["nb2"])["color"]))
            team_names.append({"short": ts["short"], "tcfg": tcfg})

    filter_buttons = '<button class="match-filter active" data-team="all">Mind</button>'
    for tn in team_names:
        filter_buttons += f'<button class="match-filter" data-team="{tn["short"]}" style="--fc:{tn["tcfg"]["color"]};--fb:{tn["tcfg"]["bg"]};--fbd:{tn["tcfg"]["border"]}">{tn["short"]}</button>'

    match_rows = ""
    for item in all_matches:
        tcfg = item["tcfg"]
        tag = f'<span class="row-league-tag" style="color:{tcfg["color"]};background:{tcfg["bg"]};border-color:{tcfg["border"]}">{item["team_short"]}</span>'
        date_str = item["date"][5:].replace("-", ".")
        hv = "vs" if item["is_home"] else "@"
        hv_badge = f'<span class="m-hv">{hv}</span>'
        if item["type"] == "played":
            wl = "W" if item["win"] else "L"
            wl_cls = "w" if item["win"] else "l"
            sc_cls = "win" if item["win"] else "loss"
            mid = date_to_match_id.get(item['date'])
            # Ha van hozzá meccs-oldal, a sor klikkelhető <a> wrapper
            if mid:
                row_tag_open = f'<a class="match-row played match-row-link" href="dashboards/meccs/{mid}.html"'
                row_tag_close = '</a>'
            else:
                row_tag_open = '<div class="match-row played"'
                row_tag_close = '</div>'
            match_rows += f"""
        {row_tag_open} data-team="{item['team_short']}" data-type="played" data-date="{item['date']}" style="display:none">
          <div class="m-date">{date_str}</div>
          {hv_badge}
          {tag}
          <div class="m-detail">{item['matchup']}</div>
          <div class="m-score {sc_cls}">{item['score']}</div>
          <span class="m-badge {wl_cls}">{wl}</span>
        {row_tag_close}"""
        else:
            opp_display = ('@' if not item['is_home'] else '') + item['opp']
            km_html = ""
            if item.get('km'):
                km_html = f'<span class="km-tag km-small" title="~{item["km"]} km Budapesttől">🚗 {item["km"]}km</span>'
            match_rows += f"""
        <div class="match-row upcoming" data-team="{item['team_short']}" data-type="upcoming" data-date="{item['date']}" style="display:none">
          <div class="m-date">{date_str}</div>
          {hv_badge}
          {tag}
          <div class="m-detail">{opp_display} {km_html}</div>
          <div class="m-time">{item.get('time','')}</div>
          <span class="m-badge">&nbsp;</span>
        </div>"""

    matches_section = ""
    if match_rows:
        # 1 csapatra nincs értelme a filter — az összes meccs egyszerűen jön
        matches_section = f"""
    <div class="section-title">MECCSEK</div>
    <div class="matches-list">{match_rows}
    </div>
    <script>
    (function(){{
      var allRows = Array.from(document.querySelectorAll('.match-row'));
      // Hide all, then show last 5 played + next 5 upcoming (single team, no filter)
      allRows.forEach(function(r){{ r.style.display = 'none'; }});
      var played = allRows.filter(function(r){{ return r.dataset.type === 'played'; }});
      var upcoming = allRows.filter(function(r){{ return r.dataset.type === 'upcoming'; }});
      played.sort(function(a,b){{ return b.dataset.date.localeCompare(a.dataset.date); }});
      upcoming.sort(function(a,b){{ return a.dataset.date.localeCompare(b.dataset.date); }});
      var last5 = played.slice(0,5).reverse();
      var next5 = upcoming.slice(0,5);
      last5.concat(next5).forEach(function(r){{ r.style.display = ''; }});
    }})();
    </script>"""

    # ── Combined calendar (all teams) ──
    all_matches_by_date = {}  # (year, month, day) → list of match dicts
    for ts in team_summaries:
        lg = ts.get("league", "nb2")
        tcfg = _team_color_cfg(TEAMS.get(ts.get("team_key", ""), {}).get("color", LEAGUES.get(lg, LEAGUES["nb2"])["color"]))
        for m in ts.get("cal_data", []):
            d = datetime.strptime(m["date"], "%Y-%m-%d").date()
            is_home = m["is_home"]
            opponent = m["away_team"] if is_home else m["home_team"]
            opp_short = calendar_short_name(opponent)
            display_opp = opp_short if is_home else f"@{opp_short}"

            if m["played"] and m["home_score"] is not None:
                our_score = m["home_score"] if is_home else m["away_score"]
                opp_score = m["away_score"] if is_home else m["home_score"]
                is_win = our_score > opp_score
                score_str = f"{our_score}-{opp_score}"
            else:
                is_win = None
                score_str = None

            key = (d.year, d.month, d.day)
            if key not in all_matches_by_date:
                all_matches_by_date[key] = []
            all_matches_by_date[key].append({
                "opp": display_opp,
                "time": m.get("time", ""),
                "score": score_str,
                "win": is_win,
                "home": is_home,
                "played": m["played"],
                "is_cup": m.get("is_cup", False),
                "team_short": ts["short"],
                "league": lg,
                "lg_cfg": tcfg,
                "km": None if is_home else _away_distance_km(opponent),
            })

    # Edzések a homepage naptárba is (a Közgáz B config alapján, meccsnapokon kihagyva)
    homepage_training_dates = {}
    kg_b_cfg = TEAMS.get("kozgaz-b")
    if kg_b_cfg and kg_b_cfg.get("training_schedule") and all_matches_by_date:
        ts = kg_b_cfg["training_schedule"]
        time_str = f"{ts['start_time'][0]:02d}:{ts['start_time'][1]:02d}"
        match_dates_set = {f"{y}-{m:02d}-{d:02d}" for (y, m, d) in all_matches_by_date.keys()}
        # Csak a meccs-tartományban (season_start .. utolsó meccs)
        season_start = ts.get("season_start", min(match_dates_set))
        max_d = max(match_dates_set)
        for d, _dt in generate_training_dates(kg_b_cfg, match_dates=match_dates_set):
            ds = d.strftime("%Y-%m-%d")
            if season_start <= ds <= max_d:
                homepage_training_dates[ds] = time_str

    calendar_section = ""
    if all_matches_by_date:
        months_html, calendar_js = _build_calendar_grid(
            all_matches_by_date, multi_team=True, training_dates=homepage_training_dates
        )

        legend_html = """
    <div class="cal-legend">
      <span class="legend-item"><span class="lgn-swatch" style="background:var(--home-accent)"></span>Hazai</span>
      <span class="legend-item"><span class="lgn-swatch" style="background:var(--away-accent)"></span>Idegen</span>
      <span class="legend-item"><span class="lgn-swatch" style="background:var(--cup-accent)"></span>Kupa</span>
      <span class="legend-item" style="color:#fdcb6e;">▨ Edzés</span>
      <span class="legend-item"><span class="match-badge w" style="font-size:.65rem">W</span> Győzelem</span>
      <span class="legend-item"><span class="match-badge l" style="font-size:.65rem">L</span> Vereség</span>
    </div>
    <style>
      .lgn-swatch {
        display:inline-block; width:12px; height:12px; border-radius:3px;
        vertical-align:middle; margin-right:4px;
      }
    </style>"""

        calendar_section = f"""
    <div class="section-title">NAPTÁR</div>
    {legend_html}
    {months_html}
    {calendar_js}"""

    # ── EDZÉSLÁTOGATÁS szekció — vízszintes bar chart, csak akik ≥1x voltak ──
    attendance_section = ""
    att_rows = _fetch_attendance_raw()
    # Kiszűrjük akik 0-szor voltak
    att_rows = [r for r in att_rows if r["attended"] >= 1]
    if att_rows:
        att_rows.sort(key=lambda r: (-r["pct"], r["name"]))
        bars_html = ""
        for r in att_rows:
            pct = r["pct"]
            # Szín a bar-hoz: 80%+ zöld, 50-79 sárga, <50 piros-narancs
            if pct >= 80:
                bar_color = "rgba(0,184,148,0.5)"
                pct_color = "var(--green)"
            elif pct >= 50:
                bar_color = "rgba(253,203,110,0.5)"
                pct_color = "var(--accent4)"
            else:
                bar_color = "rgba(225,112,85,0.4)"
                pct_color = "var(--red)"
            bars_html += (
                f'<div class="att-bar">'
                f'<div class="att-bar-fill" style="width:{pct:.0f}%;background:{bar_color};"></div>'
                f'<div class="att-bar-row">'
                f'<span class="att-bar-name">{r["name"]}</span>'
                f'<span class="att-bar-val"><span class="att-ratio-small">{r["ratio"]}</span> '
                f'<span class="att-pct-small" style="color:{pct_color};">{pct:.0f}%</span></span>'
                f'</div></div>'
            )
        attendance_section = f'''
    <div class="section-title">EDZÉSLÁTOGATÁS <span class="att-count">· {len(att_rows)} játékos</span></div>
    <div class="att-chart">{bars_html}</div>
    <div class="att-note">Forrás: klubbelső Google Sheet · napi frissítés</div>
    <style>
      .att-count {{ color:var(--text-dim); font-weight:400; text-transform:none; letter-spacing:0; font-size:0.85em; }}
      .att-chart {{
        display:flex; flex-direction:column; gap:3px;
        margin:8px 0 8px; padding:8px; border-radius:12px;
        background:var(--card); border:1px solid var(--border);
      }}
      .att-bar {{
        position:relative; padding:6px 12px;
        border-radius:6px; overflow:hidden;
        background:rgba(255,255,255,0.02);
      }}
      .att-bar-fill {{
        position:absolute; left:0; top:0; bottom:0;
        z-index:0; transition:width 0.4s;
      }}
      .att-bar-row {{
        position:relative; z-index:1;
        display:flex; justify-content:space-between; align-items:center;
        font-size:0.82rem;
      }}
      .att-bar-name {{ font-weight:600; color:var(--text); }}
      .att-bar-val {{ display:flex; gap:8px; align-items:baseline; font-variant-numeric:tabular-nums; }}
      .att-ratio-small {{ color:var(--text-dim); font-size:0.72rem; }}
      .att-pct-small {{ font-weight:700; min-width:36px; text-align:right; }}
      .att-note {{ text-align:right; margin:4px 0 24px; font-size:0.7rem; color:var(--text-dim); font-style:italic; }}
      @media(max-width:600px) {{
        .att-bar {{ padding:5px 10px; }}
        .att-bar-row {{ font-size:0.75rem; }}
        .att-ratio-small {{ font-size:0.65rem; }}
      }}
    </style>'''

    return f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<link rel="apple-touch-icon" href="/kozgaz_logo.png">
<title>Közgáz Basketball</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&display=swap');
  :root {{
    --bg:#0a0b0e; --card:#151518; --card-hover:#1e1e24;
    --accent:#C41E3A; --accent2:#00cec9; --accent3:#ff6b6b; --accent4:#fdcb6e;
    --text:#e8e8f0; --text-dim:#8b8da0; --green:#00b894; --red:#e17055;
    --border:rgba(255,255,255,0.06);
  }}
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  body {{ font-family:'Inter',-apple-system,sans-serif; background:var(--bg); color:var(--text); min-height:100vh; padding:24px; }}
  .container {{ max-width:900px; margin:0 auto; }}
  {NAV_CSS}

  .hero {{
    text-align:center; padding:48px 20px 40px;
    background:linear-gradient(135deg,#151518 0%,#2a1218 100%);
    border-radius:20px; margin-bottom:36px;
    border:1px solid rgba(196,30,58,0.15);
  }}
  .hero-logo {{
    width:100px; height:100px; border-radius:50%;
    margin-bottom:18px; object-fit:cover;
    box-shadow:0 4px 20px rgba(196,30,58,0.25);
  }}
  .hero h1 {{
    font-size:2.6rem; font-weight:900; letter-spacing:2px;
    background:linear-gradient(135deg,#fff 30%,var(--accent) 100%);
    -webkit-background-clip:text; -webkit-text-fill-color:transparent;
  }}
  .hero .sub {{
    color:var(--text-dim); margin-top:10px; font-size:0.95rem;
    letter-spacing:0.5px;
  }}

  /* Record pill: W-L kompakt jelvény a hero alá */
  .record-pill {{
    display:inline-flex; align-items:center; gap:6px;
    padding:6px 14px; border-radius:20px;
    background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1);
    font-size:0.9rem; font-weight:800; margin:0 auto 20px; letter-spacing:1px;
  }}
  .rp-w {{ color:var(--green); }}
  .rp-l {{ color:var(--red); }}
  .rp-sep {{ color:var(--text-dim); }}

  {LAST_MATCH_CSS}

  /* Következő meccs kártya — 3 variáns: HAZAI (piros), IDEGEN (kék), KUPA (lila) */
  .next-match-card {{
    border-radius:14px; padding:14px 18px; margin-bottom:12px;
    border:2px solid var(--home-accent);
    background:linear-gradient(135deg, var(--home-accent-bg) 0%, var(--card) 60%);
    box-shadow:0 4px 14px rgba(0,0,0,0.15);
    position:relative; overflow:hidden;
  }}
  .next-match-card::before {{
    content:''; position:absolute; top:-30%; right:-15%;
    width:180px; height:180px;
    background:radial-gradient(circle, var(--home-accent-bg), transparent 60%);
    pointer-events:none;
  }}
  .next-match-card.nm-away {{
    border-color:var(--away-accent);
    background-image:linear-gradient(135deg, var(--away-accent-bg) 0%, transparent 100%);
  }}
  .next-match-card.nm-away::before {{ background:radial-gradient(circle, var(--away-accent-bg), transparent 65%); }}
  .next-match-card.nm-cup {{
    border-color:var(--cup-accent);
    background-image:linear-gradient(135deg, var(--cup-accent-bg) 0%, transparent 100%);
  }}
  .next-match-card.nm-cup::before {{ background:radial-gradient(circle, var(--cup-accent-bg), transparent 65%); }}
  .nm-label {{
    font-size:0.62rem; font-weight:700; text-transform:uppercase;
    letter-spacing:1.2px; color:var(--text-dim); margin-bottom:4px;
    position:relative; z-index:1;
    display:flex; align-items:center; gap:8px; flex-wrap:wrap;
  }}
  .km-tag {{
    display:inline-flex; align-items:center; gap:4px;
    background:rgba(253,203,110,0.18); color:var(--accent4);
    padding:3px 8px; border-radius:12px;
    font-size:0.68rem; font-weight:700;
    text-transform:none; letter-spacing:0.3px;
    border:1px solid rgba(253,203,110,0.3);
  }}
  .km-tag.km-small {{ padding:1px 6px; font-size:0.62rem; }}
  .nm-hv {{ color:var(--home-accent); }}
  .nm-away .nm-hv {{ color:var(--away-accent); }}
  .nm-cup .nm-hv {{ color:var(--cup-accent); }}
  .nm-date {{
    font-size:0.8rem; color:var(--text); font-weight:600;
    margin-bottom:4px; position:relative; z-index:1;
  }}
  .nm-matchup {{
    display:flex; align-items:baseline; gap:10px; flex-wrap:wrap;
    margin:6px 0 4px; position:relative; z-index:1;
  }}
  .nm-time {{ font-size:1.4rem; font-weight:900; color:var(--text); letter-spacing:-0.5px; }}
  .nm-vs {{ font-size:0.9rem; color:var(--text-dim); font-weight:600; }}
  .nm-opp {{ font-size:1.15rem; font-weight:800; color:var(--text); letter-spacing:-0.3px; }}
  .nm-venue {{
    font-size:0.72rem; color:var(--text-dim); margin-top:4px;
    position:relative; z-index:1;
  }}

  /* Footer */
  .site-footer {{
    display:flex; align-items:center; justify-content:center; gap:14px;
    flex-wrap:wrap; margin:40px 0 8px; padding-top:20px;
    border-top:1px solid rgba(255,255,255,0.06);
    font-size:0.8rem; color:var(--text-dim);
  }}
  .footer-link {{ color:var(--text-dim); text-decoration:none; font-weight:600; }}
  .footer-link:hover {{ color:var(--accent); }}
  .footer-sep {{ opacity:0.4; }}
  .footer-brand {{ opacity:0.5; }}

  .section-title {{
    font-size:0.75rem; font-weight:700; text-transform:uppercase;
    letter-spacing:1.5px; color:var(--text-dim); margin-bottom:14px;
  }}

  .match-filters {{
    display:flex; gap:8px; flex-wrap:wrap; margin-bottom:14px;
  }}
  .match-filter {{
    font-family:inherit; font-size:0.72rem; font-weight:700; padding:5px 14px;
    border-radius:20px; border:1px solid rgba(255,255,255,0.12);
    background:rgba(255,255,255,0.04); color:var(--text-dim);
    cursor:pointer; transition:all .2s; letter-spacing:.5px;
  }}
  .match-filter:hover {{ background:rgba(255,255,255,0.08); color:var(--text); }}
  .match-filter.active {{
    background:rgba(196,30,58,0.2); color:var(--accent); border-color:var(--accent);
  }}
  .match-filter[data-team]:not([data-team="all"]).active {{
    background:var(--fb); color:var(--fc); border-color:var(--fbd);
  }}
  .matches-list {{
    background:var(--card); border-radius:14px; padding:6px;
    margin-bottom:32px; border:1px solid var(--border);
  }}
  .match-row {{
    display:grid; grid-template-columns:60px 30px auto 1fr auto 36px;
    align-items:center; padding:12px 16px; gap:8px;
    border-bottom:1px solid var(--border);
    font-size:0.85rem;
  }}
  .match-row:last-child {{ border-bottom:none; }}
  .match-row.played {{ opacity:.45; }}
  .match-row.played:hover {{ opacity:.7; }}
  a.match-row-link {{ color:inherit; text-decoration:none; cursor:pointer; }}
  a.match-row-link:hover {{ background:rgba(255,255,255,0.03); }}
  a.match-row-link::after {{
    content:'›'; color:var(--text-dim); font-weight:700; margin-left:6px;
    opacity:0; transition:opacity .15s;
  }}
  a.match-row-link:hover::after {{ opacity:.8; }}
  .m-date {{ color:var(--text-dim); font-size:0.8rem; font-weight:500; }}
  .m-hv {{
    font-size:0.68rem; font-weight:800; text-align:center;
    color:var(--text);
  }}
  .m-detail {{ font-weight:600; }}
  .m-time {{ color:var(--text-dim); font-size:0.78rem; text-align:right; }}
  .m-score {{ text-align:right; }}
  .m-score.win {{ font-weight:700; color:var(--green); }}
  .m-score.loss {{ font-weight:700; color:var(--red); }}
  .row-league-tag {{
    font-size:0.72rem; font-weight:700; padding:3px 8px; border-radius:6px;
    border:1px solid; white-space:nowrap;
  }}
  .m-badge {{
    font-size:0.7rem; font-weight:800; padding:3px 8px; border-radius:6px;
    text-align:center; min-width:28px;
  }}
  .m-badge.home {{ background:rgba(196,30,58,0.15); color:var(--accent); }}
  .m-badge.away {{ background:rgba(253,203,110,0.15); color:var(--accent4); }}
  .m-badge.w {{ background:rgba(0,184,148,0.15); color:var(--green); }}
  .m-badge.l {{ background:rgba(225,112,85,0.15); color:var(--red); }}

  {CALENDAR_CSS}

  /* Hero CTA (record pill + next match card container) */
  .hero-cta {{ text-align:center; margin-bottom:8px; }}
  .hero-cta .next-match-card {{ text-align:left; }}

  /* Vékony edzés-sor a Következő Események közé */
  .event-training {{
    display:flex; align-items:center; gap:12px;
    padding:8px 14px; margin-bottom:10px;
    background:rgba(253,203,110,0.06);
    border-left:3px solid rgba(253,203,110,0.5);
    border-radius:8px;
    font-size:0.82rem; text-align:left;
  }}
  .event-training .et-label {{
    color:#fdcb6e; font-weight:700; text-transform:uppercase;
    font-size:0.7rem; letter-spacing:0.5px; white-space:nowrap;
  }}
  .event-training .et-date {{ color:var(--text); font-weight:600; }}
  .event-training .et-time {{
    color:var(--text-dim); margin-left:auto;
    font-variant-numeric:tabular-nums; font-weight:600;
  }}
  .event-training .et-venue {{ color:var(--text-dim); font-size:0.75rem; opacity:0.7; }}
  @media(max-width:600px) {{
    .event-training {{ font-size:0.78rem; padding:7px 12px; gap:8px; }}
    .event-training .et-venue {{ display:none; }}
  }}

  @media(max-width:600px) {{
    body {{ padding:10px; }}
    .container {{ overflow-x:hidden; }}
    .hero {{ padding:24px 16px; }}
    .hero-logo {{ width:70px; height:70px; margin-bottom:14px; }}
    .hero h1 {{ font-size:1.6rem; letter-spacing:1.2px; }}
    .hero .sub {{ font-size:0.82rem; }}
    /* Next match card mobilon */
    .next-match-card {{ padding:12px 14px; }}
    .nm-time {{ font-size:1.25rem; }}
    .nm-opp {{ font-size:1.05rem; }}
    .nm-date {{ font-size:0.78rem; }}
    .up-row, .res-row {{ font-size:0.78rem; gap:4px; padding:10px 12px; }}
    .matches-list {{ padding:4px; overflow:hidden; }}
    .match-row {{ grid-template-columns:48px 22px 1fr auto 32px; padding:10px 8px; gap:5px; font-size:0.78rem; }}
    .row-league-tag {{ display:none; }}
    .m-date {{ font-size:0.7rem; }}
    .m-hv {{ font-size:0.6rem; }}
    .m-badge {{ font-size:0.62rem; padding:2px 6px; min-width:24px; }}
    .m-time {{ font-size:0.7rem; }}
    .section-title {{ font-size:0.68rem; letter-spacing:1px; }}
    .site-footer {{ flex-direction:column; gap:8px; }}
    .footer-sep {{ display:none; }}
  }}
</style>
</head>
<body>
<div class="container">
  {_nav_html(depth=0, home=True)}
  <div class="hero">
    <img src="kozgaz_logo.png" alt="Közgáz Basketball" class="hero-logo">
    <h1>KÖZGÁZ BASKETBALL</h1>
    <div class="sub">Közgáz SC és DSK/B &middot; NB2 Kelet &middot; 2026/27 szezon</div>
  </div>
  <section id="kovetkezo" class="anchor-section">
    <div class="section-title">KÖVETKEZŐ ESEMÉNYEK</div>
    <div class="hero-cta">
      {cards_html}
    </div>
  </section>
  <section id="legutobbi" class="anchor-section">{last_match_section}</section>
  <section id="tabella" class="anchor-section">{standings_section}</section>
  <section id="meccsek" class="anchor-section">{matches_section}</section>
  <section id="naptar" class="anchor-section">{calendar_section}</section>
  <section id="edzeslatogatas" class="anchor-section">{attendance_section}</section>
  <section id="feliratkozas" class="anchor-section">{_ics_subscribe_card('kozgaz-b')}</section>
  <footer class="site-footer">
    <a href="dashboards/2025-26/" class="footer-link">📁 2025/26 szezon archívum</a>
    <div class="footer-sep">·</div>
    <span class="footer-brand">www.kozgazkosar.hu</span>
  </footer>
</div>
</body>
</html>"""


def generate_index(players, cfg, team_key=None):
    cards = ""
    for name, filename, games, ppg, jersey, *rest in players:
        att = rest[0] if rest else None
        att_html = (lambda r: f'<div class="player-att">🏋️ {att} <span class="att-pct">({round(int(r[0])/int(r[1])*100)}%)</span></div>')(att.split('/')) if att else ''
        rank_html = f'<div class="rank">#{jersey}</div>' if jersey else ''
        cards += f"""
      <a href="{filename}" class="player-card">
        {rank_html}
        <div class="pinfo"><div class="player-name">{name}</div>
        <div class="player-meta">{games} meccs &nbsp;|&nbsp; {ppg} PPG</div>{att_html}</div>
      </a>"""

    nav = _nav_html(active_key=team_key, depth=1)
    return f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" type="image/png" href="/kozgaz_logo.png">
<link rel="apple-touch-icon" href="/kozgaz_logo.png">
<title>{cfg["team_short"]} — Játékos Dashboardok 2025/26</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&display=swap');
  :root {{
    --bg:#0a0b0e; --card:#151518; --card-hover:#1e1e24;
    --accent:#C41E3A; --accent2:#00cec9; --text:#e8e8f0; --text-dim:#8b8da0;
    --border:rgba(255,255,255,0.06);
  }}
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  body {{ font-family:'Inter',-apple-system,sans-serif; background:var(--bg); color:var(--text); min-height:100vh; padding:24px; }}
  .container {{ max-width:900px; margin:0 auto; }}
  {NAV_CSS}
  .team-header {{
    text-align:center; padding:40px 20px 30px;
    background:linear-gradient(135deg,#151518 0%,#2a1218 100%);
    border-radius:20px; margin-bottom:30px; border:1px solid var(--border);
  }}
  .team-header h1 {{
    font-size:2.2rem; font-weight:900;
    background:linear-gradient(135deg,#fff 30%,var(--accent) 100%);
    -webkit-background-clip:text; -webkit-text-fill-color:transparent;
  }}
  .team-header .sub {{ color:var(--text-dim); margin-top:6px; font-size:0.95rem; }}
  .team-header .sub span {{ color:var(--accent2); font-weight:600; }}
  .team-card {{
    display:flex; align-items:center; gap:20px;
    background:linear-gradient(135deg,#2a1218 0%,#1a1518 100%);
    border-radius:16px; padding:22px 28px; margin-bottom:24px;
    border:1px solid rgba(196,30,58,0.3); text-decoration:none; color:var(--text);
    transition:all 0.25s;
  }}
  .team-card:hover {{
    border-color:var(--accent); transform:translateY(-2px);
    box-shadow:0 10px 30px rgba(196,30,58,0.2);
  }}
  .team-card .team-icon {{
    font-size:2.2rem; min-width:50px; text-align:center;
  }}
  .team-card .team-title {{ font-weight:800; font-size:1.1rem; }}
  .team-card .team-desc {{ font-size:0.78rem; color:var(--text-dim); margin-top:2px; }}
  .team-card .team-arrow {{
    margin-left:auto; font-size:1.4rem; color:var(--accent); opacity:0.5;
    transition:opacity 0.2s, transform 0.2s;
  }}
  .team-card:hover .team-arrow {{ opacity:1; transform:translateX(4px); }}
  .player-grid {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:16px; }}
  .player-card {{
    display:flex; align-items:center; gap:16px;
    background:var(--card); border-radius:14px; padding:18px 20px;
    border:1px solid var(--border); text-decoration:none; color:var(--text);
    transition:all 0.2s;
  }}
  .player-card:hover {{
    background:var(--card-hover); border-color:var(--accent);
    transform:translateY(-2px); box-shadow:0 8px 24px rgba(196,30,58,0.15);
  }}
  .rank {{ font-size:1.1rem; font-weight:800; color:var(--accent); min-width:36px; }}
  .player-name {{ font-weight:700; font-size:0.95rem; }}
  .player-meta {{ font-size:0.75rem; color:var(--text-dim); margin-top:2px; }}
  .player-att {{ font-size:0.7rem; color:var(--accent2); margin-top:3px; }}
  .att-pct {{ opacity:0.7; }}
  .back-link {{
    display:inline-block; color:var(--text-dim); text-decoration:none;
    font-size:0.82rem; font-weight:600; margin-bottom:16px; opacity:0.7;
    transition:color 0.2s, opacity 0.2s;
  }}
  .back-link:hover {{ color:var(--accent); opacity:1; }}
</style>
</head>
<body>
<div class="container">
  {nav}
  <a href="../index.html" class="back-link">&larr; Főoldal</a>
  <div class="team-header">
    <h1>{cfg["team_name"]}</h1>
    <div class="sub">{cfg["group_name"]} &nbsp;|&nbsp; <span>2025/26 szezon</span> &nbsp;|&nbsp; Játékos dashboardok</div>
  </div>
  <a href="csapat.html" class="team-card">
    <div class="team-icon">📊</div>
    <div><div class="team-title">Csapat Statisztikák</div>
    <div class="team-desc">Eredmények, negyedek, run-ok, forgatókönyvek, érdekességek</div></div>
    <div class="team-arrow">→</div>
  </a>
  <div class="player-grid">{cards}
  </div>
</div>
</body>
</html>"""


def generate_team(team_key):
    cfg = TEAMS[team_key]
    out_dir = os.path.join(BASE_DIR, cfg["out_dir"])
    os.makedirs(out_dir, exist_ok=True)

    pbp = _is_pbp(cfg)
    conn = get_connection()
    tp = _team_like(conn, cfg)
    src_label = f"{'PBP' if pbp else 'Scoresheet'} ({cfg['comp_code']})"

    print(f"\n{'='*50}")
    print(f"  {cfg['team_name']} — {cfg['group_name']}")
    print(f"  Pattern: {tp}  |  Forrás: {src_label}")
    print(f"{'='*50}")

    roster = get_roster(conn, cfg, tp)
    generated = []

    if not roster:
        print(f"  ⚠ Nincs játékos adat — csak naptár generálás")
    else:
        # Fetch training attendance from Google Sheets (Közgáz B only)
        att_data = {}
        if team_key == "kozgaz-b":
            print(f"\n  Edzéslátogatás fetch (Google Sheets)...")
            att_data = fetch_training_attendance()
            if att_data:
                print(f"  ✓ {len(att_data)} játékos edzéslátogatása betöltve")
            else:
                print(f"  ⚠ Nem sikerült betölteni az edzéslátogatást")

        # Bundle modes: all + home + away mindig, plus alap+play ha NB2
        bundle_modes = ['all', 'home', 'away']
        if cfg.get("mkosz_extra_comps"):
            bundle_modes += ['alap', 'play']
        # Mode → (hv_filter, phase_filter)
        _mode_args = {
            'all':  (None, None),
            'home': ('H',  None),
            'away': ('V',  None),
            'alap': (None, 'alap'),
            'play': (None, 'play'),
        }

        for idx, player in enumerate(roster):
            lic = player[0]  # license_number or player_name (unified)
            name = player[1]
            slug = slugify(name)

            # Default bundle ('all') — eredeti viselkedés a player_data-hoz;
            # mellé a többi mode bundle-jét is kiszámoljuk
            bundles = {m: get_player_bundle(conn, cfg, tp, lic, *_mode_args[m]) for m in bundle_modes}
            game_log = bundles['all']['game_log']
            quarter_stats = bundles['all']['quarter_stats']
            opp_stats = bundles['all']['opp_stats']
            tech, unsport = bundles['all']['tech'], bundles['all']['unsport']

            # Training attendance (Közgáz B only)
            att = att_data.get(name)

            html = generate_html(player, game_log, quarter_stats, opp_stats, tech, unsport, cfg, training_att=att, bundles=bundles)

            filename = f"{slug}.html"
            filepath = os.path.join(out_dir, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(html)

            jersey_display = player[2] if player[2] else ''
            generated.append((name, filename, player[3], player[5], jersey_display, att))
            print(f"  ✓ {name} → {filename}")

        # Team dashboard (3 views: all / home / away)
        _team_stats_fn = get_team_stats_pbp if pbp else get_team_stats
        team_stats = _team_stats_fn(conn, cfg, tp)
        team_stats_home = _team_stats_fn(conn, cfg, tp, hv_filter='H')
        team_stats_away = _team_stats_fn(conn, cfg, tp, hv_filter='V')
        # Alapszakasz / Rájátszás bontás csak ha van extra comp (NB2 A/B)
        team_stats_alap = None
        team_stats_play = None
        if cfg.get("mkosz_extra_comps"):
            team_stats_alap = _team_stats_fn(conn, cfg, tp, phase_filter='alap')
            team_stats_play = _team_stats_fn(conn, cfg, tp, phase_filter='play')

        # Match-level pages — minden csapatra (tier-agnosztikus)
        # A generate_match_page() lekezeli ha hiányzik progression / scoring_events:
        # web-fallback meccseken csak a hero + Q-bontás + box score jelenik meg.
        generated_match_files = {}
        if True:
            _comps = _comp_list(cfg)
            _cph = ",".join("?" * len(_comps))
            all_match_rows = conn.execute(f"""
                SELECT m.gamecode FROM matches m
                WHERE m.comp_code IN ({_cph}) AND m.season = ?
                  AND (m.team_a_name LIKE ? OR m.team_b_name LIKE ?)
                  AND m.score_a + m.score_b > 0
                ORDER BY m.match_date DESC
            """, (*_comps, SEASON, tp, tp)).fetchall()
            if all_match_rows:
                match_dir = os.path.join(out_dir, "meccs")
                if os.path.isdir(match_dir):
                    for f_name in os.listdir(match_dir):
                        if f_name.endswith(".html"):
                            os.remove(os.path.join(match_dir, f_name))
                os.makedirs(match_dir, exist_ok=True)
                total = len(all_match_rows)
                print(f"\n  Meccs-oldalak generálása ({total} meccs)...")
                for i, row in enumerate(all_match_rows, 1):
                    gc = row[0]
                    details = get_match_details(conn, cfg, tp, gc)
                    if details:
                        match_html = generate_match_page(details, cfg, team_key)
                        with open(os.path.join(match_dir, f"{gc}.html"), "w", encoding="utf-8") as f:
                            f.write(match_html)
                        generated_match_files[gc] = f"meccs/{gc}.html"
                        print(f"    [{i}/{total}] meccs/{gc}.html")
                print(f"  ✓ {len(generated_match_files)} meccs-oldal kész")

        team_html = generate_team_dashboard(team_stats, cfg, team_key=team_key, att_data=att_data,
                                            stats_home=team_stats_home, stats_away=team_stats_away,
                                            stats_alap=team_stats_alap, stats_play=team_stats_play,
                                            match_urls=generated_match_files)
        with open(os.path.join(out_dir, "csapat.html"), "w", encoding="utf-8") as f:
            f.write(team_html)
        print(f"\n  ✓ csapat.html (csapat dashboard)")

        # Csoport-összehasonlítás oldal csak NB2 csapatokra (van mkosz_extra_comps)
        if cfg.get("mkosz_extra_comps"):
            alap_data = get_league_comparison(conn, cfg["comp_code"])
            play_data = get_league_comparison(conn, cfg["mkosz_extra_comps"][0])
            if alap_data or play_data:
                comp_html = generate_league_comparison_page(cfg, alap_data, play_data, team_key=team_key)
                with open(os.path.join(out_dir, "csoport.html"), "w", encoding="utf-8") as f:
                    f.write(comp_html)
                print(f"  ✓ csoport.html (alap: {len(alap_data)}, rájátszás: {len(play_data)} csapat)")

    # Calendar — scrape from MKOSZ (or megye for county), fall back to SQLite
    if cfg.get("county"):
        print(f"\n  Meccsnaptár scraping (megye.hunbasket.hu)...")
        cal_data = scrape_schedule_county(cfg)
    else:
        print(f"\n  Meccsnaptár scraping (mkosz.hu)...")
        cal_data = scrape_schedule(cfg)
    if cal_data:
        played = sum(1 for m in cal_data if m["played"])
        upcoming = len(cal_data) - played
        print(f"  ✓ {len(cal_data)} meccs scraped ({played} lejátszott, {upcoming} következő)")

        # Sorsolás JSON a Gametime app importjához — csak scrape-elt adatból
        if cfg.get("publish_schedule_json"):
            json_dir = os.path.join(BASE_DIR, "data", team_key)
            os.makedirs(json_dir, exist_ok=True)
            with open(os.path.join(json_dir, "schedule.json"), "w", encoding="utf-8") as f:
                f.write(generate_schedule_json(cal_data, cfg, team_key))
            print(f"  ✓ data/{team_key}/schedule.json ({len(cal_data)} meccs)")
    else:
        print(f"  ⚠ Scraping sikertelen, DB fallback...")
        cal_data = get_calendar_data_db(conn, cfg, tp)
    if cal_data:
        # naptar.html eltávolítva 2026-09: a homepage NAPTÁR szekció ugyanezt mutatja

        # ICS naptár-feed (feliratkozáshoz)
        ics_content = generate_ics(cal_data, cfg)
        # A repo gyökerébe rakjuk hogy a webcal://www.kozgazkosar.hu/{team_key}.ics stimmeljen
        ics_path = os.path.join(BASE_DIR, f"{team_key}.ics")
        with open(ics_path, "w", encoding="utf-8") as f:
            f.write(ics_content)
        print(f"  ✓ {team_key}.ics ({len(cal_data)} esemény)")

    # dashboards/index.html csak akkor generálódik, ha van roster (van értelme
    # a játékos-grid oldalnak). 2026/27 elején üres → skip.
    if generated:
        index_html = generate_index(generated, cfg, team_key=team_key)
        with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(index_html)
        print(f"  ✓ index.html")

    conn.close()
    print(f"  Összesen {len(generated)} játékos + 1 csapat dashboard → {cfg['out_dir']}/")

    # Return schedule data for homepage
    return cal_data


def generate_site():
    """Generate all team dashboards and the homepage."""
    team_data = {}
    for key in TEAMS:
        try:
            cal = generate_team(key)
        except Exception as e:
            print(f"  ⚠ {key} generálás sikertelen: {e}")
            cal = None
        team_data[key] = cal or []

    # Build homepage summaries
    summaries = []
    for t in NAV_TEAMS:
        key = t["key"]
        if key not in TEAMS:
            continue
        cfg = TEAMS[key]
        matches = team_data.get(key, [])
        played = [m for m in matches if m.get("played") and m.get("home_score") is not None]
        upcoming = [m for m in matches if not m.get("played") or m.get("home_score") is None]
        upcoming.sort(key=lambda x: x["date"])

        wins = sum(1 for m in played if (m["home_score"] > m["away_score"]) == m["is_home"])
        losses = len(played) - wins

        recent = sorted(played, key=lambda x: x["date"])

        # Standings scrape (bajnoki tabella)
        standings = scrape_standings(cfg)
        if standings:
            print(f"  ✓ Tabella scraped ({len(standings)} csapat)")

        summaries.append({
            "key": key,
            "label": t["label"],
            "href": t["href"],
            "group": cfg["group_name"],
            "short": cfg["team_short"],
            "league": cfg.get("league", "nb2"),
            "team_key": key,
            "team_pattern": cfg.get("team_pattern", ""),
            "wins": wins,
            "losses": losses,
            "upcoming": upcoming,
            "recent": recent,
            "cal_data": matches,
            "standings": standings,
        })

    # Hepp Kupa meccs-oldalak (scoresheet.sqlite alapján, külön a bajnokitól)
    # Ugyanazt a gazdag generate_match_page()-t használjuk mint a bajnoki meccsekhez:
    # a get_hepp_match_details() ugyanolyan shape-ű dict-et ad vissza.
    kg_b = TEAMS.get("kozgaz-b")
    if kg_b:
        hepp = get_hepp_cup_matches(kg_b["team_pattern"])
        if hepp:
            meccs_dir = os.path.join(BASE_DIR, kg_b["out_dir"], "meccs")
            os.makedirs(meccs_dir, exist_ok=True)
            for m in hepp:
                details = get_hepp_match_details(m['match_id'], kg_b["team_pattern"])
                if not details:
                    continue
                html = generate_match_page(details, kg_b, "kozgaz-b")
                out_path = os.path.join(meccs_dir, f"{m['match_id']}.html")
                with open(out_path, "w", encoding="utf-8") as f:
                    f.write(html)
            print(f"  ✓ {len(hepp)} Hepp Kupa meccs-oldal → {kg_b['out_dir']}/meccs/")

    hp = generate_homepage(summaries)
    with open(os.path.join(BASE_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(hp)
    print(f"\n  ✓ index.html (főoldal)")


def main():
    if len(sys.argv) > 1:
        keys = sys.argv[1:]
        if "all" in keys or "site" in keys:
            generate_site()
        else:
            for key in keys:
                if key in TEAMS:
                    generate_team(key)
                else:
                    print(f"  ⚠ Ismeretlen csapat: {key}. Elérhető: {', '.join(TEAMS.keys())}, all, site")
    else:
        generate_site()


if __name__ == "__main__":
    main()
