#!/usr/bin/env python3
"""A Közgáz B statisztikái JSON-ban a Gametime appnak (Andris forkja).

Kimenet (az --out mappába, a GitHub Pages ezt teszi közzé):
  data/kozgaz-b/seasons.json              — az elérhető szezonok
  data/kozgaz-b/{szezon}/stats.json       — meccsek, játékosok, csapat
  data/kozgaz-b/{szezon}/standings.json   — tabella (MKOSZ)
  data/kozgaz-b/history.json              — szezonról szezonra (csapat, játékosok)
  data/kozgaz-b/stats.json, standings.json — a mostani szezon ugyanígy

Minden szám a generate_dashboards.py lekérdezéseiből és compute_*/_compute_*
függvényeiből jön, ugyanazokból, amikből a kozgazkosar.hu oldalai készülnek; itt
csak JSON-ba rendezzük őket. Forrás: a mkosz-stats nyilvános adatbázisa (Dani napi
importja után), a tabella a mkosz.hu-ról. A workflow-ban az adatbázis másolatát a
box_score_repair.py előbb kiegészíti a hiányzó Közgáz-sorokkal (repaired_rows tábla;
docs/scoresheet-extraction-fix.md), a mkosz_check.py pedig a Közgáz pontjait, triplái és
büntetői szerint összeveti az MKOSZ meccsoldalával (mkosz_corrections, mkosz_checks
tábla); az export ebből a másolatból fut.

A mezők leírása: docs/STATS_JSON.md (a schemas/*.schema.json-ból generálva).

Használat:
  python3 export_stats.py --db mkosz_stats.sqlite --out public \
      [--previous-base https://…/data/kozgaz-b] [--db-updated-at 2026-11-15T14:28:58Z]
"""

import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

import generate_dashboards as gd

TEAM_KEY = "kozgaz-b"
VERSION = 1

# Kupák: a meccslistában és a meccsoldalakon benne vannak, a szezonösszesítőkben
# (játékos, csapat) nem — ahogy a kozgazkosar.hu-n sem.
CUP_COMPS = {"huna_cup"}
# Az app rövid nevei, ahol a honlap szótárától (gd.CALENDAR_SHORT) eltérnek: csak
# a JSON-ba kerülnek, a honlap változatlan (Andris, 2026-11-17).
APP_SHORT_NAMES = {"RADOBASKET TÖRÖKBÁLINT": "Rado.Tbálint"}


def table_short(name):
    """Egy csapat rövid neve a JSON-ban: a honlap naptárának rövidítése, az app
    eltéréseivel (APP_SHORT_NAMES, a teljes névre; a szóközök — dupla, nem törő —
    egyetlen szóközre véve, hogy egy forrás apró eltérése ne ejtse ki)."""
    return APP_SHORT_NAMES.get(" ".join(name.split()).upper(), gd.calendar_short_name(name))


COMP_LABELS = {
    "hun3k": "NB2 Kelet",
    "hun3kob": "NB2 Közép B",
    "hun3_plya": "NB2 alsóházi rájátszás",
    "huna_cup": "Hepp Kupa",
}
VIEW_MODES = {"all": None, "home": "H", "away": "V"}
# A csapat alapszakasz / rájátszás nézete (a honlap Alapszakasz / Rájátszás gombjai).
PHASE_MODES = {"regular": "alap", "playoff": "play"}
SCENARIO_LABELS = {
    "HT_LEAD": "Félidőben vezet",
    "HT_TRAIL": "Félidőben hátrányban",
    "3Q_LEAD": "3 negyed után vezet",
    "3Q_TRAIL": "3 negyed után hátrányban",
}
STANDINGS_SOURCE = "MKOSZ"


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def season_label(season):
    """'x2627' → '2026/27'."""
    m = re.fullmatch(r"x(\d\d)(\d\d)", season)
    return f"20{m.group(1)}/{m.group(2)}" if m else season


def comp_phase(comp):
    if comp in CUP_COMPS:
        return "cup"
    return "playoff" if "_ply" in comp else "regular"


def comp_label(comp):
    return COMP_LABELS.get(comp, gd.TEAMS[TEAM_KEY]["group_name"] if comp == gd.TEAMS[TEAM_KEY]["comp_code"] else comp)


def pattern_regex(sql_like):
    """'%KÖZGÁZ%DSK/B%' → kis-nagybetűtől független regex."""
    return re.compile(".*".join(re.escape(part) for part in sql_like.split("%")), re.IGNORECASE)


def player_key(license_number, name):
    """A játékoskulcs: a licencszám, ha van, különben a névből képzett slug."""
    if license_number:
        return str(license_number), "license"
    return gd.slugify(name or ""), "name_slug"


def load_repaired(conn):
    """A box_score_repair.py által pótolt sorok: {(gamecode, csapat A/B, licencszám)}.
    Üres, ha az adatbázis nem a javított másolat (nincs repaired_rows tábla)."""
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'repaired_rows'").fetchone()
    if not has:
        return set()
    return {(gc, team, lic) for gc, team, lic in
            conn.execute("SELECT gamecode, team, license_number FROM repaired_rows") if lic}


def load_repaired_fouls(conn):
    """A box_score_repair.py által javított faultok: {(gamecode, csapat A/B, licencszám):
    Dani értéke}. Üres, ha az adatbázis nem a javított másolat (nincs repaired_fouls tábla)."""
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'repaired_fouls'").fetchone()
    if not has:
        return {}
    return {(gc, team, lic): pf for gc, team, lic, pf in
            conn.execute("SELECT gamecode, team, license_number, pf_source FROM repaired_fouls") if lic}


def _table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()


def load_mkosz_corrections(conn):
    """A mkosz_check.py által az MKOSZ szerint javított sorok: {(gamecode, csapat A/B,
    licencszám): a jegyzőkönyv (Dani adatbázisa) szerinti értékek}. Üres, ha az
    adatbázis nem a javított másolat."""
    if not _table_exists(conn, "mkosz_corrections"):
        return {}
    return {(gc, team, lic): {"points": p, "fg2_made": f2, "fg3_made": f3, "ft_made": ftm, "ft_att": fta}
            for gc, team, lic, p, f2, f3, ftm, fta in conn.execute(
                "SELECT gamecode, team, license_number, points, fg2_made, fg3_made, ft_made, ft_attempted "
                "FROM mkosz_corrections")}


def load_mkosz_checks(conn):
    """Az MKOSZ-összevetés meccsenként: {gamecode: {"status", "detail"}}. Üres, ha nem futott."""
    if not _table_exists(conn, "mkosz_checks"):
        return {}
    return {gc: {"status": st, "detail": detail}
            for gc, st, detail in conn.execute("SELECT gamecode, status, detail FROM mkosz_checks")}


def box_score_check(players, official, unassigned_fouls):
    """A forrás-ellenőrzés a pótlás előtti állapotból: a box_points csak a forrás
    sorainak pontjai, a pótolt (repaired) és a generátor által a kosarakból
    kiegészített (reconstructed) sorok nélkül. A remaining_difference a pótlás után
    is hiányzó pont; a reconstructed sorok ebbe beleszámítanak, mert azok
    ellenőrizetlenek (csak a kosarak mezszámából, név nélkül vagy más meccsről vett
    névvel)."""
    repaired = sum(p["points"] for p in players if p["repaired"])
    reconstructed = sum(p["points"] for p in players if p["reconstructed"])
    box = sum(p["points"] for p in players) - repaired - reconstructed
    return {
        "official_points": official,
        "box_points": box,
        "difference": official - box,
        "repaired_points": repaired,
        "remaining_difference": official - box - repaired,
        "unassigned_fouls": unassigned_fouls,
    }


def discover_seasons(conn):
    """Melyik szezonban mely bajnokságokban van a Közgáz B-nek lejátszott meccse."""
    pat = gd.TEAMS[TEAM_KEY]["team_pattern"]
    rows = conn.execute("""
        SELECT season, comp_code, COUNT(*), MIN(match_date), MAX(match_date)
        FROM matches
        WHERE (team_a_name LIKE ? OR team_b_name LIKE ?) AND score_a + score_b > 0
        GROUP BY season, comp_code
    """, (pat, pat)).fetchall()
    seasons = {}
    for season, comp, n, first, last in rows:
        s = seasons.setdefault(season, {"comps": {}, "first": first, "last": last})
        s["comps"][comp] = n
        s["first"] = min(s["first"], first)
        s["last"] = max(s["last"], last)
    return seasons


def season_configs(season, comps):
    """A szezon bajnoki és kupa cfg-je (a TEAMS dict mintájára)."""
    base = gd.TEAMS[TEAM_KEY]
    league = [c for c in comps if c not in CUP_COMPS]
    # Alapszakasz elöl, rájátszás utána; a bajnoki összesítők ezekből készülnek.
    league.sort(key=lambda c: (comp_phase(c) != "regular", -comps[c], c))
    cfg = dict(base)
    cfg["comp_code"] = league[0] if league else base["comp_code"]
    cfg["mkosz_extra_comps"] = league[1:]
    cfg["mkosz_season"] = season
    cfg["mkosz_comp"] = cfg["comp_code"]
    cup_cfgs = {}
    for c in comps:
        if c in CUP_COMPS:
            cc = dict(base)
            cc["comp_code"] = c
            cc["mkosz_extra_comps"] = []
            cup_cfgs[c] = cc
    return cfg, league, cup_cfgs


# ─────────────────────────────── meccsek ───────────────────────────────

def match_json(conn, season, comp, gamecode, cfg, tp, scoresheet_id, repaired, repaired_fouls,
               mkosz_corrections=None, mkosz_checks=None):
    mkosz_corrections = mkosz_corrections or {}
    mkosz_checks = mkosz_checks or {}
    details = gd.get_match_details(conn, cfg, tp, gamecode)
    if not details:
        return None
    v = gd.compute_match_view(details, cfg)
    kg_side = details["kg_side"]
    home = details["kg_is_home"]

    def side(team_ab):
        return "home" if team_ab == "A" else "away"

    def correction_key(p):
        # mkosz_check.py: a licencszám, licenc nélküli sornál a név
        return (gamecode, kg_side, p.get("license_number") or p["name"])

    kg_players = []
    jersey_key = {}
    for p in v["kg_players"]:
        key, key_type = player_key(p.get("license_number"), p["name"])
        if p["jersey"] != "":
            jersey_key[p["jersey"]] = key
        kg_players.append({
            "key": key, "key_type": key_type,
            "jersey": p["jersey"] if p["jersey"] != "" else None,
            "name": p["name"],
            "starter": bool(p["starter"]),
            "points": p["points"], "fg2_made": p["fg2_made"], "fg3_made": p["fg3_made"],
            "ft_made": p["ft_made"], "ft_att": p["ft_att"], "pf": p["pf"],
            "tech": p.get("tech", 0), "unsport": p.get("unsport", 0),
            "reconstructed": bool(p.get("_reconstructed")),
            "repaired": (gamecode, kg_side, p.get("license_number")) in repaired,
            "pf_repaired": (gamecode, kg_side, p.get("license_number")) in repaired_fouls,
            "pf_source": repaired_fouls.get((gamecode, kg_side, p.get("license_number"))),
            "stats_source": "mkosz" if correction_key(p) in mkosz_corrections else "scoresheet",
            "scoresheet_stats": mkosz_corrections.get(correction_key(p)),
        })

    opp = v["opp_total"]
    events = []
    for ev, (minute, estimated) in zip(v["progression"], v["minutes"]):
        events.append({
            "seq": ev["seq"], "quarter": ev["quarter"],
            "minute": minute, "minute_estimated": estimated,
            "team": side(ev["team"]), "is_kozgaz": ev["team"] == kg_side,
            "player": ev["player"], "points": ev["points"], "shot": ev["shot"],
            "home_score": ev["score_a"], "away_score": ev["score_b"],
        })

    def dist(d):
        if not d:
            return None
        return {"points_2": d["p2"], "points_3": d["p3"], "points_ft": d["pft"], "total": d["total"],
                "pct_2": d["pct2"], "pct_3": d["pct3"], "pct_ft": d["pctft"]}

    sb = v["starter_bench"]
    return {
        "gamecode": gamecode,
        "mkosz_match_id": gamecode,
        "scoresheet_match_id": scoresheet_id,
        "competition": comp,
        "competition_label": comp_label(comp),
        "phase": comp_phase(comp),
        "is_cup": comp in CUP_COMPS,
        "date": details["match_date"],
        "time": details["match_time"] or None,
        "venue": details["venue"] or None,
        "home_team": details["team_a_name"],
        "away_team": details["team_b_name"],
        "home_team_short": v["home_label"],
        "away_team_short": v["away_label"],
        "is_home": home,
        "opponent": details["opp_team_name"],
        "opponent_short": gd.shorten_opponent(details["opp_team_name"]),
        "opponent_table_short": table_short(details["opp_team_name"]),
        "home_score": details["score_a"],
        "away_score": details["score_b"],
        "kozgaz_score": details["kg_score"],
        "opponent_score": details["opp_score"],
        "won": bool(details["kg_won"]),
        "mkosz_url": f"https://mkosz.hu/merkozes/{season}/{comp}/{gamecode}",
        "quarters": [{"quarter": q, "home": sa, "away": sb_} for q, sa, sb_ in v["q_rows"]],
        "quarters_source": "events" if v["progression"] else "quarter_scores",
        "kozgaz_totals": dict(v["totals"]),
        "box_score_check": box_score_check(kg_players, v["kg_official"], v["orphan_fouls"]),
        "fouls_repaired": any(gc == gamecode and team == kg_side for gc, team, _ in repaired_fouls),
        "mkosz_check": mkosz_checks.get(gamecode),
        "opponent_totals": {
            "points": opp["points"], "fg2_made": opp["fg2_made"], "fg3_made": opp["fg3_made"],
            "ft_made": opp["ft_made"], "ft_att": opp["ft_att"], "ft_pct": v["opp_ft_pct"],
            "top_scorer": ({"name": opp["top_scorer"]["name"], "points": opp["top_scorer"]["points"]}
                           if opp["top_scorer"] else None),
        },
        "players": kg_players,
        "progression": {
            "events": events,
            "quarter_ends": [{"quarter": m["q"], "seq": m["x"], "home": m["home"], "away": m["away"]}
                             for m in v["q_markers"]],
        },
        "facts": {
            "comparisons": [{"label": label, "home": hv, "away": av, "format": fmt, "note": note}
                            for label, hv, av, fmt, note in v["vs_items"]],
            "starter_bench": ({
                "home_starter": sb["home_starter"], "home_bench": sb["home_bench"],
                "away_starter": sb["away_starter"], "away_bench": sb["away_bench"],
                "home_unaccounted": sb["home_unaccounted"], "away_unaccounted": sb["away_unaccounted"],
            } if sb else None),
            "lead_changes": v["lead_changes"] if v["has_progression"] else None,
        },
        "quarter_mvps": [{
            "quarter": m["q"],
            "home": {"player": m["home"][0], "points": m["home"][1]},
            "away": {"player": m["away"][0], "points": m["away"][1]},
        } for m in v["quarter_mvps"]],
        "scoring_distribution": {"kozgaz": dist(v["kg_dist"]), "opponent": dist(v["opp_dist"])},
        "foul_timeline": [{
            "jersey": row["jersey"],
            "name": row["name"],
            "player_key": jersey_key.get(row["jersey"]),
            "fouled_out": row["fouled_out"],
            "fouls": [{"quarter": f["quarter"], "minute": f["minute"], "game_minute": f["t"]} for f in row["fouls"]],
        } for row in v["foul_timeline"]],
    }


def season_matches(conn, season, comps, cfg, cup_cfgs, repaired, repaired_fouls,
                   mkosz_corrections=None, mkosz_checks=None):
    tp_league = gd._team_like(conn, cfg)
    tps = {c: tp_league for c in comps if c not in CUP_COMPS}
    for c, cc in cup_cfgs.items():
        tps[c] = gd._team_like(conn, cc)
    out = []
    for comp, tp in tps.items():
        rows = conn.execute("""
            SELECT gamecode, scoresheet_match_id FROM matches
            WHERE season = ? AND comp_code = ?
              AND (team_a_name LIKE ? OR team_b_name LIKE ?)
              AND score_a + score_b > 0
        """, (season, comp, tp, tp)).fetchall()
        for gamecode, scoresheet_id in rows:
            m = match_json(conn, season, comp, gamecode, cup_cfgs.get(comp, cfg), tp, scoresheet_id, repaired,
                           repaired_fouls, mkosz_corrections, mkosz_checks)
            if m:
                out.append(m)
    out.sort(key=lambda m: (m["date"], m["time"] or "", m["gamecode"]))
    return out


# ─────────────────────────────── játékosok ───────────────────────────────

def player_view_json(player, bundle, competition_of, repaired_games, pf_repaired_games, mkosz_games=frozenset()):
    view = gd._compute_player_view(player, bundle, with_ids=True)
    strengths, weaknesses = gd.generate_insights(
        player[1], view["games"], view["ppg"], view["fg3"], view["ft_m"], view["ft_a"],
        view["pf_pg"], view["max_pts"], bundle["quarter_stats"], bundle["opp_stats"],
        bundle["game_log"], view["total_pts"], view["starts"],
    )
    games = []
    for g in view["js_games"]:
        played = g["pts"] is not None
        games.append({
            "gamecode": g["gamecode"],
            "competition": competition_of.get(g["gamecode"]),
            "date": g["iso_date"],
            "is_home": g["hv"] == "H",
            "opponent": g["opp_full"],
            "opponent_short": g["opp"],
            "opponent_table_short": table_short(g["opp_full"]),
            "result": g["res"],
            "kozgaz_score": g["kg_score"],
            "opponent_score": g["opp_score"],
            "played": played,
            "points": g["pts"] if played else None,
            "fg2_made": g["fg2"] if played else None,
            "fg3_made": g["fg3"] if played else None,
            "ft_made": g["ft_m"] if played else None,
            "ft_att": g["ft_a"] if played else None,
            "pf": g["pf"] if played else None,
            "share_pct": g["share"] if played else None,
            "starter": g["start"] if played else None,
            "repaired": played and g["gamecode"] in repaired_games,
            "pf_repaired": played and g["gamecode"] in pf_repaired_games,
            "stats_source": (("mkosz" if g["gamecode"] in mkosz_games else "scoresheet") if played else None),
        })
    return {
        "summary": {
            "games": view["games"], "points": view["total_pts"], "ppg": view["ppg"],
            "fg2_made": view["fg2"], "fg3_made": view["fg3"],
            "ft_made": view["ft_m"], "ft_att": view["ft_a"], "ft_pct": view["ft_pct"],
            "pf": view["pf"], "pf_per_game": view["pf_pg"], "max_points": view["max_pts"],
            "starts": view["starts"], "share_pct": view["share_pct"],
            "tech": view["tech"], "unsport": view["unsport"],
        },
        "scoring_split": {"points_2": view["pts_2fg"], "points_3": view["pts_3fg"], "points_ft": view["pts_ft"]},
        "quarters": [{"quarter": i + 1, "points": view["q_data"][i], "threes": view["q_3fg_data"][i]}
                     for i in range(4)],
        "games": games,
        "insights": {"strengths": strengths, "weaknesses": weaknesses},
    }


def season_players(conn, cfg, tp, competition_of, repaired, repaired_fouls, mkosz_corrections=None):
    has_phase = bool(cfg.get("mkosz_extra_comps"))
    out = []
    for player in gd.get_roster(conn, cfg, tp):
        lic, name, jersey = player[0], player[1], player[2]
        has_license = lic is not None and lic != name
        key, key_type = player_key(lic if has_license else None, name)
        repaired_games = {gc for gc, _, rl in repaired if has_license and rl == lic}
        pf_repaired_games = {gc for gc, _, rl in repaired_fouls if has_license and rl == lic}
        mkosz_games = {gc for gc, _, rl in (mkosz_corrections or {}) if has_license and rl == lic}
        views = {}
        for mode, hv in VIEW_MODES.items():
            bundle = gd.get_player_bundle(conn, cfg, tp, lic, hv_filter=hv)
            views[mode] = player_view_json(player, bundle, competition_of, repaired_games, pf_repaired_games,
                                           mkosz_games)
        # A szakaszok, mint a csapatnál (season_team): rájátszás nélküli szezonban null.
        for mode, phase in PHASE_MODES.items():
            for side, hv in VIEW_MODES.items():
                bundle = (gd.get_player_bundle(conn, cfg, tp, lic, hv_filter=hv, phase_filter=phase)
                          if has_phase else None)
                views[mode if side == "all" else f"{mode}_{side}"] = (
                    player_view_json(player, bundle, competition_of, repaired_games, pf_repaired_games,
                                     mkosz_games)
                    if bundle else None)
        out.append({
            "key": key, "key_type": key_type, "name": name,
            "jersey": jersey, "slug": gd.slugify(name),
            "views": views,
        })
    return out


# ─────────────────────────────── csapat ───────────────────────────────

def fact_segments(text):
    """'Legerősebb negyed: <b>Q2</b> (…)' → [{text, bold}] (a honlap fact-szövegei)."""
    segs = []
    for part in re.split(r"(<b>.*?</b>)", text):
        if not part:
            continue
        bold = part.startswith("<b>")
        segs.append({"text": re.sub(r"</?b>", "", part), "bold": bold})
    return segs


def abs_diff_per_game(game_log):
    """A meccsenkénti pontkülönbségek abszolút értékének átlaga, egy tizedesre: mennyire
    voltak egyoldalúak a meccsek (a diff_per_game előjeles, abban a győzelmek és a
    vereségek kioltják egymást). A nézet meccsnaplójából; az eredmény nélküli és a 0:0-s
    (le nem játszott) sor nem számít, mint a csoport-összehasonlításban. A mérleg a
    jegyzőkönyves ágon (get_team_stats, a Közgáz B-é) ezeket is számolja, a PBP-ágon
    nem; a Közgáz B meccsei közt 2026-12-07-én nincs ilyen. Meccs nélkül 0, mint a többi
    átlag. A kerekítés a fél felé felfelé, mint a mérleg SQLite ROUND-ja (6,25 → 6,3; a
    Python round-ja 6,2-t adna); az előjeles érték két kerekített átlag különbsége, ezért
    tőle egy tizeddel eltérhet."""
    diffs = [abs(g[4] - g[5]) for g in game_log
             if g[4] is not None and g[5] is not None and g[4] + g[5] > 0]
    if not diffs:
        return 0
    mean = Decimal(sum(diffs)) / Decimal(len(diffs))
    return float(mean.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def team_view_json(d, competition_of):
    js = gd._stats_to_js(d)
    sc = js["sc"]
    return {
        "record": {
            "games": js["games"], "wins": js["wins"], "losses": js["losses"],
            "scored": js["scored"], "allowed": js["allowed"],
            "ppg": js["ppg"], "opp_ppg": js["opp_ppg"], "diff_per_game": js["diff"],
            "abs_diff_per_game": abs_diff_per_game(d["game_log"]),
            "best_score": js["best_score"], "most_allowed": js["most_allowed"],
            "players_used": js["players_used"],
            "home_wins": js["home_w"], "home_games": js["home_g"],
            "away_wins": js["away_w"], "away_games": js["away_g"],
        },
        "games": [{
            "gamecode": g[0], "competition": competition_of.get(g[0]), "date": g[1],
            "is_home": g[2] == "H", "opponent": g[3], "opponent_short": gd.shorten_opponent(g[3]),
            "opponent_table_short": table_short(g[3]),
            "kozgaz_score": g[4], "opponent_score": g[5], "result": "W" if g[4] > g[5] else "L",
        } for g in d["game_log"] if g[4] is not None and g[5] is not None],
        "quarters": [{"quarter": i + 1, "kozgaz_avg": js["q_kg"][i], "opponent_avg": js["q_op"][i],
                      "won": js["q_won"][i], "lost": js["q_lost"][i]} for i in range(len(js["q_kg"]))],
        "scenarios": [{"key": k, "label": label, "games": sc.get(k, [0, 0])[0], "wins": sc.get(k, [0, 0])[1]}
                      for k, label in SCENARIO_LABELS.items()],
        "scoring_split": {"points_2": js["pts2"], "points_3": js["pts3"], "points_ft": js["pts_ft"],
                          "pct_2": js["pct2"], "pct_3": js["pct3"], "pct_ft": js["pct_ft"],
                          "ft_made": js["ftm"], "ft_att": js["fta"]},
        "runs_for": [run_json(r) for r in d["runs_for"]],
        "runs_against": [run_json(r) for r in d["runs_against"]],
        "facts": [fact_segments(f) for f in js["facts"]],
    }


def run_json(r):
    date, opp, sq, eq, pts, baskets = r[:6]
    return {"date": date, "opponent": opp, "opponent_short": gd.shorten_opponent(opp),
            "opponent_table_short": table_short(opp),
            "start_quarter": sq, "end_quarter": eq, "points": pts, "baskets": baskets}


def season_team(conn, cfg, tp, competition_of):
    """A csapat nézetei: összes / hazai / idegen, és — ha a szezonban van rájátszás
    is, mint a honlapon — alapszakasz / rájátszás, azok hazai és idegen fele is
    (`regular_home` …; az app a két szűrőt kombinálja). Rájátszás nélkül ezek null."""
    fn = gd.get_team_stats_pbp if gd._is_pbp(cfg) else gd.get_team_stats
    views = {mode: team_view_json(fn(conn, cfg, tp, hv_filter=hv), competition_of)
             for mode, hv in VIEW_MODES.items()}
    has_phase = bool(cfg.get("mkosz_extra_comps"))
    for mode, phase in PHASE_MODES.items():
        for side, hv in VIEW_MODES.items():
            key = mode if side == "all" else f"{mode}_{side}"
            views[key] = (team_view_json(fn(conn, cfg, tp, hv_filter=hv, phase_filter=phase), competition_of)
                          if has_phase else None)
    return {"views": views}


def _per_game(key, label, fewer_is_better):
    return (key, label, lambda d: d[key], None, fewer_is_better, lambda d: f'{d[key]:.1f}')


# Az app választójának sorrendje és feliratai (Andris, 2026-12-06): a honlap mutatói (a
# büntetősek FT-vel), és az app saját mutatói, a kapottak (kevesebb a jobb) és a saját
# büntetőkísérlet. A meccsenkénti párok egy alakban, a jelző a végén zárójelben, mint a
# PPG/OPPG-nél: „… (dobott)”, „… (kapott)”. A kulcsok nem változnak (az app ezekkel jegyzi
# meg a választást). A honlap LEAGUE_METRICS-e, sorrendje és feliratai nem változnak.
APP_LABELS = {
    "fg2_pg": "2FG / meccs (dobott)",
    "fg3_pg": "3FG / meccs (dobott)",
    "ftm_pg": "FT pont / meccs (dobott)",
    "ft_pct": "FT%",
    # A bajnokság összes saját büntetőkísérlete (a honlapon „Dobott büntető / idény”).
    "fta_total": "FT-kísérlet / idény",
}
APP_ORDER = ["wl", "ppg", "oppg", "fg2_pg", "fg2_against_pg", "fg3_pg", "fg3_against_pg",
             "ftm_pg", "ftm_against_pg", "fta_pg", "fta_against_pg", "ft_pct", "fta_total"]


def _app_league_metrics():
    """A választó mutatói az APP_ORDER sorrendjében: a honlap nyolca az APP_LABELS
    feliratával, és az app saját mutatói meccsenként."""
    own = [
        _per_game("fg2_against_pg", "2FG / meccs (kapott)", True),
        _per_game("fg3_against_pg", "3FG / meccs (kapott)", True),
        _per_game("ftm_against_pg", "FT pont / meccs (kapott)", True),
        _per_game("fta_pg", "FT-kísérlet / meccs (dobott)", False),
        _per_game("fta_against_pg", "FT-kísérlet / meccs (kapott)", True),
    ]
    by_key = {m[0]: m for m in gd.LEAGUE_METRICS + own}
    return [(k, APP_LABELS.get(k, by_key[k][1])) + by_key[k][2:] for k in APP_ORDER]


APP_LEAGUE_METRICS = _app_league_metrics()


def _team_key(name):
    return " ".join((name or "").split()).upper()


def short_box_score_teams(conn, comp):
    """A bajnokság azon csapatai, amelyeknek egy lejátszott meccsén valamelyik oldal box
    score-ja nem adja ki a végeredményt (nincs sora, a sorok pontjainak összege, vagy a
    2·2FG + 3·3FG + büntető eltér), vagy egy sorában hiányzik a büntetőkísérlet, vagy
    kevesebb, mint a bedobott (2026-12-06, az FT-kísérlet mutatói miatt). Mindkét csapat
    érintett: az egyiknek a dobott, a másiknak a kapott értéke hiányos. A 0:0-s meccs nem
    számít (gd.get_league_comparison)."""
    rows = conn.execute("""
        WITH sides AS (
            SELECT gamecode, 'A' AS side, team_a_name AS name, team_b_name AS opp, score_a AS score
            FROM matches WHERE comp_code = ? AND season = ? AND score_a IS NOT NULL
                AND score_a + score_b > 0
            UNION ALL
            SELECT gamecode, 'B', team_b_name, team_a_name, score_b
            FROM matches WHERE comp_code = ? AND season = ? AND score_a IS NOT NULL
                AND score_a + score_b > 0
        )
        SELECT s.name, s.opp
        FROM sides s
        LEFT JOIN player_game_stats p ON p.gamecode = s.gamecode AND p.team = s.side
        GROUP BY s.gamecode, s.side
        HAVING COUNT(p.player_name) = 0
            OR SUM(COALESCE(p.points, 0)) != s.score
            OR SUM(2 * COALESCE(p.fg2_made, 0) + 3 * COALESCE(p.fg3_made, 0)
                   + COALESCE(p.ft_made, 0)) != s.score
            OR SUM(CASE WHEN p.ft_attempted IS NULL
                        OR p.ft_attempted < COALESCE(p.ft_made, 0) THEN 1 ELSE 0 END) > 0
    """, (comp, gd.SEASON, comp, gd.SEASON)).fetchall()
    return {name for pair in rows for name in pair if name}


def standings_games(conn, comp, is_current):
    """A lejátszott meccsek száma csapatonként az MKOSZ tabellája szerint ({nagybetűs név:
    meccs}): Dani adatbázisának standings táblájából, ha abban a szezonra megvan (ugyanaz az
    import hozta, mint a meccseket, így egy aznapi, még be nem olvasott meccs nem számít
    hiánynak). Lezárt szezonnál különben az MKOSZ oldaláról, minden csoporttal; a mostaniban
    nem, mert az MKOSZ tabellája az importnál korábban frissül (pl. egy rájátszás, amelynek
    Dani adatbázisában nincs tabellája). None, ha nem olvasható."""
    try:
        rows = conn.execute("SELECT team_name, games_played FROM standings WHERE comp_code = ? AND season = ?",
                            (comp, gd.SEASON)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if rows:
        return {_team_key(name): games for name, games in rows if games is not None}
    if is_current:
        return None
    tables = gd.scrape_standings_tables(gd.SEASON, comp)
    if not tables:
        return None
    return {_team_key(r["name"]): r["games"] for t in tables for r in t}


def incomplete_teams(conn, comp, data, expected, previous):
    """Akiknek az összehasonlításban szereplő értékei hiányos adatból készülnek: hiányos box
    score (short_box_score_teams), vagy a tabellánál kevesebb vagy több meccs. Egy csapat,
    amelyet a tabellán nem talál név szerint, nem jelölhető. Ha a tabella nem olvasható
    (expected None), a legutóbb közzétett lista is marad (previous)."""
    teams = short_box_score_teams(conn, comp)
    if expected is None:
        teams |= set(previous or [])
    else:
        expected = {_team_key(name): games for name, games in expected.items()}
        for t in data:
            games = expected.get(_team_key(t["name"]))
            if games is not None and games != t["games"]:
                teams.add(t["name"])
    known = {t["name"] for t in data}
    return sorted(t for t in teams if t in known)


def shared_ranks(data, metric):
    """Egy mutató rangsora közös helyezéssel (1, 1, 3): akiknek a megjelenített értéke
    (metric[5], a kerekítés után) egyezik, egy helyen állnak; a sorrendjük a
    gd.rank_league-é (holtversenyben ábécérend). [(helyezés, csapat), …] (Andris, 2026-12-06)."""
    out = []
    for i, t in enumerate(gd.rank_league(data, metric), 1):
        shown = metric[5](t)
        rank = out[-1][0] if out and metric[5](out[-1][1]) == shown else i
        out.append((rank, t))
    return out


def league_comparison_json(conn, league_comps, is_current, games_of=standings_games, previous=None):
    """A csoport-összehasonlítás bajnokságonként: a honlap csoport.html-jének mutatói és
    az app saját mutatói, az app sorrendjében és felirataival (APP_LEAGUE_METRICS),
    ugyanazzal a rangsorolással (gd.rank_league), holtversenyben közös helyezéssel
    (shared_ranks), és hogy kiknek az értékei készülnek hiányos adatból (incomplete_teams). A previous a legutóbb
    közzétett league_comparison[]; az is_current a mostani szezon (standings_games)."""
    cfg = gd.TEAMS[TEAM_KEY]
    prev = {t.get("competition"): t.get("incomplete_teams") for t in (previous or [])}
    out = []
    for comp in league_comps:
        data = gd.get_league_comparison(conn, comp)
        if not data:
            continue
        out.append({
            "competition": comp,
            "competition_label": comp_label(comp),
            "phase": comp_phase(comp),
            "team_count": len(data),
            "incomplete_teams": incomplete_teams(conn, comp, data, games_of(conn, comp, is_current),
                                                 prev.get(comp)),
            "metrics": [{
                "key": metric[0],
                "label": metric[1],
                "lower_is_better": metric[4],
                "rows": [{
                    "rank": rank,
                    "team": t["name"],
                    "team_short": table_short(t["name"]),
                    "is_kozgaz": bool(gd.league_is_kg(t["name"], cfg["team_short"], TEAM_KEY)),
                    "games": t["games"],
                    "value": metric[5](t),
                } for rank, t in shared_ranks(data, metric)],
            } for metric in APP_LEAGUE_METRICS],
        })
    return out


# ─────────────────────────────── tabella ───────────────────────────────

def fetch_previous(base, path):
    """A legutóbb közzétett fájl (a Pages-ről), vagy None."""
    if not base:
        return None
    try:
        with urllib.request.urlopen(f"{base.rstrip('/')}/{path}", timeout=15) as res:
            return json.loads(res.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
        return None


def with_current_shorts(standings):
    """Egy korábban közzétett tabella a mostani rövid nevekkel: a lekért adat marad,
    de a team_short a miénk (table_short), így egy új rövid név a lezárt szezonokba
    is bekerül (2026-11-17: „Rado.Tbálint”)."""
    for table in standings.get("tables", []):
        for row in table.get("rows", []):
            if row.get("team"):
                row["team_short"] = table_short(row["team"])
    return standings


def standings_json(season, league_comps, is_current, previous):
    """A szezon tabellái bajnokságonként; a Közgáz B csoportja (rájátszásnál több
    csoport közül). Lezárt szezonnál a korábban közzétett változat marad, ha van;
    sikertelen lekérésnél is a korábbi marad (a régi lekérési idővel)."""
    if previous:
        previous = with_current_shorts(previous)
    if previous and not is_current:
        return previous
    kg = pattern_regex(gd.TEAMS[TEAM_KEY]["team_pattern"])
    prev_tables = {t["competition"]: t for t in (previous or {}).get("tables", [])}
    tables = []
    for comp in league_comps:
        found = gd.scrape_standings_tables(season, comp)
        if found is None:
            if comp in prev_tables:
                tables.append(prev_tables[comp])
            continue
        mine = [t for t in found if any(kg.match(r["name"]) for r in t)]
        rows = mine[0] if mine else (found[0] if len(found) == 1 else None)
        if not rows:
            continue
        tables.append({
            "competition": comp,
            "competition_label": comp_label(comp),
            "phase": comp_phase(comp),
            "source": STANDINGS_SOURCE,
            "source_url": f"https://mkosz.hu/bajnoksag/{season}/{comp}",
            "fetched_at": now_iso(),
            "rows": [{
                "rank": r["rank"], "team": r["name"], "team_short": table_short(r["name"]),
                "is_kozgaz": bool(kg.match(r["name"])),
                "games": r["games"], "wins": r["wins"], "losses": r["losses"],
                "scored": r["scored"], "allowed": r["allowed"], "diff": r["scored"] - r["allowed"],
                "points": r["pts"], "streak": r["form"] or None,
            } for r in rows],
        })
    return {
        "version": VERSION, "team": TEAM_KEY, "season": season, "season_label": season_label(season),
        "generated_at": now_iso(), "tables": tables,
    }


def use_table_names(stats, standings):
    """Az opponent_table_short a szezon tabellájának rövid neve, ha az ellenfél ott van (a
    jegyzőkönyv csupa nagybetűs nevét a tabella nevével vetjük össze); különben marad a
    honlap naptárának rövidítése."""
    short_of = {r["team"].strip().upper(): r["team_short"] for t in standings["tables"] for r in t["rows"]}

    def walk(node):
        if isinstance(node, dict):
            if "opponent_table_short" in node:
                node["opponent_table_short"] = short_of.get(node["opponent"].strip().upper(),
                                                            node["opponent_table_short"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(stats)


# ─────────────────────────────── szezonról szezonra ───────────────────────────────

def per_game(total, games):
    return round(total / games, 1) if games else 0.0


def team_history(view):
    """A csapat egy szezonjának egy nézete meccsenkénti mutatókkal (a stats.json team_stats
    nézetéből); None, ha a nézetben nincs meccs."""
    if not view or not view["record"]["games"]:
        return None
    r, sp = view["record"], view["scoring_split"]
    g = r["games"]
    return {
        "games": g, "wins": r["wins"], "losses": r["losses"],
        "win_pct": round(100 * r["wins"] / g, 1),
        "ppg": r["ppg"], "opp_ppg": r["opp_ppg"], "diff_per_game": r["diff_per_game"],
        "ft_pct": round(100 * sp["ft_made"] / sp["ft_att"], 1) if sp["ft_att"] else None,
        # A honlap a kettesek és hármasok pontját fg2 * 2-ként, fg3 * 3-ként számolja (_stats_to_js).
        "fg2_per_game": per_game(sp["points_2"] // 2, g),
        "fg3_per_game": per_game(sp["points_3"] // 3, g),
        "home_wins": r["home_wins"], "home_games": r["home_games"],
        "away_wins": r["away_wins"], "away_games": r["away_games"],
        "quarters": [{"quarter": q["quarter"], "kozgaz_avg": q["kozgaz_avg"], "opponent_avg": q["opponent_avg"]}
                     for q in view["quarters"]],
    }


def team_history_views(stats):
    """A csapat szezonja a stats.json minden nézetében (összes, hazai, idegen, a szakaszok):
    az app szűrői a szezonok táblázatát is így bontják."""
    ts = stats["team_stats"]
    return {k: team_history(v) for k, v in ts["views"].items()} if ts else None


def player_history(s):
    """Egy játékos egy szezonjának egy nézete (a stats.json summary-jából); None, ha nem játszott benne."""
    if not s or not s["games"]:
        return None
    return {
        "games": s["games"], "points": s["points"], "ppg": s["ppg"],
        "max_points": s["max_points"], "fg2_per_game": per_game(s["fg2_made"], s["games"]),
        "fg3_per_game": per_game(s["fg3_made"], s["games"]),
        "ft_made": s["ft_made"], "ft_att": s["ft_att"],
        "ft_pct": s["ft_pct"] if s["ft_att"] else None,
        "pf_per_game": s["pf_per_game"],
    }


def standings_history(standings):
    out = []
    for t in sorted(standings["tables"], key=lambda t: (t["phase"] != "regular", t["competition"])):
        mine = [r for r in t["rows"] if r["is_kozgaz"]]
        if mine:
            out.append({"competition": t["competition"], "competition_label": t["competition_label"],
                        "phase": t["phase"], "rank": mine[0]["rank"], "teams": len(t["rows"])})
    return out


def history_json(per_season):
    """per_season: [(stats, standings)] a legrégebbi elöl."""
    players = {}
    for stats, _ in per_season:
        for p in stats["players"]:
            s = p["views"]["all"]["summary"]
            if not s["games"]:
                continue
            entry = players.setdefault(p["key"], {"key": p["key"], "key_type": p["key_type"], "seasons": []})
            entry["name"] = p["name"]  # a legutóbbi szezoné marad
            entry["seasons"].append({
                "season": stats["season"], **player_history(s),
                "views": {k: player_history(v["summary"] if v else None) for k, v in p["views"].items()},
            })
    seasons = []
    for stats, standings in per_season:
        views = team_history_views(stats)
        seasons.append({"season": stats["season"], "label": stats["season_label"],
                        "team": views["all"] if views else None, "team_views": views,
                        "standings": standings_history(standings)})
    return {
        "version": VERSION, "team": TEAM_KEY, "generated_at": now_iso(),
        "seasons": seasons,
        "players": sorted(({"key": e["key"], "key_type": e["key_type"], "name": e["name"],
                            "seasons": e["seasons"]} for e in players.values()),
                          key=lambda e: e["name"]),
    }


# ─────────────────────────────── fő ───────────────────────────────

def write_json(out_dir, rel, data):
    path = os.path.join(out_dir, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, help="mkosz_stats.sqlite")
    ap.add_argument("--out", required=True, help="kimeneti mappa (a Pages gyökere)")
    ap.add_argument("--previous-base", help="a legutóbb közzétett data/kozgaz-b URL-je (tabella-tartalék)")
    ap.add_argument("--db-updated-at", help="az adatbázis utolsó frissítése (ISO 8601), ha ismert")
    args = ap.parse_args()

    gd.STATS_DB_PATH = args.db
    conn = gd.get_connection()
    base_rel = f"data/{TEAM_KEY}"
    found = discover_seasons(conn)
    if not found:
        sys.exit("Nincs Közgáz B meccs az adatbázisban.")
    current = max(found)
    repaired = load_repaired(conn)
    repaired_fouls = load_repaired_fouls(conn)
    mkosz_corrections = load_mkosz_corrections(conn)
    mkosz_checks = load_mkosz_checks(conn)
    season_list = []
    per_season = []
    for season in sorted(found, reverse=True):
        info = found[season]
        gd.SEASON = season  # a generate_dashboards lekérdezései ezt a globálist olvassák
        cfg, league, cup_cfgs = season_configs(season, info["comps"])
        tp = gd._team_like(conn, cfg)
        matches = season_matches(conn, season, info["comps"], cfg, cup_cfgs, repaired, repaired_fouls,
                                 mkosz_corrections, mkosz_checks)
        competition_of = {m["gamecode"]: m["competition"] for m in matches}
        previous_stats = fetch_previous(args.previous_base, f"{season}/stats.json") or {}
        stats = {
            "version": VERSION,
            "team": TEAM_KEY,
            "team_name": cfg["team_name"],
            "season": season,
            "season_label": season_label(season),
            "generated_at": now_iso(),
            "source": {
                "database": "https://github.com/pozsikdani/mkosz-stats (mkosz_stats.sqlite)",
                "database_updated_at": args.db_updated_at or None,
                "aggregate_competitions": league,
            },
            "competitions": [{"code": c, "label": comp_label(c), "phase": comp_phase(c),
                              "is_cup": c in CUP_COMPS, "matches": info["comps"][c]}
                             for c in sorted(info["comps"], key=lambda c: (comp_phase(c) == "cup", comp_phase(c), c))],
            "matches": matches,
            "players": (season_players(conn, cfg, tp, competition_of, repaired, repaired_fouls, mkosz_corrections)
                        if league else []),
            "team_stats": season_team(conn, cfg, tp, competition_of) if league else None,
            "league_comparison": league_comparison_json(
                conn, league, season == current, previous=previous_stats.get("league_comparison")),
        }
        previous = fetch_previous(args.previous_base, f"{season}/standings.json")
        standings = standings_json(season, league, season == current, previous)
        use_table_names(stats, standings)
        per_season.append((stats, standings))
        for rel_dir in ([f"{base_rel}/{season}"] + ([base_rel] if season == current else [])):
            write_json(args.out, f"{rel_dir}/stats.json", stats)
            write_json(args.out, f"{rel_dir}/standings.json", standings)
        season_list.append({
            "season": season, "label": season_label(season),
            "competitions": stats["competitions"],
            "match_count": len(matches),
            "first_match_date": info["first"], "last_match_date": info["last"],
            "stats": f"{season}/stats.json", "standings": f"{season}/standings.json",
        })
        print(f"  ✓ {season}: {len(matches)} meccs, {len(stats['players'])} játékos, "
              f"{len(standings['tables'])} tabella")
    write_json(args.out, f"{base_rel}/seasons.json", {
        "version": VERSION, "team": TEAM_KEY, "current_season": current,
        "generated_at": now_iso(), "seasons": season_list,
    })
    history = history_json(sorted(per_season, key=lambda x: x[0]["season"]))
    write_json(args.out, f"{base_rel}/history.json", history)
    conn.close()
    print(f"  ✓ {base_rel}/seasons.json ({len(season_list)} szezon)")
    print(f"  ✓ {base_rel}/history.json ({len(history['seasons'])} szezon, {len(history['players'])} játékos)")


if __name__ == "__main__":
    main()
