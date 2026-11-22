#!/usr/bin/env python3
"""A Közgáz B box score-jának összevetése az MKOSZ meccsoldalával (Andris forkja).

Dani kiolvasója a pontokat a jegyzőkönyv folyamatos eredményéből számolja. Ha egy
számjegy rossz cellába esik, a pont egy másik játékoshoz kerülhet úgy, hogy a
csapat összege nem változik (2026-11-20, hun3k_141651: Látos egy büntetője
Somogyinál nem létező triplaként; docs/scoresheet-extraction-fix.md). Ezt az
összeg-ellenőrzés nem veszi észre, az MKOSZ meccsoldala viszont játékosonként
közli a pontot, a hárompontosból szerzett pontot és a büntetőt.

Ez a modul a box_score_repair.py után, a javított másolaton fut:

1. a Közgáz B minden lejátszott meccsére (minden szezon, bajnoki, rájátszás és
   kupa) beolvassa az MKOSZ meccsoldalát — kíméletesen: meccsenként legfeljebb
   egy kérés futásonként, a kérések között szünettel, és a teljes (a hivatalos
   eredményt kiadó) oldalt gyorsítótárba teszi, így egy lezárt meccs oldalát
   többé nem kéri le (--cache-dir; a workflow-ban actions/cache őrzi);
2. a Közgáz játékosainál licencszám szerint összeveti a pontot, a triplát és a
   büntetőt (bedobott és kísérlet);
3. eltérésnél az MKOSZ szerinti értéket írja a player_game_stats sorba; a
   kétpontos ezekből adódik: (pont − 3 × tripla − büntető) / 2. Csak akkor, ha
   az MKOSZ-oldal Közgáz-összege a hivatalos eredmény, minden pontot szerzett
   játékos mindkét oldalon megvan, és a kétpontos egész, nem negatív szám. A
   javítás előtti értékek a mkosz_corrections táblába kerülnek (az export ebből
   jelöli: stats_source = "mkosz", scoresheet_stats), a meccsenkénti eredmény a
   mkosz_checks táblába (az export: mkosz_check);
4. minden javítás és minden nem ellenőrizhető meccs (az oldal nem olvasható,
   nem teljes, vagy nem illeszthető) figyelmeztetés a workflow-ban, és a futás
   összesítőjében is látszik. Ilyenkor a meccs adata a mostani marad.

A licencszám a másolatban marad, a naplóba és az összesítőbe nem kerül.

Használat:
  python3 mkosz_check.py --db javitott.sqlite --cache-dir .cache/mkosz-pages [--no-fetch]
"""

import argparse
import html
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.request

import box_score_repair as bsr

MATCH_URL = "https://mkosz.hu/merkozes/{season}/{comp}/{gamecode}"
FETCH_PAUSE = 2.0             # másodperc két MKOSZ-kérés között
FETCH_TIMEOUT = 30
FIELDS = ("points", "fg2_made", "fg3_made", "ft_made", "ft_attempted")

CORRECTIONS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS mkosz_corrections (
        gamecode       TEXT NOT NULL,
        team           TEXT NOT NULL CHECK (team IN ('A','B')),
        license_number TEXT NOT NULL,
        jersey_number  INTEGER,
        player_name    TEXT NOT NULL,
        points         INTEGER,
        fg2_made       INTEGER,
        fg3_made       INTEGER,
        ft_made        INTEGER,
        ft_attempted   INTEGER,
        PRIMARY KEY (gamecode, team, license_number)
    )
"""
CHECKS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS mkosz_checks (
        gamecode TEXT PRIMARY KEY,
        status   TEXT NOT NULL CHECK (status IN ('match','corrected','unreadable','mismatch')),
        detail   TEXT
    )
"""


# ─────────────────────────── az MKOSZ meccsoldala ───────────────────────────

class PageError(ValueError):
    """Az oldal nem olvasható ki (nincs rajta box score, vagy más a szerkezete)."""


def _text(fragment):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _pair(cell):
    m = re.fullmatch(r"(\d+)\s*/\s*(\d+)", _text(cell))
    if not m:
        raise PageError(f"nem „szám/szám” cella: {_text(cell)!r}")
    return int(m.group(1)), int(m.group(2))


def parse_box_scores(page):
    """Az oldal két box score-táblája („Pont/háromp.”, „Büntető”), a hazaival kezdve:
    [{"team": csapatnév, "total": {...}, "players": [{"license", "name", "points",
    "fg3_made", "ft_made", "ft_attempted"}]}]. A „Pont/háromp.” második száma a
    hárompontosból szerzett pont, ezért a tripla ennek harmada."""
    out = []
    for table in re.findall(r"<table.*?</table>", page, re.S):
        heads = [_text(h) for h in re.findall(r"<th.*?</th>", table, re.S)]
        if "Pont/háromp." not in heads or "Büntető" not in heads:
            continue
        players, total, teams = [], None, set()
        for row in re.findall(r"<tr.*?</tr>", table, re.S):
            cells = re.findall(r"<t[dh][ >].*?</t[dh]>", row, re.S)
            if len(cells) < 2 or "Pont/háromp." in _text(row):
                continue  # a fejléc
            points, three_points = _pair(cells[-2])
            ft_made, ft_att = _pair(cells[-1])
            if three_points % 3 or ft_made > ft_att or three_points + ft_made > points:
                raise PageError(f"lehetetlen sor: {_text(row)!r}")
            stats = {"points": points, "fg3_made": three_points // 3, "ft_made": ft_made, "ft_attempted": ft_att}
            link = re.search(r'href="[^"]*/jatekos/[^/"]+/[^/"]+/(\d+)/[^"]*"[^>]*title="([^"]*)"', row)
            if link:
                team = re.search(r'class="main-chart-detail">(.*?)</div>', row, re.S)
                if team:
                    teams.add(_text(team.group(1)))
                players.append({"license": link.group(1), "name": html.unescape(link.group(2)).strip(), **stats})
            elif "Összesen" in _text(row):
                total = stats
        if total is None or len(teams) != 1:
            raise PageError("a box score-tábla összesítő sora vagy csapata nem található")
        if sum(p["points"] for p in players) != total["points"]:
            raise PageError("a játékosok pontjai nem adják ki az összesítő sort")
        out.append({"team": teams.pop(), "total": total, "players": players})
    if len(out) != 2:
        raise PageError(f"{len(out)} box score-tábla az oldalon (kettő kellene)")
    return out


def kozgaz_box(page, team_pattern):
    """Az oldalról a Közgáz B box score-ja (a csapatnév a gd team_pattern-jére illik)."""
    rx = re.compile("^" + ".*".join(re.escape(p) for p in team_pattern.split("%")) + "$", re.I)
    found = [b for b in parse_box_scores(page) if rx.match(b["team"].upper())]
    if len(found) != 1:
        raise PageError("a Közgáz B box score-ja nem azonosítható az oldalon")
    return found[0]


def page_url(m):
    return MATCH_URL.format(season=m["season"], comp=m["comp"], gamecode=m["gamecode"])


def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": bsr.USER_AGENT})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
        return resp.read().decode("utf-8", errors="replace")


class PageSource:
    """Az MKOSZ-oldalak, gyorsítótárral. Meccsenként legfeljebb egy kérés
    futásonként. A letöltött oldal azonnal a gyorsítótárba kerül; a check() kiveszi
    onnan, ha nem olvasható vagy hiányos (a Közgáz box score-ja nem adja ki a
    hivatalos eredményt), mert az még javulhat. A teljes oldal marad: egy lezárt
    meccs oldala nem változik, így többé nem kérjük le."""

    def __init__(self, cache_dir=None, fetch=_fetch, allow_fetch=True, pause=FETCH_PAUSE, sleep=time.sleep):
        self.cache_dir = cache_dir
        self.fetch = fetch
        self.allow_fetch = allow_fetch
        self.pause = pause
        self.sleep = sleep
        self.requests = 0
        self.cache_hits = 0

    def _path(self, gamecode):
        return os.path.join(self.cache_dir, f"{gamecode}.html") if self.cache_dir else None

    def cached(self, gamecode):
        path = self._path(gamecode)
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return f.read()
        return None

    def get(self, m):
        """(oldal, honnan): a gyorsítótárból vagy egyetlen kéréssel; hibánál PageError."""
        page = self.cached(m["gamecode"])
        if page is not None:
            self.cache_hits += 1
            return page, "cache"
        if not self.allow_fetch:
            raise PageError("nincs a gyorsítótárban, és a letöltés ki van kapcsolva")
        if self.requests:
            self.sleep(self.pause)
        self.requests += 1
        try:
            page = self.fetch(page_url(m))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise PageError(f"az oldal nem tölthető le ({e})") from e
        self.keep(m["gamecode"], page)  # a check() kiveszi, ha hiányos vagy nem olvasható
        return page, "mkosz"

    def keep(self, gamecode, page):
        path = self._path(gamecode)
        if not path:
            return
        os.makedirs(self.cache_dir, exist_ok=True)
        with open(path + ".part", "w", encoding="utf-8") as f:
            f.write(page)
        os.replace(path + ".part", path)

    def drop(self, gamecode):
        path = self._path(gamecode)
        if path and os.path.exists(path):
            os.remove(path)


# ─────────────────────────── összevetés és javítás ───────────────────────────

def _norm_name(name):
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z]+", " ", text.upper()).strip()


def db_rows(conn, gamecode, team):
    rows = conn.execute("""
        SELECT player_name, license_number, jersey_number, points, fg2_made, fg3_made, ft_made, ft_attempted
        FROM player_game_stats WHERE gamecode = ? AND team = ?
    """, (gamecode, team)).fetchall()
    return [{"name": n, "license": lic or None, "jersey": j, "points": p or 0, "fg2_made": f2 or 0,
             "fg3_made": f3 or 0, "ft_made": ftm or 0, "ft_attempted": fta or 0}
            for n, lic, j, p, f2, f3, ftm, fta in rows]


def plan(conn, m, box):
    """A javítások egy meccsre: ([(db-sor, új értékek)], None), vagy (None, ok), ha a
    meccs nem illeszthető (ilyenkor nem javítunk semmit)."""
    if box["total"]["points"] != m["official"]:
        return None, (f"az MKOSZ-oldal Közgáz-összege {box['total']['points']}, "
                      f"a hivatalos eredmény {m['official']}")
    rows = db_rows(conn, m["gamecode"], m["side"])
    by_license = {r["license"]: r for r in rows if r["license"]}
    by_name = {_norm_name(r["name"]): r for r in rows}
    seen, changes = set(), []
    for p in box["players"]:
        row = by_license.get(p["license"]) or by_name.get(_norm_name(p["name"]))
        if row is None:
            if p["points"] or p["ft_attempted"]:
                return None, f"{p['name']} ({p['points']} pont) az MKOSZ-oldalon van, az adatbázisban nincs"
            continue
        if id(row) in seen:
            return None, f"{p['name']}: két MKOSZ-sor illeszkedik ugyanarra a játékosra"
        seen.add(id(row))
        new = {k: p[k] for k in ("points", "fg3_made", "ft_made", "ft_attempted")}
        if all(row[k] == v for k, v in new.items()):
            continue
        fg2 = new["points"] - 3 * new["fg3_made"] - new["ft_made"]
        if fg2 < 0 or fg2 % 2:
            return None, f"#{row['jersey']} {row['name']}: az MKOSZ számaiból nem jön ki egész kétpontos"
        new["fg2_made"] = fg2 // 2
        changes.append((row, new))
    for row in rows:
        if id(row) not in seen and (row["points"] or row["ft_attempted"]):
            return None, f"#{row['jersey']} {row['name']} ({row['points']} pont) nincs az MKOSZ-oldalon"
    new_points = {id(row): new["points"] for row, new in changes}
    after = sum(new_points.get(id(row), row["points"]) for row in rows)
    if after != m["official"]:
        return None, f"a javítás után a játékosok összege {after}, a hivatalos eredmény {m['official']}"
    return changes, None


def apply(conn, m, changes):
    """A javítások beírása egy SAVEPOINT-ban; a javítás előtti értékek a mkosz_corrections-be."""
    conn.execute("SAVEPOINT mkosz")
    try:
        for row, new in changes:
            conn.execute(f"""
                UPDATE player_game_stats SET {", ".join(f"{k} = ?" for k in FIELDS)}
                WHERE gamecode = ? AND team = ? AND player_name = ?
            """, (*(new[k] for k in FIELDS), m["gamecode"], m["side"], row["name"]))
            conn.execute(f"""
                INSERT OR REPLACE INTO mkosz_corrections
                    (gamecode, team, license_number, jersey_number, player_name, {", ".join(FIELDS)})
                VALUES (?, ?, ?, ?, ?, {", ".join("?" for _ in FIELDS)})
            """, (m["gamecode"], m["side"], row["license"] or row["name"], row["jersey"], row["name"],
                  *(row[k] for k in FIELDS)))
        conn.execute("RELEASE SAVEPOINT mkosz")
        return True
    except sqlite3.Error:
        conn.execute("ROLLBACK TO SAVEPOINT mkosz")
        conn.execute("RELEASE SAVEPOINT mkosz")
        raise


def _line(stats):
    return (f"{stats['points']} pont, {stats['fg3_made']} tripla, "
            f"{stats['ft_made']}/{stats['ft_attempted']} büntető")


def check(conn, pages, log, team_pattern=None):
    """Az összevetés a megnyitott (javított másolat-)adatbázisban. Visszaad egy
    összesítő sort meccsenként."""
    team_pattern = team_pattern or bsr.gd.TEAMS[bsr.TEAM_KEY]["team_pattern"]
    conn.execute(CORRECTIONS_SCHEMA)
    conn.execute(CHECKS_SCHEMA)
    summary = []
    for m in bsr.kozgaz_matches(conn):
        label = f"{m['date']} {m['gamecode']} ({m['opponent']})"
        status, detail, corrected, origin = "match", None, [], None
        try:
            page, origin = pages.get(m)
            box = kozgaz_box(page, team_pattern)
        except PageError as e:
            pages.drop(m["gamecode"])  # a következő futás újra letölti
            status, detail = "unreadable", str(e)
            log("warning", f"MKOSZ-oldal nem olvasható: {label}",
                f"{detail}; a meccs adata a mostani marad ({page_url(m)})")
        else:
            if box["total"]["points"] != m["official"]:
                pages.drop(m["gamecode"])  # hiányos oldal: a következő futás újra letölti
            try:
                changes, why = plan(conn, m, box)
            except Exception as e:  # egy meccs hibája ne állítsa le a többit
                changes, why = None, f"hiba az összevetésben: {e}"
            if changes is None:
                status, detail = "mismatch", why
                log("warning", f"MKOSZ-összevetés nem illeszthető: {label}",
                    f"{why}; a meccs adata a mostani marad ({page_url(m)})")
            elif changes:
                try:
                    apply(conn, m, changes)
                except sqlite3.Error as e:
                    status, detail = "mismatch", f"a javítás beírása nem sikerült ({e})"
                    log("warning", f"MKOSZ-javítás nem sikerült: {label}", detail)
                else:
                    status = "corrected"
                    for row, new in changes:
                        corrected.append((row["jersey"], row["name"], row, new))
                        log("warning", f"Javítva az MKOSZ szerint: {label}",
                            f"#{row['jersey']} {row['name']}: jegyzőkönyv {_line(row)} → MKOSZ {_line(new)}")
        conn.execute("INSERT OR REPLACE INTO mkosz_checks (gamecode, status, detail) VALUES (?, ?, ?)",
                     (m["gamecode"], status, detail))
        summary.append({"gamecode": m["gamecode"], "season": m["season"], "date": m["date"],
                        "opponent": m["opponent"], "status": status, "detail": detail,
                        "source": origin, "corrected": corrected})
    return summary


STATUS_TEXT = {"match": "egyezik", "corrected": "javítva", "unreadable": "nem olvasható",
               "mismatch": "nem illeszthető"}


def write_summary(summary, pages, path):
    counts = {k: sum(1 for s in summary if s["status"] == k) for k in STATUS_TEXT}
    lines = [
        "## MKOSZ-összevetés (Közgáz B: pont, tripla, büntető)", "",
        f"{len(summary)} meccs: {counts['match']} egyezik, {counts['corrected']} javítva az MKOSZ szerint, "
        f"{counts['unreadable']} nem olvasható, {counts['mismatch']} nem illeszthető. "
        f"MKOSZ-kérés: {pages.requests}, gyorsítótárból: {pages.cache_hits}.", "",
        "| Dátum | Meccs | Ellenfél | Állapot | Javítás (jegyzőkönyv → MKOSZ) |",
        "|---|---|---|---|---|",
    ]
    for s in summary:
        if s["corrected"]:
            what = "; ".join(f"#{j} {n}: {_line(old)} → {_line(new)}" for j, n, old, new in s["corrected"])
        else:
            what = s["detail"] or "–"
        lines.append(f"| {s['date']} | {s['gamecode']} | {s['opponent']} | {STATUS_TEXT[s['status']]} | {what} |")
    text = "\n".join(lines) + "\n"
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, help="a javított másolat (box_score_repair.py --out); helyben módosul")
    ap.add_argument("--cache-dir", help="az MKOSZ-oldalak gyorsítótára")
    ap.add_argument("--no-fetch", action="store_true", help="csak a gyorsítótárban lévő oldalak")
    args = ap.parse_args(argv)
    log = bsr.make_logger()
    pages = PageSource(args.cache_dir, allow_fetch=not args.no_fetch)
    conn = sqlite3.connect(args.db)
    summary = check(conn, pages, log)
    conn.commit()
    conn.close()
    print(write_summary(summary, pages, os.environ.get("GITHUB_STEP_SUMMARY")))


if __name__ == "__main__":
    main()
