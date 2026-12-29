# karzat — the engineering log

<sub>This is the project's build log, kept in the order things happened: every decision, every
correction, every number — and the numbers here are still live, recomputed by
`scripts/check_readme.py` on every test run. The front door is [../README.md](../README.md).</sub>

**Every recorded vote of the Hungarian Parliament since 1990, on its own page,
drawn seat by seat, with the majority the House itself required.**
The parlament.hu Web API token arrived on 18 August 2026. By the end of that day the
whole of cycle 43 to date — 259 votes with their roll calls — was cached and
normalised, and the first page was built: one vote drawn seat by seat with the rule
that applied, and every vote listed with its threshold. Open `site/index.html`.

<sub>**How to read this.** The first section is the whole idea in one page. After
it come the data sources, the model, the analytical core, what the first real
payloads showed, and the list of what is still unverified. Every number in this file
is recomputed by `scripts/check_readme.py`; nothing below is a result about
Hungarian politics yet — it is a description of data and of code.</sub>

---

## What this is, in one page

**The shape it takes.** A landing page of aggregates, a directory of votes, and a
per-vote screen with a seat chart and a member inspector — the arrangement a reader
of a legislature's record needs, whichever country's record it is. Everything under
it is written for this House: six recorded positions rather than three, a majority
rule that changes from vote to vote, faction membership as a history rather than a
label, and votes keyed by a timestamp because that is how the Országgyűlés keys
them.

**One source is enough for the core.** The Országgyűlés publishes a Web API
(`https://www.parlament.hu/cgi-bin/web-api-pub/*.cgi`, XML, personal access token,
every request logged) with exactly the twelve services a vote tracker needs: MPs,
one MP, votes in a date range, one vote (by faction and by name), bills, one bill
(with its lifecycle events and the votes taken on it), committees, nationality
spokespersons, sitting days, and speeches. The manual (v2.5) is transcribed in
[`karzat/api.py`](../karzat/api.py); the manual itself is the House's own document and is not
redistributed here — [`reference/parlament-webapi/README.md`](../reference/parlament-webapi/README.md)
says how to obtain it and what was taken from it.
Magyar Közlöny — the official gazette — is *not* needed: the bill payload carries
the promulgation itself ("Állapot: kihirdetve", "Kihirdetés száma", "MK száma",
"Kihirdetés dátuma" — verified on T/71), so "what became law" comes from the same
API. The gazette would only matter for decrees, which are out of scope.

**Hungary is not a two-party House, and the interesting bits are exactly where the
US model breaks.** One chamber, 199 seats. Six recorded states, not three: *igen /
nem / tartózkodott / jelen, nem szavazott / nem szavazott / előre bejelentett
hiányzó* — abstention is a real political act here and gets its own glyph, and the
roll call distinguishes present-not-voting from absent from announced-absent. Four
factions this cycle, and MPs move between them across cycles, so faction membership
is a history. Votes are identified by a timestamp, not a roll number. And the
majority rule is the story: simple, absolute, two-thirds of those present
(sarkalatos laws), two-thirds of all 199 (Alaptörvény), four-fifths of those present
(Házszabálytól eltérés) — and the API names the rule on every vote. Drawing every
vote against a single simple-majority marker would be the easy thing to do and would
be wrong about most of the interesting ones; the threshold is computed per vote and
shown with it.

**The seat chart is the chamber.** The MP record carries `<ulohely szektor sor szek>` —
sector, row and seat — and parlament.hu draws a seat map on every MP page from a query
of its own (`patko-queries/kepviselo-helye-apatkoban`) that returns all 274 seats of the
képviselőházi ülésterem with their outlines: the ministerial *patkó* as sector 0 (22 seats —
two straight arms of eight along the centre aisle, joined by an arc of six), sectors 1 and 6
as straight blocks whose "rows" are columns nearest the aisle first, sectors 2–5 as
concentric arcs, six rows everywhere, the Speaker's platform in the mouth of the horseshoe.
That table is in `reference/parlament/patko_seats.json` with its provenance, and
`karzat/seating.py` lays every MP on their real seat: 199 of 199 match, 75 seats stay
empty and are drawn as outlines, the glyphs are sized from the plan's own pitch. Nothing
about the room is estimated any more — only the scale is a drawing choice, and the
orientation parlament.hu describes (government to the Speaker's right) is what the plan
shows. Before that table turned up I estimated the geometry twice — first with sector
wedges proportional to their widest row (cramped, overlapping), then with a uniform seat
pitch and a semicircular front bench (tidy, and still wrong in shape); both are kept in
`layout()` as the fallback for a cycle without a plan, and the story is in the git log. The generic algorithm stays as the fallback. The chart is a console, not an
illustration: hover, tap or tab to a seat and an inspector under the chart fills — name,
faction, mandate, seat, this vote's position, the cycle record (cast, with / against own
faction) and the last twenty roll calls up to that vote as a streak strip; click pins it, Esc
releases. Seats where the MP voted against their faction's plurality wear a thin white ring,
counted in the legend; the roll-call filters dim the seats they exclude, and hovering a table
row lights its seat. All of it is build-time JSON in the page (no network), and without JS the
chart is what it was: seats, rings and titles. **For researchers**, three things that
compound: every table a page shows has a CSV/JSON twin next to it — a vote's roll call as
`<slug>.csv` / `.json`, an MP's votes as `<azon>.csv` / `.json` — and each cycle has an
`adatok/` page with the whole cycle as four tables (szavazasok, nevsorok, kepviselok,
inditvanyok; CSV is UTF-8 with a BOM, comma-separated) and a data dictionary that names
every column, so nothing has to be reverse-engineered; every vote, MP and career page
has a "Hivatkozás" box with a plain citation and a BibTeX entry (copy button) that names
the sync date, so a number quoted from here can be traced to a build; and
`szemely/<azon>.html` is one person across every loaded cycle — participation and
agreement per cycle side by side, faction switches marked, then the record's faction,
mandate and motion history — linked from each cycle's MP page and listed at
`szemely/index.html`. All of it is generated from the same inputs as the pages, by
`karzat/export.py` and the builder, so a downloaded table and the page it came from can
never disagree. Two more pages per cycle are counts with their formulas named:
`kohezio/` (Rice index |igen − nem| / (igen + nem); Hix–Noury–Roland agreement index
(max − (Σ − max)/2) / Σ over igen–nem–tartózkodott; per faction per vote and cast-weighted per
cycle; the faction × faction share of votes with the same plurality; within each faction the
MP pairs that agree least, on ≥ 20 shared cast votes; "független" is flagged as not a faction)
and `szoros/` (every decision's margin to the threshold the source names, the closest hundred;
the qualified thresholds that sank a yes-majority; and, labelled as a computed assumption, the
outcomes that would flip if every MP in the roll call who cast nothing had voted with their
faction's plurality — presence-based thresholds growing with them). Each vote page shows each
faction's agreement index beside its bar. Nothing here scales, weights or predicts; the one
counterfactual says so in its heading. Long tables — the vote directory, roll calls,
the MP index, an MP's votes and motions — show 25 rows at a time with a pager (prev / next /
page numbers / "mind" for everything) that composes with the filters, the search and the
sorting; the whole table is still in the page, so without JS nothing is missing. Where a list
spans years — cycle 42's directory, an MP's votes over a term — a year filter sits above it,
and each index links the other cycle in words, not just in the top bar's switch.

## Status

- [x] W-API manual v2.5 obtained and transcribed; endpoints and parameters encoded in `karzat/api.py`
- [x] Client + CLI + offline tests (`python3 -m unittest discover -s tests -t .`)
- [x] Draft schema (`schema.sql`) and faction/majority config (`config/factions.yml`) — both marked VERIFY throughout
- [x] Majority-rule module (`karzat/majority.py`): six rules with citations, explicit present/seats bases, classifier with provenance; 23 tests
- [x] Wikidata identity spine (`scripts/pull_wikidata.py` → `reference/wikidata/members_ckl43.json`): 199 members, four groups, and the P4966 ↔ `p_azon` crosswalk for 195 of them; to verify against the API
- [x] Freshness contract (`karzat/freshness.py` + `python3 -m karzat freshness`): status and a bilingual sentence from sitting days, newest vote, last sync; 17 tests
- [x] Harness: golden fingerprints of every fixture (`tests/test_golden.py`, `python3 -m karzat fingerprint`) and the README gate (`scripts/check_readme.py`, run by the suite) — the numbers in this file are recomputed, not typed
- [x] Access token received 18 August 2026 (personal; `.env`, git-ignored)
- [x] First live calls: MP list, four months of vote lists, five vote details, sitting days, one MP, the bill list, one bill — read, fixtured (`tests/fixtures/real_*`), normalised (`karzat/normalise.py`) and gated
- [x] All 700 cycle-43 vote details synced (254 calls); every computed verdict agrees with the recorded result
- [x] **First page** — `scripts/build_site.py` → `site/index.html`, deterministic from committed `data/derived/*` (`--check` and `tests/test_site.py` guard it): the T/51 seat chart + verdict, headline counts, mode table, T/71 timeline, the 259-vote directory with filters
- [x] **The console look** — a console language (dark ground, dot grid, corner-bracketed panels, mono labels, terminal footer, boot sequence); shared generated `site/assets/karzat.css` / `karzat.js`, checked like the index
- [x] **Motions on the MP pages** — the record's `<inditvanyok>` is counts only, so `iromanyok.cgi` (the current cycle's 539 irományok, submitters as "Név (Frakció)") is resolved to people with the same resolver and listed under each current-cycle MP: 2,017 submissions, and for every one of the 203 people the list count equals the record's "önálló" count; a parser bug that dropped every submitter of a multi-submitter bill was found and fixed on the way
- [x] **For researchers: export, citation, careers** — every table on a page has a CSV/JSON twin beside it (a vote's roll call, an MP's votes) and each cycle has `adatok/` (szavazasok, nevsorok, kepviselok, inditvanyok as CSV+JSON, with a data dictionary page); every vote, MP and career page carries a "Hivatkozás" box (plain and BibTeX, copy button); `szemely/<azon>.html` is one person across every loaded cycle, linked from each cycle's MP page
- [x] **Bill journeys** — every roll call grouped by its iromány number (amendment votes `n/k` belong to bill `n`; one number space per cycle): `iromany/<n>.html` per bill with its votes in order and the API's stage text for each, an index per cycle with prefix filters, `iromanyok.csv`; vote pages and the directory link the number to it, parlament.hu's record beside it where the list has one
- [x] **Számok** — the cycle month by month (`szamok/`): votes, the qualified-majority share of decisions, participation, dissent and agreement index per faction, as small charts with the table and `havonta.csv` beneath. The charts were a picture rather than a way in, so they now open outward in three ways. A month strip above them names every month of the cycle and, on hover or arrow key, says what the House did in it — votes, sitting days, votes a day, how many of the decisions wanted a qualified majority — with a link that opens the cycle's vote list narrowed to that month; one strip for all five charts rather than a link on every point of every one of them, which would put several hundred tab stops between a keyboard and the page. The legend is a plain colour key without JavaScript and a filter with it: one click leaves a single faction lit across all five charts at once, because three of them draw ten overlapping lines and the question is almost always about one faction and never about the tangle — and only what the legend names dims, since the qualified-majority line is a series like any other but belongs to no faction, and the first version made it vanish along with the rest. The vote count is drawn twice, per month and per sitting day, because the same bar can be two different months: December 2023 and December 2025 are 181 and 182 votes, which is the same bar twice, and 60.3 against 30.3 votes a sitting day, which is a fortnight of long days against an ordinary month. Both charts are built into the page and a script hides one, so without a script the reader gets the two stacked rather than a switch that does nothing. **The denominator was wrong when this shipped, and it is the part worth writing down.** `monthly()` counted the dates on which a vote was taken and the page called them ülésnap: 106 for cycle 42 against the record's own 192, so April 2023 announced 21.0 votes a day where the House sat 5 days and divided 4.2 times a day — a five-fold overstatement, in the accessible name of every month link, under a caption promising to show when the agenda was busy. 24 of that cycle's 39 months overstated the pace by half again or more, and the cycle index of the same cycle had been printing 192 all along, so two pages of one cycle disagreed by 86 and nothing compared them. The record lists its own numbered sittings from 1998, and the page uses them now, counted by number rather than by date because the House numbers two sittings on one date separately — the rule `sitting_weeks()` already followed. Cycles 34 and 35 have no such list (the API publishes none before 1998), so their chart is labelled *szavazási naponként* and says so, rather than borrowing a word for a number it does not have. April 2023 carried 21 votes across 5 sitting days, a pace of 4.2. Hovering any chart now answers instantly: a snap-to-nearest readout built from the points' own `<title>` labels — the browser showed the same figures, but after a second and only on a four-pixel dot — respecting the legend filter, cached per hover and recollected on scroll, pointer-only because every figure it shows is already in the table and on the points for everyone else. What let it through was that the README's gate recomputed the figure the same wrong way, so the check agreed with the page and the agreement read as verification; the gate now reads `sitting_days` from the committed index, and a test fails if the Számok page and the cycle index ever disagree about how many days a cycle sat. **Three more of the same kind came out of the same review.** Every chart on the page had been announcing itself by the wrong name: `svg_series` unpacks each series into a variable called `name`, which is also the parameter holding the chart's own title, so the accessible name read "DK: Fidesz, DK, MSZP…" — and the helper meant to inject the title replaced a literal the function never emitted, so it had returned its input unchanged for as long as it existed. axe cannot catch that: it checks that an accessible name exists, not that it says anything. The panel heading promised *lépkedj a nyilakkal* with no `keydown` bound anywhere, so the arrows scrolled the page — a control that is dead *with* a script, which is worse than the no-JS case these rules are written against; the strip takes Left/Right/Home/End now, clamped at the ends because a cycle is a timeline and not a ring, and 39 tab stops become one. And cycle 34's three faction charts were drawn with no data at all — empty axes labelled 100%, an empty legend, a `havonta.csv` of one header row — which reads as "these factions were at zero" rather than "the record does not say", because the API's `nev_szerint` is empty before 1998. Those charts are one sentence now, and every cycle states how many of its votes were roll calls: cycle 35's seven dots come from one roll call in 8,144, and nothing had said so. Three additions close the round, each an answer to "can the reader check this without me". Every chart panel carries a **Miből számoltuk** block — a native `<details>`, closed to one line, no script — stating numerator, denominator and exclusions in words verified against `analytics.py`: that presence checks are votes but not decisions, that they sit in the participation denominator and in the dissent denominator while nobody can dissent on one, that a tie means no faction position and so no dissenter, and that the agreement index is (largest camp − half the rest) / cast, presence checks excluded, cast-weighted by month. The table now holds every number the six charts draw — the sitting-day column with its per-day rate, the qualified share beside its count, the agreement index in each faction cell — because six accessible names promise *a számok a táblázatban* and for two charts that was false. And under the month strip one line names the cycle's maxima — most votes, densest month, most qualified-majority decisions — as real links into the same `?m=` drill-down, ties all named, because a record month should not depend on a reader walking 47 months with a mouse. The landing page also gains its twelfth door, **Beszédidő** — the floor-time pages were reachable only through a cycle page, which for one of the site's strongest features was a filing decision, not a design
- [x] **Módszer** — `modszer/`, one page generated from the code's own tables: source, who-is-who (the resolver's order and its cycle check), the majority rules with formulas and the API's labels (from `majority.RULES` and `PAYLOAD_RULES`), presence, with/against (a tie is no plurality — fixed in the site, the analytics and the loader alike), cohesion, close votes, the pages' rules (hero pick, streak, seats), downloads, and the SQLite build with three example queries; linked from every footer, from the verdict panel and the section nav
- [x] **Keresés** — `kereses/`, one box over every loaded cycle's bills, MPs and people: a static index built with the site (`kereses/index.json`, loaded on the first keystroke), accent-insensitive, ranked by exact / prefix / contains, filters by kind and cycle, `?q=` deep links
- [x] **Felszólalások** — the sitting days' speech lists (`felszolalasok.cgi`, one call per day; `python3 -m karzat sync-speeches --ckl N`; `scripts/derive_speeches.py`): who spoke on which agenda item, what kind, in what role, for how long; speakers resolved with the roll calls' resolver (ministers and the President who are not MPs stay named, unresolved). Substantive vs procedural is a named list of kinds (`normalise.SUBSTANTIVE_KINDS` — chairing, announcements and the chair's result lines are procedural, personal-involvement remarks too), and the MP record's own per-cycle count agrees with it for 167 of 220 cycle-43 MPs and 218 of 220 in cycle 42 (the pages print both where they differ). Cycle 43: 12,716 rows over 59 sitting days, 5,501 substantive; cycle 42: 36,722 rows over 192 days. SQLite v3: `speech` and `mp_committee` tables. Also found: the API's `ulesnap` dates for the older cycles are one day early against their own weekday names — corrected from the weekday, flagged per row
- [x] **Mit csinált a képviselőm** — every MP page opened with the last sitting week in numbers (névsorban / leadott / frakciója ellen / érdemi felszólalás, then the speeches by agenda item, kind, length) and a table of every sitting week — taken off the page on 10 November 2026, because a week with a sitting day and no roll call was a row of zeros that read as a placeholder; the page now opens with a labelled list of who this is and what their record says, and the week lives on as the channels and the CSV below; committee memberships from the record; the speeches themselves, filterable; per-MP weekly Atom channel (`kepviselo/<azon>-heti.xml`), the cycle's week in numbers (`feed/heti.xml`), `adatok/heti.csv` and `adatok/felszolalasok.csv`; a `felszolalas/` page (days, kinds, the record check) and `kepviselom/` — Ki a képviselőm? by county and OEVK, the list MPs, a name box (settlement lookup is not there: the constituency settlement lists are not loaded, and the page says so). Numbers, no prose: label form, no suffix on a numeral
  - MP page layout, 10 November 2026: the header carries the photo, mandate and links; then *Részvétel* with *Bizottságok* stacked under it beside the seat chart, the dissents, the axis, every vote, and *Felszólalásai* beside *Benyújtott indítványok* (five rows a page each, so the pair stays level). A closed cycle has no seat chart and no list of motions, so there *Bizottságok* and the two motion counts stack beside *Részvétel* and the speeches run full width. The faction-membership and per-cycle motion tables live only on the career page (`szemely/`), which the MP page links.
  - Career page layout, 10 November 2026, in the order the owner set: header; *Végzettség és nyelvek* beside *Javadalmazás*; *Vagyonnyilatkozatok*; *Frakciótagság* beside *Mandátumok*; *Az életút*; then the numbers, *Ciklusonként* and *Benyújtott indítványok*, each full width. A half with nothing in it is left out and its neighbour runs full width. The header's links to the parlament.hu adatlap and to Wikidata are gone; in their place a cycle menu (a `<details>` of plain links, styled as the page is, working without scripts) opens the member's own page in any cycle they sat in, with the *önéletrajz* link beside it. Under the name, four figures (cycles, votes cast, turnout, votes against the faction) fill what was an empty half of the header and replace the two rows of the profile list that said the same.
  - Remuneration checked against parlament.hu, 10 November 2026. Every figure on the 203 career pages and in the House table was recomputed from the raw records and agrees; the amounts match the public datasheets for the members sampled. Three things were wrong and are fixed. (1) A member who leaves mid-cycle drops out of `kepviselok`, so `sync-mps` stopped asking for their record on the day they left, while parlament.hu went on publishing their last month: three former members were one month short (one of them a negative settlement, −1 225 870 Ft). `sync-mps --refresh` now also re-asks every cached record that carries remuneration and is no longer listed. (2) The House table took its month from the first row and listed everyone's latest amount under it, so six members' older months stood under an October heading; it now holds one month — the one most records state last — and counts the others in the lede. (3) The copy said the datasheet publishes one month; it publishes the cycle's months, newest first, and the career page now names the latest and lists the earlier ones. A negative month is printed with its sign and a sentence saying the record gives no reason
  - The feel of it, 11 November 2026 — six small things from a design-engineering review. Every `:hover` rule is moved into `@media (hover:hover)` by the builder (`gate_hover`), so a tap on a phone no longer leaves a stuck hover; whatever shared the rule (`:focus-visible`, `.hl`, `[open]`) stays outside it. Buttons, pager links and the cycle menu answer a press with `scale(.97)`. The cycle menu fades and grows from its button in 150 ms (`@starting-style`, origin top left). One easing token, `--ease-out`, for entrances and presses; colour and opacity hovers keep the plain `ease` they had, which is what such changes want. The intro (panels settling, labels scrambling, numbers counting, the footer's typing and its scan line) plays on the first page of a visit and not again in that tab (asked of the tab's own history through the Navigation API; a `sessionStorage` flag shipped for six days and was removed, because the site promises to store nothing on the reader's device), and all of it is off under reduced motion
- [x] **Felszólalások szövege és keresés** — `karzat sync-speech-texts --ckl N` fetches the record's text of every substantive speech (`felszolalas.cgi`, one call per speech; the payload names the MP by id where the speaker is one — it agrees with the lists' name resolution in every case), `scripts/derive_speech_texts.py` keeps them as plain paragraphs (the current cycle's file is committed; an earlier cycle's is tens of megabytes and stays local — fetch and derive it, the builder picks it up). Every substantive speech gets a page and a JSON twin (`felszolalas/<ülésnap>-<sorszám>`), every sitting day a page in the day's order grouped by agenda item; `felszolalas/kereses.html` searches the texts by word prefix (3+ letters, accents folded, terms AND-ed) over an index sharded by the token's first two letters, showing the record's own snippet; `feed/felszolalasok.xml` carries the recent speeches with their full text so a reader's filter can watch a keyword — that is the whole "topic radar": no topic classification, no summary, no server; committee sittings are not in the API and the page says so. Cycle 43: 5,356 texts, 21,561,868 characters. SQLite v4: `speech_text`
- [x] **Beszédidő** — mire ment el a Ház ideje, and not one label of it is mine. Every substantive speech carries an agenda item and four in five carry a bill number, both written by the Országgyűlés, so the page adds up seconds and groups them by the record's own strings: no topic model, no categories, nothing classified. The fragmentation that makes a year unreadable turns out to live entirely in the stage prefix — every agenda item naming a bill is written `<szakasz> <irományszám> <cím>`, and of the 182,156 that do, **0** fail to partition on the number — so dropping the stage from a debate's identity collapses "általános vita megkezdése / folytatása / lezárása" into one row and keeps the stages as their own breakdown. `analytics.floor_time` beside `cohesion` rather than a derive script: it is a groupby, not a fit. Three decisions that could each have been made dishonestly are named on the page — a joint debate is **one** row wearing every number it carried (splitting it invents a figure, charging it to the first understates the rest), the agenda slots that name no bill keep their own lines (napirend előtti alone is 15.8% of 2023 and is a time-box, not a subject), and faction size is the roll-call roster rather than a mandate count the W-API does not publish. Per cycle `beszedido/index.html` plus a page per year, the twenty longest debates of each expandable into faction × form × stage, `vitak.csv` / `bontas.csv` / `frakciok.csv` beside them. 8 cycles carry it — 204,226 substantive speeches, 13,741 hours, 1998 to 2026. What it shows that neither half shows alone: in 2023 the governing parties took 45.2% of the floor time on 67.8% of the roster, 0.67×. What the panel will not do is let that read as a silencing, because the alternative explanation is measurable and I measured it: across 203 faction-years since 1998 the ratio falls with size — factions under a twentieth of the House average 2.01× and those over half average 0.56× — because the vezérszónoki slot, allocated per faction, not per member — is 26.9% of that year and belongs to a faction however many members it has. Compare the largest faction of each era at its own size and a residual survives but nothing like the whole gap: before 2010 it ran 0.79× at 44.3% of the House, from 2010 on 0.56× at 59.0%, where a purely per-faction rule alone would predict 0.59×. So the panel says to compare like sizes, or one faction over time, rather than reading 1,00 as a floor. Tested rather than assumed, because it is the one thing that could invalidate the feature rather than a row of it: `duration_s` is the API's `videoido`, a video timecode, so if it carried the walk to the podium or clip padding every figure would be wrong in the same direction and every internal sum would still tie. The transcript is the outside witness — over the 20,283 speeches carrying both, characters against seconds correlate at 0.98 and the median rate is 913 characters a minute, ordinary Hungarian speech; padding would make short speeches yield fewer characters per second than long ones and the record does the reverse. Also flagged rather than smoothed: 3 sitting days whose own durations add up to more than a calendar day, which is not repeated rows and not a sitting past midnight, and the record does not say what it is. **Szónokok** — the same seconds person by person, because that is the question a reader actually arrives with: every speaker with measured substantive time, ranked by it, with the largest kind beside the total and the full per-kind split in `szonokok.csv`. It sits on `speaking_time()`, so the count-each-speech-once rule is inherited rather than reimplemented, and a test holds that the kind breakdown adds up to each speaker's own total. The panel's licence to rank is the caveat printed under it: a sum is a count, but two members' time is only comparable within a role, because the vezérszónoki slot belongs to the faction whoever delivers it — ministers and spokespersons appear too, with an empty faction cell, and nothing in the table calls anyone talkative. The reader ordered the page — Szónokok, then the kinds, then the stages — and both tables filter: the speakers by faction button and by typed name through the same machinery every other table uses, and the kind table by faction as one finished, builder-rendered table per faction that a script merely reveals, so no arithmetic ever runs in the browser and a variant's share column says it is the share of that faction's own time. The page's lede also lost its first person: the no-labelling claim reads the same in plain declarative — *a lap nem címkéz, csak összead*. And the record's kind labels got a translator: every jogcím on the page carries a plain-word definition — hover shows it instantly, and the same text stands in a glossary above the table for keyboard, touch and no-script readers. A test fails when a cycle brings a kind the glossary lacks, and the glossary's first line draws the editorial boundary: the label is the record's, the explanation is the page's. **Két olvasói hibajelzés zárta a kört, és mindkettő rendszerhibát talált.** A profil-mondat 56 képviselőnél az intézményt írta végzettségként — a rekord az iskolák közé sorolja a szakvizsgát és a tanfolyamot is, így állhatott ott minisztérium egyetem helyett; a sor most a képzettséget ÉS az intézményt együtt írja, átsorolás nélkül, mert egy szint-szó heurisztika a külföldi egyetemi diplomát fokozná le. A Javadalmazás-panel pedig kontextust kapott: ugyanannak a hónapnak a Ház-mediánja és a helyezés (a kormányfő alap-tiszteletdíja így már mond valamit), a kormányzati tisztség határmondata — az adatlap csak az országgyűlési javadalmazást közli —, letölthető javadalmazas.csv, és a derive mostantól előzmény-fájlba gyűjti a lekérdezett hónapokat, mert a forrás felejt, az oldal nem. Egy mondat épp e panel építése közben bukott meg a saját tesztjén: „a különbségek jellemzően a tisztségekkel járnak” — két képviselő a legmagasabb sávban áll látható tisztség nélkül, tehát a kauzális fél törölve, csak a tény maradt: az adatlap bontást nem közöl. A vagyonnyilatkozatokból összvagyont becsülni vagy a javadalmazással szembeállítani a lap nem fog: a nyilatkozat a tételek többségéhez nem ír értéket, az árazás modell lenne, nem számolás — az elutasítás indoklása ide van írva, hogy döntés maradjon, ne feledés. A hónap az egész Házra egy lapon is kint van — cklNN/javadalmazas/: mindenki egy sorban, frakcióra és névre szűrhetően, tisztség-rovattal, amely tájékoztat és nem magyaráz, tört-hónap jelzéssel ott, ahol a mandátum a hónap közben kezdődött vagy szűnt meg (a legkisebb összeg így magyarázza magát: a mandátum a hónap közepén járt le), és a profil-mondat iskola-választása is lexikai szűrőt kapott — a legutóbbi olyan sor, amelynek intézményneve maga mondja, hogy iskola; tövekre illesztve, mert a magyar többes szám a szóvégi a-t á-ra váltja, és mérve szállítás előtt: 2 521 sor marad, 127 lap javul, 20 esik vissza a teljes kiírásra. A javadalmazás-lap alá odaállt a törvény is: az Ogytv. tisztségi szorzói §-hivatkozással, két független kutató és egy döntnök által az njt.hu szövegéből ellenőrizve — a szorzók kizárólagosak, és a 106. § (2) a kulcs, amiért egy miniszterelnök az alapösszeggel áll itt: a kormánytag a kormányzati illetménye mellett kapja a képviselői tiszteletdíjat. A lap ezután megkereste azt az összeget, amelynek törvényi szorzói a sorokat forintra pontosan kiadják, és its statutory multiples land on 953 of the month's 992 stated amounts to the forint — a szorzó csak pontos egyezésnél jelenik meg, a többi sor kötőjel, mert az adatlap nem mond okot és a lap nem talál ki. **And then the pattern went site-wide as ordered: nine packages.** Eight definition families now live in the builder with one owner each — the speech kinds, the seven roll-call positions, the majority rules and results and voting modes, the chair's announcements, the mandate kinds, the gateway nouns, the iromány-number letters and the bill-record vocabulary — 73 definitions, every family drafted against the code and adversarially verified before a word shipped, and completeness tests per family so a rule majority.py can classify or a mode the indexes carry cannot exist without its sentence. The letters and the bill types are generated from the register's own `main_type`; the rest is typed once and wired everywhere by `def_term`, never retyped. The verification earned its keep twice on the way in: a drafted definition claimed the two-thirds base as "199 mandátum mellett 133 igen", which is one cycle's arithmetic printed on ten cycles' pages, and the sweep for machine language found the site's own earlier prose saying *gombot nyomott* about votes that include the oral név szerinti years — twelve sentences now say *szavazott*, because the record covers voting, not buttons
- [x] **A landing page, and one address per vote for good** — the site root is no longer the current cycle's directory but a page of its own: the chamber as it sits today drawn on the Országház floor plan with **every seat the member who holds it** — all 199 mandate-holders placed where their own record puts them, and with them the **12 nationality spokespersons** (`szoszolok.cgi` — a service I had registered and never called; they are elected by a nationality's list, sit in the back row of sectors 3–4, may speak and sit on committees, but cast no vote, so they are drawn as rings, kept out of every roster count and alignment, and their card says what they do instead). They also have a **career page** each under `szemely/` — the same address shape as an MP's, with committees and speech counts per cycle instead of votes, and a note that a cycle only appears there if the record's dated rows show it (the list itself is present-tense) — and their own kind in the search index (12 entries). The 58 seats still left as outlines are the room's spare places: it was built for 386 members, the House has had 199 since 2014 — hover or focus names them and shows the record their own page prints (leadott / frakciójával / ellene / érdemi felszólalás), a click pins the card, the name opens the page, the legend filters to one faction, and the arrow keys walk the seats; then the ten cycles since 1990 as stacked composition bars (mandates in force on each constituent sitting, read from the records' dated rows — 10 in the strip), the last sitting day with its votes and the freshness sentence, and the doors (Ki a képviselőm?, keresés, a szavak, a jelenlegi ciklus, pályaképek, módszer) as plain forms that work without JavaScript. Every cycle now lives under `ckl<N>/`, **the current one included** — before this, a vote's URL would have changed meaning at the next election, when the root switched to cycle 44; now `ckl43/szavazas/<slug>.html` is what it says it is, and the citations minted on those pages stay true
- [x] **A nap menete** — a vote page used to be an island: a decision with a chamber and a roll call, and no way to tell whether it was one vote or the fortieth of an afternoon that all went the same way. Every vote page now carries the whole sitting day as a strip — one bar per vote in the order they were taken, the margin above the axis where the decision passed and below where it did not, a tick for a quorum check that has no threshold, and the vote you are reading marked. Each bar links to its own page, and its title names the time, the subject and the difference. A day longer than 160 votes is windowed around the vote you are on and the panel says so. The data is the cycle's own index, read day by day, so it costs nothing new
- [x] **Akadálymentességi és teljesítmény-kapu** — axe-core in a real browser over one page of every kind the builder can emit, both viewports, as a test. 160,396 HTML files is not something anyone audits, and nobody needs to: it is 41 templates with the record poured through them, and `tests/test_a11y.py` fails when a `build_*_page` appears that no page kind samples — the quiet way for a gate like this to stop working is for the site to grow past it. No dependency tree: axe-core 4.13 is vendored and SHA-256 pinned the same way DuckDB-WASM is, and node drives the system Chrome over the DevTools protocol using the WebSocket it has had built in since 22, so the whole harness is one 150-line script and no `node_modules`. A DOM shim would have been lighter and would have passed a page whose grey-on-grey nobody can read, because the contrast rule needs real layout. **What it found on its first run, none of it visible to someone who reads the site the way I do:** 34 scrollable regions no keyboard could reach, across twelve page kinds — every wide table scrolls sideways on a narrow screen and a container with `overflow-x:auto` and no `tabindex` can be dragged with a mouse and reached by nothing else; and a whole sitting day's vote navigation invisible, because the strip along the top of a vote page draws every vote as a link inside an `<svg role="img">`, and `role="img"` declares an element a leaf, so a screen reader announces one image and never reaches any of them. **Two of the defects were in the gate**, which is the part worth reporting: it measured pages mid-animation and reported four serious contrast violations per page that came and went with how many pages were in the batch (the boot script fades panels in from opacity 0 and correctly bails out under `prefers-reduced-motion`, which the audit now emulates), and it loaded from `file://`, where the pages' root-absolute asset paths point at the filesystem root — 200-odd phantom missing files that would have hidden a real one. A gate that fails on its own timing teaches people to switch it off. Performance comes from the same session rather than a second tool, because for a site with no framework and no third party a composite score would average the only four numbers that mean anything — bytes, requests, DOM nodes, render-blocking — into one that hides which of them moved; budgets are per kind and loose enough to catch a page that doubles rather than one that grew. Also gated now: `<html lang>`, a non-empty `<title>`, no sideways scroll at 390px, and that the fade-in actually finishes — a boot script that throws leaves every panel at opacity 0, and a blank page passes every rule there is
- [x] **A látogató nem megy sehova máshova** — the site's position has always been that a visit is known to nobody but this project's own log, and nothing checked it. 59 pages carried `<img src="https://www.parlament.hu/…">` for the 22 people with no local portrait — and 21 of those URLs answer 404, so a reader's browser called a third party in order to be told nothing and `onerror` removed the empty image before anyone noticed. `portrait_src` no longer falls back to the record's URL: there is our own copy or there is no picture, which is the honest version of not having one. A Commons file for a non-MP government member stays, licensed and credited on the page. The built site now makes 0 requests off its own origin, and a test reads every page to keep it that way
- [x] **Published** — the site is live on AWS: a private S3 bucket in Frankfurt behind CloudFront with an Origin Access Control, TLS on CloudFront's certificate, `index.html` as the default root object and the bucket's 403-on-missing rewritten to a real 404 page. `scripts/deploy_aws.py` does the whole thing from a named profile — creates the bucket and the distribution if they are absent, uploads only the objects whose size or MD5 differs, sets content types and cache headers per extension, and asks for an invalidation. First push: 132,387 objects, 3.57 GB, 7.2 minutes. Storage runs about ten cents a month and the traffic sits inside CloudFront's perpetual free tier. Directory addresses answer too: a CloudFront Function (`scripts/attach_rewrite.py`, attached once, not part of the upload path) rewrites a trailing-slash URI to its `index.html` and 301s the slashless form to the slash — a rewrite there would break every relative link on the served page, which is why it is a redirect
- [x] **A mark of its own** — a favicon in the site's language: one half-ring of tiers over the Speaker's platform, white on near-black, inverted under a light UI. `FAVICON_SVG` is generated with the stylesheet and checked like it; `scripts/make_icons.py` renders the same geometry to `favicon.ico` (16/32/48/64) and a 180-pixel apple-touch-icon, so the build itself never needs Pillow
- [x] **A fact in the footer** — the boot log's last line is a fact from the corpus instead of a constant: which day the House voted most, the narrowest passage, the member with the most roll calls behind them. `scripts/derive_facts.py` computes them (never typed) into `data/derived/tenyek.json`, each with the page that proves it and the cycles it covers; **rankings are computed only over the months the listing cap never truncated**, so a record is a record and not an artefact of what survived the cut. Each page shows one, picked by a hash of its own address so the build stays reproducible, and a button rotates through the rest from a pool shipped at the site root
- [x] **„Ki a képviselőm?" takes a postcode** — the sharpest thing most people know about where they live. `scripts/pull_iranyitoszam.py` → `reference/valasztas/iranyitoszam.json`: Wikidata's P281 on Hungarian items, **joined to the annex by exact name only** (3,049 codes → 3,167 of the annex's 3,171 settlements; a town's range like 9000–9030 expanded), and Budapest by the rule the codes are built on (1XYZ → XY. kerület, all 23 districts). Four digits search as a postcode, anything else as a name; a three-digit number is answered, not ignored; a code shared by several villages (common post office) shows all of them. The caveat stays on the page: a postcode names a settlement, not a district — where the annex splits a city by streets, the address still decides. Found and fixed on the way: two annex names with a stray semicolon and three rows that were fragments of a law reference, not villages
- [x] **The Speaker's platform names who presides, and the cycle page's head can breathe** — the emelvény is not a seat in the plan: the Speaker and the deputy Speakers keep their floor seats and take the chair in turn, the clerks sit by it in rotation. The records date every office (`<tisztseg>`: elnök, alelnök, jegyző, háznagy, and the government's államtitkár rows too), so the platform is now drawn as the presidium's desk — the Speaker's place marked in the middle, the deputies at the sides in their faction colours, each a second handle for the same member (hover names them, the card says "az Országgyűlés elnöke"), the presidium of the vote's own day on a vote page and today's on the landing; nobody is moved, no seat is invented, and without data it is the bare platform. The records reach back: cycle 42's hero day shows Kövér László in the chair. And the cycle page's head — brand, tagline, a fourteen-link crumb line with a second cycle list, then the lede, all stacked — is now the term as the title ("2026. május 9. óta"), a kicker, the lede, and the cycle's pages grouped at the side under three small labels; the cycle switch lives in the top bar, once
- [x] **One chamber, every cycle** — the current cycle is drawn on the Országház's own floor plan; the earlier ones cannot be (the API gives `<ulohely>` for today only), and until now they were drawn in a different language altogether: bare dots on faint guide arcs. Now every chamber reads the same — each member sits in a seat cell of the same shape, the same glyphs carry the same six positions, the Speaker's platform and its label are there, and the seat inspector behaves identically. What differs is stated under the drawing instead of being implied by the style: "Ugyanaz a terem ugyanúgy olvasva, de a helyek kiosztása a miénk: frakciónként, azon belül szavazat szerint… ez tehát nem a valódi ülésrend." No spare seats are invented for those cycles — a cell exists only where a member sits
- [x] **A miniszteri pad** — a reader noticed the front bench was not full, and it was not: a minister need not hold a mandate, and those who do not are in none of the lists karzat reads. They do speak, though, and a speech payload names its speaker by id — so `scripts/derive_kormany.py` harvests the ids in the cycle's speech texts that are in neither the MP nor the spokesperson list, keeps the ones whose own record seats them on the bench, and takes the office from what the record of the speech prints. 5 of them (the deputy PM among them), each drawn as a faint disc, each with a page under `szemely/` listing their speeches. parlament.hu photographs only the members it lists — its portrait endpoint answers 404 for these five — so `scripts/pull_kormany_photos.py` looks them up on Wikidata and takes the Commons picture where one exists (3 of the 5), with the author and licence from the Commons API, shown in the image's title and on the page; the match counts only when the item is a human, the name agrees, and either P4966 is our own id or P39 is the office the record prints. The two without a free picture say so instead of showing a broken frame. Every portrait on the site, whatever its source, goes through the same black-and-white filter — cards included and a card that says "nem szavaz — a kormány tagja mandátum nélkül". What this cannot find is stated rather than hidden: a government member who has not spoken this cycle stays invisible, so 5 bench seats are still outlines; and a former MP's record that keeps an old seat is dropped rather than drawn (one such claim). Cycle-43 vote pages name them on their seats too — correctly as non-voters
- [x] **Every cycle since 1990** — the backfill of cycles 34–41 is in: 80,270 votes over ten cycles (1990-05-02 → 2026-08-11), 50,195 of them roll calls that name the members — none before 1998, the API's `<nev_szerint>` is empty then, so cycles 34 and 35 have the faction tallies only and their rosters come from the records (416 and 386 people); 1,604 people in all. Cycles up to 41 are built as an **archive**: light vote pages (verdict, tallies, faction bars, motions; no chamber, no per-vote roll-call table or data twins — the roll calls are in each cycle's `adatok/nevsorok.csv.gz` — gzip, 150–190 MB plain for a 1998–2010 cycle — and in the SQLite), MP pages without the full vote table; feeds, exports, cohesion, close votes and the rest as for the two live cycles. The old payloads taught the parser three more things: unescaped `"` and `&` (repaired), a header that names one more vote than its roll call (the votes cast are the base then), and cycle labels printed as "1990-94" / "1994-98" in the records. Rule vs source across the corpus: 15 disagreements in 80,270 — after two evidence-based corrections to the bases (below); before them, 272 in cycle 38 alone
- [x] **Speeches 1998–2022** — the lists of cycles 36–41 synced: 1,643 day lists, 453,818 rows, 183,796 substantive, 444,626 rows resolved to MPs (the API has no speech lists before 1998, nor an ülésnap list — cycles 34 and 35 stay without); the record agrees with the substantive count for 2,058 of 2,082 MP-cycles — after the old lists' own words for a speech joined the rule (`expozé`, `önálló indítvány indokolása`, `sürgősség indoklása`, `kivételes eljárás indoklása`: none of them occurs in cycles 42–43; before them the record disagreed for two MP-cycles in five); the rest are off by one or two. 540 of the 1,643 day lists print the day one day early — the same shift as the old ülésnap lists — while every row's own `<felszkezdete>` carries the right day, so the rows win and the header is kept as `date_listed`. The unresolved rows are ministers without a mandate, the ombudsmen, the Court's and the Audit Office's presidents, Nelson Mandela. An archive cycle gets no page per speech without the record's text (tens of thousands of near-empty pages per cycle otherwise): the rows live on the day pages with an anchor each, and the MP panels, the weekly digests, `felszolalasok.csv` and the database are filled in. The texts of these cycles are not fetched: 183,796 calls at the polite pace, about 31 hours — a decision for later
- [x] **Mennyit beszéltek — and the trap under it** — every speech row has carried its recorded length all along and nothing on the site had ever added two of them together, which is why nothing had met what happens when you do. A speech held in a joint debate is listed again under every motion the debate covered, with the same length, so summing the rows as they come overstates a cycle by 1.29× (cycle 43) to **6.68× (cycle 37: 16,559 hours against 2,480, which is 58 hours of talking per sitting day)** — and unevenly, because joint debate is not distributed evenly between the sides. `speaking_time()` counts each speech once, and the cycle's numbers page now shows the floor faction by faction beside its share of the seats: in cycle 43 the largest group holds 70% of the seats and 52% of the microphone, the smallest group in the table 3% of the seats and 12% of the microphone. Members' pages carry their own time. Four tests hold the rule — including one that fails if a future capture stops marking the copies at all, because that is the failure that would double every total in silence
- [x] **Who is this, before the numbers** — a reader landing on a member's page met a table of participation rates before they knew who they were looking at. The page now opens with a paragraph the record writes itself: faction and constituency, how many cycles and since when, the offices held (the ceremonial one-day posts filtered out by length, not by anyone's opinion of importance), the latest unbroken run of a local-government post, current committees, the most recent degree. Nothing is inferred — a clause whose field is empty is absent rather than guessed — and no value out of the record is ever inflected, because a generated Hungarian suffix on "Vasvár Város Önkormányzata" is the one thing in such a line that could be wrong. It covers all 1,602 people. The obvious alternative was to summarise the record's own biography PDF with a language model, and it was measured before it was rejected: those PDFs exist for 184 people, carry a private mobile number and a personal e-mail address in the header, and would have put the only sentence on the site that no source said in the place where an error is least detectable
- [x] **Miről szól** — every törvényjavaslat of cycle 43 has a plain-language account of what it does on its bill page, right under the record, and a one-line excerpt on each of its vote pages that says it is about the bill as a whole. It is the one place on the site where a language model writes prose, so it is fenced the way the biography PDFs above were not: `scripts/summarize_bills.py` runs Claude through the local `claude -p` (the owner's subscription, no key stored) on the submitted PDF only, and nothing it says reaches a page until three checks pass. The submitter's one quoted sentence must stand in the reasoning word for word — Python checks it, and checks it is from the reasoning and not the preamble that often repeats it. Every page number is looked up, never taken from the model: the bill's own § headings are the longest run of numbers that only ever grows in reading order, so a quoted "69. §" of the amended law that wraps to the start of a line breaks the run and is left out; an annex and a treaty article inside it are found the same way, and a § whose heading the PDF's text layer lost ("S. §", or nothing) is placed only when both neighbours share a page — otherwise the link opens the PDF at its start rather than at a guess. Then a second, separate pass reads the text and the summary and lists any claim the text does not carry, any change that cites the reasoning instead of the bill, and any word that judges rather than reports; up to two rewrites, and a summary that still fails stays in the file and off the site. What I got wrong first: I let the model give the pages and the checker judge them, and the two argued for three rounds over whether a § "is on" the page where it starts or the page where the claim stands — 29 bills held for nothing but that, and the published ones carried the model's pages, a few pointing into the reasoning. Lookup ended the argument and moved pages on 32 of the 90 published summaries. The budget, its 2026 amendment and the EU–Mexico agreement (1,046 pages) are too long to read whole; they are read without their annexes, pages kept in place, and the panel says which pages were left out. The panel always says what the text is: the submitted one, and, when the House adopted a summarising amendment, that the promulgated law can differ from it.
- [x] **A sitemap that is a recommendation, not an inventory** — `sitemap.xml` and a `Sitemap:` line in robots.txt, listing the doors and one career page per human the record has ever named. Not the vote pages: at the two-second crawl delay this site asks for, naming all of them would be a request to spend four days fetching what one Parquet file hands over in a single call, which is the argument robots.txt already makes — everything else is reachable by following links, which is what a crawler is for. The career pages are in it because a name is what somebody types into a search engine and `szemely/<azon>.html` is the durable answer: an MP's per-cycle page moves to a new address at every election and that one does not. It was written beside robots.txt at first, which is before the cross-cycle pages and the careers exist, so a build against an empty `site/` produced a sitemap of the ten cycles and nothing else, while a build over an existing tree found the previous run's `szemely/` on disk and looked correct. The failure is invisible in exactly the case anyone would test in. It is written last now, and the test counts the career pages in it against the ones on disk rather than checking that the word appears
- [x] **A stale stylesheet, and the three things it broke** — a reader reported that the day strip was black rectangles on a black ground and the career timeline was black text in a black box. Both drawings were correct; the stylesheet in front of them was a day old. `karzat.css` and `karzat.js` are versionless names that were being cached for a day, so new HTML met old CSS, and without the rules an SVG falls back to what SVG defaults to: fill black, size intrinsic. They now expire with the HTML they belong to — small files, and CloudFront answers the revalidation. The lesson generalises past this bug: a page and the stylesheet that draws it should not have different lifetimes
- [x] **The terminal keeps one line** — the footer printed four lines of true numbers on every page: the corpus, this page's cycle, the rule-versus-record check, the sync stamp. All four already live where they belong — the totals on the landing page, the freshness sentence above the fold, the disagreements on the method page — so the terminal keeps only the line that is different on every page and worth stopping for: a fact from the corpus, with the page that proves it
- [x] **The life path, in HTML** — the career timeline was an SVG scaled to the panel, which scaled its type with it: lane names arrived at whatever size the viewport decided, and the only way to learn what a bar meant was to hover it, which a phone cannot do. It is HTML now — the page's own type, the lane names as text, and every span carrying its name beside it. Two things that were unreadable are fixed with it: a post held term after term (six mayoral terms at one town) merges into the one span it describes instead of six labels fighting for the same pixels, and spans that genuinely overlap (a committee office during a ministry) stack on their own rows rather than on top of each other
- [x] **The pictures are ours, and they are small** — the pages had always linked a portrait where it lives rather than copying it, which is the polite thing to do and also the slow one: a 40 kB colour JPEG per face, fetched from another host, then turned grey by the browser on every paint. `scripts.pull_portraits` walks the 1,617 pictures the rosters name and caches the 1,596 that answer (22 return 404 and simply have no picture anywhere), and `scripts.make_portraits` renders each to a 192×256 grey WebP — twice the largest size any page draws it at, the tone baked in — averaging about 4 kB: 57.1 MB of colour JPEG becomes 6.3 MB. The build reads a committed manifest rather than the output directory, so the markup cannot drift from what was rendered; a person the manifest does not know keeps their original URL. CloudFront serves them for a month rather than a day. This is redistribution rather than a hotlink. parlament.hu does publish terms of use (`/web/guest/felhasznalasi-feltetelek`, read 29 December 2026; an earlier note here said it did not): photos are credited „parlament.hu” and are not to be archived, passed on or altered in meaning. Serving these reduced copies is the owner's decision, made with those terms in view; each hero portrait now carries the credit as a visible caption, and the terms page tells reusers to take the originals from parlament.hu
- [x] **The Speaker's platform in the room's own scale** — the dais drew its office-holders with a smaller token than the floor's seats, so the same person had two sizes depending on where you looked at them. Now a chair on the platform is a floor seat's own glyph, and the platform is sized from that: the deputies' arc keeps a third of a seat between neighbours, the dais is wide and tall enough to hold the arc inside its edge with a margin, and the Speaker's marked place sits forward of the arc, just larger than the mark itself
- [x] **The 400-row cap, and 17,285 votes that were never there** — mining the corpus for footer facts turned up 54 months holding exactly 400 votes, which is not how a parliament sits. `szavazasok.cgi` returns at most 400 rows per response and keeps the **latest**; its parameters take dates and not times, so a truncated month cannot be paged, offset or narrowed by hour. Re-listing those months day by day (1,644 calls, 47 minutes) recovered **17,285 votes**, and fetching each one's roll call took 17,285 more calls and four hours with nothing failing. The corpus is now **79,829 votes, 49,771 of them naming the members, 17,444,402 roll-call positions** and 0 unresolved names — cycle 34 alone went from 13,746 to 21,674 votes. The merge that folds the day-level listings back into the monthly ones keys on the vote's own timestamp, because the two overlap heavily; concatenating them counted 22,254 votes twice, which is how the first draft of this paragraph came to claim 102,083. Two invariant tests now hold the line: a vote is listed once per cycle, and the roll-call store may not name a vote the index does not list. What is still short is written down rather than smoothed over: **26 sitting days** had more than 400 votes in a single day, and for those the service has no route back — `reference/parlament/listakorlat.json` records the cap, the months it touched, what came back and what did not
- [x] **Ameddig a jegyzőkönyv elér** — a page whose subject is the data's own edge. Month by month since 1990, the height of a column is that month's votes and the bright part is how many the House recorded by name; two lanes under the axis mark the 26 permanently short days and the months containing a secret ballot. It states two things plainly that no chart of ours had: **before 1998 there is no roll call at all** — cycles 34 and 35 hold 29,818 votes and one name-level list between them, because `<nev_szerint>` is empty in those payloads, not because the fetch was lazy — and the 268 secret ballots have nothing to download by definition. The counts are the same derived indexes every cycle page is built from, so the page cannot drift from the site around it
- [x] **A Ház arcéle** — the first page that reads across the ten cycles rather than inside one, and it is deliberately asymmetric. Mandates are recorded completely since 1990, so **how many members are serving a first term** is a real series and is drawn as one: 100% in 1990, down to 15% in the 199-seat House of 2014, and **79% in 2026** — the largest turnover since the first free election. Degrees, languages and local-government service are *not* drawn that way, because they come from each person's record as it stands today: 273 of cycle 34's 416 members carry a schooling row against 383 of 386 in cycle 35, so a column chart of it would show the archive being tidied, not the Parliament changing. Those three appear once, over all 1,602 people, with a table of exactly how completely each cycle is filled in printed beside them
- [x] **Five sections of the MP record the site had never read** — the reply to `kepviselo.cgi` carries seventeen blocks and the parser was using eleven. No new call was needed: the 1,636 cached records already held **2,561 schooling rows, 2,033 languages, 9,303 asset declarations, 1,094 local-government seats** and a month of remuneration for the 205 people currently entitled to one. Each career page now draws **az életút** — the cycles sat, the offices the record dates, the local seats held before or between, and the years the degrees carry, all on one time axis, with a span the record leaves open running to the newest vote on the site rather than to the clock — and beneath it the declarations as one square per document linking the published PDF (hollow where the record says one was due and gives no link), the one month of remuneration labelled as the snapshot it is, and the degrees and languages as the record states them. `<ulohely>` and `<email>` are present in every record and empty in every record; the parser leaves them alone and the seat keeps coming from the seating plan
- [x] **A törvény útja** — `iromany.cgi` had been called exactly once, as a probe. `karzat sync-bills` now caches the current cycle's whole list and every record (1,518 motions, 1,516 records, ~5 minutes), and a motion's page draws its road: submitted, every vote the record dates as a tick that links to that vote's page, promulgated as a square with the law reference, a hair on the axis for every day the log touches, the committees assigned to it, and the complete event log — 5,311 events across the cycle, 35 promulgated laws — printed whole rather than filtered through my guess at what counts as a milestone. Current cycle only, and that is the service's limit, not a choice: `iromanyok.cgi` takes no cycle parameter (`p_ckl` was probed and changes nothing) and `p_izon` is a sequence that restarts each cycle, while the vote payloads carry the irományszám and never the izon — so the 14,056 motions the older cycles' votes point at cannot be addressed at all, and the page says so instead of implying the archive is thin
- [x] **Loose ends** — portraits: every MP page, the seat inspector, the MP index, the finder and the career pages show the parlament.hu photo (the record's `fenykep`, 195×260), loaded from there and not copied, in a black-and-white treatment (`filter: grayscale(1) contrast(1.12) brightness(.92)`), attributed on the image (later: served as our own reduced copies, and captioned visibly — see above for parlament.hu's terms and the owner's decision). `bizottsagok.cgi` exists as the manual's broken cell suggested: `karzat sync-committees` (35 calls, always fresh) caches the 28 committees' records — type, chair, vice-chairs, members by id, and the next sitting's invitation date and URL when one is out; `bizottsag/` per cycle (the API's present-tense records for the current cycle, the MP records' membership histories for every cycle, subcommittees under their parent), a `feed/bizottsagok.xml` channel of announced sittings. "Ki a képviselőm?" takes a town: `reference/valasztas/oevk_telepules.json` is the electoral-district law's annex (2011. évi CCIII. tv., 2. melléklet, the text in force from 2024-12-31, njt.hu) parsed into 106 OEVK and 3,171 settlement/district names; the 23 cities and districts the annex splits by streets list every candidate and say the address decides. And the legal citations in `karzat/majority.py` were read against the consolidated Alaptörvény and House Rules on njt.hu — every VERIFY flag is gone except the API's 4/5-of-all label from 2014, for which neither text gives a basis
- [x] **Értesítések** — Atom feeds written by the builder, so a scheduled rebuild is the alert channel (`karzat/feeds.py`; `feed/` per cycle): every roll call with a dissent (`kulonvelemeny.xml`, one entry per vote listing who voted against their faction's plurality), the same per faction (`frakcio-<slug>.xml`) and per MP (`kepviselo/<azon>.xml`), and every vote (`szavazasok.xml`); a page explains them and lists them, `adatok/kulonvelemenyek.csv` is the complete record, the index and MP pages announce their feeds for autodiscovery. Independents are not a faction and are not in the channels (the CSV keeps their rows). Each channel carries the newest 100 entries but never less than the last five sitting days (a marathon day has 160+ votes). Deterministic: ids are URNs from cycle, vote time and channel, `updated` is the sync stamp, never the clock; links are absolute when `KARZAT_SITE_URL` is set for the published build and relative to the feed file otherwise. Cycle 43: 222 roll calls with a dissent, 773 dissents in all; the same numbers the MP pages and the cohesion page print, tested to agree
- [x] **Cohesion and close votes** — `karzat/analytics.py`: Rice and Hix–Noury–Roland agreement indices per faction per vote and per cycle, the faction × faction plurality-agreement matrix, MP × MP agreement within a faction (≥ 20 shared votes), all with the formulas printed on `kohezio/`; and `szoros/`, the decisions ranked by margin to their threshold, the yes-majorities a qualified threshold sank, and — a labelled counterfactual — the outcomes that would flip if every non-caster had voted with their faction's plurality; every vote page shows each faction's AI beside its bar; CSVs for all of it
- [x] **Cycle 42 pages** — the same builder, one level down (`site/ckl42/`): its own index, 2,599 vote pages and 214 MP pages, a cycle switch in the top bar and cross-links between an MP's two pages; inputs `votes_index_ckl42.json.gz` + `votes_positions_ckl42.json.gz` (deterministic gzip, 424 KB together) + `mps_ckl42.json`; the missing `kepviselo.cgi` records fetched (171 of the 214 people are not in the cycle-43 roster); factions attributed by each person's last roll call (10 switchers)
- [x] `sync-mps`: all 199 MP records; the **real seating plan** reconstructed from `<ulohely>` (`karzat/seating.py`, `scripts/derive_seating.py` → `data/derived/seating.json`) and drawn on the page — 195 of the hero vote's 199 placed, the 4 MPs whose mandates have since ended kept visible without a seat
- [x] **SQLite loader** (`karzat/load.py`, `python3 -m karzat load` / `stats`): schema v3 (v2 at the time) built from scratch from the cache — twelve seconds for two cycles then, twelve minutes for ten now — 79,829 votes, 17,444,402 roll-call positions with 0 unresolved names, 3,580 faction-history rows, 3,278 mandates across cycles, 539 bills — plus a per-vote faction-plurality table and views (`v_vote`, `v_mp_alignment`) so discipline and absence are plain SQL
- [x] **Per-vote pages**: `site/szavazas/<slug>.html` for all 259 votes — the reconstructed chamber for that vote, the verdict card, faction bars, and a sortable, filterable roll call with every MP's seat; prev/next; the directory links to them. Generated from the committed `data/derived/votes_positions.json` (git-ignored output, 0.6 s for all 259)
- [x] **MP pages**: `site/kepviselo/<p_azon>.html` for all 201 people in the roll calls plus an index — mandate, seat highlighted on the chamber, faction history and mandates back to 1990, motion counts, this cycle's participation and with/against-own-faction record with definitions on the page, the votes cast against the faction plurality, and every vote linked. Portraits shown (since **The pictures are ours** above, served from our own origin; before that, linked). Names on vote pages link here
- [x] **Cycle 42 backfilled** (2022-05-02 → 2026-05-08): 2,599 votes over 192 sitting days listed and every roll call fetched (2,445 calls at the polite pace, about 26 a minute, in one afternoon); a second Wikidata snapshot for the names; the list-level summary in `data/derived/first_light_ckl42.json`, the comparison below; both cycles in the database. What the backfill taught the vocabulary: a **seventh** roll-call state, `Ig.távol` (excused absence — 1,223 entries in 288 of cycle 42's roll calls, none in cycle 43's first 259), and how the faction rows aggregate the seven into five columns (`igtav_db` = Ig.távol + Előre bejelentett hiányzó, `nemszav_db` = Nem szav. + Jelen, nem szav.) — schema v2, one real fixture, one test

## Run it

Python 3.11 or newer (`zoneinfo`, `str | None`), `requests`; on Windows also `tzdata` (see `requirements.txt`).

```bash
python3 -m unittest discover -s tests -t .      # offline; 587 tests
python3 -m scripts.run_tests                     # the same tests across the cores, as the nightly runs them
python3 -m scripts.check_readme                  # every registered number in this file, recomputed (--sync rewrites)
python3 -m karzat dry-run                        # request URLs, no network
cp .env.example .env                             # then paste the token
python3 -m karzat probe                          # one call: encoding, root tag, counts, first record
python3 -m karzat sync-votes --from 2026-05-01   # month-windowed lists + one call per vote, cached
python3 -m karzat sync-mps [--refresh]           # MP list + one call per MP, then the nationality spokespersons and their records, cached (--refresh: re-fetch, the records' per-cycle counts grow)
python3 -m karzat sync-speeches --ckl 43         # one call per sitting day: the day's speech list, cached (the newest day re-fetched)
python3 -m karzat sync-speech-texts --ckl 43     # one call per substantive speech: the record's text, cached (--pace 1.5 beside another sync)
python3 -m karzat sync-committees                # the committee list and every record (~35 calls, always fresh: they carry the next sitting)
python3 -m karzat freshness --fetch              # one ulesnap call; writes data/freshness.json + the sentence
python3 -m karzat inspect data/raw/szavazas/2026-09-15T09-37-07.xml   # cached XML → JSON
python3 -m karzat fingerprint tests/fixtures/*.xml   # digest table for tests/test_golden.py
python3 -m scripts.pull_wikidata                 # re-pull the Wikidata member snapshot (deliberately)
KARZAT_SITE_URL=https://<host>/<path> python3 -m scripts.build_site   # the published build: absolute citation and feed links
python3 -m scripts.derive_first_light            # cache → data/derived/{first_light,votes_index,hero_vote}.json
python3 -m karzat load --since 2026-05-01        # cache → data/karzat.sqlite (rebuilt from scratch, git-ignored)
python3 -m karzat stats --json                   # counts + sanity queries; writes data/derived/db_summary.json
python3 -m scripts.derive_seating                # kepviselo records → data/derived/seating.json (the chamber)
python3 -m scripts.derive_mps                    # MP records + list + Wikidata → data/derived/mps.json
python3 -m scripts.derive_szoszolok              # the nationality spokespersons → data/derived/szoszolok.json (seat, nationality, committees)
python3 -m scripts.derive_kormany                # the ministerial bench's non-MP members → data/derived/kormany.json
python3 -m scripts.pull_kormany_photos           # Wikidata/Commons photographs for them (parlament.hu has none) → reference/wikidata/kormany_photos.json
python3 -m scripts.pull_iranyitoszam             # postcode → settlement (Wikidata P281 + the Budapest rule) → reference/valasztas/iranyitoszam.json
python3 -m scripts.build_site                    # data/derived + config → the landing page + one tree per cycle under site/ckl<N>/ (--check verifies the landing and the assets)
python3 -m http.server 4174 --directory site     # then open http://localhost:4174/
```

Everything the client fetches is cached as raw XML under `data/raw/<service>/` with
readable names (`szavazas/2026-09-15T09-37-07.xml`, `kepviselo/mp_z004.xml`), so
re-runs cost nothing and the request log on the other side stays short. `data/raw/`
is git-ignored. Live requests are paced at ≥ 0.6 s.

## Data sources

| Source | Role | Status |
|---|---|---|
| parlament.hu Web API (`web-api-pub/*.cgi`) | Everything: MPs, votes, bills, committees, sittings, speeches | Token received 2026-08-18; UTF-8 XML; shapes in `karzat/normalise.py`; requests logged, personal, non-transferable; republishing is an intended use per the manual |
| Wikidata (CC0) + Commons | Identity spine: QIDs, P4966 = `p_azon`, P4100 group, constituency, portraits with per-file licences | Snapshot pulled 2026-08-18 into `reference/wikidata/`; re-pull deliberately |
| parlament.hu ülésrend (seating map) | Coordinates for real seats, if `<ulohely>` maps onto a public plan | Found: the site's own felicitas query returns the 274 seat polygons; saved as `reference/parlament/patko_seats.json`, drawn by `karzat/seating.py` |
| Magyar Közlöny (magyarkozlony.hu, single PDF per issue, RSS at `/feed`) | Decrees only | Not needed for laws: `iromany.cgi` carries kihirdetés száma / MK száma / dátum |
| njt.hu (Nemzeti Jogszabálytár) | Better structured than the gazette for "what the law says" | Phase 2 candidate |
| valasztas.hu | Constituency results per MP (margin, egyéni vs. lista) | Nice-to-have enrichment |

## The model (draft)

`schema.sql` is the target; every VERIFY comment is a claim about the XML I have not
been able to check. The decisions in it that a reader might expect to have gone the
other way, and why:

| Decision | Why |
|---|---|
| one chamber, no `chamber` column | the Országgyűlés is unicameral |
| `ckl` (43) and `session_label` (tavaszi/őszi) rather than a congress number | parlament.hu numbers terms from 34 (1990); 43 = 2026– |
| a vote is keyed by `vote.ts` (idopont) and a slug, not a roll number | the API identifies a vote by timestamp and nothing else |
| seven positions, not three | abstention is a political act here and gets its own glyph; presence is recorded separately from voting; there are two kinds of excused absence |
| `faction_id` plus an `mp_faction` history | there are several factions and members move between them across cycles |
| `majority_rule` and `needed` on every vote | the rule differs from vote to vote and the source states it — this is the whole analytical point |
| `mp_mandate.kind` egyéni/lista with a constituency | a mixed electoral system |
| `bill.submitters` with `submitter_kind` kormány/képviselő | government against individual-member bills is the transparency angle |
| the directory paginates rather than capping | a sitting day can hold hundreds of votes |
| portraits from parlament.hu, as reduced black-and-white copies, the source written under each hero portrait | parlament.hu's terms (photos credited, not archived or passed on) were read on 29 December 2026; serving the copies is the owner's decision |

## Majority rules — the analytical core

`karzat/majority.py` gives every vote an explicit rule, base, threshold and margin. The
arithmetic is fixed ("több mint a fele" → ⌊N/2⌋+1; "kétharmada" → ⌈2N/3⌉; "négyötöde" →
⌈4N/5⌉); the legal citations were read against the consolidated texts on njt.hu on 19 August
2026 — Magyarország Alaptörvénye and the House Rules (10/2014. (II. 24.) OGY határozat, HHSZ) — and
name the paragraph read; one rule the API's vocabulary carries ("az összes képviselő 4/5-ével",
seen in 2014) has no basis I could find in either text and stays flagged.

| Rule | Base | Needed (N=199 / present 176) | Applies to (citation) |
|---|---|---|---|
| `egyszeru` | present | 100 / 89 | default — Alaptörvény 5. cikk (6); quorum 5. cikk (5) |
| `abszolut` | all MPs | 100 | miniszterelnök választás 16. cikk (4); bizalmatlansági / bizalmi szavazás 21. cikk (2)–(3); kivételes eljárás elrendelése HHSZ 62. § (1) |
| `ketharmad_jelenlevo` | present | 133 / 118 | sarkalatos törvény T) cikk (4); házszabályi rendelkezések 5. cikk (7); sürgős tárgyalás HHSZ 60. § (7) |
| `ketharmad_osszes` | all MPs | 133 | Alaptörvény módosítás S) cikk (2); alkotmánybírák 24. cikk (8); Kúria elnöke 26. cikk (3), legfőbb ügyész 29. cikk (4), alapvető jogok biztosa 30. cikk (3), ÁSZ elnöke 43. cikk (2); KE 1. forduló 11. cikk (3); zárt ülés 5. cikk (1) |
| `negyotod_jelenlevo` | present | 160 / 141 | Házszabálytól eltérés HHSZ 65. § (1) |
| `negyotod_osszes` | all MPs | 160 | the API's own label, 2014; no basis found (VERIFY) |
| `relativ` | candidates | — | KE 2. forduló 11. cikk (4): the most valid votes; not decidable from a yes/no tally |

Two modelling choices, both deliberate and both flagged in every verdict: **abstainers are
present** (tartózkodás counts against a motion under every present-based rule), and when the
source does not state the number present the module falls back to yes+no+abstain and says so
(`present_assumed`). What "present" is, the record decided once eight cycles were in: the base
of the present-based majorities is the **votes cast** — igen + nem + tartózkodott, the API's own
"Összes szavazat" — and MPs registered "Jelen, nem szav." are not in it. Counting them in
contradicts the House's own Elfogadva/Elutasítva 272 times in cycle 38 (2006–2010), 15 times in
39, 4 in 40, 2 in 41; counting only the votes cast, never (25,000 present-based decisions across
cycles 38–43, one plain secret ballot in 2017 aside). Likewise the base of the all-MP rules is
the mandates in force on the day, not a constant: a two-thirds-of-all secret ballot on
2014-12-01 passed with 132 yes, two-thirds of the 197 mandates then held (`normalise.SeatsInForce`,
from the records' election rows; falls back to 386 / 199). Which rule applies is decided by, in order: an explicit statement in the
payload (vocabulary table to be filled from real XML), keyword evidence in the vote subject or
bill title (each hit reported with the matched text), and only then the *default* of simple
majority — recorded as such, so the site can never quietly show a default as a fact.

Per Wikidata on 2026-08-18, the 199 members of cycle 43 sit in four groups — TISZA 141,
Fidesz 44, KDNP 8, Mi Hazánk 6 — which, if the API confirms it, puts one group above the
133-seat line on its own. That is why this module comes before any pixel of UI.

## The first page

`site/index.html` plus two generated files under `site/assets/` (`karzat.css`,
`karzat.js`; no CDN, no fonts fetched, one external link type: parlament.hu bill pages),
Hungarian-first. The look is a console, deliberately: a near-black ground with a faint
24 px dot grid, zinc-bordered panels with 16 px corner brackets, tiny upper-case
monospace labels, big light-weight numbers, a 48 px top bar (brand square, breadcrumb,
cycle, and the sync time — never a "live" pulse, because nothing here is live), and a
footer that is a terminal: five lines that describe the corpus first and the page's cycle
second — how many cycles and votes and roll calls and people the site holds, then this
cycle's numbers, the one verification worth saying (the computed result agrees with the
record on every vote, or the count that disagrees), that the seat plan exists only for the
current cycle, and the sync time — followed by a two-paragraph colophon in plain words
("Honnan" / "Mit nem"). The lines are computed at build time from every cycle's inputs, so
they grow as cycles are loaded and never say more than is loaded; an earlier version listed
API endpoints and called itself a boot log, which read as a machine talking about itself.
The boot choreography — panels settling in, mono labels scrambling into place, numbers
counting up to exactly what is printed, the log typing itself — is vanilla JS on
`data-kz-*` attributes; the whole sequence is skipped under `prefers-reduced-motion` and
in a hidden tab, and without JS the pages are complete, the vote directory included (its
259 rows are rendered at build time; the script only filters). Dark only, like the
original, with the label greys lifted above the reference's zinc-500 so 9–11 px text
clears 4.5:1 on the black. The freshness sentence prints the sync as a Budapest
timestamp, not "15 perce": a static page is read later than it is built. Top: the freshness contract's
sentence. Hero: T/51, the 16th
amendment of the Alaptörvény, 15 June 2026 — 199 seats drawn by faction and by the
recorded positions (six occur in cycle 43; the seventh, excused absence, is drawn only where
it occurs), with the verdict card: mode as the API states it, rule, base 199,
needed 133, 135 igen, margin +2, and "számítás egyezik" because the computed verdict
agrees with the recorded result. Then the headline counts, the mode table, T/71's four
days, and the directory: all 259 votes, newest first, each with its rule, threshold /
base, tally, margin and result, filterable by rule and result and searchable by subject.
The seats are the chamber's own: every MP at their sector / row / seat from the API,
seen from the Speaker's platform, opposition left and government right, ministers on the
front bench, the empty seats faint; what is estimated (uniform seat width, row spacing,
the direction of seat numbers) the footer says, in one line. Every vote in the directory has its own page of the same
shape — chamber, verdict, faction bars — plus the full roll call as a table you can sort
and filter by faction and position, each MP with their seat, and links to the previous
and next vote. Secret ballots say plainly that there is no roll call; the quorum check
says it is not a decision. Every MP has a page too: mandate and seat (highlighted on the
chamber), faction history and mandates as far back as the API records them, motion counts
per cycle, and this cycle's voting record — participation, and whether each cast vote
matched the plurality of the MP's own faction — the definition in one line next to the
numbers, the votes cast against the faction listed, and every vote linked. These are
counts, not verdicts, and the pages say so — briefly: after a pass that cut every API
field name, formula and method caveat out of the panels (they live in the footer's two short
paragraphs and here), the pages carry labels and numbers, and little else. The MP record's `<inditvanyok>` block is
counts per cycle only — önálló / nem önálló — so the pages also list *what* the MP
submitted this cycle: `iromanyok.cgi` names submitters as "Név (Frakció)" and the same
resolver turns those into people; 2,017 submissions across the current cycle's 539
irományok, and for every one of the 203 people the list count equals the record's
"önálló" count (a test keeps it so). Amendments ("nem önálló") are not in that list, and
neither is any earlier cycle — the closed-cycle panel says so in one line. Finding this exposed a parser bug:
`parse_iromanyok` kept one `<benyujto>` and dropped all of them when a bill had several.

Built by `scripts/build_site.py` from committed inputs only, with no clock read, so a
clean checkout reproduces the index byte for byte (`--check`, `tests/test_site.py`) and
regenerates the 259 vote pages from `data/derived/votes_positions.json` — a compact store
of every roll call (p_azon, faction, position) that is committed so the pages never
depend on the raw cache.

**Cycle 42 has the same pages one level down**, under `site/ckl42/`: its own index (all
2,599 votes in the directory, the 15th Alaptörvény amendment's final vote — 140–21–0,
needed 133 — as the hero), 2,599 vote pages and 214 MP pages, built by the same functions
with a `cycle` argument; the top bar switches cycles and an MP who sat in both has each
page linking to the other. Two things a closed cycle cannot have, and the pages say so:
the API publishes seats present-tense only (of 173 former MPs' records exactly one still
carries a seat — a leftover, not history), so cycle-42 chamber views are the by-faction
fallback layout, not an ülésrend, and there is no seat column; and instead of the freshness
sentence the index says the cycle is closed (2022-05-02 – 2026-05-08) and prints the sync
stamp. The roster is everyone in the cycle's roll calls — 214 people with the replacements,
each under the faction printed at their last roll call, which is how the LMP group's
dissolution and the Jobbik departures show up (10 people end the cycle in a different group
than they began it). Inputs: `votes_index_ckl42.json.gz` and `votes_positions_ckl42.json.gz`
(gzip with mtime zeroed, so a re-derive from the same cache is byte-identical; 424 KB
together instead of 16 MB), `mps_ckl42.json` (171 of the 214 are not in the cycle-43 roster and needed their own
`kepviselo.cgi` record — six had come in for the name resolver, the rest in one afternoon at
the polite pace), and `factions_ckl42` in
`config/factions.yml` with the eleven groups the roll calls print. The generated tree is
big — over a gigabyte of HTML, JSON and CSV, because every roll call is a page with two data twins and every MP page
lists every vote — and git-ignored like the cycle-43 pages.

## The database

`schema.sql` is the contract and `karzat/load.py` the only writer. `python3 -m karzat load
--since 1990-01-01` rebuilds `data/karzat.sqlite` from the raw cache — all ten cycles, about
twelve minutes and 3.5 GB (two cycles took twelve seconds) — atomically, and runs a
foreign-key check at the end; nothing is ever edited in place. Loaded today: 1,636 MPs (217 with a seat in their record — the 199
sitting, and one former MP whose record still carries a leftover seat — 1,602 with a Wikidata
QID, plus 1,437 rows for former MPs — every cached `kepviselo.cgi` record loads, and the
cache now holds everyone since 1990 for the name resolver), 3,580 faction-history rows and
3,278 mandates back to 1990, 1,858 sitting days,
79,829 votes of which 49,771 carry a roll call — 17,444,402 positions, 0 unresolved names — 50,335
motions, 539 bills, and 299,811 rows of `vote_faction_majority` (each faction's plurality
position per vote). The zero is earned, not assumed, twice over. First, six former MPs
resolved to nobody until their own `kepviselo.cgi` records were fetched, because the roll
call prints the API's spelling ("Z. Kárpát Dániel", "Czunyiné Dr. Bertalan Judit", "Szabó
Timea") where Wikidata's label differs — so every cached record feeds the resolver, and the
API's spelling wins. Second, and worse, a zero can hide a wrong person: cycle 42's "Dr. Kiss
János (Fidesz)" resolved for a while to the 2026 TISZA MP Kiss János, because a bare-name
fallback against today's list ran before anything else. The resolver now goes exact label →
the API's own record spelling → bare name, and any candidate must not contradict the printed
faction in the record's faction history for the vote's cycle; two candidates it cannot tell
apart stay unresolved. A cross-check that every attribution agrees with the person's own
record is now a test, for both cycles. Two
views make the analytics the README promised into queries: `v_vote` (vote + motion + rule)
and `v_mp_alignment` (per MP: cast, abstained, absent, with / against own faction). The
consistency check that matters is in `stats`: 15 votes where the computed threshold and the
recorded result disagree — now across ten cycles and 49,771 roll calls, not 700 (each of the
15 is marked on its page and listed in the cycle's directory; the base corrections that took
cycle 38 from 272 to 2 are in the method note). Numbers here
come from `data/derived/db_summary.json`, written by `python3 -m karzat stats --json`.

## The identity spine

`reference/wikidata/members_ckl43.json` is a dated snapshot of Wikidata's view of the
chamber, pulled by `scripts/pull_wikidata.py` (one SPARQL query, plus Commons lookups for
image licences). It hedges two things the W-API may or may not give me — per-MP ids in the
roll and reusable portraits — and it turned out to carry more than a hedge: **P4966
"Hungarian National Assembly ID" is the W-API's `p_azon`** (its formatter URL ends in
`kepv_adat?p_azon=$1`), so the crosswalk between the two worlds exists before the token does.
On the first pull: 203 statements, 199 current members and 4 ended (two Fidesz seats changed
hands in July and August), 195 of the 199 with a P4966 id — the two without are the
replacements seated on 10 August, whom Wikidata has not caught up with — 106 with a
constituency (P768; exactly the number of single-member districts, so that is the egyéni set)
and 50 with a Commons portrait, under a mix of licences that has to be honoured per file.
Group comes from the P4100 qualifier, not from P102 party membership, which lags. All of it
is to be verified against `kepviselok.cgi`; the numbers in this paragraph are gated by
`scripts/check_readme.py` on the snapshot itself.

## Generated, not typed

Two mechanisms carried over from the sibling repos, both live before any real data exists:

- **Golden fingerprints.** Every payload in `tests/fixtures/` is pinned in
  `tests/test_golden.py` as a digest of *how this code reads it* — canonical JSON of the
  parsed structure, not the bytes. Change the parser and the test says so; regenerate with
  `python3 -m karzat fingerprint tests/fixtures/*.xml` and say why in the commit. An
  unregistered fixture fails too, so nothing is pinned by accident. Today the fixtures are
  synthetic and say so in their names; the first job after the token is to replace them with
  trimmed real payloads.
- **The README gate.** `scripts/check_readme.py` registers fragments of this file verbatim
  with their numbers as format specs, recomputes the numbers from the code (`majority`
  thresholds), the config (Wikidata seat counts and their sum) and test discovery, and fails
  on any drift or on a fragment that has stopped appearing. It runs inside the test suite.
  When derived data exists, the site's census numbers join the same list.

## The freshness contract

A site can pulse "live" while its ingest has been dead for weeks, and nothing on the
page would say so. This one cannot: `karzat/freshness.py` takes the sitting days known from `ulesnap.cgi`, the newest
vote held, and the last successful sync, and produces a status and **a sentence** — the
sentence is what the page shows, in Hungarian and English. Its rules: never say "live" (a
test forbids the word); always name the date of the newest vote; count what is missing in
*sitting days*, not calendar days, so recess is not staleness ("Parliament sat on 22 and 23
July 2026; the votes from those 2 sitting days are not here yet"); always state the sync's
age and say plainly when it has not run on schedule; and when the sitting-day list is
unavailable, say that currency cannot be told rather than imply it. `sync-votes` and
`sync-mps` record `data/sync_state.json` only on success; `freshness` reads it, costs one
`ulesnap` call, and writes `data/freshness.json` for the static build.

## Decisions

- **Votes are keyed by timestamp**, URL slug `YYYY-MM-DDTHH-MM-SS`; no invented roll numbers.
- **Six positions, explicit majority rule, faction history** — the things a three-state, single-threshold model cannot express, fixed in the schema rather than in the UI.
- **Members are joined by `p_azon`, never by name.** The roll call prints names + faction; names are unique in the current list and resolve exactly, honorifics included; former MPs resolve through Wikidata aliases (P4966 = `p_azon`) or stay explicitly unresolved.
- **Raw XML is the source of truth on disk; SQLite is derived** and can be rebuilt. This is the same
  "generated, not typed" discipline as the assay repos.
- **Working assumption for the front end: static site + JSON, built by a scheduled job** (the token held as a secret, never on disk), published as static files. No server, no auth. Whether the visual language goes for an animated terminal or takes a calmer line is still open.
- **No gazette scraping.** Promulgation comes from the API; decrees are out of scope.

## What the first payloads answered (18 August 2026, 15 calls)

1. **Encoding:** UTF-8, declared. No HTML inside fields; submitter links are URL-encoded JSON in an `href` attribute that carries the MP's `p_azon`.
2. **`szavazas.cgi`:** `<tulajdonsagok>` is a list of `<tulajdonsag nev ertek>` pairs and **names the majority rule** in "Szavazási mód" (`Listás`, `Listás a jelenlevők 2/3-ával`, `Listás az összes képviselő 2/3-ával`, `Listás az összes képviselő felével`, `Listás a jelenlevők 4/5-ével`, `Titkos…`, `Jelenlét megállapítás`), the counts, "Összes szavazat" (= igen+nem+tartózkodott on all 259 votes) and "Elfogadás" (`Elfogadva` / `Elutasítva` / `Határozatképes`). `<nev_szerint>` carries **names + faction, not ids**; positions are `Igen`, `Nem`, `Tart.`, `Jelen, nem szav.`, `Nem szav.`, `Előre bejelentett hiányzó`. `<kepvcsop_szerint>` gives per-faction counts including `igtav_db` (announced absence) and a totals row. Secret ballots have neither.
3. **`iromany.cgi`:** carries "Állapot: kihirdetve", "Kihirdetés száma", "MK száma", "Kihirdetés dátuma", "Benyújtva", "Tárgyalási mód" (e.g. `kivételes tárgyalásban`), the submitter, dated free-text events, the votes taken on it, and the committee with the HHSZ paragraph it acted under (`62. § (5) bekezdés` for the exceptional procedure).
4. **`kepviselo.cgi`:** `<ulohely szektor sor szek>`; faction history across cycles with dates; elections with constituency ("Vas 2. OEVK") and mandate dates; motion and speech counts per cycle; pay, asset declarations, education. **All 197 Wikidata P4966 ids resolve; the two missing ids are `006E` (Hortay Olivér) and `006F` (Palóc André).** Names are unique across the 199.
5. **Sizes:** vote list ≈ 120 KB per month, vote detail ≈ 21 KB, MP list 80 KB, MP record 24 KB, bill list 419 KB (507 bills). No throttling seen at 0.6 s pacing.
6. **Factions** are spelled `TISZA`, `Fidesz`, `KDNP`, `Mi Hazánk` — the config ids were right.
7. **Qualified-majority parts are voted separately:** the motion outcome reads "…minősített többséget igénylő része elfogadva" / "…egyszerű többséget igénylő része elfogadva".
8. **Sitting days:** `<ulesnap>` has `datum`, `ulnap`, `nap`, `ulszak` ("2026. tavaszi", "2026. nyári"), `ulesjelleg` (`Rendes` / `Rendkívüli`).

## Still unverified

1. The legal definition of "jelen lévő" for present-based majorities. The normaliser counts igen + nem + tartózkodott + "Jelen, nem szav." and records the basis on every vote; whether the Országgyűlés counts exactly that is a reading of the Házszabály I have not done.
2. The citations in `karzat/majority.py` (Alaptörvény / HHSZ paragraphs) — the API's own rule labels make them unnecessary for classification, but they are still asserted in the docs.
3. `bizottsagok.cgi` (the manual's link is broken; not called yet), and the earliest date `szavazasok.cgi` serves.
4. ~~Whether parlament.hu portraits may be republished~~ — parlament.hu's terms were found and read on 29 December 2026; serving reduced copies is the owner's decision (see the portraits entry).
5. What `szektipus` `p` (21 seats at the outer ends of sectors 1–2 and 5–6, none occupied by an MP) and `s` (one seat) mean in parlament.hu's seat table — the source does not say; the sides of the horseshoe are described as the EP members' and permanent guests' places, which fits, but is not confirmed.

## First light — what the cached payloads say

Numbers here come from `data/derived/first_light.json` (regenerate with
`python3 -m scripts.derive_first_light`) and from the fixtures; the gate checks them.

Between 9 May and 22 August 2026 the Országgyűlés recorded 700 votes over 59 sitting
days: 690 decisions and 10 quorum check, 15 of them secret ballots. With every roll
call in hand (the secret ballots have none), the majority module's verdict agrees with the Országgyűlés's own
Elfogadva/Elutasítva on 700 of 700 — 0 disagreements — which is the first evidence
that the "present" interpretation is at least not contradicted by the record. 503 were plain
"Listás" votes; 146 needed two-thirds of those present, 7 two-thirds of all 199, 13
more than half of all 199, 6 four-fifths of those present — 184 qualified-majority
votes, a quarter of all decisions. 12 votes ordered exceptional procedure
(*kivételes eljárás*), 16 ordered urgent procedure, 6 approved a departure from the
House rules, and 120 accepted an interpellation answer. The chamber holds 199 members:
106 elected in single-member districts and 93 from the national list. T/71 — the
bill reversing Hungary's withdrawal from the International Criminal Court — was
submitted on 25 May, voted through in exceptional procedure in 2 days, and
promulgated as 2026. évi XV. törvény in Magyar Közlöny 60 on 28 May: 3 days from
submission to promulgation.

## Two cycles side by side — counts, not conclusions

The same derive, run over the previous term (`--since 2022-05-02 --until 2026-05-08
--suffix ckl42`), gives cycle 42 as a baseline for cycle 43's first months. Cycle 42:
2,599 votes over 192 sitting days — 13.5 per sitting day — of which 2,583 decisions and 16
quorum checks (10 of them inquorate, "Határozatképtelen"), 20 secret ballots; 556
qualified-majority votes, 22% of decisions; 28 exceptional-procedure orders and 13 urgent
ones in four years; 406 interpellation answers accepted; 5 departures from the House
rules. Cycle 43 so far: 700 votes over 59 sitting days — 11.9 per sitting day — 184
qualified-majority votes, 27% of decisions; 12 exceptional-procedure orders and 16 urgent ones
in the first three months. The mode vocabulary is identical across both cycles (the
four-fifths-of-all form appears only in 2014). What these counts mean — a busier or a more
rushed parliament, a larger or a smaller share of two-thirds legislation — is exactly what
this repository does not yet claim; both cycles' roll calls are in the database, and
cycles 34–41 are downloading, for whoever wants to ask properly.

## What this does not show

The "first light" figures describe three months of one cycle from list payloads and
a handful of details; they are counts, not findings. Nothing here says anything
about how MPs vote, how disciplined factions are, or how fast laws pass in general —
one bill's 3 days is an example of a field, not a statistic. Those claims need the
per-vote roll calls ingested and the majority module run over all of them, and then
this section will say what the numbers cannot support.

## Layout

```
karzat/            api.py (W-API client, cache) · xmlutil.py · cli.py · normalise.py (payload → records) · load.py (cache → SQLite) · majority.py (rules, thresholds, classifier) · seating.py (the chamber: parlament.hu's floor plan, or the estimate) · freshness.py (what the site may say about currency) · export.py (CSV/JSON shapes + data dictionary) · analytics.py (cohesion indices, close votes) · fingerprint.py · wikidata.py
scripts/           check_readme.py — the README gate ("Generated, not typed") · pull_wikidata.py — the identity-spine snapshot · derive_first_light.py, derive_seating.py, derive_mps.py — cache → data/derived · build_site.py — data/derived → site/
site/              index.html — the first page, generated, guarded by --check and tests/test_site.py · assets/karzat.css, karzat.js — the shared look and the boot sequence, generated and checked the same way · per cycle (root = current, ckl<N>/ = earlier): szavazas/ (one page per vote + .json/.csv) · kepviselo/ (one per MP + .json/.csv, index) · iromany/ (one per bill, index) · kohezio/ · szoros/ · szamok/ · felszolalas/ · kepviselom/ · feed/ (Atom channels + their page) · adatok/ (tables + data dictionary) · site-wide: szemely/ (careers) · modszer/ · kereses/ (all generated, git-ignored)
tests/             offline tests: client/XML · normaliser on real payloads · majority arithmetic · freshness sentences · golden fingerprints · README gate; fixtures/ (real W-API captures + one synthetic)
schema.sql         normalised store (SQLite), v3 (speeches and committee memberships; v2 added the seven roll-call states) — built by karzat/load.py into data/karzat.sqlite (git-ignored)
config/factions.yml faction ids/colours/order (verified spellings), the six positions, majority rules with their API labels
reference/         parlament-webapi/ (a pointer to the manual, not a copy) · wikidata/ (member snapshot + README) · valasztas/ (constituency annex, postcodes) · parlament/ (the listing cap)
data/raw/          git-ignored XML cache · data/derived/ committed summaries the README is gated on
```

## Every motion, not only the ones that were voted on

Until this point a motion had a page only if the House had held a recorded vote on it, and for the oversight
instruments that produced a rule worth stating as a set rather than a tendency: **the site published an
interpellation if and only if the member rejected the minister's answer**, because only a rejection is put to a
vote. 54 records carry `képviselő elutasította a választ` in their log. The registry holds
1,516 full motion records for cycle 43 — the listing names 1,518 and the difference is one
number under which three different motions run, of which the service returns one — and 1,387 of
them had no page at all.

Each `<esemeny>` in a record carries an `ülésnap/sorszám` reference into the speech corpus. All 3,712 of
them resolve to a row, and 1,644 resolve to a speech whose text the site already holds; the rest are the
chair's procedural announcements, which the record does not print as speeches, so nothing is missing. That makes
242 of the 1,235 oversight motions carry the exchange as it was spoken — 738
turns, 1,331,648 characters, question and answer both, nothing summarised.

I sorted the turns by the transcript's own sitting day and sequence rather than by the record's event date,
because most multi-turn exchanges happen inside a single day: the date is not an order. The existing event log
sorts by `(date, event text)`, which alphabetises a follow-up ahead of the question it follows. Three exchanges
legitimately open before the question — on `A/155` the member announced on sitting day 6 that he would not accept
a substitute answerer and the question was put on day 8 — and a rule that forced the question to the top would
hide exactly that.

A turn is any event whose reference resolves to a held text, labelled with the record's own words, rather than a
whitelist of the Hungarian phrases that name an exchange. The whitelist finds ten fewer turns, and four of them
are the member refusing a substitute answerer.

The panel is on the oversight pages only, and the pages say why. The same rule applied to legislation would add
48 records and 906 turns, but a question's two-to-five references *are* the question,
while a bill's are a slice of a multi-day debate that already lives on the speeches' own pages.

Four fields were being discarded in derivation, because `prop_map` keeps `@ertek` and drops `@href`. The costly
one is `Címzett`: filled on 1,235 of the 1,235 oversight instruments and on none of the
legislative ones, every value an office rather than a person, and nothing had ever read it. `Irományszöveg`'s
value is the literal label "szöveges PDF", so anything rendering it as a link would have emitted
`href="szöveges PDF"`; only its href is the document.

A page never says a field is missing when that kind of motion cannot have it. The generated "the record does not
carry" line is gated on what at least half of the motions of the same kind do carry, which silences it on every
oversight page — otherwise each of them would have ended with a sentence regretting the absence of a committee
and a promulgation, which questions do not have. This is the same trap as the 12%-filled panel I rejected
earlier, and it took a reviewer to see that I had walked back into it.

I do not badge the status. Every answered interpellation reads `elfogadva`, including all 54 where
the record's own log says the member rejected the answer, so a coloured badge would be the one genuine lie on
the page.

## The passages that turn up in more than one mouth

The transcript is 60,703 speeches across four cycles, and `scripts/derive_echo.py` finds every run of thirty
or more words that appears verbatim in speeches by two different members: 1,253 of them. Finding them was the
easy half. Separating what they mean is the work, and it cannot be automated, because three quite different
things look identical to a matcher.

The first thing it found was a **template**: the Legislative Committee's report, read aloud by three members on
three different days, seventy-four identical words, because the wording is the committee's and they were taking
turns at the same job. At a ten-word window the whole top of the list was politeness formulas and the chair
announcing who was taking the chair — which is why the threshold is thirty, a measured number rather than a
chosen one. The second is **quotation**, the commonest reason two members share a passage: one is reading the
other back to them, usually to disagree. Only the third is a line being carried, and the page cannot tell you
which is which.

So it does not try. It records what is measurable — who said it first, who repeated it, how many days later,
whether they share a faction — and prints the passage. 741 of the repetitions are inside a single faction and
days apart; 344 cross factions. Neither number is added to the other and neither is given a name, because the
record cannot support one. A test asserts that the site's own prose never characterises a repetition; the
transcript it quotes may say anything, and does.

One figure I cannot explain and am therefore not interpreting: cycle 41 has 329 of its 437 repetitions inside a
single faction against 56 across factions, where cycle 42 is nearly even at 245 and 201. The share of speeches
that resolve to a faction is level across the cycles — 85 to 95 per cent inside the repetitions themselves — so
it is not an artefact of who could be identified. It is a real difference, and that is where the measurement
stops.

## Two records of the same fact, made to answer to each other

The House writes down a member's faction twice and never reconciles the two. Their own record carries dated
faction rows; every roll-call name list labels them independently at every vote. Where both exist, a claim about
a change of faction is checkable rather than merely sourced, which is the only kind of claim worth publishing.

There are 298 changes of faction inside a mandate since 1990, by 255 people, across
261 mandates. Those are three answers to three different questions and the inventory I started
from had merged two of them: its "261 switches" is the count of person-mandates, not of changes.
A change between mandates is not a switch at all — counting every adjacent pair of rows gives 985, because a
member returned across eight elections has seven boundaries and no switches.

135 of them can be tested against the name lists, and the second half of the inventory's claim —
that all of them agree — is not true either. 106 agree from the first vote after the change.
14 show the old faction on the day of the change itself and the new one
afterwards. 9 keep the old label for months: seven of them are the LMP members
who left on 12 February 2013, whom the lists went on calling LMP for another 366 days. And
6 name a faction neither record row mentions. Every one of the
15 is printed on the page with the member's
name on it, because a reconciliation nobody can audit is worth nothing.

Three ways I measured it wrongly first, each recorded in the code because each is a trap. Counting row-adjacency
rather than changes within a mandate. Leaving the window after a change open, so a member who went A to B to C
read as a disagreement at A to B. And grouping by the record's cycle field while testing against whichever
cycle's ballots I happened to be iterating, which put a 2013 departure against 2018 votes and looked exactly like
a year-long discrepancy — the same shape as the real one, which is why it took a third look to separate them.

## Watching the source that everything rests on

This project has one dependency and it is somebody else's server. parliament.hu publishes no changelog, its
payloads carry no version, and a record can be amended after the fact with no notice to anyone. Until now the
cache made that invisible by construction: a refresh overwrote the stored bytes, so an amendment upstream would
have been absorbed in silence and a number on a page would have moved with nothing anywhere to explain it. That
is the failure the whole freshness contract exists to prevent, arriving through the one door nobody was watching.

`WebApi.fetch` now compares before it writes. A refresh whose bytes differ keeps the superseded payload and
appends a line naming the service, the parameters, and both hashes — the token never among them, which a test
asserts. It costs one hash of something already in memory, and it turns every refresh the nightly already
performs into a check of the source against itself.

`scripts/watch_source.py` is what makes refreshes happen on purpose, and it is deliberately narrow and
deliberately slow. Narrow, because only records that should never change prove anything: a committee's
membership and a running cycle's motion change legitimately and constantly, but the detail of a vote held in
2019 is a closed historical fact, and if it moves that is news. Slow, because 120 records a night against 79,829
cached vote details is a two-year sweep — the right pace for an integrity check running on a server that is not
mine. Records go in rotation, least recently checked first, so coverage grows evenly instead of re-asking the
same thousand.

Twenty-five records asked so far, nothing rewritten. The interesting number is the one that is not zero, and it
may be years before there is one; the point is that if it happens, the old bytes will still be here.

## A receipt for every number

The site's rule is that a number is generated rather than typed, and the README gate enforces it. But
"generated" answers *how*, not *from what*. A reader looking at a count of votes has no way to tell which
payloads produced it, or whether the code that counted them is the code in front of them.

`scripts/derive_receipt.py` pins the three things that have to agree. The corpus: 148304 cached
payloads, 2.75 GB, their content hashes folded in sorted order into one root, per service and
then over the services. The code: the commit, and whether the working tree was clean — a dirty tree is recorded
as dirty rather than quietly attributed to the commit it sits on, because that is exactly the case where
somebody trying to reproduce a figure fails and cannot see why. And each derived file's own hash, so
`--verify` can check the receipt against the disk without re-deriving anything.

Content, never modification time. A refetch returning identical bytes must not look like a change and one
returning different bytes must, which is the same property the source watcher needs and the reason both exist.
The sensitivity is tested rather than assumed: adding an eight-byte comment to one payload out of
148304 moves the root, and restoring the file restores it.

What the receipt does not claim is that a given number came from a given payload. Tracking that would mean
instrumenting every read in every derivation. The honest cheaper answer is the one here — this figure came from
this corpus state under this code — and both halves are checkable, which is more than most published statistics
offer. It costs 41 seconds a night.

## The whole corpus in eight files

The site publishes a CSV per cycle per table, which is right for a spreadsheet and wrong for a question that
spans 1990 to 2026: nine downloads and a join before you start. `scripts/derive_parquet.py` writes the same data
in one piece — 80,270 votes, 17,528,659 cast positions,
3,265 member-cycles, and five more tables: the
503,256 speeches from the floor, the bills, the faction switches,
the committee seats, and every motion each vote names.

The size is the surprising part. Seventeen million positions come to
2.7 MB and all eight files together to 7.9 MB, because the columns
that dominate the row count — member, faction, position — are low cardinality and dictionary encoding is close
to free on them. The entire named voting record of the Hungarian Parliament since 1990, plus every speech from
the floor, is a smaller download than a photograph.

It is also seekable, in row groups rather than one block, so a question can pull only what answers it over
ordinary HTTP range requests. That matters less at seven megabytes than I expected it to, and it is the
groundwork for running the queries in the browser rather than on a server there is none of.

The speech table taught its own lesson, and the gate below did not catch it. The exporter fell back to the
unsuffixed `speeches.json.gz` — the current cycle's file — whenever a per-cycle one was missing, which is true
of cycles 34 and 35. So the 1990-94 and 1994-98 parliaments were each given 4,651 speeches dated 2026, spoken
by members who would not sit for thirty years: 9,302 rows of fiction that parsed cleanly and counted plausibly.
I had measured the right figure, 495,191, before writing the exporter; the exporter said
504,493 and I did not compare the two. The gate then blessed the wrong number,
because a figure registered after the defect is registered against it. So the check is arithmetic the machine
does every run — no row may be dated outside the cycle it is filed under, and no two cycles may share a block
of identical rows — rather than a number I remember to look at.

That last table exists because writing this one found a defect in the previous version. A vote can name several
motions and the export kept `motions[0]`, which is fine for six votes in seven and drops the rest: 10,960 of
80,270 name more than one. A single column made that invisible — the value was
always present and always plausible. `szavazas_iromany` carries all 104,745 of
them, and a test asserts the two agree rather than trusting that they do.

Two things are asserted rather than assumed, because both are ways a published extract can quietly disagree with
the site it came from. Every named vote's positions must sum to the tallies its own header carries — checked
across three thousand votes, since a mismatch would mean the file and the pages disagree and one of them is
wrong. And all seven positions must survive: collapsing them into yes, no and abstain is the commonest way this
data is misread, and an export that did it silently would hand the mistake to everyone who downloaded it.

## SQL in the reader's browser, with no server anywhere

The Parquet files are 7.4 MB, small enough that a browser can hold the lot — so `riport/` loads a
database compiled to WebAssembly, registers them as views, and answers whatever you type. Grouping 17.4
million cast positions by faction takes 734 ms; the harder example, a window function and two joins to find who
voted against their own faction's majority, takes 94. Nothing is sent anywhere, because there is nowhere to send
it: the query runs on the reader's machine against static objects on a CDN.

A result is also a chart, drawn in the site's own hand rather than a library's, and exportable as SVG, PNG or
print-to-PDF. What the chart is allowed to say took more thought than drawing it. Offered a line over faction
names it refuses and says why: a line between Fidesz and MSZP asserts a path from one to the other, and the
order along that axis is whatever `ORDER BY` happened to produce. The check is that the labels ascend, not that
they look like dates — the closest-votes example returns dates sorted by margin, which read as a timeline and
are not one, and an earlier version of the test passed them.

Two smaller things came out of looking at what a reader actually sees. The first version labelled the first and
last point of a scatter and no others, so sixteen parties arrived with two names on them; and the whole figure
was scaled down to fit a phone, which renders ten-unit type at three pixels. Neither is visible from the source.
The columns are Hungarian now too — `frakcio`, `nev`, `szavazat` — because an English schema on a Hungarian site
is a seam the reader has no reason to step over.

A Content-Security-Policy on the distribution then found the hole in that claim, which is the best argument
for having one. `default-src 'none'` and each capability granted only where the built site actually uses it —
a scan of six thousand pages found no off-origin image, stylesheet or script, so the policy could be strict
rather than the usual `'self'` shrug. On the Riport page it immediately blocked a request I did not know the page
made: DuckDB downloads its Parquet extension at run time from `extensions.duckdb.org`. Locally, with no policy,
that succeeded silently — meaning every reader would have called a third party, the precise thing vendoring the
runtime was supposed to prevent. I had verified the static files and could not see a run-time fetch; the policy
could. The extension is mirrored now, pinned in the same lock, and the page makes zero off-origin requests,
measured in a browser rather than argued from the source.

The runtime is vendored rather than loaded from a public CDN, and that is the decision worth explaining. This
site sets no cookie, runs no analytics and calls no third party, so a visit is known to nobody but the access
log this project keeps for thirty days. A single `<script src="https://cdn…">` would undo that quietly, for
every visitor. So `scripts/fetch_duckdb.py` pulls the seven files once, rewrites their imports to relative paths,
and records every SHA-256 in a lock file; a refetch that does not match is an error rather than a warning,
because this is executable code served to readers.

That last sentence is also why the runtime is not cached for a year. It was, `immutable`, on an unversioned
name — which would have meant that a fix to the engine reached nobody who had already loaded the page. A
content hash in the filename is the tidier answer and the wrong one here: `duckdb.mjs` imports its siblings by
name from inside the file, so hashing means rewriting somebody else's module graph to buy propagation for an
event that happens about never. A day's cache costs one conditional request, a 304 on unchanged bytes answered
at the edge, and bounds the staleness at a day instead of a year.

The size of that download was wrong on the page for as long as it existed, and the way it was wrong is worth
recording. The page promised "~6 MB", which was the engine's gzipped size — correct as a number and false as a
claim, because CloudFront declines to compress an object over 10 MB and the engine is 35.7. So it went out raw:
five times what the reader was told, while the 2.8 MB Parquet extension beside it got brotli and looked like
proof the thing worked. Measuring it needed a request to the live distribution, not a reading of the config,
which said `Compress: True` and was telling the truth about its intent. The deploy pre-gzips the engine now and
the page counts the bytes rather than remembering them. The 35 MB is git-ignored — a clone rebuilds it, and the page
says the runtime is not installed rather than half-working.

I red-teamed the page before shipping it, which found a third defect the tests would not have. Values in the
result table were escaped and column names were not, so `SELECT 1 AS "<img src=x onerror=…>"` put a live element
in the header and ran the handler — verified in a browser, not reasoned about. The reach is the reader's own:
they type the query, the origin holds no cookie and no session, and nothing reads a query from the URL. It is
still a known injection and it is fixed, with a test that asserts every interpolation into `innerHTML` goes
through the escaper rather than asserting the one payload.

The same pass established three things that are *not* wrong, which is worth writing down because I would
otherwise have assumed the first two and been unable to say so. The WebAssembly sandbox has no filesystem, so
`read_csv_auto('/etc/passwd')` returns "no files found". A query naming a remote URL is refused — but by the
other origin's CORS policy rather than by anything here, so a permissively-configured target would be fetched by
the reader's browser, and that is a property of the engine rather than a hole in the page. And a runaway query
had no brake at all: a cross join over 17.4 million rows sits in the worker until the tab is closed. There is a
cancel now; it terminates the worker, because nothing else reliably stops it.

Two more defects on the way, both of which only a real browser would have shown. The deploy had no content type for
`.wasm`, so the runtime would have gone out as `application/octet-stream`, which CloudFront does not compress —
34 MB on the wire instead of 6. And the wasm path was relative: it is fetched by the worker rather than by the
page, so `../assets/…` resolved against the wrong base, became `/assets/assets/…` and 404ed, surfacing only as a
WebAssembly compile error that named no URL. Every path in the loader is absolute now, and a test greps for a
relative one.

## One axis, and the parliament it does not fit

The cohesion pages measure how tightly each group votes together and how often any two agree. That second
table is a ten-by-ten grid, and the question it cannot answer is whether the grid is really a line — because
if it is, every number in it follows from a single position per member.

`scripts/derive_idealpoints.py` fits the field's standard model to find out: a one-dimensional two-parameter
logistic item-response model, σ(a·x + b), the arithmetic that scores an exam candidate on a latent ability
from which questions they answered. Nobody declares what the axis means. It comes out of the votes.

| cycle | model | majority rule | APRE | second dimension |
|---|---|---|---|---|
| 43 | 99.7% | 78.0% | 98.5% | 0.2% |
| 42 | 98.1% | 78.2% | 91.1% | 0.4% |
| 41 | 98.5% | 75.9% | 93.8% | 0.2% |
| 40 | 98.0% | 76.4% | 91.7% | 0.7% |
| **39** | **92.1%** | **82.0%** | **56.0%** | **5.2%** |
| 38 | 98.4% | 60.8% | 96.0% | 0.3% |
| 37 | 98.7% | 60.6% | 96.8% | 0.1% |
| 36 | 97.0% | 67.9% | 90.6% | 0.5% |

Seven parliaments are a line. The eighth is the interesting one. In 2010–14 the model classifies 92.1% of
votes where guessing each vote's majority already gets 82.0%, and 5.2% of structure is left over — so the fit
is much weaker than the raw percentage suggests, which is why the null model is printed beside it. Looking at
what the axis found there: Jobbik at one extreme and everyone else bunched at the other, with Fidesz and MSZP
close together despite their majorities voting the same way in only 26% of divided votes. One line cannot hold
two cleavages, and rather than pick one it splits the difference. The page says so above the chart.

Two mistakes on the way, both of the kind that produce a plausible number with a false explanation.

The first fit put two Fidesz members of cycle 42 at +9.5 on a scale whose standard deviation is one. They were
the two most active members in the House — 2,063 votes each, not one against their own side. A member who is
never on the losing side is perfectly separable: the likelihood has no maximum for them and the estimate runs
until the iteration count stops it. Published, it would have named two people as extremists for being the most
disciplined members present. A standard normal prior bounds it, and that is the whole of what "bayesian" is
doing in the name of the method — Fidesz's internal spread fell from 1.23 to 0.10.

The second was orientation. The axis has no inherent direction, so each cycle was turned to put the largest
group on the right — and the largest group changed party between the 42nd and the 43rd, so the axis flipped
meaning between two adjacent parliaments and the same picture would have read as a realignment that never
happened. It anchors on a group present in every estimable cycle instead.

The positions are not comparable between cycles: each is estimated from votes the others never saw, so +1.2
here and +1.2 there are different places. That is also why this lives on the per-cycle cohesion page and not
on a page of its own — a page showing all eight at once would invite the one comparison the method does not
licence. Cycles 34 and 35 have no named roll calls at all and get an empty state pointing at the coverage
page, because an empty chart would imply the estimate was made and came out flat.

## The search that did not rank

The plan was semantic search. The record's texts are searchable by word prefix, and the obvious next step is
embeddings — find the speech that is about the same thing in other words. Before building it I wanted a number,
and the record turned out to supply both halves of one for nothing: an iromány's `targy` is a short description
of what a bill is about, written by the House rather than by the members who debated it, and every speech filed
against that bill is a right answer. That is 492 questions over cycle 42's 12,047 speeches, and 888 over cycle
40's 20,179.

The first thing it measured was this project's own search, finding the right speech in its first ten **7.7%** of
the time. Not because the ranking was poor — because there was none. The page required every typed word to
appear and then ordered the survivors by date. A question of more than two or three words matched almost
nothing, and whatever it matched came back by accident of when it was said. I had described this page to myself
as "prefix search, no stemming", which is true and is not the thing that was wrong with it.

| | recall@10 | MRR | what it ships to the reader |
|---|---|---|---|
| every word required, newest first | 7.7% | 0.245 | — |
| **the same index, scored by BM25** | **40.6%** | **0.723** | **nothing** |
| LSA over the corpus itself, k=256 | 30.8% | 0.441 | ~15 MB per cycle |
| multilingual-e5-small, speech in passages | 39.2% | 0.593 | ~100 MB model |
| e5 and word overlap, half and half | 47.0% | 0.685 | ~100 MB model |
| e5 distilled to one vector per term | 0.7% | 0.015 | 43 MB |

Four of those five are the semantic search I set out to build, and every one of them needs something shipped to
the reader that BM25 does not. The best beats BM25 by three points of recall for a hundred megabytes of model in
the browser. The one that ships no model scores 0.7%, because these embeddings do not average over a query's
words that way — a result worth writing down, since averaging them is the obvious thing to try.

So the index carries the count as well as the fact, the page scores instead of filtering, and the improvement
is between 26 and 44 points of recall@10 depending on the cycle. `scripts/bench_search.py` is the measurement,
runnable against any cycle; the numbers above are its output, and the page tells the reader both of them.

The bench is the part worth keeping. It cost an afternoon and it changed the answer: the feature I was asked
for was not the feature that was missing, and nothing but a measurement would have said so.

## Testing the shapes I did not think of

Sixteen defects came out of one afternoon's review of the Riport page. Going back over them, they were not
sixteen kinds of mistake. They were one kind, sixteen times: **a data shape nobody imagined.** A NULL in the
first row of a result, so a column of numbers was judged to be text. A DECIMAL that Arrow hands over as its
unscaled integer, so 1,5 printed as 15. A field that usually holds one bill number and, on 28,106 rows, holds
two joined with " · ". A per-cycle file that is simply absent, and a fallback that gave the 1990 parliament
4,651 speeches dated 2026.

Every one of them shipped with the suite green, and that is not an indictment of the suite. An example test
checks the case its author thought of, and the case its author thought of was never the problem.

So `tests/test_properties.py` does not name inputs. It describes the shape of a valid input and states
something that must be true of every one of them — a date survives being written and read, a threshold never
exceeds its base, a repair run twice is the same as run once, the chart picks the same columns whichever row
came first, every motion in the record reaches the link table. Hypothesis invents a few hundred cases per
property, reaching first for the empty string, the zero, the single element, the duplicate, the out-of-order.
When one breaks it shrinks the failure to the smallest input that still breaks it, which is the difference
between knowing there is a bug and knowing what the bug is.

The first run failed four properties and **all four were mine**: three passed text to functions that take
bytes, and one demanded that a timestamp round-trip keep its microseconds, which the API's second-resolution
format cannot. Hypothesis shrank that one to `2000-01-01 00:00:00.000001` — the smallest datetime in range
with anything to lose. The generator says so now rather than the round-trip quietly rounding, because a
strategy that hides a limitation is how a green test comes to mean nothing.

Which raises the question these tests have to answer about themselves: does a property that passes prove
anything? So each was checked by mutation — break the code it guards, on purpose, and see whether it notices.
Nine of ten mutations were caught. The one that walked past is the interesting one: a repair rewritten to emit
`&amp;amp;` is still idempotent, because the second pass leaves a valid entity alone, while every ampersand in
the corpus silently doubles. Idempotence was never the thing the repair owed. The property now asserts what it
does owe — repair it, parse it, and the text reads back as it went in — and that mutation is caught too.

One property earns its place without ever failing. `cache_key` gives the hot services readable filenames built
from a few named parameters, which is worth a great deal when you are looking at 200,000 cached payloads, and
means the key ignores every parameter it was not told about. No call site varies one today; I checked all
fourteen. The property and its companion — which reads the call sites and compares them against the key — exist
because that correspondence was held in nobody's head, and the failure it would cause is a payload served for
the wrong question, from disk, with no request made and nothing to see.

## A guard that cannot fail

The record arrives in two halves that are days apart. A vote is published the day it is cast; the verbatim
transcript follows later, and until it does the House's own service answers an empty list for that sitting
day. So every page built from speech data is behind every page built from votes — while the sync stamp in
the top bar, which is true and is about the sync, invites the reader to assume otherwise. A reader asked
whether Beszédidő was current. It was two sitting days behind, and nothing on the page said so.

The fix is one sentence, computed once: where the transcript ends, which sitting days come after it, and why.
I put it on four pages and thought the job was done. An adversarial review of my own change found it needed
seven, and named the two that mattered. **Beszédidő's year page is one click below the index that carries the
note** — the link is directly underneath it — and the year page makes the more specific claim: "138 óra 34
perc · 23 ülésnap", where the cycle index two levels up says 25. The reader learns the edge on one page and
is misled on the next, which is exactly the failure the note exists to prevent. The other was Számok, which
carries the cycle's whole floor-time panel — microphone share against seat share, per faction — in the same
document as vote charts that run to the last sitting day. One page, two epochs, no sentence between them.

The note now belongs to `speaking_panel()` rather than to the Számok page, because the panel is what owns
those numbers; the page around it is fresher and has every right to be. Three more pages state a speech
aggregate and got it too — the member's page, the government member's page, and Beszédidő's year page,
scoped to its own year so a cycle running into a second one does not print next year's dates.

### The test that could not go red

The class guarding all of this passed, and would have passed with the feature deleted. Two of its three tests
called `skipTest` when nothing was missing; the third degenerated to asserting that the last covered day is a
day the corpus covers. Every real assertion was gated on the live corpus happening to be behind — so on the
day the House caught up, which is the feature's own success condition, the class would have quietly stopped
testing anything.

So the state is fabricated rather than waited for. Both halves are pinned: the note appearing, and the note
disappearing. The wording is checked at every count it can render, one through twelve, which caught a second
defect on its own — the sentence kept a private copy of the Hungarian number words that ran out at five and
fell back to a digit, so from six missing days it would have printed "Azóta 6 ülésnap volt", the exact shape
its own test banned. The nightly would have refused to publish on a busy sitting stretch. The file already had
`HU_NUMWORD` covering one to ten, twenty lines away.

And the list of pages is no longer written down. The test reads the builder's call graph, finds every page
function that reaches speech data, and requires each to reach `transcript_note` — through a helper if that is
how it gets there, which is how Számok qualifies. It found a page I had missed while I was writing it. One
builder is exempt, and the exemption is asserted rather than argued: a sitting day's own page is written from
the speech rows themselves, so a day with no transcript has no page rather than an empty one — and if that
ever stops being true, a test says so.

### Three more inert guards

The review turned up the same shape three more times, in code that had nothing to do with the note.

**The link allowlist did not know the press page existed.** Two tests assert that a cycle page only climbs out
of its own directory into the shared trees — assets, people, method, search. The impressum in the footer links
to `../sajto/index.html`, which is a shared tree of exactly that kind, and the pattern had never been told.
Both tests had been red since the impressum shipped. No reader was ever harmed — the link resolves, and the
separate link-walk over every internal reference proves it — but I committed and deployed on a red gate,
which is the process failing exactly where it is supposed to hold.

**The escape guard was blind on the interpreter it guarded.** The builder holds JavaScript in Python strings,
and a JS regex is full of sequences Python does not recognise. There is a test for it, and its docstring
explains that an unattended nightly must not stop on the day Python makes these an error. It catches
`SyntaxWarning` — which is what Python 3.12 raises. The nightly runs 3.11, where the same fault is a
`DeprecationWarning`. A `/\+/g` I had written in the share-link loader sat in the file warning on every
single build, with the suite green. Both classes are errors now.

**A security argument rested on a premise I had just broken.** The Riport page escapes column names because a
red-team pass found that `SELECT 1 AS "<img src=x onerror=…>"` put a live element in the header. The test's
reasoning said the reach was the reader's own: they typed the query, and nothing read one from the URL. The
shareable link ended that. A query now arrives in `?q=` and runs itself, so the guard went from tidiness to
the thing standing between a pasted link and a script in the reader's page. It still holds — every
interpolation goes through `esc()`, and the test asserts the shape rather than the symptom — but the sentence
under it was describing a site that no longer existed. What is left is small and now written down: no cookie,
no session, static public files, and the query runs in a worker, so the worst a hostile link can do is spend
the reader's own CPU on their own copy of public data. That is the argument for letting a link run on arrival,
and it had to be made rather than inherited.

The share link had no test of any kind, incidentally — and it had already shipped one bug: the button was
first placed inside the chart box, which is hidden whenever a query fails, so the reader lost it exactly when
they most wanted to send someone the query that broke.

### The site is a function of the builder too

Writing the note found something larger by accident. Rebuilding one archive cycle's member page to see what
my change did to it produced a diff with two entries: my own blank line, and the entire impressum block in
the footer.

The impressum had shipped five days earlier. The record then stood still, and every morning the nightly said
what it is supposed to say — *nothing new — no build, no upload.* So the footer reached the 3,060 pages of the
open cycle, which the intraday path rebuilds, and none of the other 155,739. Ninety-seven per cent of the site
was serving a footer with no impressum in it, and the reader who had asked for that link to be visible would
have found it on the current cycle and nowhere else.

Nothing was stale in the sense this project usually means. Every number was right. But **the freshness test
asks whether the record moved, and the site is a function of the record and of the code**. The second half had
no test at all — and no gate could have caught it, because every gate in the chain runs on the tree the build
just produced, never on the tree that is actually live. A build that never happens is invisible to a test of
the build.

This is the derive-subset bug one level up, and it takes the same answer: name the whole set. The nightly now
fingerprints what the HTML is a function of — `build_site.py`, every module under `karzat/`, the faction
config — and writes that digest into the publish stamp beside the timestamp. A morning where the record has
not moved but the digest has is a morning that builds, and says which digest changed and why. A test asserts
the coverage the way it means it: it perturbs each watched file in turn and requires the digest to move, so a
file dropped from the list turns the suite red rather than going quietly unwatched.

Two smaller consequences fell out. The intraday path rebuilds the open cycle only, which is right for a
sitting day's votes and wrong for a change of markup — so a moved digest forces the whole tree, or the
publish would leave the site half in each style. And a publish stamp with no digest in it reads as *unknown*
rather than *unchanged*, which rebuilds. The safe direction here is the wasteful one: a needless rebuild costs
a quarter of an hour, a missed one is a site that quietly contradicts itself for a week.

## Exit 2 in zero seconds

A reader asked why the site still said 28 August. The answer took an hour to find and was four faults deep,
and every one of them was a failure that had been reported and then discarded.

The nightly had been calling `python3 -m scripts.derive_speeches` with no `--cycle` since 18 August. The
script requires it, argparse printed a usage line and exited 2 in zero seconds, and the derive loop's
`allow_fail=True` moved on. Nothing looked wrong: one line among ninety in a log nobody reads when the run
ends green. Meanwhile `derive_speech_texts --cycle 43`, which does pass the flag, kept working. So the two
halves of the same record drifted apart inside our own pipeline — the verbatim **texts** for the 25th sitting
day were fetched and derived, while the **list** of that day's speeches stayed frozen on 18 August.

The symptom surfaced three weeks and one layer later. The echo index is built from the texts, so it found a
repeated passage in a speech from day 25 and linked to its page; the page is built from the list, so it was
never written. A broken internal link turned the gate red, the gate refused to publish, and the site stopped
moving. Every part of that is the system working correctly — a stale site is a smaller harm than a wrong one
— but the thing it was protecting against was a typo in an argv, and it took four days of red to say so.

**A step that cannot start is not a step that failed.** `allow_fail` exists so one bad derivation does not
take the chain down; it was never meant to cover a command that was written wrong. The loop now collects
which steps failed, names them, and refuses to build — because a site assembled from a fresh speech-text file
and a stale speech list is exactly the mixed-epoch output this project spends most of its effort preventing.

And the test that would have caught it on the first night costs nothing to run: read every argv the nightly
builds out of its source, read each target script's own `required=True` flags, and check that the one
satisfies the other. No subprocess, no data, no network. It found the bug immediately when the fault was
put back.

### The same shape, three more times

**The footer's facts froze on 20 August.** `derive_facts` is the only step that reads the SQLite corpus, and
nothing in the chain builds it. At first it exited 1 with a clear "no database" message, swallowed; then a
stray zero-byte `data/karzat.sqlite` — one `sqlite3 <path>` with no statement leaves one behind — made
`DB.exists()` true, and the clear message became `OperationalError: no such table: vote` from inside a query,
which reads like a schema bug rather than a missing input. Two weeks of a page stamping today's date over a
fact computed a fortnight ago. `karzat load` is now part of the chain, before the step that needs it, and the
script asks the file whether it holds the table rather than whether it exists. This is the derive-subset bug
for the third time: *an input a step needs is the chain's job to produce.*

**The nightly skipped thirty-six tests every night.** `node` lives under nvm; launchd's PATH is
`/usr/bin:/bin:/usr/sbin:/sbin` and nothing else, so `shutil.which("node")` answered None on a machine that
has node installed. The search tests, the share-link tests and the real JavaScript parse all skipped
themselves. The gate was materially weaker precisely when nobody was watching it. The lookup now goes where a
person would look — Homebrew, `/usr/local`, the nvm version directories — instead of trusting the environment
it was launched in.

**And the fallback for those skips reported a false failure.** With no node, the bundle test falls back to a
heuristic. Its first version counted apostrophes per line and failed on the correct bundle, because English
comments contain them. Its replacement looked for "a quote with nothing after it", which matches the
*closing* quote of every ordinary call: `classList.add('js');` reported itself as an unterminated string, and
the nightly went red for four days over a bundle that was fine. A heuristic that has cried wolf twice does
not get tuned a third time — it is a scanner now, walking the line and asking whether it ends inside a
string, and it is proved in both directions against real lines and deliberately broken ones.

The through-line is not that these were hard to find. It is that all four were *already being reported* —
exit 2, exit 1, thirty-six skip lines, a red test — into a log that only gets read when something else goes
wrong. The pipeline was loud and nobody was listening, which is the same thing as being silent.

## An alarm wired through the thing it watches

The site said 28 August for two months. The nightly ran every one of those nights and the log holds not a
single `published` line.

Three failures in sequence, and the reason none of them reached anybody is the first thing to fix. When a
run dies it publishes an SNS alert — using the same AWS credentials it was using when it died. From late
October the S3 handover started answering `InvalidAccessKeyId`; the alert then answered
`InvalidClientTokenId`, and both facts went into a 46,000-line append-only log that is read when something
else has already gone wrong. **An alarm that depends on the system it is watching cannot report the failure
of that system**, which is the only failure anybody needs it for.

The credentials work again and nothing I did made them, so the honest line is that the cause is unexplained
and may come back. The deafness is what is fixed: a warning that shares nothing with AWS — a marker file
whose mtime is the time of death, and a desktop notification; no key, no region, no network — and the head
of the next run now names the last run's failure instead of burying it.

### The gate that could not pass

Everything else was the gate refusing to publish, correctly, on assertions that had stopped being true for
reasons that were not defects.

**The September node fix was half a fix.** `shutil.which("node")` was replaced everywhere; five
`subprocess.run(["node", …])` call sites were not. Under launchd's PATH those stopped skipping and started
dying with `FileNotFoundError` — an absence turned into a crash by the repair for it. The lesson is narrow
and repeatable: when a fix has a detection half and an action half, one function owns both, or a call site
will take one and leave the other.

**A rate is the wrong shape for a claim about agreement.** The record check's 95% floor drifted under in
October for the same structural reason that broke its companion in September: the longer a cycle runs, the
more sitting chairs and question-answering state secretaries accumulate a gap between our "substantive" and
the datasheet's "felszólalás". That gap is a difference of definition. A ratio cannot separate it from a
defect, so the rule now asks each disagreement to explain itself — we hold more (a member with no mandate,
undercounted by their own sheet), or we hold fewer and the sheet's own procedural count must be large enough
to have drawn the difference from. The smallest such pool today is 340 against a gap of 11.

**"The site must never say it is live" was a substring sweep.** The Ház titled an interpellation "…vagy az
ottélők…", the letters of "élő" sit inside a word the Országgyűlés chose, and the site went off the air. It
asks about words now, and a word the record itself uses is the House talking rather than us. It cannot yet
tell apart a motion genuinely titled "élő állatok szállításáról"; the comment says so instead of pretending
otherwise.

**Five counts were pinned to August.** 201 members, three dissents for Mi Hazánk, seven for one member —
each now read from its own source. A sweep of the other sixty-odd integer assertions in the suite found them
legitimate: arithmetic over fixed tallies, fixtures, the closed 42nd cycle, the 274-seat floor plan. The
disease is not endemic; it lives exactly where a test looks at the open cycle.

### What the fresh data then found, which is the part worth having

**A voting identity with no record.** `Kardosné Gyurkó Katalin` appeared in the alignment as a name where an
id belongs. The roll call spells her Katalin; her own `kepviselo.cgi` record spells her Kata. Both are
parlament.hu — the House disagreeing with itself about a given name. Wikidata has her (the snapshot is
refreshed here, 201 → 203 members) but her item carries no P4966, so the alias spine could not bridge it.

The resolver now accepts a given name that is a prefix of another by **at most three characters**, when every
other name token matches exactly and the faction check leaves one candidate. A short form drops a syllable,
not a name. That bound is not decoration: writing the test for the rule showed that without it, Anna merges
into Annabella — and a wrong identity reads exactly like a right one, which would have been a worse fault
than the one being repaired. `Kardosné Gyurkó Katalin (TISZA)` still resolves to nobody.

**A link to a page that is never written.** The speeches index builds its day table from the derived day
list; the day pages are written from the speech rows. A sitting whose transcript has not arrived is in the
first and not the second, so the index pointed at `nap42.html` and the link check went red. It gets a row
without a link now, and its counts read "—" rather than 0 — nobody said nothing; we have not been told yet.

**And a test of mine that asserted the world was other than it is.** In September I wrote that no recent
sitting day may be empty. That is not a rule. The House publishes a transcript days after the sitting, so an
empty day two days old is ordinary, and on 7 November the assertion went red over the 5th — it would have
frozen the site for precisely the thing the site exists to explain. The 27 August fault was narrower and has
a signature: the list was fetched two days *before* the sitting and the empty reply cached for good. So the
test asks when we last asked, not what we hold.

All four of the original failures were being reported the whole time — exit 2, exit 1, thirty-six skip
lines, a red test. A pipeline that is loud where nobody listens is a pipeline that is silent.

## A watchdog that lives somewhere else

The fix above left one hole, and it was the original one in a different coat. The local marker and the
desktop notification both need the build machine awake to write them, and SNS needs it awake to send. A
laptop that sleeps, loses its network or never starts the job is silent on every channel at once.

So the last alarm runs on somebody else's computer. `.github/workflows/freshness-watch.yml` runs each morning
on GitHub's runners and reads only what any reader could read: the live site. It opens an issue — which mails
the owner — when the pipeline has stopped finishing or stopped publishing, rewrites that issue in place while
the problem stands (one email, not one a day), and closes it on the first healthy check. The run also goes
red, which GitHub mails separately: two channels, neither of which touches the laptop, AWS or the nightly.

**The page's own date is the wrong thing to watch.** When the House does not sit, a healthy pipeline rightly
rebuilds nothing for up to `--refresh-days`, so the stamp can be a week old with nothing wrong, and a watchdog
reading it must either wait a week before it may worry or cry wolf every recess. Instead the nightly writes a
`heartbeat.json` on both of its healthy exits — "published" and "nothing new" — and on no other, so its age is
the time since the pipeline last finished properly. It carries the producer's own `refresh_days`, and the
watchdog derives its publish threshold from that rather than from a second constant that would drift.

Three details decided whether it is worth anything. The default cache header holds a `.json` at the edge for
a day, which would let a dead pipeline look alive for 24 hours to the one reader whose only question is
whether it is alive — the heartbeat is served `no-cache`, and a second write was confirmed visible from
outside within seconds. One missed night is a closed laptop and does not mail anybody; two do. And GitHub
switches off a public repository's scheduled workflows after 60 days without activity, while the nightly
never pushes — so two quiet months, the exact failure this exists for, would have disabled the watchdog
too. It re-enables itself through the API on every run.

The script imports nothing outside the standard library and nothing from this repository, and a test holds
it to that: independence that is not enforced is a dependency waiting to be added.

## A nightly that took seven hours to do seventy-nine minutes of work

The chain needs 79 minutes on an awake machine. On real nights it took three and a half to seven hours,
and the reason was not in the code: on 7 November the Mac fell asleep 226 times between 03:00 and 09:00,
woke for a few seconds every quarter of an hour, and the nightly advanced only in those slivers. A request
that takes 0.2 s awake took 100 to 200 s. The launchd job now runs under `caffeinate -ims`, which holds a
sleep assertion for exactly as long as the nightly lives and releases it when it exits. It only works on
mains power, and a shut lid without an external display sleeps anyway — the watchdog is what notices that.

The other half was rebuilding things that cannot have changed. The two closed cycles' pages were rebuilt
and re-uploaded every night although no closed cycle ever gains a vote. **Skipping them is safe only if
"cannot have changed" is proved, not assumed**, and the first attempt at the proof found two reasons it was
false: a closed page carries a footer fact drawn from the whole corpus, and links to the same person in the
other cycle. So each fact now records the cycle that holds it, a closed page draws only from facts held by
closed cycles, and the nightly hashes everything a closed page is built from — the builder, the identity
list, those facts, the reference files and the 55 per-cycle files — and rebuilds the closed tree only when
that digest moves. `tests/test_closed_cycles.py` traces every file a closed-cycle build actually reads,
proves each file declared unused really is unused by swapping in an old version and comparing the output
byte for byte, and checks the digest moves when any input does.

The corpus database is likewise rebuilt only when a content hash of its raw inputs changes, and when it is
rebuilt the resolver remembers each (name, cycle) answer and votes go in by the batch rather than the row.

Measured on two awake runs with votes to publish, before and after:

| step | before | after |
|---|---|---|
| database | 9.0 min | 7.1 min (skipped when its inputs have not moved) |
| build | 12.2 min | 1.2 min |
| deploy | 22.4 min, 49,522 objects | 8.1 min, 7,415 objects |
| tests | 23.2 min | 19.4 min (unchanged; the difference is noise) |
| **total** | **79.4 min** | **48.1 min** |

The first run after the change paid once for it: 110 minutes, because the closed tree had to be built and
uploaded under its new footer facts. The tests are now the longest step, and they stay.

## Licence

Four different things live in this repository, and only one of them is mine to license.

**The code** — everything under `karzat/`, `scripts/`, `tests/`, and the templates inside
`build_site.py` — is MIT, in `LICENSE`. Take it, fork it, point it at another parliament's
API; that is what it is for.

**The record** is not mine and never becomes mine. Votes, members, motions, committees and
the shorthand record belong to the Országgyűlés and are reached through the W-API under a
registered token. Nothing in this repository grants you a right to them: if you want the
same data, register for your own token at parlament.hu. Attribute the House, not me.

**The derivation** — the shape I gave that record: the schema in `schema.sql`, the summary
files in `data/derived/`, and the per-cycle tables the site publishes under `adatok/` as
JSON and CSV — is the part I actually made, and it is [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
Use the tables, cite karzat and parlament.hu. Where a derived file merely restates the
record verbatim there is nothing for me to license, and I claim nothing over it.

**The pictures** come from the House's own `fenykep` endpoint. For a long time this said
parlament.hu states no terms of use; it does (`/web/guest/felhasznalasi-feltetelek`), and
they ask for the credit „parlament.hu” and forbid archiving, passing on, or altering a photo
in meaning. Keeping the reduced copies is the owner's decision, taken with those terms read. The site serves a
resized, greyscale copy from its own origin — a copy, not a hotlink, which is the more
exposed of the two positions — and every hero portrait has its source written under it, not only in a tooltip. The
image files are not in this repository (`site/assets/portre/` is git-ignored); a clone
rebuilds them from the cache or falls back to loading them from parlament.hu directly. If
the House objects, one constant in `build_site.py` turns every copy back into a link.
The handful of government members the House does not photograph are taken from Wikimedia
Commons instead, under whatever each file's own licence is, with author and licence printed
on the image and on the page.

The W-API manual is the House's own document, handed to each registrant with no redistribution
licence stated, so this repository points at it rather than carrying a copy: what was transcribed
from it lives in `karzat/api.py`, and `reference/parlament-webapi/README.md` says how to get the
original and check the transcription against it. The Wikidata snapshots in `reference/wikidata/` are CC0 from source.
