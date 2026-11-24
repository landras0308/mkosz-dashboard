# Jegyzőkönyv-kiolvasás: a kimaradó játékossorok, a kétszer számolt faultok és a javításuk

Andris forkja, 2026-11-16. Dani `mkosz-scoresheet` repójának kiolvasójáról
(`extract_scoresheet.py`), és arról, hogyan kerüli meg a fork a hibát úgy, hogy
Dani repóihoz nem nyúl. A végén a javasolt javítás Dani kiolvasójához, átadásra.

## Tünet

Az FKE–Közgáz B meccsen (2026-10-31, `hun3k_141597`, jegyzőkönyv `F2KE-0021`) a
Közgáz #5-ös játékosa a PDF-ben benne van (első sor, kezdő), de a box score-ból
hiányzik: a mkosz_stats-ban a Közgáz játékossorainak összege 62, a hivatalos
eredmény 75. A 13 pont a kosarak listájában (`scoring_events`) megvan, licencszám
nélkül.

- A honlap meccsoldala és a fork meccsnézete ezt eddig is pótolta a kosarakból
  (`get_match_details()`, `reconstructed`), de kezdőként nem jelölte.
- A játékosnézetben (meccslista, összesítő) és a szezon-összesítőben a meccs
  „nem játszott” volt, mert ezek a `player_game_stats`-ból számolnak.

## Az ok

Az `extract_players()` a játékossorokat **fix y-ablakokban** keresi: sablononként
egy kezdő y (`TEAM_A_PLAYERS` / `TEAM_B_PLAYERS` + a `detect_template()` eltolása) és
24,5 px sormagasság, 12 sor. Ehhez a 2025/26-os PDF-ek igazodnak: a licencszám ott
16–18 px-lel az ablak teteje alatt ül, a sorköz 24,5 px.

2026 október közepétől az MKOSZ PDF-jeinek egy része más elrendezésű. A
`detect_template()` ezeket is TYPE2-nek ismeri fel, de:

- a sorköz 25,6–27,6 px (nem 24,5);
- az első sor licencszáma az ablak tetejétől 0,3–2 px-re van, vagy fölötte (az
  FKE-meccsen 0,5 px-lel fölötte: 1012,51 az 1013,0 helyett).

Ennek a következményei, a 2026/27-es 104 PDF-en mérve (2026-11-16):

1. **Kimarad az első sor**, ha a licencszám az ablak fölé kerül: a sort üresnek
   veszi (`continue`). 12 csapatrész, köztük a Közgáz B az FKE-meccsen.
2. **Kimarad a 12. sor**: a nagyobb sorköz miatt a 12. sor a 12. ablak alá esik.
   Az NB1 B (`hun2a`) meccsein rendszeres, és előfordul `hun3k` / `huna_cup`
   meccseken is.
3. **Kétszer számolt faultok.** Az `extract_personal_fouls()` a játékos ablakát
   12 px-lel lefelé kiterjeszti (az alsó indexek miatt); az új sorköznél ez a
   következő sor faultjait is magába veszi. A Közgáz B-nél: 2026-10-13
   (`hun3k_141615`) #11 és #19 egy-egy, 2026-10-31 (`hun3k_141597`) #18 kettő és
   #22 egy fault többlettel. A fork ezeket a Közgáz B meccsein javítja (lásd lent).
   Ugyanígy fix ablakkal olvassa az `extract_team_fouls()` a „Csapat hibák” mezőt: az
   új elrendezésben 10-31-én a 3–4. negyed X-eit az 1–2. negyedhez olvassa, 10-13-án
   egyet sem talál. (A mkosz_stats a csapatfaultokat nem tárolja, ezért ez ott nem
   látszik.)
4. Az elcsúszott ablakok miatt az új elrendezésben egyes sorokban üres a név, vagy
   rossz a kezdő-jelölés; az edző licencsora („(2026_…)”) segédedzőként kerül be.
5. A tördelt (kétsoros) nevek második sora a régi elrendezésben is elveszhet (a sor
   alja +7,8 px-nél van, a második sor +8–9 px-en), és vele a második sorban álló
   „(KAP)” is.

Három további észrevétel, ami nem ehhez a hibához tartozik:

- A `huna_cup_1032`-t a `detect_template()` TYPE3-nak ismeri fel, és 7 sor kimarad.
- A `scoresheet.sqlite` kulcsa a jegyzőkönyvszám (`F2KE-0021`), ami szezononként
  újrakezdődik: a 2025/26-os `hun3k_125493.pdf` is `F2KE-0021`, és a két PDF naponta
  felülírja egymást. A mkosz_stats-ban ma mindkét meccs külön, helyesen szerepel.
- A `reconcile_jersey_numbers()` a hiányzó játékos kosarait egy olyan csapattárshoz
  is átírhatja, akinek a mezszáma ugyanarra a számjegyre végződik (pl. #4 → #14), ha
  egyetlen ilyen van. Az FKE-meccsen ilyen nem volt.

## A fork javítása (box_score_repair.py)

A fork workflow-ja (`.github/workflows/stats-export.yml`) az export előtt:

1. **Letölti** a Közgáz B meccseinek PDF-jegyzőkönyveit (bajnoki és kupa, minden
   szezon, ami a mkosz_stats-ban van; `https://hunbasketimg.webpont.com/pdf/{szezon}/{gamecode}.pdf`).
2. **Újra kiolvassa** őket Dani kiolvasójával (`vendor/mkosz_scoresheet/`,
   változatlan másolat), de a sorhatárokat a csapatrészben ténylegesen megtalált
   licencszám-sorokhoz igazítja:
   - a csapatrész a „Játék engedély száma / Játékos neve” fejléc és az „EDZŐ”
     felirat között van;
   - licencsor: a licencszám oszlopában (x 20–85, hivatalos kék) legalább 5 számjegy
     a sor elején;
   - a sorköz a következő licencsorig tart (az utolsónál a mediánja);
   - név-sáv: 13,5 px-lel a licencsor fölött kezdődik, egy sorköz magas; fault-sáv:
     8 px-lel fölötte, és a +12 px-es kiterjesztéssel együtt is csak a következő sor
     fault-sávjáig ér.

   Dani soron belüli logikája (név, tördelés, „(KAP)”, X, kezdő, fault-klaszterek)
   ugyanaz: a fork az `extract_players()`-t és az `extract_personal_fouls()`-t egy-egy
   sorra hívja. A futó eredmény, a kosarak, a mezszám-egyeztetés és a játékosstat is
   Dani függvényeivel készül, egy memóriabeli adatbázisban.
3. **Pótolja** a letöltött adatbázis ideiglenes másolatában a Közgáz hiányzó
   `player_game_stats` sorait (pont, 2FG, 3FG, büntető, fault, kezdő), és a mezszám
   licenc nélküli kosarait a pótolt játékoshoz köti (negyedes bontás, eredmény
   alakulása). Csak akkor, ha mind teljesül:
   - a sor tényleg hiányzik (se licencszám, se név szerint nincs meg — a PDF-beli és a
     játékos más meccseiről ismert névvel is keresve), és a mezszáma nem egy másik
     játékosé;
   - a PDF ugyanaz a meccs: a végeredmény egyezik, és ha az adatbázisban van
     jegyzőkönyvszám, az is;
   - a PDF újraolvasása teljes: a Közgáz-sorok összege a hivatalos eredmény;
   - a PDF-ből számolt és az adatbázis kosaraiból számolt statja egyezik;
   - a pótlás után a játékosok összege = a hivatalos eredmény = a kosarak összege.

   Különben nem nyúl a meccshez, és a workflow figyelmeztet. Minden meccs (és minden
   felülírás) külön SAVEPOINT-ban íródik: ha a beírás hibára fut, csak az a meccs marad
   ki, figyelmeztetéssel.
4. **Kézi felülírás** tartaléknak: `data/box_score_overrides.json` (gamecode, side,
   jersey, `license_key`, starter, nem kötelezően pf). A `license_key` a licencszámból
   képzett kivonat (`python3 box_score_repair.py key <licencszám>`), hogy a fájlban
   ne álljon olvashatóan; a 6 jegyű licencszám kipróbálással visszakereshető, ezért
   ez nem titkosítás. A kulcs csak olyan játékoshoz oldható fel, aki legalább egy
   Közgáz B-meccsen licenccel szerepel. Ugyanaz a védőkorlát; a felülírás magától
   hatástalan, ha a sor már megvan (a forrásban vagy a PDF-ből pótolva), vagy ha a meccs
   box score-ja már teljes (így teljes meccshez nem ad pont nélküli „játékost”).

A pótolt sorokat a másolat `repaired_rows` táblája jelöli. Az export:

- `matches[].players[].repaired` és `players[].views.*.games[].repaired`: a sort a
  fork pótolta;
- `matches[].box_score_check` a pótlás előtti állapotból számol (`box_points`,
  `difference`), és új mezőkben a pótlást is mutatja: `repaired_points`,
  `remaining_difference` (ami a forrás és a pótolt sorok után is hiányzik; a generátor
  által a kosarakból kiegészített, ellenőrizetlen `reconstructed` sorok ebbe
  beleszámítanak). A honlap figyelmeztetése a `reconstructed` sorokat is beszámítja, ez
  az ellenőrzés nem.

A workflow kimenetében minden pótolt sor `notice`, minden kimaradt pótlás és
megmaradt eltérés `warning`, a futás összesítőjében pedig a Közgáz B összes meccse
egy táblázatban (hivatalos, előtte, utána, állapot). Ha a tesztek elbuknak (vagy a
tesztek PDF-jei nem tölthetők le), a pótlás kimarad, és az export figyelmeztetéssel a
forrás-adatbázisból fut; ha maga a pótlás áll le hibával, ugyanígy.

**Eredmény (2026-11-16):** a Közgáz B 27 meccséből egyen pótolt sort a fork (FKE,
#5, 13 pont, kezdő, 0 fault); utána mind a 27 meccsen egyezik az összeg.

## A faultok javítása

A sorpótlás után, ugyanabban a futásban, a fork a Közgáz B minden meccsén
összeveti a játékosonkénti faultot Dani adatbázisával: a javított kiolvasás
(licencsorokhoz igazított fault-sáv, Dani `extract_personal_fouls()`-ával) adja a
faultot. Ha egy játékosnál eltér, a fork a javított értéket használja — csak akkor,
ha mind teljesül:

- a javított érték játékosonként legfeljebb Dani értéke: a kétszer számolás csak
  többletet okoz, így ha valakinél nőne (pl. két játékos faultja felcserélődött),
  az más hiba, és a fork nem javít;
- a forrás minden Közgáz-sorát ismeri a PDF újraolvasása (licencszám szerint), és a
  javított faultok összege egyenlő a PDF játékos-faultjainak számával (nincs olyan
  fault, aminek a játékosa nincs a forrásban);
- **csapatfaultok:** negyedenként a javított faultok száma — legfeljebb 4-ig, mert a
  „Csapat hibák” mező negyedenként 4 X-et jelöl; a hosszabbítás a 4. negyedhez
  számít — egyenlő a jegyzőkönyv X-jelöléseivel. A jelöléseket a fork a feliratokhoz
  igazítva olvassa (`team_fouls()`: a csapat „Csapat:” felirata és a játékostábla
  fejléce közötti „Negyed 1 … 2 …” / „Negyed 3 … 4 …” sorok), nem Dani fix ablakával;
- **időrend:** a javított faultok (negyed, perc) eseményei mind megvannak Dani
  `personal_fouls` időrendjében, és Dani többlet-eseményei mind egy valódi fault
  ismétlései (ugyanaz a negyed és perc). Ez a mezszámot nem nézi; a játékosok közti
  felcserélést az előző, játékosonkénti feltétel szűri ki.

Különben nem nyúl a meccs faultjaihoz, és a workflow figyelmeztet („Fault nem
javítva”). Javításkor a `player_game_stats` faultja és a Közgáz oldal mezszámos
`personal_fouls` sorai (időrend, T/U) a PDF-ből íródnak, egy SAVEPOINT-ban; a
mezszám nélküli (edzői) sorok maradnak. A javított sorokat a másolat
`repaired_fouls` táblája jelöli (Dani értéke és a javított érték); az export ebből
jelöli őket: `matches[].players[].pf_repaired` és `pf_source` (Dani értéke), és
`players[].views.*.games[].pf_repaired`. A javított meccsen a Közgáz **teljes**
fault-időrendje a PDF-ből jön, mert Dani hibája a sorok közti eltolás is: a
`foul_timeline` olyan játékosnál is változhat, akinek a faultszáma nem változott
(2026-10-31: #14, #20, #38; 2026-10-13: #14 — mind a PDF szerint helyes). Ezt a
meccs-szintű `matches[].fouls_repaired` jelöli. A futás összesítőjében a „Javított
faultok” oszlop mutatja őket (vagy hogy ismert eltérés), a naplóban `notice`.

A 252 csapatrészből (a 2026/27-es 104 PDF és a Közgáz 22 darab 2025/26-os PDF-je) 244-ben a
javított faultok negyedenként pontosan kiadják a csapatfault-jelöléseket; a többi
7-ben (egy Közgáz-meccs: 2025-11-25) nem, és egynél a feliratok sem találhatók.

**Eredmény (2026-11-16):**

| Meccs | Játékos | Dani | Javított |
|---|---|---:|---:|
| 2026-10-13, `hun3k_141615` (Pénzügyőr) | #11 | 1 | 0 |
| 2026-10-13, `hun3k_141615` (Pénzügyőr) | #19 | 2 | 1 |
| 2026-10-31, `hun3k_141597` (FKE) | #18 | 2 | 0 |
| 2026-10-31, `hun3k_141597` (FKE) | #22 | 3 | 2 |

A 2025/26-os szezonban 11 meccsen tér el a javított fault Dani adatbázisától, de
egyiken sem javít a fork: tízen Dani `personal_fouls` időrendje sérült (értelmetlen
percek, pl. „610”, „99”, vagy hiányzik) — ezt a szezont Dani kiolvasójának egy korábbi
változata olvasta be —, egyen (2025-11-25) a csapatfault-jelölések nem egyeznek. Ezek
a napi futásban egyetlen összesítő figyelmeztetésként látszanak („Fault nem javítva
(ismert eltérések)”: hány meccs, melyik okkal).

Az ismert eltéréseket a `data/known_foul_mismatches.json` sorolja fel (gamecode és
okkód: `timeline`, `team_marks`, `sum`, `unknown_row`, `error`). Ha egy ott szereplő
meccs ugyanazzal az okkal bukik, az összesítőbe kerül; ha más okkal, vagy a meccs
nincs a listán (új, eddig nem látott eltérés), egyenként jelez. Ha egy ismert
eltérés megszűnik (a forrás javult, vagy a fork már javítani tudja), a workflow
értesít („Ismert fault-eltérés megszűnt”), és a sor törölhető a listából.

### Ellenőrzés helyben

```bash
pip install PyMuPDF==2.1 jsonschema
REQUIRE_PDFS=1 python3 -m unittest discover -s tests -v
python3 box_score_repair.py --db /tmp/mkosz_stats.sqlite --out /tmp/javitott.sqlite --pdf-dir /tmp/kozgaz-pdfs
python3 mkosz_check.py --db /tmp/javitott.sqlite --cache-dir .cache/mkosz-pages
python3 export_stats.py --db /tmp/javitott.sqlite --out public
```

## Elcsúszott pontok: a 2026-11-20-i NYÍKSE–Közgáz B meccs

Andris forkja, 2026-11-22.

### Tünet

`hun3k_141651` (SUNSHINE-NYÍKSE–Közgáz B, 85–105). Az app és a honlap box score-ja
két játékosnál eltért az MKOSZ meccsoldalától, a csapatösszeg mindkét helyen 105 volt:

| Játékos | App, honlap | MKOSZ |
|---|---|---|
| #22 Somogyi György | 13 pont, 1 tripla | 12 pont, tripla nélkül |
| #5 Látos András | 5 pont, 1/1 büntető | 6 pont, 2/2 büntető |

Mivel az összeg nem változott, sem Dani box score-ellenőrzése, sem a fork pótlása
(amely a csapatösszeget méri) nem jelzett.

### Melyik lépés hibázik

**1. A folyamatos eredmény kiolvasása** (Dani `extract_scoresheet.py`,
`compute_scoring_events()`). A 3. negyedben Látos két büntetőt dobott: 72→73 és
73→74. A második (folytatólagos) büntető sorában a jegyző mezszámot nem ír, a
folyamatos eredmény „74” tízes jegye viszont pont az oszlophatáron áll, és a
mezszám-cellába esett. A kiolvasó ezt mezszám 7-nek és eredmény 4-nek olvasta. A 4
kisebb az addigi 73-nál, ezért a sort eldobta. A következő sor (Somogyi kétpontosa,
74→76) így 73→76 lett: 3 pont, vagyis tripla.

Ugyanezt a hibát a meglévő határkorrekció nem fogta meg. Az csak akkor választja szét
a beszorult számjegyet, ha a cellában mezszám is van (legalább két karakter), a
`_try_repair_score()` pedig csak hátulra fűz számjegyet.

**Dani ezt 2026-11-22-én javította** (mkosz-scoresheet 4956e30, #6,
`_reclaim_leading_digit()`). A számjegyet akkor veszi vissza az eredményhez, ha az
eredmény úgy, ahogy olvasta, visszafelé lépne, a visszaillesztett pedig 1–3 ponttal
nő. Utána teljes újraimport futott (mkosz-stats a624955, 15:42 UTC). Azóta a
`player_game_stats` mindkét játékosnál az MKOSZ szerinti.

**2. Az import nem írja felül a kosarakat** (Dani mkosz-stats
`importers/scoresheet.py`). A `scoring_events` és a `quarter_scores` sorai
`INSERT OR IGNORE`-ral kerülnek be, `(gamecode, event_seq)` kulccsal. Az
újraimport ezért a már meglévő sorokat nem cseréli. A javított kiolvasás eggyel több
kosarat talál (a visszanyert 73→74-et), ettől a sorszámok eggyel eltolódnak.
Az import így:

- a régi, hibás kosarakat megtartja: 73→76 hármas Somogyinál, a 74-es büntető nincs;
- csak a legutolsó, új sorszámú kosarat szúrja be, ami a régi utolsó kosár ismétlése
  (#15 hármasa 85–105-nél kétszer szerepel).

A kosarak összege ettől 108, a hivatalos eredmény 105 (2026-11-22, a624955). A box
score-t ez nem érinti, de a kosarakból számolt részeket igen:

- az eredmény alakulásában a 73→76 Somogyi triplájaként látszik;
- a 3. negyed MVP-je Somogyi 5 ponttal, holtversenyben Jeneivel (helyesen Jenei 5, Somogyi 4);
- a játékosok negyedenkénti pontjai és triplái;
- a „Pontszerzés megoszlása” a box score-ból jön, az helyes.

A negyedek eredménye helyes, mert az a kosarak eredményeiből adódik, és az ismétlés
nem változtat rajta.

**A helyes javítás Dani importjához:** a `scoring_events` (és a `quarter_scores`)
importja előbb törölje az újraimportált meccs sorait (`DELETE … WHERE gamecode = ?`),
ahogy a `personal_fouls`-nál és a `timeouts`-nál már teszi, és utána szúrja be őket.
Ezt követően egy teljes újraimport a többi meccsen is rendbe teszi a kosarakat. Ez
Dani repója; a fork nem nyúl hozzá.

### A fork ellenőrzése: összevetés az MKOSZ meccsoldalával (mkosz_check.py)

A fork workflow-ja a box score-pótlás után, ugyanazon a javított másolaton, a Közgáz
B minden lejátszott meccsén (minden szezon; bajnoki, rájátszás és kupa) összeveti a
játékosonkénti pontot, triplát és büntetőt az MKOSZ meccsoldalával
(`https://mkosz.hu/merkozes/{szezon}/{bajnokság}/{gamecode}`).

- **Az oldal:** a „Pont/háromp.” oszlop a pontot és a hárompontosból szerzett pontot
  adja (a tripla ennek harmada), a „Büntető” a bedobottat és a kísérletet. A játékost a
  linkjében álló licencszám azonosítja, ha nem illeszthető, a neve.
- **Javítás:** eltérésnél a pont, a tripla és a büntető (bedobott és kísérlet) az
  MKOSZ szerinti lesz, a kétpontos ezekből adódik: (pont − 3 × tripla − büntető) / 2.
  Csak akkor javít, ha mind teljesül:
  - az oldal két box score-táblája kiolvasható, és a játékosok összege kiadja a tábla
    „Összesen” sorát;
  - az MKOSZ-oldal Közgáz-összege a hivatalos eredmény;
  - minden pontot szerzett (vagy büntetőt dobott) játékos mindkét oldalon megvan;
  - a kétpontos egész, nem negatív szám;
  - a javítás után a játékosok összege a hivatalos eredmény.

  Különben a meccs adata a mostani marad, és figyelmeztetés jön („MKOSZ-összevetés nem
  illeszthető”). Egy meccs javítása egy SAVEPOINT-ban íródik.
- **Nem olvasható oldal:** ha az oldal nem tölthető le, nincs rajta box score, vagy más a
  szerkezete, a meccs adata a mostani marad, és figyelmeztetés jön („MKOSZ-oldal nem
  olvasható”).
- **Riasztás:** minden javítás figyelmeztetés a workflow-ban („Javítva az MKOSZ
  szerint”: a jegyzőkönyv és az MKOSZ szerinti érték), és a futás összesítőjében
  meccsenként egy sor mutatja az állapotot.
- **Kíméletes olvasás:** meccsenként legfeljebb egy kérés futásonként, a kérések között
  2 másodperc szünettel. A letöltött oldal gyorsítótárba kerül (`.cache/mkosz-pages`,
  a workflow-ban `actions/cache`, `mkosz-pages-v1-…` kulccsal). A teljes oldal (a
  Közgáz-összeg a hivatalos eredmény) ott marad, így egy lezárt meccs oldalát többé
  nem kéri le. A hiányos vagy nem olvasható oldal kikerül, és a következő futás újra
  lekéri. Az összes oldal újraolvasásához a kulcs `v1`-e emelendő.
- **A JSON-ban:**
  - `matches[].players[].stats_source`: `scoresheet` vagy `mkosz`;
  - `matches[].players[].scoresheet_stats`: a jegyzőkönyv szerinti értékek, ha a fork
    javított (pont, kétpontos, tripla, büntető, kísérlet), különben null;
  - `matches[].mkosz_check`: `match`, `corrected`, `unreadable` vagy `mismatch`, az
    okkal;
  - `players[].views.*.games[].stats_source`: ugyanez a játékos meccssorában.

  A meccsoldal, a játékosnézetek és a szezon-összesítők a javított sorokból számolnak.
- **Amit nem javít:** a kosarak listáját (`scoring_events`). A fenti importhiba miatt a
  kosarakból számolt részek (eredmény alakulása, negyed-MVP, a játékosok negyedes
  bontása) addig eltérhetnek, amíg Dani importja nem cseréli a kosarakat.

A javítás előtti értékeket a másolat `mkosz_corrections` táblája, a meccsenkénti
eredményt a `mkosz_checks` tábla őrzi. A licencszám a naplóba és az összesítőbe nem
kerül. Tesztek: `tests/test_mkosz_check.py` (kitalált nevekkel és licencszámokkal).

### Eredmény: a 2025/26-os és 2026/27-es Közgáz-meccsek (2026-11-22)

29 meccs (2025/26: 16 alapszakasz és 6 rájátszás; 2026/27: 5 bajnoki és 2 kupa), két
adatbázison. Az MKOSZ-oldalakat egyszer kérte le, a második futás a gyorsítótárból
olvasott.

| Meccs | Játékos | Jegyzőkönyv | MKOSZ | Reggeli adatbázis (af30745) | Mai adatbázis (a624955) |
|---|---|---|---|---|---|
| 2026-11-20, `hun3k_141651` (NYÍKSE) | #22 Somogyi | 13 pont, 1 tripla | 12 pont, 0 tripla | eltér | egyezik |
| 2026-11-20, `hun3k_141651` (NYÍKSE) | #5 Látos | 5 pont, 1/1 büntető | 6 pont, 2/2 büntető | eltér | egyezik |
| 2026-03-01, `hun3k_125647` (BKG-Veresegyház) | #11 Bartus | 14/14 büntető | 14/15 büntető | eltér | eltér |
| 2026-03-01, `hun3k_125647` (BKG-Veresegyház) | #39 Bencze | 0/0 büntető | 0/2 büntető | eltér | eltér |

A többi 27 meccsen a pont, a tripla és a büntető játékosonként egyezik. A Veresegyház-
meccsen csak a büntetőkísérlet tér el (a pont nem): a jegyzőkönyv kiolvasásából két
kihagyott büntető hiányzik. Mind a 29 oldal olvasható és illeszthető volt.

Mellékesen: Dani 2026-11-20-tól a meccs kulcsába a PDF nevét (a gamecode-ot) írja,
nem a jegyzőkönyvszámot (mkosz-scoresheet #5). A fork pótlásának védőkorlátja eddig a
PDF-beli jegyzőkönyvszámot várta, ezért az újraimport után minden meccsen kihagyta
volna a pótlást. Most a gamecode-ot is elfogadja, mert a fork a PDF-et is a
gamecode-dal tölti le. Dani #3–#4 javítása és a 2026-11-22-i újraimport után a pótlás
és a fault-javítás mind a 29 meccsen üres: a forrás már helyes. A 2025/26-os ismert
fault-eltérések is megszűntek (mind a 11), ezért a `data/known_foul_mismatches.json`
listája üres.

## A forrás javította: a fork javításai biztonsági hálóként (2026-11-24)

Andris forkja, 2026-11-24. Dani 2026-11-23-i javításai után:

- **mkosz-scoresheet:** #7 (a cache nem írja felül a verziókövetett adatbázist), #8
  (a balra csúszott perc és a hosszabbítás negyede), #9 (a magányos „-” nem
  átlógó jel: a kihagyott büntetők), #10 (a név-ablak nem vágja le a nevek elejét),
  #11 (TYPE3 csapatrész-eltolás, felirat-horgonyzott edzősáv), utána teljes
  újraolvasás (8ccb024).
- **mkosz-stats:** #4 (újraimportnál a meccs sorai cserélődnek, nem egészülnek ki),
  #5 (a hiányzó táblák a meglévő adatbázison is létrejönnek), újraimport (3d02c55), és
  a napi importok (99d6a3a, 2026-11-24 15:32 UTC).

Mindhárom fork-javítás a 2025/26-os és 2026/27-es szezon mind a 29 Közgáz-meccsén
üresen fut le. Az adatbázis 99d6a3a változatán helyben és a workflow-ban is mérve:

| Javítás | Mit csinál, ha a forrás hibás | Most | Miért üres |
|---|---|---|---|
| Sorpótlás (`box_score_repair.py`) | a PDF-ből pótolja a hiányzó Közgáz-sort | 0 sor | minden sor megvan (licencszám vagy név szerint), a játékosok összege mind a 29 meccsen a hivatalos eredmény |
| Fault-javítás (ugyanott) | a kétszer számolt faultot a PDF szerintire írja | 0 fault | a forrás faultjai játékosonként egyeznek a licencsorokhoz igazított újraolvasással |
| MKOSZ-felülírás (`mkosz_check.py`) | a pontot, a triplát és a büntetőt az MKOSZ szerintire írja | 0 játékos | mind a 29 meccsen játékosonként egyezik az MKOSZ-oldallal |

A NYÍKSE-meccs (2026-11-20, `hun3k_141651`) a 2026-11-22-i újraimport óta egyezik.
A Veresegyház-meccs (2026-03-01, `hun3k_125647`) most egyezik először: Dani #9-es
javítása óta a két kihagyott büntető is a forrásban van (Bartus 14/15, Bencze 0/2).
A JSON-ban ezért mindenhol `stats_source = "scoresheet"`, `mkosz_check.status =
"match"`, `scoresheet_stats = null`; a `repaired`, a `pf_repaired` és a
`fouls_repaired` mindenhol hamis.

**Kétszer nem javíthat.** Mindhárom javítás a célértéket írja be, nem a
különbséget. Csak akkor nyúl a sorhoz, ha az eltér a céltól:

- a sorpótlás csak ott, ahol a sor hiányzik;
- a fault-javítás csak ott, ahol a forrás faultja más, mint a PDF szerinti;
- az MKOSZ-összevetés csak ott, ahol más, mint az MKOSZ szerinti.

Helyes forrásnál ezért magától üres. Egy újabb futás a már javított másolaton sem
változtatna semmin.

**Maradnak biztonsági hálónak.** Ha egy új PDF-elrendezés vagy egy újabb kiolvasási
hiba visszahozza az eltérést, a háló újra javít, és a workflow-ban figyelmeztet.
Két korlát:

- **A régebbi kiolvasó.** A sorpótlás és a fault-javítás a `vendor/` alatti, régebbi
  Dani-kiolvasóval olvas újra. Dani 2026-11-22 utáni javításai (#6–#11) abban nincsenek
  benne. Ha a régebbi kiolvasás téved, a védőkorlát kiszűri: a PDF-összegnek a
  hivatalos eredménynek kell lennie, a faultnak pedig a csapatfault-jelöléseknek és az
  időrendnek. Ilyenkor a háló nem javít, csak figyelmeztet. A `vendor/` másolat
  Dani mostani kiolvasójára frissíthető. Most nem kell: a régebbi kiolvasó mind a 29
  meccsen egyezik a forrással.
- **Az MKOSZ-oldal.** Az MKOSZ-összevetés lezárt meccsenként egyszer kéri le az
  oldalt, gyorsítótárból (lásd fent).

### A kosárlista, a negyedek és a hosszabbítás (2026-11-24)

Mind a 29 meccsen, a JSON-ban (`matches[].progression`, `quarters`) mérve:

- a kosárlista összege csapatonként a hivatalos eredmény;
- a futó eredmény minden kosárnál az addigi pontok összege;
- a kosárlistából negyedenként összeadott pont a `quarters` értéke;
- a Közgáz-játékosok kosarainak összege a box score pontja.

Dani #4-es importjavítása óta a régi kosársorok nem maradnak meg. A NYÍKSE-meccs
3. negyedének MVP-je így már Jenei, nem Somogyi. Az FKE-meccs (2026-10-31) név nélküli
kosarai pedig a pótolt #5-ös játékoshoz kerültek.

**Hosszabbítás:** a Veresegyház-meccsen Dani #8-as javítása óta a hosszabbítás külön
negyed:

- a kosarai `quarter = 5`-tel szerepelnek, 2–5 perccel (eddig a 4. negyedben voltak);
- a `quarters` ötödik eleme 14–8;
- a `quarter_ends` ötödik eleme a 103–97-es végeredmény.

A 4. negyed írott percei sorban nőnek (1–9, a végén „0”, ami a 10. perc). A fork
exportjához ehhez nem kellett nyúlni.

**Percek:**

- a 2358 kosárból 1424-nek nincs saját perce (60%), mert a jegyzőkönyv csak új percnél
  ír időt;
- perc nélküli negyed már nincs (2026-11-22-én a NYÍKSE 3. negyede ilyen volt);
- visszalépő írott perc csak a NYÍKSE 4. negyedében maradt (3, 5, 6, 8, **2**, 9,
  **1**), ezt az app becsültnek veszi.

**Dani adatában maradt, az app nem használja:** a `scoring_events.shot_type` 222
Közgáz-meccses kosárnál „3FG”, de a kosár 1 vagy 2 pontos (az egész adatbázisban kb.
8400). Sorozatokban jön: egy tripla után a következő kosarak is „3FG” jelölést kapnak.
Ez már a 2026-11-22-i adatbázisban is így volt. A pont helyes. A játékosonkénti
`fg3_made` is helyes: a 3 pontos „3FG”-k száma mind a 252 játékos-meccsen egyezik
vele, az összes „3FG” száma csak 208-on. A jelölés így két JSON-mezőben téves:

- a kosár `shot` mezőjében (`progression.events[].shot`);
- a játékosok negyedenkénti `threes` értékében (`players[].views.*.quarters[]`).

Az app egyiket sem mutatja; Dani honlapján a játékosoldal „3FG bedobva” negyedes
grafikonja nagyobbat mutat.

## A helyes javítás Dani kiolvasójához (mkosz-scoresheet)

1. **A sorok a licencsorokhoz igazodjanak, ne fix ablakokhoz.** Az
   `extract_players()` előbb keresse meg a csapatrészben (fejléc és „EDZŐ” között) a
   licencszám-sorokat, és a sorhatárokat ezekből számolja: a sor egy sorköz magas,
   a sorköz a következő licencsorig tart. Így sem az első, sem a 12. sor nem esik ki,
   és a `max_rows` korlát sem kell.
2. **A faultok ugyanezekhez a sorokhoz kerüljenek.** Az `extract_personal_fouls()`
   most a játékos sorszámából (`pi`) számolja az ablakot, nem a sor helyéből: ha egy
   sor kimarad, a faultok elcsúsznak, és a +12 px-es kiterjesztés az új sorköznél
   átlóg a következő sorba. A fault-ablak a játékos saját sorához tartozzon, és ne
   érjen túl a következő sor fault-ablakának tetején (a fork: 8 px-lel a licencsor
   fölött kezdődik, és a következő sor ugyanilyen pontjáig tart).
   Az `extract_team_fouls()` a „Negyed” feliratokhoz igazodjon, és a kiolvasó
   ellenőrizze, hogy negyedenként `min(faultok, 4)` = X-jelölések.
3. **Önellenőrzés kiolvasáskor.** Ha egy kosár mezszámához nincs játékossor, vagy a
   játékosok összege nem egyezik a végeredménnyel, az `extraction_log` ne `success`
   legyen, hanem figyelmeztetés a mezszámmal.
4. **Újrafuttatás** `--force`-szal az x2627 szezonra; a mkosz-stats importja beszúrja
   az új sorokat. Az import `ON CONFLICT ... DO UPDATE`-je a meglévő sorok faultjait is
   frissíti.
5. Külön: a `scoresheet.sqlite` meccskulcsa legyen szezonnal egyedi (pl. a PDF neve
   vagy `szezon + jegyzőkönyvszám`), és a TYPE3-felismerés nézze meg a `huna_cup_1032`-t.

A fork javítása ezt a logikát követi (`box_score_repair.py`: `team_region()`,
`license_lines()`, `row_lines()`, `extract_rows()`, `extract_fouls()`,
`team_fouls()`), átvehető. A meglévő sorokból a fork csak a faultot írja át, és csak
a fenti védőkorláttal; ha Dani kiolvasója javul, a pótlás és a fault-javítás magától
üres lesz (a forrás már helyes). Utána a `vendor/` másolat frissíthető vagy törölhető.
