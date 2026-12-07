# Andris forkja — statisztika-JSON a Gametime appnak

Ez a fork Dani `mkosz-dashboard` repójából készült, egyetlen célra: a Közgáz B
statisztikáit JSON-ban közzétenni a Gametime app „Eredmények” fülének. A
kozgazkosar.hu-t továbbra is Dani repója építi; ez a fork nem épít honlapot.

## Mi más, mint Dani repójában

- `export_stats.py` — a JSON-export (`stats.json`, `standings.json`, `seasons.json`,
  minden elérhető szezonra, és `history.json` a szezonok összehasonlításához). Csak a
  `generate_dashboards.py` függvényeit hívja; a `history.json` a szezonok `stats.json`-
  jának számait osztja meccsenkéntire.
- `generate_dashboards.py` — a számítások kiemelve, hogy a honlap és a JSON ugyanazt
  a kódot használja (a honlap HTML-je byte-ra ugyanaz maradt, mindkét szezonra
  ellenőrizve):
  - `compute_match_view()` — a meccsoldal minden számított értéke (negyedek,
    összesítő, eredmény alakulása, érdekességek, negyed-MVP-k, pontmegoszlás,
    faultok időrendje, vezetési idő); a `generate_match_page()` ebből épít HTML-t;
  - `_filled_minutes()` — a kosarak percének előre kitöltése (a becsült percek
    jelölésével), a záró 5 perc is ezt használja;
  - `get_player_bundle()` — egy játékos egy nézetének lekérdezései;
  - `_compute_player_view(..., with_ids=True)` — a meccssorok azonosítókkal;
  - `scrape_standings_tables()` — az MKOSZ-oldal összes tabellája (rájátszásnál
    csoportonként), a `scrape_standings()` ebből az elsőt adja, mint eddig;
  - `get_match_details()` a játékosoknál a nyers licencszámot is visszaadja;
  - `LEAGUE_METRICS`, `rank_league()`, `league_is_kg()` — a csoport-összehasonlítás
    mutatói és rangsora; a `generate_league_comparison_page()` és a JSON
    `league_comparison[]`-je is ebből készül.
- `box_score_repair.py` — a Közgáz B hiányzó box score-sorainak pótlása a PDF-
  jegyzőkönyvekből, a letöltött adatbázis ideiglenes másolatában (Dani kiolvasója a
  fix sorablakok miatt az idei PDF-ekben kihagyhatja az első és a 12. sort). Dani
  kiolvasójának változatlan másolatára épül (`vendor/mkosz_scoresheet/`), csak a
  sorhatárokat adja meg a licencsorokból; kézi tartalék: `data/box_score_overrides.json`.
  Ugyanígy javítja a Közgáz B meccsein a kétszer számolt faultokat (védőkorláttal:
  csapatfault-jelölések és Dani időrendje); az ismert, nem javítható eltérések
  listája: `data/known_foul_mismatches.json`.
  Az ok, a védőkorlát és a Dani kiolvasójához javasolt javítás:
  `docs/scoresheet-extraction-fix.md`. Tesztek: `tests/`.
- `mkosz_check.py` — a box score-pótlás után a Közgáz B minden meccsén a játékosonkénti
  pont, tripla és büntető összevetése az MKOSZ meccsoldalával (a jegyzőkönyv kiolvasása
  egy pontot másik játékoshoz is tehet úgy, hogy az összeg nem változik, pl.
  2026-11-20). Eltérésnél az MKOSZ szerinti érték kerül a másolatba (a kétpontos ebből
  adódik), a JSON-ban `stats_source = "mkosz"` és `scoresheet_stats`, a meccsen
  `mkosz_check`; minden javítás és minden nem olvasható oldal figyelmeztetés. Az
  oldalakat meccsenként egyszer kéri le, gyorsítótárral (`actions/cache`). Részletek:
  `docs/scoresheet-extraction-fix.md`. Tesztek: `tests/test_mkosz_check.py`.
- 2026-11-24 óta a sorpótlás, a fault-javítás és az MKOSZ-felülírás mind a 29
  Közgáz-meccsen üres: Dani forrása (mkosz-scoresheet #6–#11, mkosz-stats #4–#5)
  javította a hibákat. A három javítás biztonsági hálónak marad, és helyes forrásnál
  nem csinál semmit (`docs/scoresheet-extraction-fix.md`).
- `export_stats.py` `APP_SHORT_NAMES` — ahol az app rövid neve eltér a honlap
  szótárától (`CALENDAR_SHORT`), pl. „RADOBASKET Törökbálint” → „Rado.Tbálint”
  (a honlapon marad „Rado.bálint”); csak a JSON tabellás rövid neveire hat.
- `export_stats.py` szakasz-nézetek — a játékosoknak is van alapszakasz / rájátszás
  nézetük (`players[].views.regular` …, a honlap játékosoldalának Alapszakasz /
  Rájátszás gombja szerint, hazai és idegen felével), és a `history.json` minden
  szezont nézetenként is ad (`team_views`, `players[].seasons[].views`): az app szűrői
  a szezonok táblázatát is így bontják.
- Csoport-összehasonlítás (2026-12-06): a `get_league_comparison()` a kapott 2FG-t és
  3FG-t is számolja (az ellenfél box score-sorai), és a 0:0-s, le nem játszott meccset
  kihagyja (a 2026/27-es FKE–Sunshine 0:0-ként áll Dani adatbázisában; a honlap
  csoport.html-je ettől eltérne, de a fork nem épít honlapot). Az `export_stats.py`
  `APP_LEAGUE_METRICS`-e a honlap nyolc mutatója mellé a 3FG után beteszi a két kapott
  mutatót (kevesebb a jobb, `lower_is_better`), és bajnokságonként megadja, kiknek az
  értékei készülnek hiányos adatból (`incomplete_teams`: hiányos box score, vagy a
  tabellától eltérő meccsszám — Dani adatbázisának tabellája, lezárt szezonnál az MKOSZ
  oldala). Holtversenyben közös a helyezés (1, 1, 3) minden mutatónál, a megjelenített
  érték szerint (`shared_ranks`; a honlap csoport.html-je sorszámot ad).
  Büntetők (2026-12-06): a kapott büntetőpont és -kísérlet, a saját büntetőkísérlet
  meccsenként; a választó sorrendje és feliratai az `APP_ORDER` és az `APP_LABELS`
  szerint (a büntetősek FT-vel; a „Dobott büntető / idény” helyett „FT-kísérlet / idény”
  lett, mert a bajnokság összes saját kísérletét számolja); a hiányos adathoz a hiányzó vagy a bedobottnál
  kisebb büntetőkísérlet is számít. A meccsenkénti párok feliratai egy alakban, a jelző
  a végén zárójelben, mint a PPG/OPPG-nél („2FG / meccs (dobott)”, „2FG / meccs
  (kapott)” …; a kulcsok változatlanok). A honlap `LEAGUE_METRICS`-e nem változik. Tesztek:
  `tests/test_league_comparison.py`.
- `export_stats.py` `abs_diff_per_game()` (2026-12-07) — a csapat minden nézetének
  mérlegében (`team_stats.views.*.record`) az előjeles `diff_per_game` mellett a
  meccsenkénti pontkülönbségek abszolút értékének átlaga: mennyire voltak egyoldalúak a
  meccsek (az app Szezon-összesítőjének „Különbség/meccs (absz. érték)”-e). A nézet
  meccsnaplójából, egy tizedesre, a fél felfelé kerekítve, mint a mérleg SQLite
  `ROUND`-ja; meccs nélkül 0. Az eredmény nélküli és a 0:0-s sor nem számít, mint a
  csoport-összehasonlításban; a mérleg a jegyzőkönyves ágon (`get_team_stats`, a Közgáz
  B-é) ezeket is számolja, de a Közgáz B meccsei közt nincs ilyen. A honlap nem változik.
  Tesztek: `tests/test_team_view.py`.
- `stats_schema.py` — a séma egy helyen; ebből készül a `schemas/*.schema.json` és a
  `docs/STATS_JSON.md`, és ez ellenőrzi a kimenetet.
- `.github/workflows/stats-export.yml` — háromóránként fut (a 47. percben), és csak
  akkor generál, ha Dani mkosz-stats adatbázisa változott a legutóbb közzétett
  `stats.json` `source.database_updated_at`-jához képest; különben a futás az
  ellenőrzés után véget ér. Ha változott: tesztek, box score-pótlás, MKOSZ-összevetés,
  export a javított másolatból, közzététel a fork GitHub Pages oldalán (külön jobban, egy
  újrapróbálással). Kézi indításnál a
  `force` változatlan adatbázisnál is újragenerál. A többi workflow
  (`daily-update.yml`, `update-attendance.yml`) a forkban ki van kapcsolva.

## Függőségek

- `jsonschema` — a kimenet séma-ellenőrzése.
- `PyMuPDF` (2.1-re rögzítve) — a PDF-jegyzőkönyvek kiolvasása a box score-pótláshoz;
  Dani kiolvasója és a honlap workflow-ja is ezt használja.

## Helyben

```bash
curl -fsSLo /tmp/mkosz_stats.sqlite https://raw.githubusercontent.com/pozsikdani/mkosz-stats/main/mkosz_stats.sqlite
pip install jsonschema PyMuPDF==2.1
REQUIRE_PDFS=1 python3 -m unittest discover -s tests -v
python3 box_score_repair.py --db /tmp/mkosz_stats.sqlite --out /tmp/mkosz_stats_repaired.sqlite --pdf-dir /tmp/kozgaz-pdfs
python3 mkosz_check.py --db /tmp/mkosz_stats_repaired.sqlite --cache-dir .cache/mkosz-pages
python3 export_stats.py --db /tmp/mkosz_stats_repaired.sqlite --out public
python3 stats_schema.py check public
# séma vagy leírás változott:
python3 stats_schema.py write
```
