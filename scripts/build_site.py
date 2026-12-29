#!/usr/bin/env python3
"""Build the site — site/index.html and one page per vote under site/szavazas/ — from committed inputs.

    python3 -m scripts.build_site               # index + every vote page
    python3 -m scripts.build_site --index-only  # just the index
    python3 -m scripts.build_site --check       # exit 1 if the committed index or site/assets/* differ from a fresh build

Inputs (all committed, all produced by scripts/derive_* from the cache):
  data/derived/votes_index.json      every listed vote: motion, majority verdict, tallies, sitting days
  data/derived/votes_positions.json  every roll call, compact (azon, faction, position code)
  data/derived/seating.json          the reconstructed chamber (coordinates per p_azon)
  data/derived/first_light.json      the headline counts
  data/derived/hero_vote.json        kept for the README gate; the hero itself is rendered like any vote page
  data/derived/mps.json              every person in the roll calls: mandate, seat, faction history, elections
  config/factions.yml                faction colours and left→right order

Outputs: site/index.html — the landing page: the chamber as it sits today (every seat the member who holds it), the
ten cycles since 1990, the last sitting day, the doors — and site/assets/karzat.css + karzat.js (committed, checked);
then one tree per cycle under site/ckl<N>/ (index, szavazas/<slug>.html × votes, kepviselo/<p_azon>.html × MPs,
felszolalas/, bizottsag/, feed/, adatok/ …) and the cross-cycle szemely/, kereses/, modszer/ (generated, git-ignored).
Every cycle lives one level down, the current one included: a vote's address never changes when the next cycle
starts. The look is
The console language: dark ground, dot grid, corner-bracketed panels, mono labels,
a terminal footer whose log lines are real values, and a boot sequence that reduced-motion users never see.

Deterministic: no clock is read (the freshness sentence is computed at the derive timestamp
stored in the inputs). site/index.html is committed and guarded by --check + tests; every other
page is generated (git-ignored) and reproducible from the committed inputs.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
from collections import Counter
import json
import os
import math
import re
import sys
from datetime import date as _date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from karzat.freshness import BUDAPEST, assess  # noqa: E402
from karzat.load import cycle_of_date  # noqa: E402
from karzat.normalise import CYCLE_LABELS as CYCLE_LABELS_  # noqa: E402
from karzat.majority import PAYLOAD_RULES, RULES, Rule  # noqa: E402
from karzat import export as ex  # noqa: E402
from karzat import analytics as an  # noqa: E402
from karzat import feeds as fd  # noqa: E402

# KARZAT_DERIVED points the whole build at another copy of data/derived. It exists for one test: the proof
# that a closed cycle's pages do not depend on the open cycle's volatile files swaps those files for an
# older real state and rebuilds, and doing that to the real directory would pull the ground from under every
# other test running beside it.
DERIVED = Path(os.environ["KARZAT_DERIVED"]) if os.environ.get("KARZAT_DERIVED") else ROOT / "data" / "derived"
SEATING = DERIVED / "seating.json"
SITE_DIR = ROOT / "site"
SITE = SITE_DIR / "index.html"
ASSETS_DIR = SITE_DIR / "assets"
CORNERS = '<span class="kz-corner tl"></span><span class="kz-corner tr"></span><span class="kz-corner bl"></span><span class="kz-corner br"></span>'
FACTIONS = ROOT / "config" / "factions.yml"

from karzat.normalise import POSITION_LABEL, POSITION_ORDER   # one table, beside the codes
HU_MONTHS = ['január', 'február', 'március', 'április', 'május', 'június', 'július', 'augusztus', 'szeptember', 'október', 'november', 'december']


# -- inputs -----------------------------------------------------------------------------------

def factions(cycle: int = 43) -> list[dict]:
    """Minimal reader for config/factions.yml (id, name, colour, sort_order) — no YAML dependency.

    `factions:` is the current cycle (43); `factions_ckl<N>:` blocks describe earlier cycles.
    """
    out, cur, block = [], None, None
    want = "factions" if cycle == 43 else f"factions_ckl{cycle}"
    for line in FACTIONS.read_text(encoding="utf-8").splitlines():
        top = re.match(r"^([A-Za-z_0-9]+):\s*(?:#.*)?$", line)
        if top:
            block = top.group(1)
            cur = None
            continue
        if block != want:
            continue
        m = re.match(r"\s*-\s*id:\s*\"?([^\"#]+?)\"?\s*(?:#.*)?$", line)
        if m:
            cur = {"id": m.group(1).strip()}
            out.append(cur)
            continue
        if cur is None:
            continue
        for key, pat in (("name", r'\s*name:\s*"?([^"#]+?)"?\s*(?:#.*)?$'),
                         ("colour", r'\s*colour:\s*"?(#[0-9A-Fa-f]{3,8})"?'),
                         ("sort_order", r'\s*sort_order:\s*(\d+)')):
            m = re.match(pat, line)
            if m:
                cur[key] = int(m.group(1)) if key == "sort_order" else m.group(1).strip()
    return sorted([f for f in out if "sort_order" in f], key=lambda f: f["sort_order"])


CURRENT_CYCLE = 43
ARCHIVE_MAX_CYCLE = 41   # cycles up to this one are built light: 60 000 roll calls at full weight would be ~20 GB of pages
CYCLE_DIR: dict[int, str] = {}           # every cycle lives one level down, site/ckl<N>/ — the current one too, so a vote's
                                         # address never changes when the next cycle starts; the site root is the landing page
CYCLE_SPAN = {43: "2026-05-09 –", 42: "2022-05-02 – 2026-05-08", 41: "2018-05-08 – 2022-05-01", 40: "2014-05-06 – 2018-05-07",
              39: "2010-05-14 – 2014-05-05", 38: "2006-05-16 – 2010-05-13", 37: "2002-05-15 – 2006-05-15", 36: "1998-06-18 – 2002-05-14",
              35: "1994-06-28 – 1998-06-17", 34: "1990-05-02 – 1994-06-27"}


def load_json(path: Path):
    """path.json, or path.json.gz next to it (a whole cycle's index and store are committed gzipped)."""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    gz = path.with_suffix(path.suffix + ".gz")
    if gz.exists():
        import gzip
        with gzip.open(gz, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    raise FileNotFoundError(path)


def available_cycles() -> list[int]:
    """Cycles with derived inputs: the current one plus every votes_index_ckl<N>.json(.gz), newest first."""
    out = {CURRENT_CYCLE}
    for p in DERIVED.glob("votes_index_ckl*.json*"):
        out.add(int(re.search(r"ckl(\d+)", p.name).group(1)))
    return sorted(out, reverse=True)


def cycle_dir(cycle: int) -> str:
    return CYCLE_DIR.get(cycle, f"ckl{cycle}/")


_TOTALS: dict = {}


_HU_FOLD = str.maketrans({"á": "a", "é": "e", "í": "i", "ó": "o", "ö": "o~", "ő": "o~", "ú": "u", "ü": "u~", "ű": "u~"})


def name_key(name: str | None) -> str:
    """Sort key for a person's name: no honorific (Dr., ifj. …), Hungarian order — á with a, ö/ő after every o,
    ü/ű after every u (a rough collation; the digraphs are left alone)."""
    from karzat.normalise import strip_honorific
    return strip_honorific(name or "").casefold().translate(_HU_FOLD)


def cut(text: str, n: int) -> str:
    """Shorten to about n characters at a word boundary, with an ellipsis; short strings pass through untouched."""
    t = (text or "").strip()
    if len(t) <= n:
        return t
    head = t[:n]
    if " " in head[n // 2:]:
        head = head[:head.rfind(" ")]
    return head.rstrip(" ,;:–-") + "…"


PHOTO_BASE = "https://www.parlament.hu/felicitas/api/query/resource/kepviseloexportok/kepviselo-exported-queries-provider/kepviselo-kepek/"


PORTRAITS = (load_json(DERIVED / "portre.json").get("people") or {}) if (DERIVED / "portre.json").exists() else {}


def portrait_src(mp: dict) -> str:
    """Where the page should ask for this person's picture — our own copy, or nothing at all.

    A 192×256 grey WebP of about three kilobytes, against the forty the API serves in colour. The path is
    root-absolute because the same picture is drawn from four directory depths.

    This used to fall back to the record's own URL for anyone with no local copy, on the reasoning that a
    person added since the last render should still have a face. Two things were wrong with that. It made the
    reader's browser call parlament.hu — on 59 pages — from a site whose whole position is that a visit is
    known to nobody but this project's own log, and no page said so. And it did not even work: of the 22
    people it applied to, 21 of those URLs answer 404, so the browser made a third-party request to be told
    nothing, and `onerror` quietly removed the image. The honest version of "we have no picture of this
    person" is no picture.

    A Commons file for a non-MP government member is a different case and stays: it is a deliberate,
    licensed inclusion with its author printed beside it."""
    azon = mp.get("p_azon")
    if azon and azon in PORTRAITS:
        return f"/assets/portre/{azon}.webp"
    url = mp.get("photo_url") or ""
    return url if "wikimedia.org" in url or "wikipedia.org" in url else ""


def portrait_html(mp: dict, cls: str = "", alt: bool = False) -> str:
    """A portrait, lazily, without a referrer, in the site's black-and-white treatment, attributed in the title.
    Ours is already grey and already the size it is drawn at; the stylesheet's contrast and brightness sit on top so
    a local copy and a remote one look alike. parlament.hu for the members it photographs (the record's <fenykep>,
    195×260); a Wikimedia Commons file with its author and licence for the House's non-MP members, whom
    parlament.hu does not photograph. Empty when there is no picture at all.

    The alt text is empty by default, and that is the accessible choice rather than a lazy one. Everywhere this
    is used, the person's name is written beside the picture — so a name in the alt makes a screen reader say
    it twice, once as an image and once as the text, which is noise pretended to be help. `alt=True` is for
    the one case where the picture stands alone with no name next to it."""
    src = portrait_src(mp)
    if not src:
        return ""
    klass = ("portrait " + cls).strip()
    credit = mp.get("photo_credit") or "fénykép: parlament.hu"
    local = src.startswith("/assets/")
    w, h = (192, 256) if local else (195, 260)
    text = f'{esc(mp.get("name") or "")} arcképe' if alt else ""
    return (f'<img class="{klass}" src="{esc(src)}" alt="{text}" width="{w}" height="{h}" loading="lazy" decoding="async" '
            f'referrerpolicy="no-referrer" title="{esc(credit)}" onerror="this.remove()">')


def portrait_figure(mp: dict) -> str:
    """The hero portrait with its source written under it. The credit used to live only in the image's title,
    which a phone never shows and a mouse shows only on a hover; parlament.hu's terms ask for the source to be
    named, and a name nobody can see is not named. If the image fails to load, the caption goes with it."""
    img = portrait_html(mp, "hero")
    if not img:
        return ""
    credit = mp.get("photo_credit") or "fénykép: parlament.hu"
    img = img.replace('onerror="this.remove()"', 'onerror="this.parentNode.remove()"')
    return f'<figure class="pfig">{img}<figcaption>{esc(credit)}</figcaption></figure>'


def ext_url(u: str | None) -> str:
    """An outbound link, http(s) only: a bare host gets https://, anything with another scheme is dropped."""
    u = (u or "").strip()
    if not u:
        return ""
    if re.match(r"^https?://", u, re.I):
        return u
    if re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I):
        return ""
    return "https://" + u


def hu_the(n: int) -> str:
    """"a" or "az" before a Hungarian ordinal, which depends on how the number is said, not how it is written.

    1 is "első", 5 "ötödik", 1000 "ezredik" — all vowels — and so is anything whose reading starts with one of
    them: 1000, 1500, 500. "a 1." is the kind of slip a reader notices immediately and a builder never does."""
    t = str(abs(int(n)))
    if t[0] == "5" or t[0] == "1" and len(t) in (1, 4, 7):
        return "az"
    return "a"


def hu_dec(x, places: int = 2) -> str:
    """A decimal with the Hungarian comma: 0.87 → '0,87'."""
    return "—" if x is None else f"{x:.{places}f}".replace(".", ",")


def hu_money(n: int) -> str:
    """A forint amount that may be negative: the same grouping, with a real minus sign."""
    return ("\u2212" if n < 0 else "") + hu_num(abs(n))


def hu_num(n) -> str:
    """31 402 — thousands with a non-breaking space, as Hungarian prints them."""
    return f"{n:,}".replace(",", "\u00a0") if isinstance(n, int) else str(n)


def site_totals() -> dict:
    """What the whole site holds, computed once from every cycle's derived inputs: cycles, the span of dates,
    votes, roll calls, disagreements, and the union of the rosters. Numbers here are only ever what is loaded."""
    if _TOTALS:
        return _TOTALS
    cycles = available_cycles()
    votes = rolls = disagreements = 0
    starts, ends, people = [], [], set()
    per_cycle: dict[int, dict] = {}
    for c in cycles:
        sfx = "" if c == CURRENT_CYCLE else f"_ckl{c}"
        fl = load_json(DERIVED / f"first_light{sfx}.json")
        idx = load_json(DERIVED / f"votes_index{sfx}.json")
        votes += fl["votes"]
        # a roll call is a vote whose record names the members: before 1998 the API prints none (empty <nev_szerint>)
        n_rolls = sum(1 for v in idx["votes"] if (v.get("position_counts") or {}) and sum((v.get("position_counts") or {}).values()) > 0)
        rolls += n_rolls
        disagreements += len(idx.get("disagreements") or [])
        starts.append(fl["window"]["from"]); ends.append(fl["window"]["to"])
        mp_path = DERIVED / f"mps{sfx}.json"
        roster = load_json(mp_path)["mps"] if mp_path.exists() else {}
        people |= set(roster)
        per_cycle[c] = {"votes": fl["votes"], "roll_calls": n_rolls, "from": fl["window"]["from"], "to": fl["window"]["to"],
                        "people": len(roster), "sitting_days": (fl.get("sitting_days") or {}).get("count") or 0,
                        "disagreements": len(idx.get("disagreements") or []), "last_sync_at": idx.get("last_sync_at")}
    _TOTALS.update({"cycles": cycles, "from": min(starts), "to": max(ends), "votes": votes, "roll_calls": rolls,
                    "disagreements": disagreements, "people": len(people), "per_cycle": per_cycle})
    return _TOTALS


def load_inputs(cycle: int = CURRENT_CYCLE) -> dict:
    sfx = "" if cycle == CURRENT_CYCLE else f"_ckl{cycle}"
    idx = load_json(DERIVED / f"votes_index{sfx}.json")
    store = load_json(DERIVED / f"votes_positions{sfx}.json")
    fl = load_json(DERIVED / f"first_light{sfx}.json")
    plan = json.loads(SEATING.read_text(encoding="utf-8")) if (cycle == CURRENT_CYCLE and SEATING.exists()) else None   # seats are present-tense in the API
    mps_path = DERIVED / f"mps{sfx}.json"
    mps = load_json(mps_path)["mps"] if mps_path.exists() else {}
    facs = factions(cycle)
    sp_path = DERIVED / f"speeches{sfx}.json"
    speeches = load_json(sp_path) if (sp_path.exists() or sp_path.with_suffix(".json.gz").exists()) else None   # the cycle's speech lists, when synced
    tx_path = DERIVED / f"speech_texts{sfx}.json"
    texts = load_json(tx_path) if (tx_path.exists() or tx_path.with_suffix(".json.gz").exists()) else None      # the fetched texts, when any
    cm_path = DERIVED / "committees.json"
    committees = load_json(cm_path) if (cycle == CURRENT_CYCLE and cm_path.exists()) else None                     # the API's committees are present-tense
    sz_path = DERIVED / "szoszolok.json"
    szoszolok = load_json(sz_path) if (cycle == CURRENT_CYCLE and sz_path.exists()) else None                      # so is the spokesperson list
    km_path = DERIVED / "kormany.json"
    kormany = load_json(km_path) if (cycle == CURRENT_CYCLE and km_path.exists()) else None                        # the ministerial bench's non-MP members
    ipf = DERIVED / "idealpoints.json"
    idealpoints = load_json(ipf) if ipf.exists() else {}
    sbf = DERIVED / "search_bench.json"
    search_bench = load_json(sbf) if sbf.exists() else {}
    pqf = DERIVED / "parquet.json"
    parquet = load_json(pqf) if pqf.exists() else {}
    rc_path = DERIVED / "receipt.json"
    receipt = load_json(rc_path) if rc_path.exists() else {}
    fs_path = DERIVED / "faction_switches.json"
    switches = load_json(fs_path) if fs_path.exists() else {}
    ec_path = DERIVED / "echo.json"
    echo = ((load_json(ec_path).get("cycles") or {}).get(str(cycle)) or {}) if ec_path.exists() else {}
    ir_path = DERIVED / "iromany_records.json"
    bill_recs = ((load_json(ir_path).get("records") or {}) if (cycle == CURRENT_CYCLE and ir_path.exists()) else {})  # motion records: current cycle only, izon is per-cycle
    # Also keyed by the bare number, because that is what a page is named after and what the roll calls carry. The
    # record's own key is the full motion number ("T/122"), and 15 motions are reached only through amendment-
    # numbered votes ("122/3"), so their derived label was a bare integer that matched no record: those pages have
    # been showing a number where the title belongs, and no road panel at all.
    bill_recs_by_num = {int(r["szam_parsed"]["number"]): r for r in bill_recs.values()
                        if isinstance((r.get("szam_parsed") or {}).get("number"), int)}
    # Plain-language summaries of the current cycle's bills (scripts/summarize_bills.py). Only those that passed
    # every check are printed; one flagged for review stays in the file and off the site.
    os_path = DERIVED / "osszefoglalok.json"
    summaries = ({k: v for k, v in load_json(os_path).items() if v.get("status") == "ok" and v.get("summary")}
                 if (cycle == CURRENT_CYCLE and os_path.exists()) else {})
    inp = {"idx": idx, "store": store, "fl": fl, "plan": plan, "facs": facs, "mps": mps, "speeches": speeches, "texts": texts, "committees": committees, "szoszolok": szoszolok, "kormany": kormany, "echo": echo, "switches": switches, "receipt": receipt, "parquet": parquet, "search_bench": search_bench, "idealpoints": idealpoints, "bill_recs": bill_recs, "bill_recs_by_num": bill_recs_by_num, "summaries": summaries,
           "by_ts": {v["ts"]: v for v in idx["votes"]}, "order": [v["ts"] for v in idx["votes"]]}
    inp["alignment"] = compute_alignment(inp)
    inp["cycle"] = cycle
    inp["closed"] = cycle != CURRENT_CYCLE
    inp["archive"] = cycle <= ARCHIVE_MAX_CYCLE                              # light pages: the roll calls live in adatok/ and the database
    inp["base_depth"] = 1                                                    # every cycle's tree is one level below the site root
    inp["cycles"] = available_cycles()
    # the same person in the other cycles' rosters, for cross-links between an MP's pages
    inp["also_in"] = {}
    for c in inp["cycles"]:
        if c == cycle:
            continue
        other = DERIVED / ("mps.json" if c == CURRENT_CYCLE else f"mps_ckl{c}.json")
        if other.exists():
            inp["also_in"][c] = set(load_json(other)["mps"])
    return inp


CAST = ("igen", "nem", "tartozkodott")
ECHO_WORDS = 30            # scripts/derive_echo.py --words; the page states it, so it lives in one place


def compute_alignment(inp: dict) -> dict:
    """One pass over every roll call: per vote the faction pluralities, per MP the record.

    Definitions (also printed on the pages): an MP voted *with* their faction when their cast
    position (igen / nem / tartózkodott) equals the plurality of the faction's cast positions in
    that vote; *against* when it differs; positions that are not a cast vote (jelen, nem szavazott;
    nem szavazott; előre bejelentett hiányzó) are participation, not alignment. A quorum check
    (jelenlét megállapítása) counts as participation only: nobody is with or against a faction there.
    """
    st = inp["store"]
    codes = st["codes"]
    per_mp: dict[str, dict] = {}
    plur_by_vote: dict[str, dict[str, tuple[str, int, int]]] = {}
    for ts in inp["order"]:
        rows = st["positions"].get(ts) or []
        if not rows:
            continue
        v = inp["by_ts"][ts]
        by_f: dict[str, dict[str, int]] = {}
        expanded = []
        for key, fi, code in rows:
            f = st["factions"][fi]
            pos = codes.get(code, code)
            expanded.append((key, f, pos))
            if pos in CAST:
                by_f.setdefault(f, {}).setdefault(pos, 0)
                by_f[f][pos] += 1
        plur = {}
        if v.get("kind") != "jelenlet":                        # a quorum check is presence, not a position: no with/against
            for f, c in by_f.items():
                pos, n = max(c.items(), key=lambda kv: kv[1])
                if sum(1 for v in c.values() if v == n) > 1:
                    continue                                   # a tie is no plurality: nobody is with or against it
                plur[f] = (pos, n, sum(c.values()))
        plur_by_vote[ts] = plur
        for key, f, pos in expanded:
            rec = per_mp.setdefault(key, {"votes": [], "counts": {}, "with": 0, "against": 0, "cast": 0, "in_roll": 0})
            rec["in_roll"] += 1
            rec["counts"][pos] = rec["counts"].get(pos, 0) + 1
            fp = plur.get(f)
            align = None
            if pos in CAST:
                rec["cast"] += 1
                if fp and fp[2] > 0:
                    align = "with" if pos == fp[0] else "against"
                    rec[align] += 1
            rec["votes"].append({"ts": ts, "faction": f, "position": pos, "faction_plurality": fp[0] if fp else None,
                                 "align": align, "kind": v["kind"], "secret": v.get("secret")})
    return {"per_mp": per_mp, "plurality_by_vote": plur_by_vote}


def vote_view(inp: dict, ts: str) -> dict:
    """The row from votes_index + its expanded roll call — the one shape every renderer reads."""
    v = dict(inp["by_ts"][ts])
    st = inp["store"]
    rows = st["positions"].get(ts) or []
    codes = st["codes"]
    positions = []
    for key, fi, code in rows:
        azon = key if key in st["members"] else None
        name = st["members"][key]["name"] if azon else key
        positions.append({"mp_azon": azon, "name": name, "faction": st["factions"][fi], "position": codes.get(code, code)})
    v["positions"] = positions
    v["roll_call_available"] = bool(positions)
    return v


# -- seat chart -------------------------------------------------------------------------------

def hemicycle_layout(n: int, rows: int = 7, r0: float = 78.0, gap: float = 17.0) -> list[dict]:
    """Fallback layout: concentric semicircular rows, seats per row ∝ radius, ordered left→right then inner→outer."""
    radii = [r0 + i * gap for i in range(rows)]
    total = sum(radii)
    per = [round(n * r / total) for r in radii]
    s, i = sum(per), rows - 1
    while s < n:
        per[i] += 1; s += 1
    while s > n:
        if per[i] > 1:
            per[i] -= 1; s -= 1
        else:
            i -= 1
    seats = []
    for row, (r, k) in enumerate(zip(radii, per)):
        for j in range(k):
            a = math.pi - (j / (k - 1) if k > 1 else 0.5) * math.pi
            seats.append({"cx": round(r * math.cos(a), 2), "cy": round(-r * math.sin(a), 2), "angle": a, "row": row})
    seats.sort(key=lambda p: (-p["angle"], p["row"]))
    return seats[:n]


def _node(cx: float, cy: float, pos: str, c: str, k: float = 1.0) -> str:
    """One MP as a glyph; `k` scales the 5.2-unit design radius to the layout's seat pitch."""
    R, r, d, sw, sw1 = 5.2 * k, 4.6 * k, 2.2 * k, 1.6 * k, 1.0 * k
    f = lambda v: f"{v:.2f}"
    if pos == "igen":
        return f'<circle cx="{cx}" cy="{cy}" r="{f(R)}" fill="{c}"/>'
    if pos == "nem":
        return f'<circle cx="{cx}" cy="{cy}" r="{f(r)}" fill="none" stroke="{c}" stroke-width="{f(sw)}"/>'
    if pos == "tartozkodott":
        return (f'<circle cx="{cx}" cy="{cy}" r="{f(r)}" fill="none" stroke="{c}" stroke-width="{f(sw)}"/>'
                f'<path d="M {f(cx-r)} {cy} A {f(r)} {f(r)} 0 0 1 {f(cx+r)} {cy} Z" fill="{c}"/>')
    if pos == "jelen_nem_szavazott":
        return f'<circle cx="{cx}" cy="{cy}" r="{f(r)}" fill="none" stroke="{c}" stroke-width="{f(sw)}" stroke-dasharray="{f(2.4*k)} {f(2*k)}"/>'
    if pos == "nem_szavazott":
        return f'<circle cx="{cx}" cy="{cy}" r="{f(r)}" fill="{c}" fill-opacity="0.35" stroke="{c}" stroke-opacity="0.6" stroke-width="{f(sw1)}"/>'
    if pos == "igazoltan_tavol":   # excused absence (cycle 42 onwards): the small dot inside a faint ring
        return (f'<circle cx="{cx}" cy="{cy}" r="{f(r)}" fill="none" stroke="{c}" stroke-opacity="0.5" stroke-width="{f(sw1)}"/>'
                f'<circle cx="{cx}" cy="{cy}" r="{f(d)}" fill="{c}" fill-opacity="0.6"/>')
    return f'<circle cx="{cx}" cy="{cy}" r="{f(d)}" fill="{c}" fill-opacity="0.6"/>'


def _annulus(ri: float, ro: float, a0: float, a1: float, cls: str) -> str:
    """An annular wedge between radii ri < ro and angles a0 → a1 (angles decrease left→right)."""
    return (f'<path d="M {ri*math.cos(a0):.1f} {-ri*math.sin(a0):.1f} L {ro*math.cos(a0):.1f} {-ro*math.sin(a0):.1f} '
            f'A {ro:.1f} {ro:.1f} 0 0 1 {ro*math.cos(a1):.1f} {-ro*math.sin(a1):.1f} L {ri*math.cos(a1):.1f} {-ri*math.sin(a1):.1f} '
            f'A {ri:.1f} {ri:.1f} 0 0 0 {ri*math.cos(a0):.1f} {-ri*math.sin(a0):.1f} Z" class="{cls}"/>')


def room_floor(geo: dict) -> str:
    """The room under the seats: each sector's floor with its row guides, and the front-bench band."""
    if "sector_wedges_rad" not in geo:
        return ""
    gap, r0, r_out = geo["row_gap"], geo["r0"], geo["outer_radius"]
    out = []
    for sec, (a0, a1) in geo["sector_wedges_rad"].items():
        out.append(_annulus(r0 - gap * 0.55, r_out + gap * 0.55, a0, a1, "floor"))
        for row in range(1, geo["max_row"] + 1):
            rr = r0 + (row - 1) * gap
            out.append(f'<path d="M {rr*math.cos(a0):.1f} {-rr*math.sin(a0):.1f} A {rr:.1f} {rr:.1f} 0 0 1 {rr*math.cos(a1):.1f} {-rr*math.sin(a1):.1f}" class="rowline"/>')
    fb, fs = geo["front_bench_radius"], geo["front_bench_span_rad"]
    a0, a1 = math.pi / 2 + fs / 2, math.pi / 2 - fs / 2
    out.append(_annulus(fb - gap * 0.5, fb + gap * 0.5, a0, a1, "floor"))
    out.append(f'<path d="M {fb*math.cos(a0):.1f} {-fb*math.sin(a0):.1f} A {fb} {fb} 0 0 1 {fb*math.cos(a1):.1f} {-fb*math.sin(a1):.1f}" class="rowline"/>')
    return "".join(out)


PODIUM = '<path d="M -11 0 A 11 11 0 0 1 11 0 L 11 3 L -11 3 Z" class="rostrum"/><path d="M -6 -3 A 6 6 0 0 1 6 -3 L 6 0 L -6 0 Z" class="rostrum hi"/>'

HOUSE_OFFICES = {"az Országgyűlés elnöke": "elnök", "az Országgyűlés alelnöke": "alelnök", "jegyző": "jegyző", "háznagy": "háznagy"}


def presidium(mps: dict, on_day: str | None = None) -> dict[str, list[dict]]:
    """Who presides, from the records' dated <tisztseg> rows: {'elnök': [mp], 'alelnök': [...], 'jegyző': [...]} —
    the offices in force on `on_day` (today when None). The Speaker's platform is not a seat in the plan: the Speaker
    and the deputy Speakers keep their seats on the floor and take the chair in turn; the clerks (jegyzők) sit by the
    chair in rotation. So the drawing marks the platform with the office-holders rather than moving anyone's seat."""
    out: dict[str, list[dict]] = {v: [] for v in HOUSE_OFFICES.values()}
    for azon, mp in mps.items():
        for o in mp.get("offices") or []:
            role = HOUSE_OFFICES.get(o.get("office") or "")
            if not role:
                continue
            frm, to = o.get("from"), o.get("to")
            if on_day:
                if (frm and frm > on_day) or (to and to < on_day):
                    continue
            elif to:
                continue                                       # today: only the offices still in force
            out[role].append({"azon": azon, "name": mp["name"], "faction": mp.get("faction"), "from": frm, "to": to})
    for lst in out.values():
        lst.sort(key=lambda m: name_key(m["name"]))
    return out


def podium_svg(pres: dict[str, list[dict]] | None, facs: list[dict], k: float = 1.0, width: float = 44.0) -> str:
    """The Speaker's platform with its office-holders — a dais the width of the aisle between the bench's arms, the
    Speaker's chair centred and forward on a marked place, the deputy Speakers in an open arc behind, each in their
    faction colour and each a real seat group (hover/click as on the floor; the member's floor seat lights with it).
    Without data, the bare platform. The dais is furniture: it takes the room's scale (`width`), not the glyph's;
    the dots take the floor seats' own size (`k`), so the same people carry the same mark. Nothing is moved — these
    members are drawn on the floor too; this says who may take the chair."""
    if not pres or not (pres.get("elnök") or pres.get("alelnök")):
        return PODIUM
    colour = {f["id"]: f["colour"] for f in facs}
    speaker = pres.get("elnök") or []
    deps = pres.get("alelnök") or []
    # the same person carries the same mark wherever they are drawn, so a chair on the dais is a floor seat's dot
    # (5.2·k, the "igen" glyph) and not a smaller token. The dais is then sized to hold them: wide enough that the
    # deputies' arc keeps a seat's worth of air between neighbours, tall enough that the arc sits inside its edge.
    r = 5.2 * k
    pitch = 2 * r + 3.4 * k                                        # neighbouring chairs keep a third of a seat apart
    span = max(len(deps) - 1, 0) * pitch                           # the arc's width, centre of the first to the last
    W = max(width / 2, span / 2 + r * 1.75)                        # …and the dais holds it with a margin
    H = max(width * 0.42, r * 6.2)
    parts = [f'<path d="M {-W:.1f} 3 L {-W:.1f} {-H * 0.6:.1f} Q 0 {-H:.1f} {W:.1f} {-H * 0.6:.1f} L {W:.1f} 3 Z" class="rostrum"/>',
             f'<path d="M {-W + 1.4:.1f} 3 L {-W + 1.4:.1f} {-H * 0.6 + 0.8:.1f} Q 0 {-H + 1.4:.1f} {W - 1.4:.1f} {-H * 0.6 + 0.8:.1f} L {W - 1.4:.1f} 3 Z" class="rostrum edge"/>']
    def dot(m, cx, cy, role):
        c = colour.get(m.get("faction") or "", "#8a8a8a")
        return (f'<g class="seat pres" tabindex="-1" data-az="{esc(m["azon"])}" data-f="{esc(m.get("faction") or "")}" data-role="{esc(role)}" aria-label="{esc(m["name"])} — az Országgyűlés {esc(role)}e">'
                f'<title>{esc(m["name"])} ({esc(m.get("faction") or "")}) — az Országgyűlés {esc(role)}e · az elnöki emelvény</title>'
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{c}"/>'
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r * 1.8:.2f}" class="hit"/></g>')
    # the deputies: an open arc along the dais' back edge, left to right in the order the records list them
    n = len(deps)
    for i, m in enumerate(deps):
        t = (i / (n - 1) - 0.5) if n > 1 else 0.0                 # -0.5 … 0.5
        x = t * span
        y = -H * 0.40 - (H * 0.16) * (1 - (2 * t) ** 2)           # inside the dais, bowing up with its back edge
        parts.append(dot(m, x, y, "alelnök"))
    # the Speaker's chair: centred, forward of the arc, on a marked place just larger than the mark itself
    for m in speaker:
        box = r * 2.6
        parts.append(f'<rect x="{-box / 2:.2f}" y="{-H * 0.17 - box / 2:.2f}" width="{box:.2f}" height="{box:.2f}" rx="{box * 0.22:.2f}" class="rostrum hi"/>')
        parts.append(dot(m, 0, -H * 0.17, "elnök"))
    return "".join(parts)


def _seat_group(pos: str, faction: str, azon: str | None, align: str | None, title: str, node: str, ring_r: float, k: float, hit_r: float | None = None) -> str:
    """One interactive seat: an invisible hit circle the size of the whole seat cell (so hovering near the dot
    is hovering the dot), data hooks for the inspector and filters, and a white ring when
    the MP voted against their faction. The hover glow is the hit circle's own fill, not a CSS filter."""
    cx, cy = node_cx(node), node_cy(node)
    ring = f'<circle cx="{cx}" cy="{cy}" r="{ring_r:.2f}" class="against"/>' if align == "against" else ""
    hit = f'<circle cx="{cx}" cy="{cy}" r="{(hit_r if hit_r else 5.2 * k * 1.7):.2f}" class="hit"/>'
    attrs = f'class="seat" data-pos="{pos}" data-f="{html.escape(faction or "")}"' + (f' data-az="{html.escape(azon)}"' if azon else "") + (f' data-al="{align}"' if align else "") + ' tabindex="-1"'
    return f'<g {attrs}><title>{title}</title>{hit}{ring}{node}</g>'


def node_cx(node: str) -> str:
    return re.search(r'cx="([^"]+)"', node).group(1)


def node_cy(node: str) -> str:
    return re.search(r'cy="([^"]+)"', node).group(1)


def seat_svg_real(view: dict, facs: list[dict], plan: dict, align: dict | None = None, szoszolok: dict | None = None,
                  kormany: dict | None = None, pres: dict | None = None) -> tuple[str, dict]:
    """The reconstructed chamber: every voting MP at their (sector,row,seat). Returns (svg, info).

    `szoszolok`: (sector,row,seat) → the nationality spokesperson holding that seat. No roll call ever names them —
    they may not vote — so their seats stay outlines here, but the outline says whose seat it is instead of "üres"."""
    colour = {f["id"]: f["colour"] for f in facs}
    coords = plan["coords"]; geo = plan["geometry"]
    k = geo.get("node_radius", 5.2) / 5.2                       # glyphs sized to the plan's seat pitch, never overlapping
    align = align or {}
    ring_r = 5.2 * k * 1.55
    hit_r = geo.get("seat_pitch", 5.2 * k * 2) * 0.55            # the whole seat cell answers to the pointer
    parts, unplaced = [], []
    for m in view["positions"]:
        azon = m.get("mp_azon")
        c = colour.get(m["faction"] or "", "#8a8a8a")
        pos = m["position"]
        title = html.escape(f'{m["name"]} ({m["faction"]}) — {POSITION_LABEL.get(pos, pos)}')
        if azon and azon in coords:
            xy = coords[azon]
            place = "miniszteri pad" if xy.get("front_bench") else str(xy["sector"]) + ". szektor"
            where = " · " + place + ", " + str(xy["row"]) + ". sor, " + str(xy["seat"]) + ". szék"
            parts.append(_seat_group(pos, m["faction"], azon, align.get(azon), title + html.escape(where), _node(xy["x"], xy["y"], pos, c, k), ring_r, k, hit_r))
        else:
            unplaced.append(m)
    outlines = plan.get("seat_outlines")
    aisle = 44.0
    if outlines:
        # the platform sits in the mouth of the horseshoe: its width is the gap between the bench's two arms
        fb = [o for o in outlines if o["sector"] == geo.get("front_bench_sector")]
        if fb:
            aisle = max(26.0, (max(o["x"] for o in fb) - min(o["x"] for o in fb)) * 0.62)
        # parlament.hu's own floor plan: every seat's outline is the floor; empty seats stay outlines
        occupied = {(c["sector"], c["row"], c["seat"]) for c in coords.values()}
        sz = szoszolok or {}
        km = kormany or {}
        def _empty_title(o):
            key = (o["sector"], o["row"], o["seat"])
            if key in occupied:
                return ""
            place = "miniszteri pad" if o["sector"] == geo.get("front_bench_sector") else f'{o["sector"]}. szektor, {o["row"]}. sor'
            r = sz.get(key)
            if r:
                return f'<title>{html.escape(r["name"] or "")} — {html.escape(r["nationality"] or "")} nemzetiségi szószóló, nem szavaz · {html.escape(place)}, {o["seat"]}. szék</title>'
            g = km.get(key)
            if g:
                return f'<title>{html.escape(g["name"] or "")} — {html.escape(g.get("office") or "kormánytag")}, nem képviselő, nem szavaz · {html.escape(place)}, {o["seat"]}. szék</title>'
            return f'<title>üres hely · {html.escape(place)}, {o["seat"]}. szék</title>'
        empties = "".join(
            f'<polygon points="{o["points"]}" class="seatshape{" occ" if (o["sector"], o["row"], o["seat"]) in occupied else ""}">'
            + _empty_title(o) + '</polygon>' for o in outlines)
        W = max(abs(geo["x_min"]), abs(geo["x_max"])) + 22
        R = -geo["y_min"] + 10
        labels = []
        for sec, (ax, ay) in geo["sector_label_anchors"].items():
            if int(sec) == geo.get("front_bench_sector"):
                continue
            labels.append(f'<text x="{ax}" y="{ay}" class="seclabel" text-anchor="middle" dominant-baseline="middle">{sec}</text>')
        floor = []
        fx, fy = geo["sector_label_anchors"].get(str(geo.get("front_bench_sector")), (0, -40))
        arc = f'<text x="{fx}" y="{fy}" class="seclabel s" text-anchor="middle">miniszteri pad</text>'
    else:
        # the estimated geometry: numbers a row skips are the empty seats, drawn faint
        empties = "".join(f'<circle cx="{e["x"]}" cy="{e["y"]}" r="{4.6*k:.2f}" class="seat-empty"><title>üres hely · '
                          + ("miniszteri pad" if e.get("front_bench") else f'{e["sector"]}. szektor, {e["row"]}. sor') + f', {e["seat"]}. szék</title></circle>'
                          for e in plan.get("empty_seats") or [])
        R = geo["outer_radius"] + 12
        W = R + 20                                                    # half-width of the drawing
        labels = []
        for sec, (a0, a1) in geo["sector_wedges_rad"].items():
            mid = (a0 + a1) / 2
            labels.append(f'<text x="{R*math.cos(mid):.1f}" y="{-R*math.sin(mid):.1f}" class="seclabel" text-anchor="middle" dominant-baseline="middle">{sec}</text>')
        floor = [room_floor(geo)]
        arc = '<text x="0" y="-13" class="seclabel s" text-anchor="middle">miniszteri pad</text>'
    # MPs the plan cannot place: a small labelled tray, bottom left, outside the room
    tray = ""
    if unplaced:
        x0, y0 = -W + 8, 14
        tray = f'<text x="{x0:.1f}" y="{y0 - 4:.1f}" class="seclabel s">ülőhely nélkül</text>'
        for i, m in enumerate(unplaced):
            c = colour.get(m["faction"] or "", "#8a8a8a")
            why = "azonosítatlan név" if not m.get("mp_azon") else "nincs ülőhely a képviselői adatlapon (a mandátum azóta megszűnt)"
            tray += _seat_group(m["position"], m["faction"], m.get("mp_azon"), align.get(m.get("mp_azon") or ""),
                                f'{html.escape(m["name"])} ({html.escape(m["faction"] or "")}) — {POSITION_LABEL.get(m["position"], m["position"])} · {why}',
                                _node(x0 + 3 + i * 6, y0 + 3, m["position"], c, k), ring_r, k, hit_r)
    svg = (f'<svg viewBox="{-W:.0f} -{R+8:.0f} {2*W:.0f} {R+30:.0f}" role="group" aria-label="Az ülésterem rekonstruált ülésrendje: {len(view["positions"])} képviselő, frakció és szavazat szerint">'
           + "".join(floor) + arc + podium_svg(pres, facs, k, aisle) + '<text x="0" y="9" class="seclabel s" text-anchor="middle">elnöki emelvény</text>'
           + "".join(labels) + empties + "".join(parts) + tray + '</svg>')
    return svg, {"placed": len(view["positions"]) - len(unplaced), "unplaced": len(unplaced), "seated_total": plan["seated"], "empty": len(plan.get("empty_seats") or []),
                 "seats_in_plan": len(outlines) if outlines else None}


def _seat_cell(cx: float, cy: float, angle: float, w: float, h: float) -> str:
    """One seat of the floor, drawn like the real plan's outline: a small rounded cell turned to face the platform."""
    deg = math.degrees(math.atan2(-math.cos(angle), -math.sin(angle)))
    return (f'<rect x="{-w / 2:.2f}" y="{-h / 2:.2f}" width="{w:.2f}" height="{h:.2f}" rx="{min(w, h) * 0.22:.2f}" class="seatshape occ" '
            f'transform="translate({cx:.2f} {cy:.2f}) rotate({deg:.1f})"/>')


def seat_svg_fallback(view: dict, facs: list[dict], align: dict | None = None, pres: dict | None = None) -> str:
    order = {f["id"]: f["sort_order"] for f in facs}
    colour = {f["id"]: f["colour"] for f in facs}
    pos_rank = {p: i for i, p in enumerate(POSITION_ORDER)}
    members = sorted(view["positions"], key=lambda p: (order.get(p["faction"] or "", 999), pos_rank.get(p["position"], 9), name_key(p["name"])))
    seats = hemicycle_layout(len(members))
    align = align or {}
    # glyphs sized to the layout's own pitch: 199 seats sit comfortably at the design size, 386 do not
    dmin = 12.0
    for i, a in enumerate(seats):
        for b in seats[max(0, i - 3):i]:
            d = math.hypot(a["cx"] - b["cx"], a["cy"] - b["cy"])
            if 0 < d < dmin:
                dmin = d
    k = min(1.0, dmin / 12.4)
    # the floor first, so the glyphs sit in seats — the same reading as the reconstructed chamber, only the placement
    # is ours (faction, then vote), which the note under the drawing says
    cells = "".join(_seat_cell(seat["cx"], seat["cy"], seat["angle"], dmin * 1.04, dmin * 0.9) for seat in seats[:len(members)])
    parts = []
    for seat, m in zip(seats, members):
        c = colour.get(m["faction"] or "", "#8a8a8a")
        title = html.escape(f'{m["name"]} ({m["faction"]}) — {POSITION_LABEL.get(m["position"], m["position"])}')
        parts.append(_seat_group(m["position"], m["faction"], m.get("mp_azon"), align.get(m.get("mp_azon") or ""), title,
                                 _node(seat["cx"], seat["cy"], m["position"], c, k), 5.2 * k * 1.55, k, dmin * 0.55))
    return ('<svg viewBox="-200 -200 400 222" role="group" aria-label="Ülésrend-diagram: minden képviselő egy helyen, frakciónként és szavazat szerint">'
            + podium_svg(pres, facs, k) + '<text x="0" y="9" class="seclabel s" text-anchor="middle">elnöki emelvény</text>'
            + cells + "".join(parts) + '</svg>')


# -- helpers ----------------------------------------------------------------------------------

def hu_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{y}. {HU_MONTHS[int(m)-1]} {int(d)}."


def rule_short(rule: str | None) -> str:
    return {"egyszeru": "egyszerű", "abszolut": "abszolút (összes ½)", "ketharmad_jelenlevo": "⅔ jelenlévők",
            "ketharmad_osszes": "⅔ összes", "negyotod_jelenlevo": "⅘ jelenlévők", "negyotod_osszes": "⅘ összes",
            "relativ": "relatív"}.get(rule or "", "—")


def esc(s) -> str:
    return html.escape("" if s is None else str(s))


def result_badge(v: dict) -> str:
    if v.get("passed") is True:
        return '<span class="badge ok">Elfogadva</span>'
    if v.get("passed") is False:
        return '<span class="badge no">Elutasítva</span>'
    return f'<span class="badge mid">{esc(v.get("result_raw"))}</span>'


# -- CSS / JS ---------------------------------------------------------------------------------

CSS = """
/* Readability (2026-11): body text was 14px at weight 300, grey on near-black, and the labels and sub-lines
   9-10px. Pretty, and tiring on a phone in daylight. Body is now 15px at 400, every HTML size under 12px moved
   up a step (9→10.5, 10→11), the three secondary greys one shade lighter. Text drawn inside the charts' SVGs
   is in viewBox units and was left alone.
   Type scale (2026-11): those steps left nineteen sizes, most of them half a pixel apart. Every HTML size is now
   one of eight — 11 labels · 13 secondary and tables · 15 body and running prose · 17 ledes · 22 titles ·
   30 big numbers · 40 headings · 52 the landing's name. A new rule picks from these; a test holds the list. */
:root{--ease-out:cubic-bezier(.23,1,.32,1);--sz:#b9a06a;--bg:#050505;--panel:rgba(10,10,10,.9);--panel-deep:rgba(5,5,5,.95);--topbar:rgba(5,5,5,.9);--terminal:#000;
--border:#27272a;--border-hi:#3f3f46;--corner:#777;--text:#e4e4e7;--dim:#a1a1aa;--dim2:#9b9ba4;--dim3:#8d8d96;--dim4:#82828b;--line2:#18181b;--grid:rgba(255,255,255,.05);
--ok:#34d399;--okbg:rgba(16,185,129,.1);--okbd:rgba(16,185,129,.4);--bad:#f87171;--badbg:rgba(239,68,68,.1);--badbd:rgba(239,68,68,.4);--white:#fff;
--sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;--mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%;color-scheme:dark}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 var(--sans);-webkit-font-smoothing:antialiased;font-weight:400}
a{color:inherit;text-decoration:none}a:hover{color:var(--white)}
::-webkit-scrollbar{width:4px;height:4px}::-webkit-scrollbar-track{background:transparent}::-webkit-scrollbar-thumb{background:#3f3f46;border-radius:4px}
.mono{font-family:var(--mono);font-variant-numeric:tabular-nums}
.label{font-family:var(--mono);font-size:11px;letter-spacing:.3em;text-transform:uppercase;color:var(--dim2)}
[id]{scroll-margin-top:64px}
/* the save row the exporter injects: it exists only when a script runs, so it needs no gate — and it is
   not a toggle, so it carries no pressed state */
.figsave{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0 2px}
.figsave button{border:1px solid var(--border);background:transparent;color:var(--dim2);padding:5px 9px;
  font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;cursor:pointer}
.figsave button:hover,.figsave button:focus-visible{color:var(--white);border-color:var(--border-hi)}
.figsave .fs-note{font-family:var(--mono);font-size:11px;color:var(--dim3);letter-spacing:.05em}
@media print{.figsave{display:none}}
/* top bar */
.kz-topbar{position:sticky;top:0;z-index:20;height:48px;border-bottom:1px solid var(--border);background:var(--topbar);backdrop-filter:blur(6px);display:flex;align-items:center;justify-content:space-between;gap:16px;padding:0 16px;font-family:var(--mono);font-size:11px;letter-spacing:.2em;text-transform:uppercase}
.kz-topbar .l{display:flex;align-items:center;gap:14px;min-width:0;flex:1 1 auto}.kz-topbar .r{display:flex;align-items:center;gap:14px;flex:0 0 auto;white-space:nowrap}
.kz-topbar .brand{display:flex;align-items:center;gap:10px;color:var(--white);font-weight:500;letter-spacing:.35em;flex-shrink:0}
.kz-topbar .brand i{width:8px;height:8px;background:var(--white);display:inline-block;transition:box-shadow .2s}.kz-topbar .brand:hover i{box-shadow:0 0 8px rgba(255,255,255,.8)}
.kz-topbar .sep{width:1px;height:16px;background:var(--border)}
.kz-topbar nav{display:flex;align-items:center;gap:8px;min-width:0;color:var(--dim2);white-space:nowrap}.kz-topbar nav a,.kz-topbar nav .cur{min-width:0;overflow:hidden;text-overflow:ellipsis}.kz-topbar nav a:hover{color:var(--white)}.kz-topbar nav .cur{color:var(--white)}.sl{color:var(--border-hi)}
.kz-topbar .kv{color:var(--dim2);white-space:nowrap}.kz-topbar .kv b{color:#d4d4d8;font-weight:400;margin-left:6px}.kz-topbar .cyc a{margin-left:2px;padding:6px 4px;display:inline-block}.kz-topbar .cyc a:hover{color:var(--white)}
.kz-topbar .dot{width:6px;height:6px;border-radius:50%;background:#52525b;display:inline-block;margin-right:6px}
@media(max-width:900px){.kz-topbar nav[aria-label="Útvonal"] a,.kz-topbar nav[aria-label="Útvonal"] .sl{display:none}
/* The scrolling strip and the shrinkable right group were written for phones and stopped at 600px, so between
   600 and 900 the bar was rigid and pushed the whole document sideways — 54px on a cycle page, and 138 once the
   umbrella pages traded "Ciklus" for the longer "Ugrás a ciklusra". A tablet is where nobody looked. The fix is
   not a new mechanism, it is the existing one applied at the width where it is actually needed. */
.kz-topbar .r{flex:0 1 auto;min-width:0}
.kz-topbar .cyc{overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch;
  mask-image:linear-gradient(to right,#000 calc(100% - 14px),transparent)}
.kz-topbar .cyc::-webkit-scrollbar{display:none}
.kz-topbar .cyc .hide-xs{display:none}}@media(max-width:760px){.kz-topbar .hide-sm{display:none}}/* Under 600px the bar used to hide every cycle but the current one, which saved room by removing the only way to
   reach the other nine: nine links measured 0x0 on a phone. They stay, as a strip that scrolls inside the bar if
   it must. The separators go instead — they cost width and carry nothing — and each link becomes a target the
   full 48px height of the bar, with the current cycle underlined rather than merely brighter. */
@media(max-width:600px){.kz-topbar .hide-xs{display:none}.kz-topbar .kv.sync{display:none}.kz-topbar .r{flex:0 1 auto;min-width:0}
/* The breadcrumb's links already go at 900px; below 600 the current crumb goes too. Its nav shrinks to zero
   width but does not clip, so the crumb painted straight over the cycle strip — and it is the one label on
   the page that is pure repetition: the <h1> two lines below says the same thing. */
.kz-topbar nav[aria-label="Útvonal"]{display:none}
.kz-topbar .cyc{overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch;mask-image:linear-gradient(to right,#000 calc(100% - 14px),transparent)}
.kz-topbar .cyc::-webkit-scrollbar{display:none}
.kz-topbar .cyc .sl{display:none}
.kz-topbar .cyc a,.kz-topbar .cyc b{margin:0;padding:0 6px;min-width:26px;height:48px;display:inline-grid;place-items:center;vertical-align:top;font-weight:400}
/* "where you are" is a <b aria-current> on a cycle page and an <a class=near> on the landing, where no <b> is
   printed; .near means the two neighbouring cycles on a cycle page, so underlining it there would mark the
   wrong two. Hence the :has() guard rather than one rule for both. */
.kz-topbar .cyc b[aria-current]{color:var(--white);box-shadow:inset 0 -2px 0 currentColor}
.kz-topbar .cyc:not(:has(b[aria-current])) a.near{color:var(--white);box-shadow:inset 0 -2px 0 currentColor}}
/* main */
.kz-main{padding:20px 16px 16px;background-image:radial-gradient(var(--grid) 1px,transparent 1px);background-size:24px 24px;background-position:50%}
.wrap{max-width:1400px;margin:0 auto}
.crumbs{font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;color:var(--dim2);margin:0 0 10px}.crumbs a:hover{color:var(--white)}
/* the cycle page's head: the term as the title, the cycle's pages grouped at the side */
/* The nav sits on its own row at full width rather than beside the title. Four groups in the header's
   right half were 80px columns with "szoros szavazások" colliding into the next one; two by two fixed the
   collision by making the header two bands tall, which cost more than it bought. Full width is both: four
   comfortable columns, and one band instead of two. */
.cyc-head{display:grid;grid-template-columns:1fr;gap:16px 40px;align-items:start;padding:6px 0 18px;border-bottom:1px solid var(--border);margin-bottom:16px}
.cyc-title{max-width:78ch}
.cyc-title .kicker{display:block;font-family:var(--mono);font-size:11px;letter-spacing:.3em;text-transform:uppercase;color:var(--dim2);margin-bottom:8px}
.cyc-title h1{font-size:30px;line-height:1.1;letter-spacing:-.02em}.cyc-title .lede{margin-top:10px;max-width:58ch}
.cyc-nav{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px 28px;padding-top:2px}
.cyc-nav .grp{display:flex;flex-direction:column;gap:3px;font-family:var(--mono);font-size:13px;letter-spacing:.04em}
.cyc-nav .lbl{font-size:11px;letter-spacing:.25em;text-transform:uppercase;color:var(--dim3);margin-bottom:4px;padding-bottom:4px;border-bottom:1px solid var(--border)}
.cyc-nav a{color:var(--dim);padding:2px 0;border-bottom:1px solid transparent}.cyc-nav a:hover,.cyc-nav a:focus-visible{color:var(--white)}
@media(max-width:900px){.cyc-nav{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:600px){.cyc-nav{grid-template-columns:1fr 1fr}}
a:focus-visible,button:focus-visible,input:focus-visible,[tabindex]:focus-visible{outline:1px solid var(--dim);outline-offset:2px}
.hero-h{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px 18px;margin:0 0 6px}
.portrait{filter:grayscale(1) contrast(1.12) brightness(.92);border:1px solid var(--border);background:#111;object-fit:cover;display:block;flex:0 0 auto}
.portrait.hero{width:72px;height:96px}.portrait.thumb{width:27px;height:36px;vertical-align:middle;margin-right:8px;display:inline-block}.portrait.insp{width:48px;height:64px;float:left;margin:2px 12px 4px 0}
.pfig{margin:0;flex:none;display:flex;flex-direction:column;gap:4px}.pfig figcaption{font-family:var(--mono);font-size:11px;line-height:1.3;color:var(--dim2);max-width:120px;overflow-wrap:anywhere}.hero-h.withpic{align-items:flex-start;gap:14px}.hero-h.withpic>div{min-width:0}.hero-h.withpic h1{margin-top:2px}.hero-h.withpic .hero-meta{margin-top:6px}
td.withthumb{white-space:nowrap}td.withthumb a{vertical-align:middle}
/* The quiz: ten fieldsets of four radios. Plain form controls, so a keyboard and a screen reader get them for
   free; the result button is a script's, and appears only when the script does (.filters). */
.weeklist{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:12px;max-width:78ch}.weeklist li{padding-left:12px;border-left:1px solid var(--border-hi)}.weeklist a,.wk a{text-decoration:underline;text-underline-offset:3px}.weeklist .sub{display:block;color:var(--dim);font-size:13px;margin-top:2px}.weeklist .hero-meta{display:inline;margin-left:6px}
.quizq{border:1px solid var(--border);margin:0 0 10px;padding:10px 12px;background:rgba(0,0,0,.3);min-width:0}
.quizq legend{font-family:var(--sans);font-size:15px;color:var(--white);padding:0;float:left;width:100%;line-height:1.4}
.quizq .sub{clear:both;margin:0;padding:4px 0 8px;font-size:13px;color:var(--dim2)}.quizq .sub a{color:var(--dim);text-decoration:underline;text-decoration-color:var(--border-hi);text-underline-offset:2px}
.quizr{display:flex;flex-wrap:wrap;gap:6px 18px}.quizr label{font-family:var(--sans);font-size:15px;color:var(--text);display:inline-flex;align-items:center;gap:6px;min-height:26px;cursor:pointer}
.quizr input{accent-color:var(--white);width:16px;height:16px;margin:0}
.townhit{font-family:var(--sans);font-size:13px;color:var(--text);margin:8px 0;padding:8px 10px;border:1px solid var(--border);background:rgba(0,0,0,.3)}.townhit ul{margin:4px 0 0 18px;padding:0}.townhit .sub{color:var(--dim2);font-size:13px}
@media print{.portrait{filter:grayscale(1)}}
h1{margin:0;font-size:40px;font-weight:300;letter-spacing:-.03em;color:var(--white);line-height:1.05}
.lede{margin:6px 0 0;color:var(--dim);max-width:78ch;font-size:15px}
/* panels */
.panel{position:relative;background:var(--panel);border:1px solid var(--border);padding:16px 18px;margin-top:16px}
.panel.deep{background:var(--panel-deep)}
.kz-corner{position:absolute;width:16px;height:16px;border:0 solid var(--corner);pointer-events:none}
.kz-corner.tl{top:-1px;left:-1px;border-top-width:1px;border-left-width:1px}.kz-corner.tr{top:-1px;right:-1px;border-top-width:1px;border-right-width:1px}
.kz-corner.bl{bottom:-1px;left:-1px;border-bottom-width:1px;border-left-width:1px}.kz-corner.br{bottom:-1px;right:-1px;border-bottom-width:1px;border-right-width:1px}
.panel > h2{margin:0 0 10px;font-family:var(--mono);font-size:11px;letter-spacing:.3em;text-transform:uppercase;color:var(--dim2);font-weight:400;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
.panel > h2 .tag{color:var(--dim2);letter-spacing:.15em}
/* a panel that folds: the whole heading is the handle, a triangle says which way it is */
.fold>summary{list-style:none;cursor:pointer}.fold>summary::-webkit-details-marker{display:none}
.fold>summary>h2{margin:0;font-family:var(--mono);font-size:11px;letter-spacing:.3em;text-transform:uppercase;color:var(--dim2);font-weight:400;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
.fold>summary>h2 .tag{color:var(--dim2);letter-spacing:.15em}.fold[open]>summary>h2{margin-bottom:10px}
.fold>summary>h2>span:first-child::before{content:"▸";display:inline-block;width:1.4em;letter-spacing:0}.fold[open]>summary>h2>span:first-child::before{content:"▾"}
.fold>summary:hover>h2>span:first-child,.fold>summary:focus-visible>h2>span:first-child{color:var(--white)}
.grid{display:grid;grid-template-columns:1.25fr .9fr;gap:16px}.grid.one{grid-template-columns:1fr}.grid .panel{margin-top:16px;min-width:0}.grid .stack{display:flex;flex-direction:column;min-width:0}.grid .stack .panel:last-child{flex:1}
.jump{position:relative;display:inline-block}.jump summary{list-style:none;cursor:pointer;user-select:none;border:1px solid var(--dim3);background:var(--panel-deep);color:var(--text);padding:4px 10px;font-family:var(--mono);font-size:13px;white-space:nowrap}.jump summary::-webkit-details-marker{display:none}.jump summary::after{content:'▾';margin-left:10px;color:var(--dim)}.jump[open] summary::after{content:'▴'}.jump summary:hover,.jump[open] summary{border-color:var(--text)}.jump summary:focus-visible,.jump-menu a:focus-visible{outline:1px solid var(--text);outline-offset:2px}.jump-menu{position:absolute;z-index:30;top:calc(100% + 4px);left:0;min-width:100%;display:flex;flex-direction:column;background:var(--bg);border:1px solid var(--dim3);box-shadow:0 8px 24px rgba(0,0,0,.5)}.jump-menu a{display:flex;justify-content:space-between;gap:18px;padding:6px 10px;font-family:var(--mono);font-size:13px;color:var(--text);text-decoration:none;white-space:nowrap;border-bottom:1px solid var(--line2)}.jump-menu a:last-child{border-bottom:0}.jump-menu a:hover,.jump-menu a:focus-visible{background:var(--text);color:var(--bg)}.jump-menu .yrs{color:var(--dim)}.jump-menu a:hover .yrs,.jump-menu a:focus-visible .yrs{color:inherit}.who-top .hero-h.withpic>div{min-width:0}.jumprow{display:flex;margin-top:4px;flex-wrap:wrap;align-items:center;gap:6px 12px}.jumprow>a{white-space:nowrap}.figs{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px 18px;align-items:end;margin:18px 0 0;padding:14px 0 0;border-top:1px solid var(--border)}.figs div{min-width:0}.figs dt{font-family:var(--mono);font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--dim2);margin:0 0 4px}.figs dd{margin:0;font-size:30px;line-height:1.1;letter-spacing:-.02em;color:var(--text);font-variant-numeric:tabular-nums;white-space:nowrap}@media(max-width:560px){.figs{grid-template-columns:repeat(2,minmax(0,1fr))}.figs dd{font-size:22px}}
.jump-menu{transform-origin:top left;transition:opacity .15s var(--ease-out),transform .15s var(--ease-out)}
@starting-style{.jump[open] .jump-menu{opacity:0;transform:scale(.97)}}
.filters button,.pgr button,.door .row button,.inspector .pin button,.figsave button,.cite .copy,.pager a,.jump summary,.landing .chamber-today .legend button.f{transition:color .15s,border-color .15s,transform .16s var(--ease-out)}
.filters button:active,.pgr button:active,.door .row button:active,.inspector .pin button:active,.figsave button:active,.cite .copy:active,.pager a:active,.jump summary:active,.landing .chamber-today .legend button.f:active{transform:scale(.97)}
@media (prefers-reduced-motion:reduce){.jump-menu{transition:none}.filters button:active,.pgr button:active,.door .row button:active,.inspector .pin button:active,.figsave button:active,.cite .copy:active,.pager a:active,.jump summary:active,.landing .chamber-today .legend button.f:active{transform:none}}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
.fresh{margin-top:14px;padding:10px 14px;border:1px solid var(--border);border-left:2px solid var(--dim2);background:var(--panel-deep);font-family:var(--mono);font-size:13px;color:var(--dim);letter-spacing:.02em;position:relative}
.fresh:before{content:">";color:var(--dim3);margin-right:8px}
/* text */
.hero-title{font-size:22px;font-weight:300;letter-spacing:-.01em;line-height:1.3;margin:2px 0 8px;color:var(--white)}
.hero-title a{color:var(--white);border-bottom:1px solid var(--dim3)}.hero-title a:hover{border-bottom-color:var(--white)}
.hero-meta{color:var(--dim2);font-size:13px;font-family:var(--mono);letter-spacing:.02em}
.hero-meta.prose{font-family:var(--sans);font-size:13px;color:var(--dim);letter-spacing:0}
.prose .mono{overflow-wrap:anywhere}

.speech{font-family:var(--sans);font-size:15px;line-height:1.55;color:var(--text);max-width:72ch}.speech p{margin:0 0 .9em}.speech mark,.snip mark{background:rgba(255,255,255,.18);color:var(--white);padding:0 2px}
.snip{font-family:var(--sans);font-size:13px;color:var(--dim);display:block;margin-top:3px;letter-spacing:0;text-transform:none}
tr.grp td{background:rgba(255,255,255,.03);color:var(--dim);font-family:var(--sans);font-size:13px;padding-top:10px}tr.dim td{color:var(--dim3)}tr.dim a{color:var(--dim2)}
/* chart */
.chart svg{width:100%;height:auto;display:block;margin-top:6px}
.seat circle,.seat path{transition:opacity .15s,filter .2s;cursor:crosshair}
.chart svg .seat{transition:opacity .15s,filter .15s;outline:none;cursor:pointer}
.chart svg a.seat:focus-visible .today,.landing .chamber-today a.seat:focus-visible .today{stroke:var(--white);stroke-width:2;paint-order:stroke}
.chart svg .seat[data-pos="nem_szavazott"],.chart svg .seat[data-pos="bejelentett_hianyzo"],.chart svg .seat[data-pos="igazoltan_tavol"],.chart svg .seat[data-pos="jelen_nem_szavazott"]{opacity:.55}
.chart svg .seat.dim{opacity:.12}
.chart svg .seat.hl,.chart svg .seat:hover,.chart svg .seat:focus-visible{opacity:1}
.chart svg .hit{fill:#fff;fill-opacity:0;stroke:none;transition:fill-opacity .12s}
.chart svg .seat.hl .hit,.chart svg .seat:hover .hit,.chart svg .seat:focus-visible .hit{fill-opacity:.22}
.chart svg .seat:focus-visible .hit{stroke:#fff;stroke-width:1.2;stroke-opacity:.9}
.chart svg .against{fill:none;stroke:#fff;stroke-width:.55;stroke-opacity:.9}
.chart.pinned svg .seat:not(.hl){opacity:.35}
tbody tr.hl td{background:rgba(255,255,255,.07)}
/* seat inspector */
.chartbox{margin:0;border:1px solid var(--border);background:var(--panel-deep);padding:14px}
.chartbox svg{display:block;width:100%;height:auto;overflow:visible}
@media(max-width:700px){.chartbox{overflow-x:auto}.chartbox svg{min-width:660px}
.chartbox figcaption{position:sticky;left:0}}
.chartbox .ax{stroke:var(--border);stroke-width:1}
.chartbox .grid{stroke:var(--line2);stroke-width:1}
.chartbox .bar{fill:var(--c,#8a8a8a)}
.chartbox .ln{fill:none;stroke:var(--c,#d4d4d8);stroke-width:1.5}
.chartbox .pt{fill:var(--c,#d4d4d8)}
.chartbox text{font-family:var(--mono);font-size:11px;fill:var(--dim2)}
.chartbox text.v{fill:var(--text)}
@media print{.chartbox{border-color:#999;background:#fff;overflow:visible}.chartbox text{fill:#333}
.chartbox .ln{stroke:#333}.chartbox .ax{stroke:#999}.chartbox .grid{stroke:#ddd}
.chartbox svg{min-width:0;break-inside:avoid}}
.inspector{display:flow-root;margin-top:10px;min-height:66px;border:1px solid var(--border);background:var(--panel-deep);padding:9px 12px;font-family:var(--mono);font-size:13px;letter-spacing:.02em;color:var(--dim);position:relative}
.inspector .insp-hint{color:var(--dim2);font-size:11px;letter-spacing:.08em;padding-top:14px}
.inspector .row1{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 14px}
.inspector .name{font-family:var(--sans);font-size:15px;font-weight:400;color:var(--white)}.inspector .name a{color:var(--white);border-bottom:1px solid var(--dim3)}.inspector .name a:hover{border-bottom-color:var(--white)}
.inspector .meta{color:var(--dim2);font-size:11px;letter-spacing:.06em}.inspector .meta b{color:var(--text);font-weight:400}
.chart svg .seat.pres circle,.landing .chamber-today .seat.pres circle{transition:opacity .15s}
.inspector .row2{display:flex;flex-wrap:wrap;align-items:center;gap:8px 18px;margin-top:6px}
.inspector .rec{color:var(--dim)}.inspector .rec b{color:var(--white);font-weight:400}
.inspector .streak{display:inline-flex;gap:2px;align-items:center}.inspector .streak i{width:7px;height:10px;display:inline-block;background:var(--line2);border:1px solid var(--border)}
.inspector .streak i.w{background:var(--c);border-color:var(--c)}.inspector .streak i.a{background:#fff;border-color:#fff}.inspector .streak i.c{background:var(--dim3);border-color:var(--dim3)}.inspector .streak i.n{background:transparent}.inspector .streak i.x{visibility:hidden}
.inspector .streak i.now{outline:1px solid var(--white);outline-offset:1px}
.inspector .lbl{font-size:11px;letter-spacing:.2em;text-transform:uppercase;color:var(--dim2);margin-right:4px}
.inspector .pin{position:absolute;top:6px;right:8px;font-size:11px;letter-spacing:.2em;text-transform:uppercase;color:var(--dim3)}
.inspector .pin button{border:1px solid var(--border);background:transparent;color:var(--dim2);font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;padding:2px 6px;cursor:pointer;margin-left:6px}
.inspector .pin button:hover{color:var(--white);border-color:var(--border-hi)}
@media(max-width:600px){.inspector .row1 .meta{flex-basis:100%}}
.rostrum{fill:var(--border)}.rostrum.hi{fill:var(--border-hi)}.rostrum.edge{fill:var(--panel-deep);fill-opacity:.55}.floor{fill:rgba(255,255,255,.028)}.rowline{fill:none;stroke:rgba(255,255,255,.07);stroke-width:.5}
.seatshape{fill:rgba(255,255,255,.035);stroke:rgba(255,255,255,.12);stroke-width:.35;vector-effect:non-scaling-stroke}.seatshape.occ{fill:rgba(255,255,255,.06)}
.ts .axis{stroke:var(--border-hi);stroke-width:1}.ts .axl{font-size:9px;fill:var(--dim2);font-family:var(--mono)}.tswrap{overflow-x:auto}.tswrap svg{min-width:480px;display:block}
.seclabel{font-size:5px;fill:var(--dim2);font-family:var(--mono);letter-spacing:.1em}.seclabel.s{font-size:3.4px;letter-spacing:.15em;fill:var(--dim3)}.seat-empty{fill:none;stroke:var(--border-hi);stroke-width:.6}.aisle{stroke:var(--line2);stroke-width:.8}.fbarc{fill:none;stroke:var(--border-hi);stroke-width:.8;stroke-dasharray:2 2}
[data-s]{transition:opacity .12s}
[data-s].dim{opacity:.1}
.viewsw{position:absolute;top:12px;right:16px;display:inline-flex;border:1px solid var(--border)}
.vbtn{background:none;border:0;border-right:1px solid var(--border);color:var(--dim);font:inherit;
  font-size:.74rem;letter-spacing:.06em;text-transform:uppercase;padding:3px 10px;cursor:pointer}
.vbtn:last-child{border-right:0}
.vbtn[aria-pressed="true"]{background:var(--line2);color:var(--white)}
.switched .vlab{display:none}
.lg-hint{color:var(--dim2);font-size:.78rem;letter-spacing:.02em;text-transform:none}
.legend.pick .f{cursor:pointer;background:none;border:0;font:inherit;color:inherit;padding:0}
.legend.pick .f[aria-pressed="true"]{color:var(--white)}
.mostrip{display:flex;flex-wrap:wrap;gap:3px;margin:2px 0 10px}
.mostrip .mo{font-family:var(--mono);font-size:11px;letter-spacing:.04em;color:var(--dim);padding:3px 6px;border:1px solid var(--border);text-decoration:none;line-height:1}
.mostrip .mo:hover,.mostrip .mo:focus-visible{color:var(--white);border-color:var(--border-hi);background:rgba(255,255,255,.05)}
.mostrip .mo.on{color:var(--white);border-color:var(--dim3)}
.moread{min-height:3.2em;border-top:1px solid var(--line2);padding-top:8px;margin-top:2px}
.moread b{color:var(--text);font-weight:400}
.mopeaks{margin:2px 0 8px;font-family:var(--mono);font-size:11px;letter-spacing:.06em;color:var(--dim2)}
.mopeaks a{color:var(--dim);text-decoration:underline;text-decoration-color:var(--dim3);text-underline-offset:2px}
.mopeaks a:hover,.mopeaks a:focus-visible{color:var(--white)}
.tswrap{position:relative}
.tstip{position:absolute;pointer-events:none;background:var(--terminal);border:1px solid var(--border-hi);
  color:var(--text);font-family:var(--mono);font-size:11px;letter-spacing:.04em;padding:3px 7px;
  white-space:nowrap;z-index:5}
.term{text-decoration:underline dotted;text-decoration-color:var(--dim3);text-underline-offset:3px;cursor:help}
.gloss{margin:6px 0 0}
.gloss dt{color:var(--text);font-family:var(--mono);font-size:13px;margin-top:8px}
.gloss dd{margin:2px 0 0;color:var(--dim)}
.ppos{position:relative;height:8px;background:var(--line2);margin-top:8px}
.ppos i{position:absolute;top:-2px;width:2px;height:12px;display:block}
.ppos i.med{background:var(--dim3)}
.ppos i.me{background:var(--white)}
.how{margin-top:8px}
.how summary{cursor:pointer;color:var(--dim2);font-family:var(--mono);font-size:11px;letter-spacing:.2em;text-transform:uppercase}
.how summary:hover,.how summary:focus-visible{color:var(--white)}
.how summary:focus-visible{outline:1px solid var(--dim);outline-offset:2px}
.how .prose{color:var(--dim);margin-top:6px;max-width:70ch;font-size:.9em}
.how .prose a{color:var(--dim)}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;margin-top:8px;font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;color:var(--dim2)}
.legend .f{display:inline-flex;align-items:center;gap:6px}.legend i{width:9px;height:9px;border-radius:50%;display:inline-block}.legend svg{width:12px;height:12px;flex:none;color:var(--dim)}
/* numbers */
.tally{display:grid;grid-template-columns:repeat(3,1fr);gap:1px;background:var(--border);border:1px solid var(--border);margin:8px 0 12px}
.tally div{background:var(--panel-deep);padding:10px 12px}
.tally b{display:block;font-size:40px;font-weight:300;letter-spacing:-.03em;line-height:1;color:var(--white);font-family:var(--sans);font-variant-numeric:tabular-nums}
.tally span{display:block;margin-top:6px;font-family:var(--mono);font-size:11px;color:var(--dim2);text-transform:uppercase;letter-spacing:.2em}
.tally{grid-template-columns:repeat(3,minmax(0,1fr))}.tally.six{grid-template-columns:repeat(3,minmax(0,1fr))}.tally.six b{font-size:30px}.tally.seven{grid-template-columns:repeat(4,minmax(0,1fr))}.tally.seven b{font-size:30px}
.verdict{display:grid;grid-template-columns:auto 1fr;gap:5px 16px;font-size:13px;margin-top:8px;font-family:var(--mono)}
.verdict dt{color:var(--dim2);text-transform:uppercase;letter-spacing:.15em;font-size:11px;padding-top:2px}.verdict dd{margin:0;color:var(--text)}
.verdict dd .hero-meta{display:block;color:var(--dim2);font-size:11px}
/* mi jön: a sitting day in a sentence or two — prose in the sans, the day label stays the terminal mono */
.verdict.days{grid-template-columns:96px 1fr;gap:12px 16px}.verdict.days dt{line-height:1.5}.verdict.days dd{font-family:var(--sans);font-size:15px;line-height:1.55}.verdict.days a{text-decoration:underline;text-decoration-color:var(--border-hi);text-underline-offset:2px}.verdict.days a:hover{text-decoration-color:var(--white)}.verdict.days .sub{color:var(--dim2)}
.sum .sum-lede{font-size:17px;line-height:1.55;color:var(--text);max-width:72ch;margin:4px 0 16px}
.sum .sum-dl{grid-template-columns:120px 1fr;gap:14px 18px}
.sum .sum-dl dd{font-family:var(--sans);font-size:15px;line-height:1.6;max-width:80ch}
.sum .sum-list{margin:0;padding-left:16px;display:flex;flex-direction:column;gap:7px}
.sum .src{font-size:11px;color:var(--dim2);border:1px solid var(--border-hi);padding:0 5px;margin-left:4px;white-space:nowrap}
.sum a.src:hover{color:var(--white);border-color:var(--dim3)}
.sum .sum-quote{margin:18px 0 0;border-left:2px solid var(--border-hi);padding:4px 0 4px 14px;max-width:80ch}
.sum .sum-quote blockquote{margin:6px 0 0;font-size:15px;line-height:1.6;color:var(--dim);font-style:italic}
.sum .sum-note{margin:16px 0 0;font-size:13px;color:var(--dim);max-width:80ch;border-top:1px solid var(--border);padding-top:12px}
@media(max-width:640px){.sum .sum-dl{grid-template-columns:1fr}}
.vote-sum{margin:10px 0 0;max-width:80ch;font-size:15px;line-height:1.55;color:var(--text)}.vote-sum .label{display:block;margin-bottom:2px}.vote-sum a{color:var(--dim);text-decoration:underline;text-decoration-color:var(--border-hi);text-underline-offset:2px;white-space:nowrap}.vote-sum a:hover{color:var(--white)}
.badge{display:inline-block;padding:2px 8px;border:1px solid var(--border);font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;color:var(--dim)}
.badge.hi{border-color:var(--dim3);color:var(--white)}.badge.ok{border-color:var(--okbd);background:var(--okbg);color:var(--ok)}.badge.no{border-color:var(--badbd);background:var(--badbg);color:var(--bad)}.badge.mid{color:var(--dim2);background:rgba(24,24,27,.6)}
.bar{height:6px;background:var(--line2);position:relative;margin:8px 0 4px}
.bar i{position:absolute;left:0;top:0;bottom:0;background:var(--white);opacity:.9}
.bar em{position:absolute;top:-3px;bottom:-3px;width:2px;background:var(--dim)}
.fbars{margin-top:12px;font-family:var(--mono);font-size:11px;letter-spacing:.1em;text-transform:uppercase}.fbars .row.hdr{color:var(--dim2);font-size:11px;margin-bottom:2px}.fbars .row{display:grid;grid-template-columns:78px 1fr 106px;gap:8px;align-items:center;margin:5px 0;color:var(--dim)}.fbars .row.hdr span{white-space:nowrap}
.fbars .stack{display:flex;height:6px;overflow:hidden;background:var(--line2)}.fbars .stack i{display:block;height:100%}
.fbars .row .sub{display:block;color:var(--dim2);font-size:11px;letter-spacing:.06em;text-transform:none;line-height:1.3}.fbars .row.hdr .sub{white-space:normal}
.counts{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));margin-top:16px;border-top:1px solid var(--border);border-left:1px solid var(--border)}
@media(max-width:1100px){.counts{grid-template-columns:repeat(3,minmax(0,1fr))}}@media(max-width:560px){.counts{grid-template-columns:repeat(2,minmax(0,1fr))}}
.counts .c{background:var(--panel-deep);padding:14px 16px;position:relative;border-right:1px solid var(--border);border-bottom:1px solid var(--border)}
.counts b{display:block;font-size:30px;font-weight:300;letter-spacing:-.03em;color:var(--white);font-family:var(--sans);font-variant-numeric:tabular-nums;line-height:1}
.counts span{display:block;font-family:var(--mono);font-size:11px;color:var(--dim2);text-transform:uppercase;letter-spacing:.2em;margin-top:8px}
.counts span.sub{color:var(--dim2);text-transform:none;letter-spacing:.05em;margin-top:3px}
/* directory / tables */
.filters{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 10px;align-items:center}
/* A control only a script can work is not offered until the script has said it is here. `html.js` is set
   by the first line of karzat.js; without it these are simply absent rather than present and inert. */
.filters button,.filters input,.filters select,.filters .n{display:none}
html.js .filters button,html.js .filters input,html.js .filters select{display:inline-block}
html.js .filters .n{display:inline}
.filters:not(:has(a)):not(:has(.lbl)){margin:0}html.js .filters{margin:6px 0 10px}
.cite .copy,[data-fact-next]{display:none}
html.js .cite .copy{display:inline-block}html.js [data-fact-next]{display:inline-block}
.filters label.sub{display:none}html.js .filters label.sub{display:inline}
/* a sentence that promises a hover popup is only shown to readers who can actually get one */
.hover-hint{display:none}@media (hover:hover){html.js .hover-hint{display:inline}}
.filters button{border:1px solid var(--border);background:transparent;color:var(--dim2);padding:6px 10px;min-height:26px;font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;cursor:pointer;transition:color .15s,border-color .15s}
.filters button:hover{color:var(--white);border-color:var(--border-hi)}.filters button.on{border-color:var(--dim3);color:var(--white);background:rgba(24,24,27,.6)}
.filters input{border:1px solid var(--dim3);background:rgba(0,0,0,.4);color:var(--text);padding:5px 9px;font-family:var(--mono);font-size:13px;min-width:220px}
.filters input::placeholder{color:var(--dim2)}
.filters .n{color:var(--dim2);font-family:var(--mono);font-size:11px;letter-spacing:.15em;margin-left:auto}
/* the landing page */
.landing .masthead{position:relative;border:1px solid var(--border);background:var(--panel-deep);padding:24px 26px 16px;display:grid;grid-template-columns:minmax(240px,.85fr) 1.7fr;gap:18px 32px;align-items:center}
.landing .mast-h h1{font-size:52px;margin:0 0 12px}
.landing .mast-lede{color:var(--dim);font-size:15px;max-width:40ch;margin:0;line-height:1.55}
.landing .mast-next{margin:14px 0 0;font-family:var(--mono);font-size:13px;letter-spacing:.04em}.landing .mast-next a{color:var(--text);border-bottom:1px solid var(--border-hi);padding-bottom:1px}.landing .mast-next a:hover,.landing .mast-next a:focus-visible{color:var(--white);border-color:var(--white)}
.landing .chamber-today{margin:0;min-width:0}.landing .chamber-today svg{width:100%;height:auto;display:block;outline:none}
.landing .chamber-today figcaption{margin-top:4px;font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;color:var(--dim2)}
.landing .chamber-today figcaption .sub{text-transform:none;letter-spacing:.05em;margin-left:6px}.landing .chamber-today .legend{margin-top:6px}
.landing .chamber-today .today{transition:opacity .15s}
.landing .chamber-today .seat{transition:opacity .15s;outline:none;cursor:pointer}
a.seat{text-decoration:none}
.landing .chamber-today .seat.dim{opacity:.12}
.landing .chamber-today .legend .f[data-f="szószóló"] i{box-sizing:border-box}
.landing .chamber-today .seat.hl,.landing .chamber-today .seat:hover,.landing .chamber-today .seat:focus-visible{opacity:1}
.landing .chamber-today .hit{fill:#fff;fill-opacity:0;stroke:none;transition:fill-opacity .12s}
.landing .chamber-today .seat.hl .hit,.landing .chamber-today .seat:hover .hit,.landing .chamber-today .seat:focus-visible .hit{fill-opacity:.22}
.landing .chamber-today .seat:focus-visible .hit{stroke:#fff;stroke-width:1.2;stroke-opacity:.9}
.landing .chamber-today.pinned .seat:not(.hl){opacity:.35}
.landing .chamber-today .legend button.f{border:1px solid transparent;background:transparent;color:inherit;font:inherit;padding:2px 6px 2px 2px;cursor:pointer}
.landing .chamber-today .legend button.f:hover,.landing .chamber-today .legend button.f:focus-visible{border-color:var(--border-hi);color:var(--white)}
.landing .chamber-today .legend button.f.on{border-color:var(--dim3);color:var(--white);background:rgba(24,24,27,.6)}
.landing .inspector{min-height:74px}
.counts.land{grid-template-columns:repeat(4,minmax(0,1fr))}
.grid.land{grid-template-columns:1.35fr .95fr;margin-top:16px}
.cycles{display:flex;flex-direction:column;gap:4px;margin-top:4px}
.cyc{display:grid;grid-template-columns:44px minmax(0,1fr);gap:2px 14px;align-items:start;padding:9px 10px;border:1px solid transparent;color:inherit;text-decoration:none}
.cyc .top{display:flex;justify-content:space-between;gap:8px 16px;flex-wrap:wrap;align-items:baseline}
.cyc:hover,.cyc:focus-visible{border-color:var(--border-hi);background:rgba(255,255,255,.025)}.cyc.now{border-color:var(--border)}
.cyc .num{font-size:17px;color:var(--white);letter-spacing:-.02em;line-height:1.2}
.cyc .body{display:block;min-width:0}
.cyc .span{display:block;font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--dim2)}
.cyc .compbar{display:flex;height:12px;margin:6px 0 5px;overflow:hidden;background:var(--line2)}.cyc .compbar i{display:block;height:100%;position:static}
.cyc .leg{display:block;font-size:11px;letter-spacing:.05em;color:var(--dim2);line-height:1.8}
.cyc .leg i{display:inline-block;width:7px;height:7px;margin-right:4px;vertical-align:0}.cyc .leg b{color:var(--text);font-weight:400}
.cyc .stat{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--dim2);text-align:right}
.doors{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin-top:16px}
/* A count that does not divide by three used to leave the last row hanging on the left with two holes
   beside it. The grid should not decide what gets built — this project once declined to invent a feature
   to fill exactly such a hole — so an orphan centres itself and a pair sits centred too, whatever the
   site's next page turns out to be. */
.doors > :last-child:nth-child(3n+1){grid-column:2}
.doors > :nth-last-child(2):nth-child(3n+1){grid-column:1/span 2}
.doors > :nth-last-child(2):nth-child(3n+1) ~ *{grid-column:3}
.door{display:flex;flex-direction:column;color:inherit;text-decoration:none;min-height:150px}
.door p{color:var(--dim);font-size:13px;margin:0 0 12px;line-height:1.5}
.door .row{display:flex;gap:8px;margin-top:auto}.door .row+.row{margin-top:8px}.door .row input{flex:1 1 auto;min-width:0;border:1px solid var(--dim3);background:rgba(0,0,0,.4);color:var(--text);padding:7px 10px;font-family:var(--mono);font-size:13px}
.door .row input::placeholder{color:var(--dim2)}
.door .row button{border:1px solid var(--border);background:transparent;color:var(--dim2);padding:6px 12px;font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;cursor:pointer}
.door .row button:hover,.door .row button:focus-visible{color:var(--white);border-color:var(--border-hi)}
.door .go{display:block;margin-top:auto;color:var(--dim2);font-size:11px;letter-spacing:.15em;text-transform:uppercase}
a.door:hover,a.door:focus-visible{border-color:var(--border-hi)}a.door:hover .go{color:var(--white)}
@media(max-width:900px){.landing .masthead{grid-template-columns:1fr;padding:18px 16px 14px}.landing .mast-h h1{font-size:40px}.counts.land{grid-template-columns:repeat(2,minmax(0,1fr))}.grid.land{grid-template-columns:1fr}.doors{grid-template-columns:1fr}.cyc{grid-template-columns:40px minmax(0,1fr)}.cyc .stat{text-align:left}}
/* the sitting day as a strip: one bar per vote, the margin above or below the axis */
.strip .stripwrap{overflow-x:auto;margin-top:6px;padding:2px 0}
.strip svg{width:100%;height:56px;display:block;min-width:320px}
.strip .axis{stroke:var(--border-hi);stroke-width:.4}
.strip .b rect{fill:var(--dim3);transition:fill .12s}
.strip .b .hit{fill:transparent}
.strip .b.pass rect:first-child{fill:#3f7a55}.strip .b.fail rect:first-child{fill:#8a4a4a}.strip .b.q rect{fill:var(--border-hi)}
.strip .b:hover rect:first-child,.strip .b:focus-visible rect:first-child{fill:var(--white)}
.strip .b.now rect:first-child{fill:var(--white)}
.strip .b.now .hit{fill:rgba(255,255,255,.07)}
/* one person on one time axis: mandates, offices, local-government seats, the years of the degrees. HTML, not
   SVG, so the type is the page's own size and every span can carry its name instead of hiding it in a tooltip. */
.lifewrap{margin-top:8px;display:flex;flex-direction:column;gap:6px}
.life .lane{display:flex;align-items:center;gap:12px;min-height:26px}
.life .ln{flex:0 0 92px;font-family:var(--mono);font-size:11px;letter-spacing:.18em;text-transform:uppercase;color:var(--dim2);text-align:right}
.life .track{position:relative;flex:1 1 auto;height:calc(var(--rows,1) * 20px + 2px);background:linear-gradient(var(--line2),var(--line2)) 0 50%/100% 1px no-repeat}
.life .sp{position:absolute;left:var(--x);width:var(--w);top:calc(var(--r,0) * 20px + 3px);height:16px;background:var(--c);display:flex;align-items:center;padding:0 6px;overflow:hidden;transition:filter .12s}
.life .sp.hollow{background:transparent;box-shadow:inset 0 0 0 1px var(--c)}
.life .sp:hover{filter:brightness(1.25)}
.life .sp b{font:400 11px/1 var(--sans);color:#0b0b0b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.life .sp.hollow b{color:var(--dim)}
.life .sch{position:absolute;left:var(--x);top:7px;width:8px;height:8px;margin-left:-4px;border-radius:50%;background:var(--dim2)}
.life .sch b{position:absolute;left:50%;transform:translateX(-50%);top:10px;font-family:var(--mono);font-size:11px;color:var(--dim3);font-weight:400}
.life .lane.axis{min-height:16px}
.life .lane.axis .track{height:12px;background:none}
.life .lane.axis i{position:absolute;left:var(--x);transform:translateX(-50%);font-family:var(--mono);font-size:11px;color:var(--dim3);font-style:normal}
@media (max-width:640px){.viewsw{position:static;margin:0 0 10px}.life .ln{flex-basis:56px;font-size:11px}.life .sp b{font-size:11px}}
/* the asset declarations: one square per document, grouped by the year the record states */
.vny{display:flex;flex-wrap:wrap;gap:12px;margin-top:4px}
.vny .yr{display:flex;flex-direction:column;align-items:center;gap:4px}
.vny .yr b{font-family:var(--mono);font-size:11px;font-weight:400;color:var(--dim3)}
.vny .sq{display:flex;gap:3px}
.vny a{width:13px;height:13px;background:var(--dim3);display:block;position:relative}
.vny a:hover,.vny a:focus-visible{background:var(--white)}
.vny .vs{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.vny .due{width:13px;height:13px;display:block;box-shadow:inset 0 0 0 1px var(--border-hi)}
.paybar{display:flex;height:10px;margin:2px 0 10px;background:var(--line2);gap:1px}
.paybar i{width:var(--w);background:var(--white);opacity:var(--o,1)}
.paybar i:nth-child(2){opacity:.7}.paybar i:nth-child(3){opacity:.48}.paybar i:nth-child(4){opacity:.32}.paybar i:nth-child(5){opacity:.22}
/* the record's own edge: a month per column, bright where the House recorded names */
.cov .covwrap{overflow-x:auto;margin-top:6px}
.cov svg{width:100%;height:210px;display:block;min-width:520px}
.cov .all{fill:var(--border-hi)}.cov .named{fill:#d4d4d8}
.cov .hit{fill:transparent}.cov .mc:hover .all,.cov .mc:hover .named{fill:var(--white)}
.cov .ax{stroke:var(--border-hi);stroke-width:.5}
.cov .cyc{stroke:var(--grid);stroke-width:1}
.cov .short{fill:#8a4a4a}.cov .secret{fill:var(--sz)}
.cov .cl,.cov .yl{font-family:var(--mono);font-size:9px;fill:var(--dim3)}
.covkey{display:flex;flex-wrap:wrap;gap:14px;margin-top:8px;font-family:var(--mono);font-size:11px;letter-spacing:.1em;color:var(--dim2)}
.covkey i.k{display:inline-block;width:10px;height:10px;margin-right:5px;vertical-align:-1px}
.covkey i.named{background:#d4d4d8}.covkey i.all{background:var(--border-hi)}.covkey i.short{background:#8a4a4a}.covkey i.secret{background:var(--sz)}
/* first-term share, cycle by cycle */
.turn .turnwrap{overflow-x:auto;margin-top:6px}
.turn svg{width:100%;height:190px;display:block;min-width:560px}
.turn .first{fill:#d4d4d8}.turn .back{fill:var(--line2)}
.turn .tc:hover .first{fill:var(--white)}
.turn .pc,.turn .cl2,.turn .cl3{font-family:var(--mono);text-anchor:middle}
.turn .pc{font-size:11px;fill:var(--text)}.turn .cl2{font-size:10px;fill:var(--dim2)}.turn .cl3{font-size:9px;fill:var(--dim3)}
td.lb{width:40%}td.lb i{display:block;height:6px;width:var(--w);background:var(--dim2)}
/* one motion's road: submitted, the votes it took, promulgated */
.road svg{width:100%;height:62px;display:block;margin-top:4px}
.road .ax{stroke:var(--border-hi);stroke-width:.5}
.road .start{fill:var(--dim)}.road .prom{fill:var(--white)}
.road .ev{stroke:var(--border-hi);stroke-width:1}
.road .bm.v rect:first-child{fill:var(--dim2)}.road .bm.v .hit{fill:transparent}
.road .bm.v:hover rect:first-child,.road .bm.v:focus-visible rect:first-child{fill:var(--white)}
.road .dl{font-family:var(--mono);font-size:10px;fill:var(--dim3)}.road .dl.end{text-anchor:end}
.roadkey{display:flex;flex-wrap:wrap;gap:14px;font-family:var(--mono);font-size:11px;letter-spacing:.1em;color:var(--dim2)}
.roadkey i.k{display:inline-block;width:10px;height:10px;margin-right:5px;vertical-align:-1px}
.roadkey i.start{background:var(--dim);border-radius:50%}.roadkey i.v{background:var(--dim2);width:3px;margin-right:8px}.roadkey i.prom{background:var(--white)}
.evlog{margin-top:12px}
.evlog summary{font-family:var(--mono);font-size:11px;letter-spacing:.2em;text-transform:uppercase;color:var(--dim2);cursor:pointer;padding:6px 0}
.evlog summary:hover{color:var(--white)}
.who-top{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,6fr);gap:12px 40px;align-items:start;margin:0 0 6px}.who-top .hero-h.withpic{flex-wrap:nowrap;margin:0}.who-top .verdict.who{margin:6px 0 0}.who-top .portrait.hero{width:120px;height:160px}.who-top .hero-h.withpic{gap:20px}.who-top .hero-meta{line-height:1.9}.who-top .hero-meta a{white-space:nowrap}@media(max-width:640px){.who-top .portrait.hero{width:84px;height:112px}.who-top .hero-h.withpic{gap:14px}}@media(max-width:900px){.who-top{grid-template-columns:1fr}}
.verdict.who{grid-template-columns:150px 1fr;gap:8px 16px;margin:16px 0 4px;max-width:96ch}.verdict.who dt{line-height:1.6}.verdict.who a{text-decoration:underline;text-decoration-color:var(--border-hi);text-underline-offset:2px}.verdict.who a:hover{text-decoration-color:var(--white)}.verdict.who dd{font-family:var(--sans);font-size:15px;line-height:1.5}
@media(max-width:640px){.verdict.who{grid-template-columns:1fr;gap:2px 0}.verdict.who dd{margin-bottom:8px}}
/* Visually hidden, and hidden without escaping its container. The usual recipe adds position:absolute, and
   an absolutely positioned element inside a horizontally scrolling table is laid out against whatever
   ancestor happens to be positioned — which here was the page. A 1px span at x=531 pushed the document to
   532px inside a 390px viewport, so a label written for screen readers made the whole page scroll sideways
   for everyone else. Staying in flow at 1px costs nothing and cannot do that. */
.vh{display:inline-block;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap;border:0;vertical-align:top}
.floorrow{border-top:1px solid var(--border)}.floorrow:first-of-type{border-top:0}
.floorrow>summary{position:relative;cursor:pointer;display:grid;grid-template-columns:52px 104px minmax(0,1fr) auto;gap:10px;align-items:baseline;padding:9px 2px 9px 20px;color:var(--dim);font-size:13px;list-style:none}
.floorrow>summary>.mono{white-space:nowrap}
.floorrow>summary:focus-visible{outline:1px solid var(--dim);outline-offset:2px}
.floorrow>summary::-webkit-details-marker{display:none}
.floorrow>summary::before{content:"+";position:absolute;left:2px;color:var(--dim2);font-family:var(--mono)}
.floorrow[open]>summary::before{content:"–"}
.floorrow>summary:hover,.floorrow[open]>summary{color:var(--white)}
.floorrow>summary .t{color:var(--text);overflow-wrap:anywhere}
.floorrow>summary .num{color:var(--white);font-variant-numeric:tabular-nums}
.floorrow>summary .dim{color:var(--dim2);font-size:11px;white-space:nowrap}
.floorbody{padding:2px 0 16px 24px;border-left:1px solid var(--line2);margin-left:6px}
.floorbody .fbars .row{grid-template-columns:minmax(0,164px) 1fr 104px;align-items:center}
.floorbody .fbars .row .k{white-space:normal;overflow-wrap:anywhere;line-height:1.35}
.floorbody .fbars .row .v{white-space:nowrap}
@media(max-width:640px){.floorbody{padding-left:12px}.floorbody .fbars .row{grid-template-columns:minmax(0,104px) 1fr 84px}}
.stagelist{list-style:none;margin:0 0 10px;padding:0;font-size:13px;color:var(--dim)}
.stagelist li{display:flex;justify-content:space-between;gap:12px;max-width:56ch;padding:2px 0;border-bottom:1px dotted var(--line2)}
@media(max-width:640px){.floorrow>summary{grid-template-columns:52px minmax(0,1fr);row-gap:2px}
.floorrow>summary .t,.floorrow>summary .dim{grid-column:1/-1}}
/* Print: a closed <details> hides its content on the ::details-content slot, so styling the child does
   nothing — every breakdown vanished from the paper with the section still inviting a click. Reveal the
   slot, and drop the +/- marker and the invitation with it. */
@media print{.floorrow::details-content{content-visibility:visible!important;block-size:auto!important}
.floorrow>summary::before{content:""}.floorrow>summary{padding-left:2px}}
.tablewrap{overflow-x:auto;border:1px solid var(--border);background:rgba(0,0,0,.35)}tr[hidden]{display:none}tr[id]{scroll-margin-top:72px}tr:target td{background:rgba(255,255,255,.07);box-shadow:inset 2px 0 0 var(--white)}
.cite pre{margin:0;white-space:pre-wrap;word-break:break-word;font-size:13px;color:var(--dim);background:rgba(0,0,0,.35);border:1px solid var(--border);padding:8px 10px;flex:1 1 auto}
.cite .cite-row{display:flex;gap:8px;align-items:flex-start;margin-top:6px}.cite details summary{cursor:pointer;color:var(--dim2);font-size:11px;letter-spacing:.2em;text-transform:uppercase;margin-top:8px}
.cite .copy{border:1px solid var(--border);background:transparent;color:var(--dim2);font-family:var(--mono);font-size:11px;letter-spacing:.15em;text-transform:uppercase;padding:4px 8px;cursor:pointer;white-space:nowrap}
.cite .copy:hover{color:var(--white);border-color:var(--border-hi)}.cite .copy.done{color:var(--ok);border-color:var(--okbd)}
.pgr{display:flex;flex-wrap:wrap;align-items:center;gap:4px;margin-top:8px;font-family:var(--mono);font-size:11px;letter-spacing:.1em}
.pgr button{border:1px solid var(--border);background:transparent;color:var(--dim2);min-width:28px;min-height:26px;padding:4px 8px;font-family:var(--mono);font-size:11px;letter-spacing:.1em;cursor:pointer}
.pgr button:hover{color:var(--white);border-color:var(--border-hi)}.pgr button.on{border-color:var(--dim3);color:var(--white);background:rgba(24,24,27,.6)}.pgr button:disabled{opacity:.35;cursor:default}
.pgr .gap{color:var(--dim3);padding:0 2px}.pgr .all{margin-left:8px;text-transform:uppercase}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:7px 10px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line2)}
th{font-family:var(--mono);font-size:11px;text-transform:uppercase;letter-spacing:.2em;color:var(--dim2);font-weight:400;background:rgba(5,5,5,.95)}
th.sortable{cursor:pointer}th.sortable:hover{color:var(--white)}th.sortable .sortbtn{all:unset;cursor:pointer;font:inherit;color:inherit;letter-spacing:inherit;text-transform:inherit}th.sortable .sortbtn:focus-visible{outline:1px solid var(--dim);outline-offset:2px}th.sortable[aria-sort="ascending"]:after{content:" ↑"}th.sortable[aria-sort="descending"]:after{content:" ↓"}th.num{text-align:right}
tr:last-child td{border-bottom:0}tbody tr:hover td{background:rgba(24,24,27,.5)}
td.num{text-align:right;white-space:nowrap;font-family:var(--mono)}td.ts{white-space:nowrap;color:var(--dim2);font-family:var(--mono);font-size:13px}td.ts a:hover{color:var(--white)}
td .sub{color:var(--dim2);font-size:13px;display:block;font-family:var(--mono);letter-spacing:.02em}
td a{color:var(--text);text-decoration:underline;text-decoration-color:var(--dim3);text-underline-offset:2px}td a:hover{color:var(--white);text-decoration-color:var(--white)}
.pos{display:inline-flex;align-items:center;gap:6px}.pos svg{width:12px;height:12px;flex:none}
.d{width:9px;height:9px;border-radius:50%;background:var(--c);display:inline-block;flex:none}
.g{width:12px;height:12px;border-radius:50%;display:inline-block;box-sizing:border-box;flex:none}
.g-igen{background:var(--c)}.g-nem{border:1.6px solid var(--c)}
.g-tartozkodott{border:1.6px solid var(--c);background:linear-gradient(to bottom,var(--c) 50%,transparent 50%)}
.g-jelen_nem_szavazott{border:1.6px dashed var(--c)}
.g-nem_szavazott{border:1px solid var(--c);background:var(--c);opacity:.5}
.g-bejelentett_hianyzo{background:var(--c);opacity:.6;transform:scale(.5)}
.g-igazoltan_tavol{border:1px solid var(--c);opacity:.7;background:radial-gradient(circle,var(--c) 0 34%,transparent 36%)}
.timeline{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:8px;font-family:var(--mono);font-size:11px;letter-spacing:.05em}@media(max-width:560px){.timeline{grid-template-columns:repeat(2,minmax(0,1fr))}}.timeline div{border-left:1px solid var(--dim3);padding-left:8px;color:var(--dim)}.timeline b{display:block;color:var(--white);font-weight:400;letter-spacing:.15em;text-transform:uppercase;margin-bottom:2px}
.pager{display:flex;justify-content:space-between;gap:12px;margin:16px 0 0;font-family:var(--mono);font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:var(--dim2)}.pager a{max-width:46%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;border:1px solid var(--border);padding:6px 10px}.pager a:hover{color:var(--white);border-color:var(--border-hi)}
/* terminal footer */
.kz-terminal{margin:0 auto 40px;width:calc(100% - 32px);max-width:1400px;background:var(--panel);border:1px solid var(--border);padding:14px 18px;font-family:var(--mono);font-size:11px;letter-spacing:.05em;color:var(--dim2);position:relative}
.kz-terminal .scan{position:absolute;inset:0;overflow:hidden;pointer-events:none}
.kz-terminal .log{color:var(--dim2);line-height:1.7;position:relative}.kz-terminal .log span{display:block}
.kz-terminal .factline{color:var(--dim)}.kz-terminal .factline a{color:var(--text);border-bottom:1px solid var(--border-hi)}.kz-terminal .factline a:hover{color:var(--white);border-color:var(--white)}
/* The footer's prose links looked like prose: the site strips underlines globally, so the impressum and the
   method page sat in the paragraph with nothing to say they could be clicked. Same idiom the fact line above
   already uses — an underline the reader can see and a hover that brightens it. */
.kz-terminal .method a{color:var(--text);border-bottom:1px solid var(--border-hi)}
.kz-terminal .method a:hover,.kz-terminal .method a:focus-visible{color:var(--white);border-color:var(--white)}.kz-terminal .factline .sub{color:var(--dim3);font-style:normal;margin-left:8px;font-size:11px;letter-spacing:.12em;text-transform:uppercase}.kz-terminal .factline .more{margin-left:10px;border:1px solid var(--border);background:transparent;color:var(--dim2);cursor:pointer;font:inherit;line-height:1;padding:1px 6px}.kz-terminal .factline .more:hover,.kz-terminal .factline .more:focus-visible{color:var(--white);border-color:var(--border-hi)}
.kz-terminal .cursor{display:inline-block;width:6px;height:11px;background:var(--dim2);vertical-align:-2px;margin-left:2px;animation:kz-blink 1s step-end infinite}
.kz-terminal .method{margin-top:14px;padding-top:12px;border-top:1px solid var(--line2);font-family:var(--sans);font-size:11px;color:var(--dim);letter-spacing:0;line-height:1.6;max-width:110ch;position:relative}
.kz-terminal .method>summary{list-style:none;cursor:pointer;font-family:var(--mono);font-size:11px;letter-spacing:.3em;text-transform:uppercase;color:var(--dim2)}.kz-terminal .method>summary::-webkit-details-marker{display:none}
.kz-terminal .method>summary::before{content:"▸";display:inline-block;width:1.4em;letter-spacing:0}.kz-terminal .method[open]>summary::before{content:"▾"}.kz-terminal .method>summary:hover,.kz-terminal .method>summary:focus-visible{color:var(--white)}.kz-terminal .method[open]>summary{margin-bottom:4px}
.kz-terminal .method h3{font-family:var(--mono);font-size:11px;letter-spacing:.3em;text-transform:uppercase;color:var(--dim2);margin:8px 0 4px;font-weight:400}
@keyframes kz-blink{0%,100%{opacity:1}50%{opacity:0}}
.kz-terminal .scan:after{content:"";position:absolute;top:-10%;left:0;width:100%;height:2px;background:rgba(255,255,255,.08)}html.kz-boot .kz-terminal .scan:after{animation:kz-scan 6s linear infinite}
@keyframes kz-scan{0%{top:-10%}100%{top:110%}}
@media (prefers-reduced-motion:reduce){html.kz-boot .kz-terminal .scan:after,.kz-terminal .cursor{animation:none}[data-s]{transition:none}}
/* Printing a public record is a thing people do with it, and three declarations were missing here.
   `color-scheme:dark` is set on <html> and never reset, so Chrome painted all four page margins
   near-black — 15% of a multi-page sheet. `--terminal` was left out of the flip, so the footer block
   printed as a black slab with #444 text and a #000 link on it, at a contrast of 1.0. And a table
   with `overflow-x:auto` is clipped at the sheet edge with nothing to say so: the 20-page MP index
   printed without the words `Részvétel` and `Frakció ellen` at all, and the cycle index printed the
   header `EREDMÉNY` forty times and `Elfogadva` never. A table that looks complete and is not is the
   worst thing a record site can put on paper. */
@media print{html{color-scheme:light}:root{--bg:#fff;--panel:#fff;--deep:#fff;--text:#111;--white:#000;--dim:#333;--dim2:#444;--dim3:#555;--border:#bbb;--border-hi:#999;--line2:#eee;--grid:transparent;--panel-deep:#fff;--terminal:#fff}
.tablewrap,.tswrap,.covwrap,.turnwrap,.stripwrap{overflow:visible!important}
.tablewrap table{font-size:11px}.tablewrap th,.tablewrap td{padding:2px 4px}

body{background:#fff;color:#111}.kz-topbar,.pgr,.filters button,.copy,.kz-corner,.scan,.insp-hint{display:none!important}.kz-topbar+*{margin-top:0}
tr[hidden]{display:table-row!important}[style*="opacity:0"]{opacity:1!important}
/* .tablewrap and th paint themselves with literal rgba rather than tokens, so flipping the palette never
   reached them: every table on the site printed as a black block with #444 headings on it. Found by lifting
   the print rules onto the screen and looking, which is the only way to see a stylesheet nobody renders. */
.tablewrap{background:#fff!important}th{background:#f2f2f2!important;color:#222!important}
tbody tr.hl td,tr:target td{background:#f6f6f6!important}tr.grp td{background:#fafafa!important}
tbody tr:hover td{background:transparent!important}
#run,#stop{display:none!important}#q{border-color:#ccc!important;background:#fafafa!important;color:#111!important}.panel,.kz-terminal{break-inside:avoid;border-color:#bbb}a{color:#000;text-decoration:underline}.chart svg .seat{opacity:1!important}}

/* The export layer lives LAST on purpose. `html.kz-export .against` and `.chart svg .against` have
   the same specificity, so whichever is written later wins — and written earlier, the export palette
   lost the dissent ring silently: sixteen members who voted against their own faction kept a white
   ring on a white ground. Specificity ties are decided by position, so the overrides sit at the end. */
/* Broadcast export. The site is dark by design; television is not, and a programme that has to redraw a
   chart in its own graphics loses the attribution with it. This palette exists for the instant the exporter
   reads computed styles off the live tree — it is added to <html>, read, and removed in the same tick, so a
   reader never sees it. Labels grow a little too: at 1920 pixels wide a 5-unit label is legible on a monitor
   and not on a screen across a studio. */
html.kz-export{--bg:#fff;--panel:#fff;--panel-deep:#fff;--terminal:#fff;--text:#111;--white:#000;
  --dim:#3f3f46;--dim2:#52525b;--dim3:#52525b;--dim4:#52525b;--line2:#e4e4e7;--grid:rgba(0,0,0,.10);
  --border:#c7c7cc;--border-hi:#8e8e93;--corner:#8e8e93;--ok:#047857;--bad:#b91c1c;--sz:#8a6d1f}
html.kz-export .seclabel{font-size:6.2px}html.kz-export .seclabel.s{font-size:4.4px}
html.kz-export .chart svg text,html.kz-export .covwrap svg text,html.kz-export .tswrap svg text{font-weight:400}
/* These are painted with white-alpha literals rather than variables, because the room is drawn for a dark
   page — on a white ground the chamber's floor, its empty seats and the ring around a member who voted
   against their own faction all vanish. The ring especially: it is the one mark on a vote chart that names
   a person's choice, and an export that silently drops it would be a picture that says something else. */
html.kz-export .floor{fill:rgba(0,0,0,.035)}
html.kz-export .rowline{stroke:rgba(0,0,0,.10)}
/* The seat cells are furniture, not data. On the dark page they recede on their own; on white the first
   attempt made them grey blocks that competed with the members and left the room looking moth-eaten, so
   they are pulled back until they read as a plan under the people rather than beside them. */
html.kz-export .seatshape{fill:rgba(0,0,0,.028);stroke:rgba(0,0,0,.085)}
html.kz-export .seatshape.occ,html.kz-export .occ{fill:rgba(0,0,0,.045)}
html.kz-export .seat-empty{stroke:rgba(0,0,0,.16)}
html.kz-export .aisle{stroke:rgba(0,0,0,.14)}
html.kz-export .fbarc{stroke:rgba(0,0,0,.16)}
html.kz-export .hit{fill:transparent}
html.kz-export .against{stroke:#111}
html.kz-export .rostrum{fill:rgba(0,0,0,.05);stroke:rgba(0,0,0,.18)}
/* Two more data marks painted with light literals rather than tokens, found by an adversarial review after
   the chamber's were fixed: the coverage chart's named share and the profile chart's first-term share. Both
   keep the light-means-X relationship their own key states — the named part stays the lighter of the two —
   but shifted into a range that exists on white. Left alone, the coverage export said no vote was ever
   recorded by name, and the profile export swapped its two legends. */
html.kz-export .cov .all{fill:#3f3f46}
html.kz-export .cov .named{fill:#a1a1aa}
html.kz-export .turn .first{fill:#a1a1aa}
html.kz-export .turn .back{fill:#3f3f46}
/* Between 900 and about 1100px the top bar's two halves overlapped: the right half (the ten-cycle strip,
   and on site-wide pages "Ugrás a ciklusra" before it) would not shrink, so the left half was squeezed
   below the width of its own brand and "KARZAT" ran into "UGRÁS". Now the left half keeps at least the
   brand, the breadcrumb's name is clipped, and the cycle strip scrolls under a fade the way it does on a
   phone, its numbers never squeezed. */
.kz-topbar .l{flex:0 1 auto;min-width:min-content}
.kz-topbar .r{flex:0 1 auto;min-width:0}
.kz-topbar .cyc{min-width:0;overflow-x:auto;scrollbar-width:none;mask-image:linear-gradient(to right,#000 calc(100% - 14px),transparent)}
.kz-topbar .cyc>*{flex-shrink:0}
.kz-topbar nav[aria-label="Útvonal"] .cur{max-width:28ch}
@media(max-width:1100px){.kz-topbar .cyc .hide-xs{display:none}}
.kz-topbar .tsearch{display:flex;align-items:center;margin:0}
.kz-topbar .tsearch input{width:200px;height:28px;background:transparent;border:1px solid var(--border-hi);color:var(--text);
  font:13px var(--sans);letter-spacing:0;text-transform:none;padding:0 9px}
.kz-topbar .tsearch input::placeholder{color:var(--dim3)}
.kz-topbar .tsearch input:focus{outline:none;border-color:var(--dim2);width:260px}
.kz-topbar .tsearch-link{display:none;color:var(--dim2);padding:6px 4px}
@media(max-width:1180px){.kz-topbar .tsearch input{width:150px}.kz-topbar .tsearch input:focus{width:200px}}
@media(max-width:760px){.kz-topbar .tsearch input{display:none}.kz-topbar .tsearch-link{display:inline-block}}
.lede.summary{margin:2px 0 18px;max-width:72ch;font-size:17px;line-height:1.5;color:var(--text)}
/* On a phone the small mono controls were 12-18px tall — a month chip, a panel's link tag, the copy button,
   the export buttons — under the 24px WCAG 2.2 sets as the floor for a target. A finger gets them taller;
   a mouse keeps the dense desktop layout. */
@media (pointer:coarse){
  h2 .tag a,.kz-terminal .method a{display:inline-block;padding-block:6px}
  .kz-topbar .brand{padding-block:6px}
  .mostrip .mo{padding:7px 9px;line-height:1.2}
  .cite-row .copy,button[data-lbl]{min-height:32px;padding-inline:10px}
  .cite details summary{padding-block:8px}
}
"""

JS_HASJS = """
// First statement in the bundle, before anything can throw. Controls that only a script can operate were
// shipped as static markup on 5,146 pages — filter and sort buttons, complete with `aria-pressed`, so a
// screen reader announced a state that could never change and a reader without JavaScript was offered
// affordances that did nothing. The stylesheet hides them until this line runs, which is the only honest
// signal that they will work.
(function(){
  document.documentElement.classList.add('js');
  // …and the gated controls get their toggle state here rather than from the builder. The stylesheet hides
  // them until the line above runs, but markup outlives a stylesheet: reader mode and text browsers drop the
  // CSS and keep the HTML, and a <button> there is once again a control announced to a
  // screen reader that nobody can operate. The builder ships the class ("on") that says which one is current;
  // the ARIA state is this script's to make, because this script is what makes it true.
  // Only groups that actually toggle. `.filters` is the site's generic control row and also holds pure
  // action buttons — the Riport page's nine SQL examples fill a textarea and are not states — so a group
  // earns aria-pressed by containing a current choice (the builder's `on` class), and one that has none
  // gets nothing. Announcing "not pressed" on a button that runs an example is the same fault one level up.
  var groups = document.querySelectorAll('.filters');
  for (var g = 0; g < groups.length; g++) {
    if (!groups[g].querySelector('button.on')) continue;
    var f = groups[g].querySelectorAll('button');
    for (var i = 0; i < f.length; i++) f[i].setAttribute('aria-pressed', f[i].classList.contains('on') ? 'true' : 'false');
  }
})();
"""

JS_TSTIP = """
(function(){
  // The charts' points already carry their exact figures as <title> children — the browser shows them, but
  // slowly, and only when the cursor lands on a four-pixel dot. This reads the same titles and shows the
  // nearest point's figure instantly, wherever the cursor is over the chart. Pointer-only by design: the
  // same numbers are in the table below and in every point's title, so a keyboard or touch reader loses
  // nothing that this adds.
  if (!window.matchMedia || !matchMedia('(hover:hover)').matches) return;
  document.querySelectorAll('.tswrap').forEach(function(wrap){
    var svg = wrap.querySelector('svg.ts'); if (!svg) return;
    var tip = null, pts = null, raf = 0;
    function collect(){
      pts = [];
      svg.querySelectorAll('circle,rect').forEach(function(el){
        var t = el.querySelector('title'); if (!t) return;
        var r = el.getBoundingClientRect();
        pts.push({ el: el, x: r.left + r.width / 2, y: r.top + Math.min(r.height / 2, 8), text: t.textContent });
      });
    }
    function hide(){ if (tip) { tip.remove(); tip = null; } pts = null; }
    wrap.addEventListener('mouseenter', collect);
    wrap.addEventListener('mouseleave', hide);
    wrap.addEventListener('scroll', hide);            // positions cached in client space go stale on scroll
    wrap.addEventListener('mousemove', function(e){
      if (raf) return;
      raf = requestAnimationFrame(function(){
        raf = 0;
        if (!pts) collect();
        var best = null, bd = Infinity;
        for (var i = 0; i < pts.length; i++) {
          var p = pts[i];
          if (p.el.classList.contains('dim')) continue;      // the legend filter hides these; so does the tip
          var dx = p.x - e.clientX, dy = p.y - e.clientY, d = dx * dx + dy * dy / 4;
          if (d < bd) { bd = d; best = p; }
        }
        if (!best) { hide(); return; }
        if (!tip) {
          tip = document.createElement('div');
          tip.className = 'tstip';
          tip.setAttribute('aria-hidden', 'true');
          wrap.appendChild(tip);
        }
        tip.textContent = best.text;
        var wr = wrap.getBoundingClientRect();
        var left = best.x - wr.left + wrap.scrollLeft, top = best.y - wr.top - 26;
        tip.style.left = Math.max(0, Math.min(left - tip.offsetWidth / 2, wrap.scrollWidth - tip.offsetWidth)) + 'px';
        tip.style.top = Math.max(0, top) + 'px';
      });
    });
  });
})();
"""

JS_FLOORF = """
(function(){
  // The kind names carry their plain-word definition in data-def; hovering one shows it in the same box the
  // charts use for their readout. Pointer-only: the identical text sits in the "Mit jelentenek a jogcímek?"
  // glossary right above the table, which is the keyboard, touch and no-script path.
  if (window.matchMedia && matchMedia('(hover:hover)').matches) {
    var tip = null;
    document.addEventListener('mouseover', function(e){
      var t = e.target.closest && e.target.closest('.term');
      if (!t) { if (tip) { tip.remove(); tip = null; } return; }
      if (!tip) {
        tip = document.createElement('div');
        tip.className = 'tstip';
        tip.style.maxWidth = '340px';
        tip.style.whiteSpace = 'normal';
        tip.setAttribute('aria-hidden', 'true');
      }
      tip.textContent = t.getAttribute('data-def') || '';
      var host = t.closest('.tablewrap') || t.parentElement;
      if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
      host.appendChild(tip);
      var hr = host.getBoundingClientRect(), tr = t.getBoundingClientRect();
      tip.style.left = Math.max(0, tr.left - hr.left + host.scrollLeft) + 'px';
      var above = tr.top - hr.top - tip.offsetHeight - 6;
      tip.style.top = (above >= 0 ? above : tr.bottom - hr.top + 6) + 'px';
    });
  }
})();

(function(){
  // The jogcím panel ships one finished table per faction and this only chooses which one is visible: no
  // arithmetic runs here, so the browser cannot disagree with the builder. The buttons live in a .filters
  // block, which the stylesheet keeps hidden until html.js — without a script there is one table and no
  // control pointing at the others.
  var box = document.getElementById('jogcim'); if (!box) return;
  var btns = box.querySelectorAll('button[data-fft]'); if (!btns.length) return;
  btns.forEach(function(b){
    b.addEventListener('click', function(){
      var want = b.getAttribute('data-fft');
      box.querySelectorAll('.ffv').forEach(function(v){ v.hidden = v.getAttribute('data-ffv') !== want; });
      btns.forEach(function(x){ var on = x === b; x.classList.toggle('on', on); x.setAttribute('aria-pressed', on ? 'true' : 'false'); });
    });
  });
})();
"""

JS_PAGER = """
(function(){
  // Every table with data-page-size gets a pager: 25 rows at a time, prev / next / page numbers / 'mind'.
  // Filters mark excluded rows with data-x and call table.__pager.render(true); sorters re-append rows and
  // call render(false). Without JS the whole table is in the page.
  function paginate(table){
    var per0 = parseInt(table.getAttribute('data-page-size') || '25', 10), per = per0, page = 1;
    var tbody = table.tBodies[0]; if (!tbody) return;
    var counter = table.getAttribute('data-counter') ? document.getElementById(table.getAttribute('data-counter')) : null;
    var wrap = table.closest('.tablewrap') || table;
    var nav = document.createElement('nav'); nav.className = 'pgr';
    // Two paginated tables on one page produced two <nav>s called 'Lapozás', which in a landmark list is
    // two entries a reader cannot tell apart. The table's own caption or the heading above it names them.
    var named = (table.caption && table.caption.textContent.trim())
             || (function(sec){ var h = sec && sec.querySelector('h2'); return h ? h.textContent.trim() : ''; })(table.closest('section'));
    nav.setAttribute('aria-label', named ? 'Lapozás: ' + named.slice(0, 60) : 'Lapozás');
    wrap.parentNode.insertBefore(nav, wrap.nextSibling);
    function render(reset){
      if (reset) page = 1;
      // A table whose rows live outside the page (table.__virtual: the long closed-cycle directories) keeps
      // only the shown page in the DOM; every other table hides and shows the rows it already has.
      var V = table.__virtual;
      var rows = V ? V.rows() : Array.prototype.slice.call(tbody.rows).filter(function(r){ return !r.classList.contains('empty') && !(r.cells.length === 1 && r.cells[0].colSpan > 1); }), vis = rows.filter(function(r){ return !r.hasAttribute('data-x'); });
      var total = vis.length, pages = Math.max(1, Math.ceil(total / per));
      if (page > pages) page = pages;
      var from = (page - 1) * per, to = Math.min(total, from + per);
      if (V) {
        Array.prototype.slice.call(tbody.rows).forEach(function(r){ if (!r.classList.contains('empty')) tbody.removeChild(r); });
        vis.slice(from, to).forEach(function(r){ r.hidden = false; tbody.appendChild(r); });
      } else {
        rows.forEach(function(r){ r.hidden = true; });
        vis.slice(from, to).forEach(function(r){ r.hidden = false; });
      }
      var pending = tbody.hasAttribute('data-rest') && !V;
      if (counter) counter.textContent = (total ? (from + 1) + '–' + to : '0') + ' / ' + total + (total !== rows.length ? ' (' + rows.length + ')' : '') + (pending ? ' · a többi ' + ((+tbody.getAttribute('data-total') || 0) - rows.length) + ' töltődik…' : '');
      if (pages <= 1 && per === per0 && total <= per0) { nav.innerHTML = ''; nav.hidden = true; return; }
      nav.hidden = false;
      var nums = [], seen = {};
      [1, 2, page - 2, page - 1, page, page + 1, page + 2, pages - 1, pages].forEach(function(n){ if (n >= 1 && n <= pages && !seen[n]) { seen[n] = 1; nums.push(n); } });
      nums.sort(function(a, b){ return a - b; });
      var html = '<button type="button" data-pg="prev"' + (page <= 1 ? ' disabled' : '') + ' aria-label="Előző oldal">‹</button>', last = 0;
      nums.forEach(function(n){ if (n - last > 1) html += '<span class="gap">…</span>'; html += '<button type="button" data-pg="' + n + '"' + (n === page ? ' aria-current="page" class="on"' : '') + '>' + n + '</button>'; last = n; });
      html += '<button type="button" data-pg="next"' + (page >= pages ? ' disabled' : '') + ' aria-label="Következő oldal">›</button>';
      html += '<button type="button" data-pg="all" class="all' + (per > per0 ? ' on' : '') + '">' + (per > per0 ? per0 + ' / oldal' : 'mind') + '</button>';
      nav.innerHTML = html;
    }
    var empty = null;
    function emptyRow(total){
      // an emptied table keeps its header and says so, instead of ending in a blank
      if (!total) { if (!empty) { empty = document.createElement('tr'); empty.className = 'empty'; var td = document.createElement('td'); td.colSpan = (table.tHead && table.tHead.rows[0] ? table.tHead.rows[0].cells.length : 1); td.textContent = 'Nincs találat.'; empty.appendChild(td); } if (empty.parentNode !== tbody) tbody.appendChild(empty); }
      else if (empty && empty.parentNode) empty.parentNode.removeChild(empty);
    }
    var render0 = render;
    render = function(reset){ render0(reset); var placeholder = Array.prototype.some.call(tbody.rows, function(r){ return r.cells.length === 1 && r.cells[0].colSpan > 1 && !r.classList.contains('empty'); }); emptyRow(placeholder ? 1 : tbody.querySelectorAll('tr:not([data-x]):not(.empty)').length); };
    nav.addEventListener('click', function(e){
      var b = e.target.closest('button[data-pg]'); if (!b) return;
      var v = b.getAttribute('data-pg'), had = document.activeElement === b;
      if (v === 'prev') page--; else if (v === 'next') page++;
      else if (v === 'all') { per = per > per0 ? per0 : 100000; page = 1; }
      else page = parseInt(v, 10);
      render(false);
      if (had) { var again = nav.querySelector('button[data-pg="' + v + '"]:not([disabled])') || nav.querySelector('button[data-pg="' + (v === 'prev' ? 'next' : v === 'next' ? 'prev' : 'all') + '"]') || nav.querySelector('button.on'); if (again) again.focus(); }
      var top = wrap.getBoundingClientRect().top; if (top < 60) window.scrollTo({top: window.pageYOffset + top - 64, behavior: 'auto'});
    });
    table.__pager = {render: render};
    render(false);
  }
  document.querySelectorAll('table[data-page-size]').forEach(paginate);
  // the career page's cycle menu is a <details> of links; it closes on a click elsewhere and on Escape
  document.querySelectorAll('details.jump').forEach(function(d){
    document.addEventListener('click', function(e){ if (d.open && !d.contains(e.target)) d.open = false; });
    d.addEventListener('keydown', function(e){ if (e.key === 'Escape' && d.open) { d.open = false; d.querySelector('summary').focus(); } });
  });
  window.__karzatRerender = function(table, reset){ if (table && table.__pager) table.__pager.render(reset); else if (table) { var rows = Array.prototype.slice.call(table.tBodies[0].rows); rows.forEach(function(r){ if (!r.classList.contains('grp')) r.hidden = r.hasAttribute('data-x'); }); } };
})();
"""

JS_INDEX = """
(function(){
  var tbody = document.getElementById('rows'), n = document.getElementById('n'); if (!tbody) return;
  var rows = Array.prototype.slice.call(tbody.rows), rule = 'all', result = 'all', year = 'all', q = '';
  // A month can arrive in the address: the Számok charts point here, one bar to one month. Without a script
  // the link still lands on the list at #dir and shows all of it — less, but never a broken promise. The
  // banner says which month is showing and offers the way back out, because a filtered list that does not
  // say it is filtered is a list that lies about how much the House did.
  var month = (new URLSearchParams(location.search).get('m') || 'all');
  if (!/^\\d{4}-\\d{2}$/.test(month)) month = 'all';
  function hayOf(r){ var more = r.querySelector('.more'); return ((r.textContent || '') + ' ' + (more ? more.getAttribute('title') : '')).toLowerCase(); }
  var hay = rows.map(hayOf), total = +tbody.getAttribute('data-total') || rows.length;
  function press(sel, on){ document.querySelectorAll(sel).forEach(function(x){ var isOn = x === on; x.classList.toggle('on', isOn); x.setAttribute('aria-pressed', isOn ? 'true' : 'false'); }); }
  var table = tbody.closest('table');
  function render(){
    var k = 0;
    rows.forEach(function(r, i){
      var ok = (rule === 'all' || r.getAttribute('data-rule') === rule) && (result === 'all' || r.getAttribute('data-result') === result) && (year === 'all' || r.getAttribute('data-y') === year) && (month === 'all' || r.getAttribute('data-m') === month) && (!q || hay[i].indexOf(q) >= 0);
      if (ok) { r.removeAttribute('data-x'); k++; } else r.setAttribute('data-x', '');
    });
    if (window.__karzatRerender) window.__karzatRerender(table, true); else n.textContent = k + ' / ' + rows.length;
  }
  document.querySelectorAll('button[data-rule]').forEach(function(b){ b.addEventListener('click', function(){ rule = b.getAttribute('data-rule'); press('button[data-rule]', b); render(); }); });
  document.querySelectorAll('button[data-result]').forEach(function(b){ b.addEventListener('click', function(){ result = b.getAttribute('data-result'); press('button[data-result]', b); render(); }); });
  document.querySelectorAll('button[data-year]').forEach(function(b){ b.addEventListener('click', function(){ year = b.getAttribute('data-year'); press('button[data-year]', b); render(); }); });
  if (month !== 'all') {
    var host = document.getElementById('dir') || tbody.closest('section') || tbody.parentNode;
    var note = document.createElement('div');
    note.className = 'hero-meta prose';
    note.style.margin = '8px 0';
    var honap = ['január', 'február', 'március', 'április', 'május', 'június', 'július', 'augusztus', 'szeptember', 'október', 'november', 'december'];
    var mi = +month.slice(5, 7);
    var mnev = (mi >= 1 && mi <= 12) ? month.slice(0, 4) + '. ' + honap[mi - 1] : month;
    note.innerHTML = 'Ez a lista most csak egy hónapot mutat: <b>' + mnev + '</b> szavazásait. ' +
      '<a href="' + location.pathname + '#dir">a teljes lista: mind a ' + total + ' szavazás</a>';
    host.insertBefore(note, host.firstChild);
  }
  document.getElementById('q').addEventListener('input', function(e){ q = e.target.value.trim().toLowerCase(); render(); });
  render();
  // The long directories bring the newest hundred rows in the page and the rest in one file: parsed once,
  // kept out of the document, and handed to the pager, which puts only the shown page back in.
  var rest = tbody.getAttribute('data-rest');
  if (rest && window.fetch) {
    fetch(rest).then(function(r){ if (!r.ok) throw new Error(r.status); return r.json(); }).then(function(list){
      var t = document.createElement('tbody'); t.innerHTML = list.join('');
      var more = Array.prototype.slice.call(t.rows);
      rows = rows.concat(more); hay = hay.concat(more.map(hayOf));
      table.__virtual = {rows: function(){ return rows; }};
      render();
    }).catch(function(){
      tbody.removeAttribute('data-rest');
      var p = document.createElement('p'); p.className = 'hero-meta prose';
      p.innerHTML = 'A lista többi része most nem töltődött be. Mind a ' + total + ' szavazás megvan a <a href="adatok/szavazasok.csv">CSV-ben</a>.';
      var w = tbody.closest('.tablewrap'); w.parentNode.insertBefore(p, w);
      render();
    });
  }
})();
"""

JS_VOTE = """
(function(){
  var table = document.getElementById('roll'); if (!table) return;
  var tbody = table.tBodies[0], rows = Array.prototype.slice.call(tbody.rows), dir = {};
  var fac = 'all', pos = 'all';
  function press(sel, on){ document.querySelectorAll(sel).forEach(function(x){ var isOn = x === on; x.classList.toggle('on', isOn); x.setAttribute('aria-pressed', isOn ? 'true' : 'false'); }); }
  function apply(){
    var k = 0;
    rows.forEach(function(r){ var ok = (fac === 'all' || r.getAttribute('data-f') === fac) && (pos === 'all' || r.getAttribute('data-p') === pos) && (!table.__textMatch || table.__textMatch(r)); if (ok) { r.removeAttribute('data-x'); k++; } else r.setAttribute('data-x', ''); });
    if (window.__karzatRerender) window.__karzatRerender(table, true); else document.getElementById('rn').textContent = k + ' / ' + rows.length;
    if (window.__karzatDimSeats) window.__karzatDimSeats(fac, pos);
  }
  table.__reapply = apply;
  document.querySelectorAll('button[data-fac]').forEach(function(b){ b.addEventListener('click', function(){ fac = b.getAttribute('data-fac'); press('button[data-fac]', b); apply(); }); });
  document.querySelectorAll('button[data-posf]').forEach(function(b){ b.addEventListener('click', function(){ pos = b.getAttribute('data-posf'); press('button[data-posf]', b); apply(); }); });
  var heads = table.querySelectorAll('th.sortable');
  heads.forEach(function(th, i){
    th.setAttribute('aria-sort', 'none');
    var btn = document.createElement('button'); btn.type = 'button'; btn.className = 'sortbtn';
    while (th.firstChild) btn.appendChild(th.firstChild);
    th.appendChild(btn);
    function sort(){
      var d = dir[i] = -(dir[i] || -1);
      var key = th.getAttribute('data-key');
      function val(r){ return key === 'text' ? (r.cells[0].textContent || '').trim() : (r.getAttribute('data-' + key) || ''); }
      rows.sort(function(a, b){ var x = val(a), y = val(b); var nx = parseFloat(x), ny = parseFloat(y); if (!isNaN(nx) && !isNaN(ny)) return (nx - ny) * d; return x.localeCompare(y, 'hu') * d; });
      rows.forEach(function(r){ tbody.appendChild(r); });
      heads.forEach(function(h){ h.setAttribute('aria-sort', h === th ? (d > 0 ? 'ascending' : 'descending') : 'none'); });
      if (window.__karzatRerender) window.__karzatRerender(table, false);
    }
    btn.addEventListener('click', sort);
  });
  apply();
})();

(function(){
  // The same month counted two ways. Both charts are in the page already; this hides one and adds the switch.
  var panel = document.getElementById('szavazasszam'); if (!panel) return;
  var bar = panel.querySelector('.viewsw'); if (!bar) return;
  var views = Array.prototype.slice.call(panel.querySelectorAll('.view'));
  if (views.length < 2) return;
  // Out of the heading. A screen reader builds a heading's name from everything inside it, so leaving the
  // switch there made the h2 announce "Szavazások havonta ülésnaponként" and put the two buttons in the
  // reading order twice. The placeholder sits in the markup inside the h2 and is empty until now, so moving
  // it here costs nothing and keeps the tab order — heading, switch, chart.
  panel.querySelector('h2').insertAdjacentElement('afterend', bar);
  var btns = [];
  function pick(i){
    views.forEach(function(v, j){ v.hidden = j !== i; });
    btns.forEach(function(b, j){ b.setAttribute('aria-pressed', String(j === i)); });
  }
  views.forEach(function(v, i){
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'vbtn';
    b.textContent = v.getAttribute('data-label');
    b.addEventListener('click', function(){ pick(i); });
    bar.appendChild(b);
    btns.push(b);
  });
  panel.classList.add('switched');
  pick(0);
})();
"""

JS_INSPECT = """
(function(){
  var chart = document.querySelector('.chart'), box = document.getElementById('insp'), src = document.getElementById('insp-data');
  if (!chart || !box || !src) return;
  var data; try { data = JSON.parse(src.textContent); } catch (e) { return; }
  var svg = chart.querySelector('svg'); if (!svg) return;
  var hint = box.innerHTML, pinned = null, colours = {};
  document.querySelectorAll('.legend .f[data-f] i').forEach(function(i){ colours[i.parentNode.getAttribute('data-f')] = i.style.background; });
  svg.querySelectorAll('.seat[data-az]').forEach(function(g){ if (g.hasAttribute('data-f') && !colours[g.getAttribute('data-f')]) { var c = g.querySelector('[fill]:not([fill="none"])'); if (c) colours[g.getAttribute('data-f')] = c.getAttribute('fill'); } });
  // keyboard: the chamber is one tab stop; ← → ↑ ↓ / Home / End walk the seats, Enter pins
  var seats = Array.prototype.slice.call(svg.querySelectorAll('.seat[data-az]'));
  seats.forEach(function(g, i){ g.setAttribute('tabindex', i === 0 ? '0' : '-1'); });
  function focusSeat(i){ if (!seats.length) return; i = (i + seats.length) % seats.length; seats.forEach(function(g, k){ g.setAttribute('tabindex', k === i ? '0' : '-1'); }); seats[i].focus(); }
  svg.addEventListener('keydown', function(e){
    var g = e.target.closest('.seat[data-az]'); if (!g) return; var i = seats.indexOf(g); if (i < 0) return;
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') { e.preventDefault(); focusSeat(i + 1); }
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') { e.preventDefault(); focusSeat(i - 1); }
    else if (e.key === 'Home') { e.preventDefault(); focusSeat(0); }
    else if (e.key === 'End') { e.preventDefault(); focusSeat(seats.length - 1); }
  });
  var POS = {igen:'igen', nem:'nem', tartozkodott:'tartózkodott', jelen_nem_szavazott:'jelen, nem szavazott', nem_szavazott:'nem szavazott', bejelentett_hianyzo:'előre bejelentett hiányzó', igazoltan_tavol:'igazoltan távol'};
  var PHOTO_BASE = '/assets/portre/', PHOTO_EXT = '.webp';   // our own grey copy, ~3 kB; the picture is
  // already the size and the tone it is drawn at, so nothing is downloaded or filtered that is not shown
  var root = (document.querySelector('a.brand') || {}).getAttribute ? document.querySelector('a.brand').getAttribute('href').replace(/index\\.html$/, '') : '';
  var mpBase = (svg.closest('body').querySelector('.pager') ? '../kepviselo/' : 'kepviselo/');
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  function render(az){
    var d = data[az]; if (!d) return;
    var name = d[0], fac = d[1], mandate = d[2], seat = d[3], pos = d[4], cast = d[5], inroll = d[6], w = d[7], a = d[8], streak = d[9], office = d[10] || '';
    var c = colours[fac] || '#8a8a8a';
    var part = inroll ? Math.round(100 * cast / inroll) : 0, agree = (w + a) ? Math.round(100 * w / (w + a)) : null;
    var sq = '';
    for (var i = 0; i < streak.length; i++) { var ch = streak[i]; sq += '<i class="' + (ch === '.' ? 'x' : ch) + (i === streak.length - 1 ? ' now' : '') + '" style="--c:' + c + '"></i>'; }
    box.innerHTML = '<img class="portrait insp" src="' + PHOTO_BASE + esc(az) + PHOTO_EXT + '" alt="" width="192" height="256" loading="lazy" decoding="async" referrerpolicy="no-referrer" title="fénykép: parlament.hu" onerror="this.remove()">' +
      '<div class="row1"><span class="name"><a href="' + mpBase + esc(az) + '.html">' + esc(name) + '</a></span>' +
      '<span class="meta"><i class="d" style="--c:' + c + '"></i> ' + esc(fac) + (office ? ' · <b>' + esc(office) + '</b>' : '') + ' · ' + esc(mandate) + (seat ? ' · ' + esc(seat) : '') + '</span>' +
      '<span class="badge' + (pos === 'igen' ? ' ok' : pos === 'nem' ? ' no' : ' mid') + '">' + esc(POS[pos] || pos) + '</span></div>' +
      '<div class="row2"><span class="rec"><span class="lbl">a ciklusban</span>leadott <b>' + cast + '</b> / ' + inroll + ' (' + part + '%) · frakciójával <b>' + w + '</b> · ellene <b>' + a + '</b>' + (agree !== null ? ' · egyezés ' + agree + '%' : '') + '</span>' +
      '<span class="streak" title="az utolsó ' + streak.length + ' név szerinti szavazás eddig a szavazásig: frakciójával (szín) · ellene (fehér) · nem adott le (üres)"><span class="lbl">utolsó ' + streak.length + '</span>' + sq + '</span></div>' +
      (pinned ? '<span class="pin">rögzítve<button type="button" data-unpin>Esc</button></span>' : '');
  }
  function mark(az, on){
    svg.querySelectorAll('.seat[data-az="' + az + '"]').forEach(function(g){ g.classList.toggle('hl', on); });
    document.querySelectorAll('tr[data-az="' + az + '"]').forEach(function(r){ r.classList.toggle('hl', on); });
  }
  function show(az){ if (pinned && pinned !== az) return; render(az); }
  function reset(){ if (pinned) return; box.innerHTML = hint; }
  svg.addEventListener('mouseover', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; mark(g.getAttribute('data-az'), true); show(g.getAttribute('data-az')); });
  svg.addEventListener('mouseout', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; if (pinned !== g.getAttribute('data-az')) mark(g.getAttribute('data-az'), false); reset(); });
  svg.addEventListener('focusin', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; mark(g.getAttribute('data-az'), true); show(g.getAttribute('data-az')); });
  svg.addEventListener('focusout', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; if (pinned !== g.getAttribute('data-az')) mark(g.getAttribute('data-az'), false); reset(); });
  function pin(az){ if (pinned) mark(pinned, false); pinned = az; chart.classList.add('pinned'); mark(az, true); render(az); }
  function unpin(){ if (pinned) mark(pinned, false); pinned = null; chart.classList.remove('pinned'); box.innerHTML = hint; }
  // Each seat is a real link to that person's career page — that is what a keyboard and a reader without
  // JavaScript get. Where the script is running the card is the better answer, so the click is intercepted;
  // a modified click (new tab, new window) is left alone, because the reader asked for the page.
  svg.addEventListener('click', function(e){
    var g = e.target.closest('.seat[data-az]');
    if (!g) { unpin(); return; }
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    var az = g.getAttribute('data-az'); if (pinned === az) unpin(); else pin(az);
  });
  svg.addEventListener('keydown', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); var az = g.getAttribute('data-az'); if (pinned === az) unpin(); else pin(az); } });
  box.addEventListener('click', function(e){ if (e.target.closest('[data-unpin]')) unpin(); });
  document.addEventListener('keydown', function(e){ if (e.key === 'Escape') unpin(); });
  // the roll-call table talks back: hovering a row lights its seat
  document.querySelectorAll('tr[data-az]').forEach(function(r){
    r.addEventListener('mouseenter', function(){ mark(r.getAttribute('data-az'), true); show(r.getAttribute('data-az')); });
    r.addEventListener('mouseleave', function(){ if (pinned !== r.getAttribute('data-az')) mark(r.getAttribute('data-az'), false); reset(); });
  });
  // filters dim the seats they exclude
  window.__karzatDimSeats = function(fac, pos){
    svg.querySelectorAll('.seat').forEach(function(g){ var ok = (fac === 'all' || g.getAttribute('data-f') === fac) && (pos === 'all' || g.getAttribute('data-pos') === pos); g.classList.toggle('dim', !ok); });
  };
})();
"""

JS_HALL = """
(function(){
  // The landing page's chamber: every seat is the member who sits in it. Hover or focus names them and shows the
  // cycle record the MP page prints; a click pins the card (Esc or a click on the floor releases it, a click on the
  // name opens the page); the legend filters to one faction. Keyboard: the chamber is one tab stop, arrows walk the
  // seats in seating order, Enter pins. Everything is in the page — no request is made.
  var hall = document.querySelector('.chamber-today'), box = document.getElementById('hall'), src = document.getElementById('hall-data');
  if (!hall || !box || !src) return;
  var data; try { data = JSON.parse(src.textContent); } catch (e) { return; }
  var svg = hall.querySelector('svg'); if (!svg) return;
  var hint = box.innerHTML, pinned = null, colours = {};
  document.querySelectorAll('.chamber-today .legend .f[data-f] i').forEach(function(i){ colours[i.parentNode.getAttribute('data-f')] = i.style.background; });
  var PHOTO_BASE = '/assets/portre/', PHOTO_EXT = '.webp';   // our own grey copy, ~3 kB; the picture is
  // already the size and the tone it is drawn at, so nothing is downloaded or filtered that is not shown
  var mpBase = src.getAttribute('data-mp-base') || '';
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  var seats = Array.prototype.slice.call(svg.querySelectorAll('.seat[data-az]'));
  seats.forEach(function(g, i){ g.setAttribute('tabindex', i === 0 ? '0' : '-1'); });
  function focusSeat(i){ if (!seats.length) return; i = (i + seats.length) % seats.length; seats.forEach(function(g, k){ g.setAttribute('tabindex', k === i ? '0' : '-1'); }); seats[i].focus(); }
  function render(az){
    var d = data[az]; if (!d) return;
    var name = d[0], fac = d[1], mandate = d[2], seat = d[3], cast = d[4], inroll = d[5], w = d[6], a = d[7], sp = d[8], com = d[9];
    var photo = d[10] || (PHOTO_BASE + esc(az) + PHOTO_EXT), credit = d[11] || 'fénykép: parlament.hu';   // the House's non-MP members are not on parlament.hu's portrait endpoint
    var office = d[12] || '';                            // Speaker, deputy Speaker, clerk — drawn on the platform too
    var sz = (fac === 'szószóló');                       // a nationality spokesperson: sits and speaks, never votes
    var km = (fac === 'kormánytag');                     // a member of the government without a mandate: the same
    var c = colours[fac] || '#8a8a8a';
    var part = inroll ? Math.round(100 * cast / inroll) : null, agree = (w + a) ? Math.round(100 * w / (w + a)) : null;
    var who = (sz || km) ? esc(name) : '<a href="' + mpBase + esc(az) + '.html">' + esc(name) + '</a>';
    box.innerHTML = '<img class="portrait insp" src="' + esc(photo) + '" alt="" width="195" height="260" loading="lazy" decoding="async" referrerpolicy="no-referrer" title="' + esc(credit) + '" onerror="this.remove()">' +
      '<div class="row1"><span class="name">' + who + '</span>' +
      '<span class="meta"><i class="d" style="--c:' + c + '"></i> ' + (sz ? 'nemzetiségi szószóló' : km ? 'kormánytag, nem képviselő' : esc(fac)) + (office ? ' · <b>' + esc(office) + '</b>' : '') + ' · ' + esc(mandate) + (seat ? ' · ' + esc(seat) : '') + '</span></div>' +
      '<div class="row2"><span class="rec"><span class="lbl">a ciklusban</span>' +
      (sz ? 'nem szavaz — a szószóló felszólalhat és bizottságban dolgozik' + (com ? ' · bizottság <b>' + com + '</b>' : '')
        : km ? 'nem szavaz — a kormány tagja mandátum nélkül; a miniszteri padban ül és felszólal'
          : (inroll ? 'leadott <b>' + cast + '</b> / ' + inroll + ' (' + part + '%) · frakciójával <b>' + w + '</b> · ellene <b>' + a + '</b>' + (agree !== null ? ' · egyetért <b>' + agree + '%</b>' : '') : 'még nincs név szerinti szavazása')) +
      (sp ? ' · felszólalás <b>' + sp + '</b>' : '') + '</span>' +
      (pinned ? '<span class="pin">rögzítve<button type="button" data-unpin>Esc</button></span>' : '') + '</div>';
  }
  function mark(az, on){ svg.querySelectorAll('.seat[data-az="' + az + '"]').forEach(function(g){ g.classList.toggle('hl', on); }); }
  function show(az){ if (pinned && pinned !== az) return; render(az); }
  function reset(){ if (pinned) return; box.innerHTML = hint; }
  svg.addEventListener('mouseover', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; mark(g.getAttribute('data-az'), true); show(g.getAttribute('data-az')); });
  svg.addEventListener('mouseout', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; if (pinned !== g.getAttribute('data-az')) mark(g.getAttribute('data-az'), false); reset(); });
  svg.addEventListener('focusin', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; mark(g.getAttribute('data-az'), true); show(g.getAttribute('data-az')); });
  svg.addEventListener('focusout', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) return; if (pinned !== g.getAttribute('data-az')) mark(g.getAttribute('data-az'), false); reset(); });
  function pin(az){ if (pinned) mark(pinned, false); pinned = az; hall.classList.add('pinned'); mark(az, true); render(az); }
  function unpin(){ if (pinned) mark(pinned, false); pinned = null; hall.classList.remove('pinned'); box.innerHTML = hint; }
  svg.addEventListener('click', function(e){ var g = e.target.closest('.seat[data-az]'); if (!g) { unpin(); return; } var az = g.getAttribute('data-az'); if (pinned === az) unpin(); else pin(az); });
  svg.addEventListener('keydown', function(e){
    var g = e.target.closest('.seat[data-az]'); if (!g) return; var i = seats.indexOf(g);
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') { e.preventDefault(); focusSeat(i + 1); }
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') { e.preventDefault(); focusSeat(i - 1); }
    else if (e.key === 'Home') { e.preventDefault(); focusSeat(0); }
    else if (e.key === 'End') { e.preventDefault(); focusSeat(seats.length - 1); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); var az = g.getAttribute('data-az'); if (pinned === az) unpin(); else pin(az); }
  });
  box.addEventListener('click', function(e){ if (e.target.closest('[data-unpin]')) unpin(); });
  document.addEventListener('keydown', function(e){ if (e.key === 'Escape') unpin(); });
  // the legend filters: one faction at a time, the rest dimmed (a second click clears it)
  var fac = 'all';
  // the legend ships as inert spans (information without a script); the running script upgrades each into
  // the toggle button it binds below — no reader ever meets a focusable control that does nothing
  document.querySelectorAll('.chamber-today .legend span.f[data-hf]').forEach(function(sp){
    var b = document.createElement('button'); b.type = 'button'; b.className = sp.className;
    b.setAttribute('data-hf', sp.getAttribute('data-hf')); b.setAttribute('data-f', sp.getAttribute('data-f') || '');
    b.setAttribute('aria-pressed', 'false'); b.title = 'csak ' + sp.getAttribute('data-hf') + ' — mégegyszer: mind';
    b.innerHTML = sp.innerHTML; sp.parentNode.replaceChild(b, sp);
  });
  document.querySelectorAll('.chamber-today .legend button[data-hf]').forEach(function(b){
    b.addEventListener('click', function(){
      fac = (fac === b.getAttribute('data-hf')) ? 'all' : b.getAttribute('data-hf');
      document.querySelectorAll('.chamber-today .legend button[data-hf]').forEach(function(x){ var on = fac !== 'all' && x === b; x.classList.toggle('on', on); x.setAttribute('aria-pressed', on ? 'true' : 'false'); });
      svg.querySelectorAll('.seat[data-f]').forEach(function(g){ g.classList.toggle('dim', fac !== 'all' && g.getAttribute('data-f') !== fac); });
    });
  });
})();
"""

JS_FACT = """
(function(){
  // The footer's fact rotates on a click. The pool is fetched once from the site root and cached in the tab, so a
  // reader who keeps clicking never pays for it twice; with JavaScript off the page's own fact stands as built.
  var line = document.querySelector('.factline'); if (!line) return;
  var btn = line.querySelector('[data-fact-next]'), holder = line.querySelector('[data-fact]');
  if (!btn || !holder) return;
  var sc = document.querySelector('script[src$="assets/karzat.js"]');
  var root = sc ? sc.getAttribute('src').replace(/assets\\/karzat\\.js$/, '') : '';
  var pool = null, i = -1;
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  function show(){
    if (!pool || !pool.length) return;
    i = (i + 1) % pool.length;
    var f = pool[i];
    holder.innerHTML = (f.href ? '<a href="' + esc(root + f.href) + '">' + esc(f.hu) + '</a>' : esc(f.hu))
      + ' <i class="sub">' + esc(f.scope || '') + '</i>';
  }
  btn.addEventListener('click', function(){
    if (pool) return show();
    var x = new XMLHttpRequest(); x.open('GET', root + 'tenyek.json');
    x.onload = function(){ try { pool = (JSON.parse(x.responseText) || {}).facts || []; } catch (e) { pool = []; }
      if (!pool.length) { btn.remove(); return; }
      var here = holder.textContent.trim();
      for (var k = 0; k < pool.length; k++) if (here.indexOf(pool[k].hu.slice(0, 24)) === 0) i = k;   // continue from the one on the page
      show(); };
    x.onerror = function(){ btn.remove(); };
    x.send();
  });
})();
"""

JS_TEXTFILTER = """
(function(){
  // <input data-filter-table="id"> narrows a table by text (accent-insensitive); the button filters of the same
  // table consult table.__textMatch, so both narrow together.
  function fold(s){ return String(s || '').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g, ''); }
  document.querySelectorAll('input[data-filter-table]').forEach(function(inp){
    var table = document.getElementById(inp.getAttribute('data-filter-table')); if (!table || !table.tBodies[0]) return;
    var all = Array.prototype.slice.call(table.tBodies[0].rows), rows = [], groups = [], cur = null, curTxt = '';
    all.forEach(function(r){ if (r.classList.contains('grp')) { cur = r; curTxt = fold(r.textContent); groups.push(r); r.__rows = []; return; } r.__hay = fold(r.textContent) + ' ' + curTxt; rows.push(r); if (cur) cur.__rows.push(r); });
    table.__textq = '';
    table.__textMatch = function(r){ return !table.__textq || (r.__hay || fold(r.textContent)).indexOf(table.__textq) >= 0; };
    table.__rowf = null;                                       // an attribute filter set by button[data-rowf] (below), if any
    function apply(){
      if (table.__reapply) { table.__reapply(); return; }
      rows.forEach(function(r){ var ok = table.__textMatch(r) && (!table.__rowf || r.getAttribute(table.__rowf[0]) === table.__rowf[1]); if (ok) r.removeAttribute('data-x'); else r.setAttribute('data-x', ''); });
      groups.forEach(function(g){ var any = g.__rows.some(function(r){ return !r.hasAttribute('data-x'); }); g.hidden = !any; });
      if (window.__karzatRerender) window.__karzatRerender(table, true);
    }
    table.__applyFilters = apply;
    inp.addEventListener('input', function(){ table.__textq = fold(inp.value).trim(); apply(); });
  });
  // <button data-rowf="attr:value" data-table="id"> (or data-rowf="all") beside a text box: keeps rows whose attribute equals the value
  document.querySelectorAll('button[data-rowf]').forEach(function(b){
    var table = document.getElementById(b.getAttribute('data-table')); if (!table) return;
    b.addEventListener('click', function(){
      var v = b.getAttribute('data-rowf');
      table.__rowf = (v === 'all') ? null : v.split(':');
      document.querySelectorAll('button[data-rowf][data-table="' + table.id + '"]').forEach(function(x){ var on = x === b; x.classList.toggle('on', on); x.setAttribute('aria-pressed', on ? 'true' : 'false'); });
      if (table.__applyFilters) table.__applyFilters();
    });
  });
})();
"""

JS_MP = """
(function(){
  var t = document.getElementById('mine'); if (!t) return;
  var rows = Array.prototype.slice.call(t.tBodies[0].rows), n = document.getElementById('rn'), al = 'all', yr = 'all';
  function apply(){ var k = 0; rows.forEach(function(r){ var ok = (al === 'all' || r.getAttribute('data-al') === al) && (yr === 'all' || r.getAttribute('data-y') === yr) && (!t.__textMatch || t.__textMatch(r)); if (ok) { r.removeAttribute('data-x'); k++; } else r.setAttribute('data-x', ''); }); if (window.__karzatRerender) window.__karzatRerender(t, true); else n.textContent = k + ' / ' + rows.length; }
  t.__reapply = apply;
  function press(sel, on){ document.querySelectorAll(sel).forEach(function(x){ var isOn = x === on; x.classList.toggle('on', isOn); x.setAttribute('aria-pressed', isOn ? 'true' : 'false'); }); }
  document.querySelectorAll('button[data-alf]').forEach(function(b){ b.addEventListener('click', function(){ al = b.getAttribute('data-alf'); press('button[data-alf]', b); apply(); }); });
  document.querySelectorAll('button[data-yf]').forEach(function(b){ b.addEventListener('click', function(){ yr = b.getAttribute('data-yf'); press('button[data-yf]', b); apply(); }); });
  apply();
})();
"""

JS_CITE = """
(function(){
  // The citation names the page by its site-root path when no deployed origin was configured at build time;
  // in a browser the origin is known, so print the address the reader is actually looking at.
  var sc = document.querySelector('script[src$="assets/karzat.js"]'), root = sc ? sc.getAttribute('src').replace(/assets\\/karzat\\.js$/, '') : '';
  document.querySelectorAll('.cite[data-path]').forEach(function(sec){
    var p = sec.getAttribute('data-path'); if (!p || /^[a-z]+:/i.test(p)) return;
    var abs; try { abs = new URL(root + p, location.href).href; } catch (e) { return; }
    sec.querySelectorAll('pre').forEach(function(pre){ pre.textContent = pre.textContent.split(p).join(abs); });
  });
  document.querySelectorAll('.cite [data-copy]').forEach(function(b){
    b.addEventListener('click', function(){
      var pre = b.parentNode.querySelector('pre'); if (!pre) return;
      var done = function(){ b.classList.add('done'); b.textContent = 'másolva'; setTimeout(function(){ b.classList.remove('done'); b.textContent = 'másolás'; }, 1500); };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(pre.textContent).then(done, function(){});
      else { var r = document.createRange(); r.selectNodeContents(pre); var sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r); try { document.execCommand('copy'); done(); } catch (e) {} }
    });
  });
})();
"""

JS_SPEECHSEARCH = """
(function(){
  // felszolalas/kereses.html: terms are AND-ed; each term matches tokens by prefix (3+ letters, accents folded); the index
  // is sharded by the token's first two letters (idx2/xx.json; the digit is a format version, see the builder), the results table lists the speeches newest first and
  // fetches the visible pages' texts for a snippet.
  var q = document.getElementById('spq'), body = document.getElementById('spres'), n = document.getElementById('spn'), table = body && body.closest('table');
  var byDate = document.getElementById('spdate');
  var SHOW_MAX = 200;        // rows built into the table; the pager walks these twenty at a time
  if (!q || !body) return;
  body.innerHTML = '<tr><td colspan="3" class="hero-meta">Kezdj el gépelni (legalább három betű).</td></tr>';
  function fold(s){ return String(s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase(); }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  var meta = null, metaFailed = false, metaWaiters = [], shards = {}, texts = {}, seq = 0;
  function get(url, cb){ var x = new XMLHttpRequest(); x.open('GET', url); x.onload = function(){ if (x.status >= 400) return cb(null); try { cb(JSON.parse(x.responseText)); } catch (e) { cb(null); } }; x.onerror = function(){ cb(null); }; x.send(); }
  function shard2(key, cb){ if (shards[key] !== undefined) return cb(shards[key]); get('idx2/' + key + '.json', function(d){ shards[key] = d || {}; cb(shards[key]); }); }
  function shard(term, cb){ shard2(term.slice(0, 2), function(sh){ if (sh && sh.__split) shard2(term.slice(0, 3), cb); else cb(sh); }); }   // a big two-letter shard is split by the third letter
  function withMeta(cb){ if (meta) return cb(); if (metaFailed) return cb(); metaWaiters.push(cb); if (metaWaiters.length > 1) return; get('meta2.json', function(d){ if (d) meta = d; else metaFailed = true; var w = metaWaiters; metaWaiters = []; w.forEach(function(f){ f(); }); }); }
  var urlTimer = null;
  function syncUrl(){ clearTimeout(urlTimer); urlTimer = setTimeout(function(){ if (!history.replaceState) return; var v = q.value.trim(); history.replaceState(null, '', v ? '?q=' + encodeURIComponent(v) : location.pathname); }, 300); }
  function search(){
    var my = ++seq;
    var terms = (fold(q.value).match(/[a-z0-9]{3,}/g) || []).filter(function(t, i, a){ return a.indexOf(t) === i; });
    if (!terms.length) { body.innerHTML = '<tr><td colspan="4" class="hero-meta">Kezdj el gépelni (legalább három betű).</td></tr>'; n.textContent = ''; if (window.__karzatRerender && table) window.__karzatRerender(table, true); return; }
    var need = terms.length + 1, sets = [];
    function step(){ if (--need > 0 || my !== seq) return; render(); }
    withMeta(step);
    terms.forEach(function(t, i){
      shard(t, function(sh){
        // One typed word can match many indexed tokens by prefix, and BM25 wants them treated as one term:
        // its frequency in a document is the sum over the tokens that matched, and its document frequency is
        // the number of documents any of them reached.
        var tf = {};
        for (var k in sh) if (k !== '__split' && k.indexOf(t) === 0) {
          var arr = sh[k];
          for (var j = 0; j + 1 < arr.length; j += 2) tf[arr[j]] = (tf[arr[j]] || 0) + arr[j + 1];
        }
        sets[i] = tf; step();
      });
    });
    function render(){
      if (!meta) { body.innerHTML = '<tr><td colspan="3" class="hero-meta">A kereső listája (meta2.json) nem tölthető be.</td></tr>'; n.textContent = ''; return; }
      // Ranked, not filtered. Requiring every word and then ordering by date is what this page did, and on
      // 492 questions the record answers for itself it put the right speech in the first ten 7.7% of the
      // time — a long question matched almost nothing, and what it matched came back by accident of date.
      // BM25 over the same index finds 40.6% — the figure the page quotes comes from
      // data/derived/search_bench.json, and this comment is the last place a copy of it lives by hand. A word that appears in half the speeches counts for little; a
      // word that appears in twelve counts for a great deal; a short speech saying it twice beats a long one
      // saying it twice. Nothing here is new to information retrieval, and none of it was on this page.
      var N = meta.length, k1 = 1.5, bb = 0.75, avg = 0;
      for (var i = 0; i < N; i++) avg += (meta[i][7] || 0);
      avg = avg / Math.max(1, N) || 1;
      var score = {}, any = false;
      for (var s = 0; s < sets.length; s++) {
        var df = 0, tfs = sets[s];
        for (var kk in tfs) df++;
        if (!df) continue;
        var idf = Math.log(1 + (N - df + 0.5) / (df + 0.5));
        for (var d in tfs) {
          var f = tfs[d], dl = meta[d][7] || avg;
          score[d] = (score[d] || 0) + idf * f * (k1 + 1) / (f + k1 * (1 - bb + bb * dl / avg));
          any = true;
        }
      }
      var hits = [];
      if (any) { for (var d2 in score) hits.push(+d2);
                 hits.sort(function(a, b){ return score[b] - score[a] || b - a; }); }
      if (byDate && byDate.checked) hits.sort(function(a, b){ return b - a; });   // ids are chronological
      // Dropping the requirement that every word appear turns a sentence-length question into most of the
      // corpus: "a magyar gazdaság helyzete és a jövő évi költségvetés" scores 19,602 of cycle 40's 24,365
      // speeches, and building a row for each of them is five megabytes of HTML into innerHTML — the tab
      // stops responding. Ranked results have a long tail by construction and nobody reads past the first
      // page of it; the cut is stated rather than silent, because a hidden cut is how a search comes to look
      // like it found nothing beyond what it showed.
      var scored = hits.length;
      if (hits.length > SHOW_MAX) hits = hits.slice(0, SHOW_MAX);
      body.innerHTML = hits.map(function(i){ var m = meta[i]; var who = m[3] ? '<a href="../kepviselo/' + esc(m[3]) + '.html">' + esc(m[2]) + '</a>' : esc(m[2]);
        return '<tr data-i="' + i + '"><td class="ts mono"><a href="' + esc(m[0]) + '.html">' + esc(m[1]) + '</a></td><td>' + who + '<span class="sub">' + esc(m[4] || '') + (m[6] ? ' · ' + esc(m[6]) : '') + '</span></td><td>' + esc(m[5] || '') + '<span class="snip"></span></td></tr>'; }).join('')
        || '<tr><td colspan="3" class="hero-meta">Nincs találat.</td></tr>';
      n.textContent = (scored > hits.length
        ? 'a legjobb ' + hits.length + ' a ' + scored.toLocaleString('hu-HU') + ' találatból'
        : hits.length + ' találat')
        + (any && !(byDate && byDate.checked) ? ' · relevancia szerint' : '');
      if (window.__karzatRerender && table) window.__karzatRerender(table, true);
      snippets(terms);
    }
  }
  function snippets(terms){
    var rows = Array.prototype.slice.call(body.rows).filter(function(r){ return !r.hidden && r.hasAttribute('data-i'); });
    rows.forEach(function(r){
      var i = parseInt(r.getAttribute('data-i'), 10), m = meta[i], cell = r.querySelector('.snip'); if (!cell || cell.getAttribute('data-done')) return;
      cell.setAttribute('data-done', '1');
      var fill = function(d){ if (!d || !d.paragraphs) { cell.textContent = ''; return; }
        // matches are found on the folded text at word starts (the index rule) and painted on the original by the same
        // offsets — folding a precomposed letter keeps the length, so the offsets line up
        var txt = d.paragraphs.join(' '), f = fold(txt);
        if (f.length !== txt.length) f = txt.toLowerCase();
        var spans = [], first = -1;
        terms.forEach(function(t){ var re = new RegExp('(^|[^a-z0-9])' + t.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&'), 'g'), m; while ((m = re.exec(f))) { var st = m.index + m[1].length, en = st + t.length; while (en < f.length && /[a-z0-9]/.test(f[en])) en++; spans.push([st, en]); if (first < 0 || st < first) first = st; if (spans.length > 40) break; } });
        if (first < 0) { cell.textContent = txt.slice(0, 160) + (txt.length > 160 ? '…' : ''); return; }
        var a = Math.max(0, first - 90), b = Math.min(txt.length, first + 130), out = '', pos = a;
        spans.sort(function(x, y){ return x[0] - y[0]; }).forEach(function(sp){ if (sp[1] <= a || sp[0] >= b || sp[0] < pos) return; out += esc(txt.slice(pos, sp[0])) + '<mark>' + esc(txt.slice(sp[0], Math.min(sp[1], b))) + '</mark>'; pos = Math.min(sp[1], b); });
        out += esc(txt.slice(pos, b));
        cell.innerHTML = (a > 0 ? '…' : '') + out + (b < txt.length ? '…' : ''); };
      if (texts[m[0]]) fill(texts[m[0]]); else get(m[0] + '.json', function(d){ texts[m[0]] = d; fill(d); });
    });
  }
  // The order switch had no listener at all: ticking it changed nothing until the reader happened to
  // type another character, at which point the results silently rearranged themselves. A control that
  // does nothing when used is worse than one that is not there.
  if (byDate) byDate.addEventListener('change', search);
  q.addEventListener('input', function(){ syncUrl(); search(); });
  if (table) table.addEventListener('click', function(e){ if (e.target.closest && e.target.closest('button')) setTimeout(function(){ snippets((fold(q.value).match(/[a-z0-9]{3,}/g) || [])); }, 50); });
  document.addEventListener('click', function(e){ var b = e.target.closest && e.target.closest('nav.pgr button'); if (b && table && b.closest('nav.pgr') && b.closest('nav.pgr').previousElementSibling && b.closest('nav.pgr').previousElementSibling.contains(table)) setTimeout(function(){ snippets((fold(q.value).match(/[a-z0-9]{3,}/g) || [])); }, 50); });
  if (location.search) { var m = /[?&]q=([^&]+)/.exec(location.search); if (m) { q.value = decodeURIComponent(m[1].replace(/\\+/g, ' ')); search(); } }
})();
"""

JS_TOWN = """
(function(){
  // kepviselom/index.html: a settlement or a postcode (Budapest: a district) → its OEVK(s) → the MP; the lists are
  // telepules.json and iranyitoszam.json, loaded on the first keystroke; a city the annex splits by streets lists
  // every candidate and says the address decides. A postcode names a settlement, never a district of the annex's own.
  var q = document.getElementById('town'), out = document.getElementById('townres'), mapEl = document.getElementById('oevk-map'); if (!q || !out || !mapEl) return;
  var map; try { map = JSON.parse(mapEl.textContent); } catch (e) { return; }
  function fold(s){ return String(s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim(); }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  var data = null, loading = false, keys = null, zips = null;
  function get(url, cb){ var x = new XMLHttpRequest(); x.open('GET', url); x.onload = function(){ var v = null; try { v = JSON.parse(x.responseText); } catch (e) { v = null; } cb(v); }; x.onerror = function(){ cb(null); }; x.send(); }
  function load(cb){
    if (data) return cb();
    if (loading) return;
    loading = true;
    get('telepules.json', function(v){
      data = v || {}; keys = Object.keys(data).map(function(k){ return [fold(k), k]; });
      get('iranyitoszam.json', function(z){ zips = z || {}; cb(); });
    });
  }
  var urlTimer = null;
  function syncUrl(){ clearTimeout(urlTimer); urlTimer = setTimeout(function(){ if (!history.replaceState) return; var v = q.value.trim(); history.replaceState(null, '', v ? '?t=' + encodeURIComponent(v) : location.pathname); }, 300); }
  function render(){
    var raw = String(q.value || '').trim(), t = fold(raw);
    if (t.length < 2) { out.innerHTML = ''; return; }
    var zip = /^\\d{4}$/.test(raw) ? raw : null, names = null, note = '';
    if (zip) {
      names = (zips && zips[zip]) || null;
      if (!names) { out.innerHTML = '<div class="hero-meta">Ehhez az irányítószámhoz nincs település a listánkban. Próbáld a település nevével.</div>'; return; }
      note = '<div class="hero-meta" style="margin-bottom:6px">' + esc(zip) + ' · ' + (names.length > 1 ? esc(names.length + ' település ezzel az irányítószámmal (közös posta)') : esc(names[0])) + '</div>';
    } else if (/^\\d+$/.test(raw)) {
      out.innerHTML = '<div class="hero-meta">Az irányítószám négy számjegy — például 1114 vagy 9021.</div>'; return;
    }
    var hits;
    if (names) {
      hits = names.map(function(n){ return [fold(n), n]; });
    } else {
      var exact = keys.filter(function(k){ return k[0] === t; }), pre = keys.filter(function(k){ return k[0].indexOf(t) === 0 && k[0] !== t; }).slice(0, 12);
      hits = exact.concat(pre);
    }
    if (!hits.length) { out.innerHTML = '<div class="hero-meta">Nincs ilyen település a választókerületi mellékletben.</div>'; return; }
    out.innerHTML = note + hits.map(function(k){
      var name = k[1], list = data[name] || [];
      var parts = list.map(function(o){ var key = o[0] + '-' + o[1], mp = map[key], who = mp ? (mp[0] ? '<a data-azon="' + esc(mp[0]) + '" href="../kepviselo/' + esc(mp[0]) + '.html">' + esc(mp[1]) + '</a>' : esc(mp[1])) + (mp[2] ? ' (' + esc(mp[2]) + ')' : '') : '—';
        return esc(o[0]) + ' ' + o[1] + '. OEVK → ' + who + (o[2] ? ' <span class="sub">csak a település egy része — a cím dönt</span>' : ''); });
      return '<div class="townhit"><b>' + esc(name) + '</b>' + (list.length > 1 ? ' <span class="sub">több választókerület, utcák szerint — a cím dönt</span>' : '') + '<ul>' + parts.map(function(p){ return '<li>' + p + '</li>'; }).join('') + '</ul></div>'; }).join('');
  }
  q.addEventListener('input', function(){ syncUrl(); load(render); });
  if (location.search) { var m = /[?&]t=([^&]+)/.exec(location.search); if (m) { q.value = decodeURIComponent(m[1].replace(/\\+/g, ' ')); load(render); } }
})();
"""

JS_MATRIX = """
(function(){
  // osszevetes/ and kviz/: both read adatok/matrix.json — one string per roll call, one character per member —
  // once, on first use, and count in the page. Nothing is sent anywhere and nothing is kept: a reload forgets it.
  var cmpA = document.getElementById('cmpa'), cmpB = document.getElementById('cmpb'), cmpOut = document.getElementById('cmpout');
  var quiz = document.getElementById('quiz'), quizGo = document.getElementById('quizgo'), quizOut = document.getElementById('quizout');
  if (!(cmpA && cmpB && cmpOut) && !(quiz && quizGo && quizOut)) return;
  var LAB = {i:'igen', n:'nem', t:'tartózkodott', j:'jelen, nem szavazott', s:'nem szavazott', h:'bejelentett hiányzó', v:'igazoltan távol', '-':'nem volt a névsorban'};
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  function cast(c){ return c === 'i' || c === 'n' || c === 't'; }
  function pct(a, b){ return b ? String(Math.round(1000 * a / b) / 10).replace('.', ',') + '%' : '—'; }
  function hudate(d){ var m = ['január','február','március','április','május','június','július','augusztus','szeptember','október','november','december']; return d.slice(0, 4) + '. ' + m[+d.slice(5, 7) - 1] + ' ' + (+d.slice(8, 10)) + '.'; }
  var M = null, waiting = [], failed = false;
  function load(cb, out){
    if (M) return cb();
    waiting.push(cb);
    if (waiting.length > 1) return;
    out.innerHTML = '<div class="hero-meta">Az adat betöltése…</div>';
    var x = new XMLHttpRequest(); x.open('GET', '../adatok/matrix.json');
    x.onload = function(){ try { M = JSON.parse(x.responseText); } catch (e) { M = null; }
      if (!M || !M.positions) { failed = true; out.innerHTML = '<div class="hero-meta">Az adat nem töltődött be. Töltsd újra az oldalt.</div>'; waiting = []; return; }
      M.col = {}; M.members.forEach(function(m, i){ M.col[m[0]] = i; });
      M.row = {}; M.votes.forEach(function(v, k){ M.row[v[0]] = k; });
      var w = waiting; waiting = []; w.forEach(function(f){ f(); }); };
    x.onerror = function(){ failed = true; waiting = []; out.innerHTML = '<div class="hero-meta">Az adat nem töltődött be. Töltsd újra az oldalt.</div>'; };
    x.send();
  }

  if (cmpA && cmpB && cmpOut) (function(){
    var MAX = 150;
    function render(){
      var a = cmpA.value, b = cmpB.value;
      if (history.replaceState) history.replaceState(null, '', a || b ? '?a=' + encodeURIComponent(a) + '&b=' + encodeURIComponent(b) : location.pathname);
      if (!a || !b) { cmpOut.innerHTML = ''; return; }
      if (a === b) { cmpOut.innerHTML = '<div class="hero-meta">Ugyanazt a képviselőt választottad kétszer.</div>'; return; }
      load(function(){
        var ia = M.col[a], ib = M.col[b];
        if (ia == null || ib == null) { cmpOut.innerHTML = '<div class="hero-meta">Ez a képviselő nincs a ciklus névsorában.</div>'; return; }
        var both = 0, same = 0, diff = [];
        for (var k = 0; k < M.positions.length; k++) {
          var ca = M.positions[k].charAt(ia), cb = M.positions[k].charAt(ib);
          if (cast(ca) && cast(cb)) { both++; if (ca === cb) same++; else diff.push(k); }
        }
        var na = M.members[ia], nb = M.members[ib];
        var head = '<p class="prose"><b>' + esc(na[1]) + '</b> (' + esc(na[2] || '—') + ') és <b>' + esc(nb[1]) + '</b> (' + esc(nb[2] || '—') + ') ' +
          (both ? both + ' szavazáson adott le egyszerre szavazatot. Ebből ' + same + ' alkalommal szavaztak ugyanúgy (' + pct(same, both) + '), ' + diff.length + ' alkalommal eltérően.'
                : 'egyetlen szavazáson sem adott le egyszerre szavazatot, tehát nincs mit összevetni.') + '</p>';
        if (both && both < 20) head += '<div class="hero-meta">Kevés a közös szavazás: ebből az arányból nem érdemes következtetni.</div>';
        var rows = diff.slice().reverse().slice(0, MAX).map(function(k){ var v = M.votes[k];
          return '<tr><td class="ts mono">' + esc(hudate(v[1])) + '</td><td><a href="../szavazas/' + esc(v[0]) + '.html">' + esc((v[2] ? v[2] + ' · ' : '') + (v[3] || 'szavazás')) + '</a></td><td>' +
            esc(LAB[M.positions[k].charAt(ia)]) + '</td><td>' + esc(LAB[M.positions[k].charAt(ib)]) + '</td></tr>'; }).join('');
        cmpOut.innerHTML = head + (diff.length ? '<div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Nap</th><th scope="col">Szavazás</th><th scope="col">' + esc(na[1]) + '</th><th scope="col">' + esc(nb[1]) + '</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
          (diff.length > MAX ? '<div class="hero-meta">A legutóbbi ' + MAX + ' eltérés látszik a ' + diff.length + '-ból/-ből.</div>' : '') : '');
      }, cmpOut);
    }
    cmpA.addEventListener('change', render); cmpB.addEventListener('change', render);
    var qa = /[?&]a=([^&]*)/.exec(location.search), qb = /[?&]b=([^&]*)/.exec(location.search);
    if (qa && qb) { cmpA.value = decodeURIComponent(qa[1]); cmpB.value = decodeURIComponent(qb[1]); if (cmpA.value && cmpB.value) render(); }
  })();

  if (quiz && quizGo && quizOut) quizGo.addEventListener('click', function(){
    var qs = [].slice.call(quiz.querySelectorAll('.quizq')), ans = [];
    qs.forEach(function(f){ var r = f.querySelector('input:checked'); if (r && r.value) { var pl = {}; try { pl = JSON.parse(f.getAttribute('data-plur')) || {}; } catch (e) {} ans.push({slug: f.getAttribute('data-slug'), a: r.value, plur: pl}); } });
    if (ans.length < 3) { quizOut.innerHTML = '<div class="hero-meta">Legalább három szavazásra válaszolj, különben nincs mit összevetni.</div>'; return; }
    load(function(){
      var fac = {}, order = [];
      ans.forEach(function(q){ for (var f in q.plur) { if (!q.plur[f]) continue; if (!fac[f]) { fac[f] = {same: 0, n: 0}; order.push(f); } fac[f].n++; if (q.plur[f] === q.a) fac[f].same++; } });
      order.sort(function(x, y){ return fac[y].same / fac[y].n - fac[x].same / fac[x].n || (x < y ? -1 : 1); });
      var people = [];
      M.members.forEach(function(m, j){ var n = 0, same = 0;
        ans.forEach(function(q){ var k = M.row[q.slug]; if (k == null) return; var c = M.positions[k].charAt(j); if (cast(c)) { n++; if (c === q.a) same++; } });
        if (n * 4 >= ans.length * 3 && n) people.push({m: m, n: n, same: same}); });
      people.sort(function(x, y){ return y.same / y.n - x.same / x.n || y.n - x.n || x.m[1].localeCompare(y.m[1], 'hu'); });
      function prow(p){ return '<tr><td><a href="../kepviselo/' + esc(p.m[0]) + '.html">' + esc(p.m[1]) + '</a></td><td>' + esc(p.m[2] || '—') + '</td><td class="num mono">' + p.same + ' / ' + p.n + '</td><td class="num mono">' + pct(p.same, p.n) + '</td></tr>'; }
      var top = people.slice(0, 8), tail = people.slice(-3).reverse();
      quizOut.innerHTML = '<p class="prose">' + ans.length + ' szavazásra válaszoltál. Így szavaztak hozzád képest a frakciók többségei:</p>' +
        '<div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Frakció</th><th scope="col" class="num">Egyezés</th><th scope="col" class="num">Arány</th></tr></thead><tbody>' +
        order.map(function(f){ return '<tr><td>' + esc(f) + '</td><td class="num mono">' + fac[f].same + ' / ' + fac[f].n + '</td><td class="num mono">' + pct(fac[f].same, fac[f].n) + '</td></tr>'; }).join('') + '</tbody></table></div>' +
        '<p class="prose">A hozzád legközelebb szavazó képviselők' + (top.length && top[top.length - 1].same === top[top.length - 1].n ? ' (többen is teljesen egyeznek veled; a sorrend köztük névsor szerinti)' : '') + ':</p>' +
        '<div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Képviselő</th><th scope="col">Frakció</th><th scope="col" class="num">Egyezés</th><th scope="col" class="num">Arány</th></tr></thead><tbody>' + top.map(prow).join('') + '</tbody></table></div>' +
        (people.length > 11 ? '<p class="prose">És akik a legtöbbször szavaztak másképp:</p><div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Képviselő</th><th scope="col">Frakció</th><th scope="col" class="num">Egyezés</th><th scope="col" class="num">Arány</th></tr></thead><tbody>' + tail.map(prow).join('') + '</tbody></table></div>' : '') +
        '<div class="hero-meta prose">Az egyezés csak azokon a szavazásokon számít, ahol a képviselő ténylegesen igennel, nemmel vagy tartózkodással szavazott. ' + ans.length + ' szavazás kevés: ez játék, nem mérés.</div>';
      if (quizOut.scrollIntoView) quizOut.scrollIntoView({block: 'nearest'});
    }, quizOut);
  });
})();
"""

JS_TOPIC = """
(function(){
  // kepviselom/index.html, the second field: once the settlement has named a member, "what did they vote on …".
  // It reads that member's own file (kepviselo/<azon>.json, the same one the page offers for download) and filters
  // the titles in the page. JS_TOWN marks the members it found with data-azon; this only reads those.
  var q = document.getElementById('topic'), out = document.getElementById('topicres'), res = document.getElementById('townres'); if (!q || !out || !res) return;
  function fold(s){ return String(s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim(); }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  function slug(ts){ return ts.slice(0, 10).replace(/\\./g, '-') + 'T' + ts.slice(11).replace(/:/g, '-'); }
  var cache = {}, MAXMP = 4, MAXROWS = 40, timer = null;
  function get(azon, cb){
    if (cache[azon] !== undefined) return cb(cache[azon]);
    var x = new XMLHttpRequest(); x.open('GET', '../kepviselo/' + encodeURIComponent(azon) + '.json');
    x.onload = function(){ var v = null; try { v = JSON.parse(x.responseText); } catch (e) { v = null; } cache[azon] = v; cb(v); };
    x.onerror = function(){ cache[azon] = null; cb(null); }; x.send();
  }
  function render(){
    var t = fold(q.value);
    if (t.length < 3) { out.innerHTML = ''; return; }
    var seen = {}, mps = [];
    [].forEach.call(res.querySelectorAll('a[data-azon]'), function(a){ var z = a.getAttribute('data-azon'); if (!seen[z]) { seen[z] = 1; mps.push(z); } });
    if (!mps.length) { out.innerHTML = '<div class="hero-meta">Előbb add meg fent a települést vagy az irányítószámot: abból derül ki, ki a képviselőd.</div>'; return; }
    if (mps.length > MAXMP) { out.innerHTML = '<div class="hero-meta">' + mps.length + ' képviselő felel meg a keresésnek. Szűkítsd a települést (Budapesten a kerületet), és utána keress témára.</div>'; return; }
    var left = mps.length, parts = {};
    mps.forEach(function(z){ get(z, function(d){
      if (!d || !d.votes) parts[z] = '<div class="townhit">Ennek a képviselőnek a szavazatai nem töltődtek be.</div>';
      else {
        var hits = d.votes.filter(function(v){ return v.title && fold((v.iromany || '') + ' ' + v.title).indexOf(t) >= 0; }).reverse();
        var rows = hits.slice(0, MAXROWS).map(function(v){ return '<li><a href="../szavazas/' + esc(slug(v.ts)) + '.html">' + esc((v.iromany ? v.iromany + ' · ' : '') + v.title) + '</a> <span class="sub">' + esc(v.date) + '</span> — <b>' + esc(v.position_label || v.position) + '</b>' +
          (v.align === 'against' ? ' <span class="sub">a frakciója többsége ellen</span>' : '') + '</li>'; }).join('');
        parts[z] = '<div class="townhit"><b>' + esc(d.mp.name) + '</b> (' + esc(d.mp.faction || '—') + ') — ' + (hits.length ? hits.length + ' szavazás, amelynek a címében szerepel: „' + esc(q.value.trim()) + '”' : 'nincs olyan szavazás, amelynek a címében ez szerepel') +
          (hits.length ? '<ul>' + rows + '</ul>' + (hits.length > MAXROWS ? '<span class="sub">A legutóbbi ' + MAXROWS + ' látszik. Mind: <a href="../kepviselo/' + esc(z) + '.html">a képviselő lapján</a>.</span>' : '') : '') + '</div>';
      }
      if (--left === 0) out.innerHTML = mps.map(function(m){ return parts[m]; }).join('') + '<div class="hero-meta">A keresés a szavazás tárgyának hivatalos címében keres, nem a törvény szövegében. Egy téma más szóval is szerepelhet.</div>';
    }); });
  }
  function later(){ clearTimeout(timer); timer = setTimeout(render, 250); }
  q.addEventListener('input', later);
  var town = document.getElementById('town'); if (town) town.addEventListener('input', function(){ if (q.value) setTimeout(render, 700); });
  var m = /[?&]k=([^&]+)/.exec(location.search); if (m) { q.value = decodeURIComponent(m[1].replace(/\\+/g, ' ')); setTimeout(render, 900); }
})();
"""

JS_SEARCH = """
(function(){
  var q = document.getElementById('sq'), out = document.getElementById('sres'), n = document.getElementById('sn'); if (!q || !out) return;
  // The slot ships with the sentence a reader without JavaScript needs. We are running, so replace it with
  // the one that is true here — the instruction "start typing" is only honest once typing does something.
  out.innerHTML = '<tr><td colspan="3" class="hero-meta">Kezdj el gépelni.</td></tr>';
  var items = null, loading = false, kind = 'all', cyc = 'all';
  function fold(s){ return String(s || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, ''); }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
  var failed = false;
  function load(cb){ if (items) return cb(); if (loading) return; loading = true; var x = new XMLHttpRequest(); x.open('GET', 'index.json'); x.onload = function(){ try { items = JSON.parse(x.responseText); } catch (e) { items = []; failed = true; } items.forEach(function(it){ it.f = fold(it.t) + ' ' + fold(it.s); it.ft = fold(it.t); }); cb(); }; x.onerror = function(){ items = []; failed = true; cb(); }; x.send(); }
  var urlTimer = null;
  function syncUrl(){ clearTimeout(urlTimer); urlTimer = setTimeout(function(){ if (!history.replaceState) return; var v = q.value.trim(); history.replaceState(null, '', v ? '?q=' + encodeURIComponent(v) : location.pathname); }, 300); }
  var KIND = {iromany: 'iromány', kepviselo: 'képviselő', szemely: 'pályakép', szoszolo: 'szószóló', kormany: 'kormánytag'};
  // Two things a substring search over legal titles gets wrong in Hungarian, both measured against this
  // index before they were fixed rather than guessed at.
  //
  // The abbreviations a journalist types are not what a statute is called. "btk" returned nothing while 49
  // motions concern the büntető törvénykönyv; "ptk" nothing against 28; "gdpr" nothing against 44. Only the
  // shorthands that actually pay are here: the noisy ones (tb, kata, nav, eho) match inside unrelated words
  // as substrings and were left out on the evidence, not on taste.
  //
  // And the vowel that disappears when a Hungarian -alom/-elem word is inflected: "védelem" is not a
  // substring of "védelmi", so the dictionary form a reader types missed 597 of the 773 items about
  // védelem, "gyermekvédelem" 28 of 34, "hatalom" 99 of 110. Dropping the final "em"/"om" gives the stem
  // both forms share. Checked for noise on a sample of the 597: every one was about védelem.
  var SHORT = {btk: 'bunteto torvenykonyv', ptk: 'polgari torvenykonyv', szja: 'szemelyi jovedelemado',
               tao: 'tarsasagi ado', gdpr: 'adatvedelmi', mnb: 'magyar nemzeti bank',
               hhsz: 'hazszabaly', afa: 'altalanos forgalmi ado'};
  function variants(t){
    var v = [t];
    if (SHORT[t]) v.push(SHORT[t]);
    // stem + m, not the bare stem: every inflected form of an -alom/-elem word continues with m
    // (védelmi, védelméről, hatalmi), while the bare stem "hatal" also matches "hatálybalépés" — accent
    // folding makes hatály into hatal — and that phrase is everywhere in legislation. Measured: the bare
    // stem gave "hatalom" 110 hits of which 55 were about hatály; stem+m gives 45 and costs "védelem"
    // nothing (773 either way). Those 45 are NOT all about hatalom — 23 are felhatalmazás, meghatalmazás
    // and hatalmas, which share the root but not the subject, and an earlier version of this comment
    // claimed otherwise on a glance at the word forms without reading what they meant. They are kept
    // rather than excluded because Hungarian writes its compounds closed: anchoring the stem to a word
    // start would also throw away környezetvédelmi and rendvédelmi, which are exactly what a reader
    // searching "védelem" wants. The ranking above is what separates them — the typed word first.
    if (t.length >= 6 && (t.slice(-4) === 'elem' || t.slice(-4) === 'alom')) v.push(t.slice(0, -2) + 'm');
    // A bill number typed the way people type it: "t961" for T/961, "h12" for H/12.
    var num = /^([a-z]{1,2})(\\d+)$/.exec(t);
    if (num) v.push(num[1] + '/' + num[2]);
    return v;
  }
  // A typo found nothing at all, which said only "Nincs találat" and left the reader to guess why. When a
  // word of the query matches no item, the nearest word the index actually holds is offered instead: one
  // letter off for short words, two for long ones (swapped neighbours count as one), the commoner word on a tie.
  var vocab = null;
  function words(){
    if (vocab) return vocab;
    // keyed by the folded word, shown the way the titles write it: "alaptörvény", not "alaptorveny"
    var seen = {}, shown = {};
    items.forEach(function(it){ String((it.t || '') + ' ' + (it.s || '')).toLowerCase().split(/[^a-zà-ÿőű]+/).forEach(function(w){
      if (w.length < 4) return; var f = fold(w); seen[f] = (seen[f] || 0) + 1; if (!shown[f]) shown[f] = w; }); });
    vocab = Object.keys(seen).map(function(w){ return [w, seen[w], shown[w]]; });
    return vocab;
  }
  function near(a, b, max){
    if (Math.abs(a.length - b.length) > max) return max + 1;
    var d = [], i, j;
    for (i = 0; i <= a.length; i++) { d[i] = [i]; }
    for (j = 1; j <= b.length; j++) d[0][j] = j;
    for (i = 1; i <= a.length; i++) {
      var low = max + 1;
      for (j = 1; j <= b.length; j++) {
        var c = a[i - 1] === b[j - 1] ? 0 : 1;
        var x = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + c);
        if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) x = Math.min(x, d[i - 2][j - 2] + 1);
        d[i][j] = x; if (x < low) low = x;
      }
      if (low > max) return max + 1;
    }
    return d[a.length][b.length];
  }
  function anywhere(vs){ for (var i = 0; i < items.length; i++) for (var k = 0; k < vs.length; k++) if (items[i].f.indexOf(vs[k]) >= 0) return true; return false; }
  function suggestion(terms){
    var changed = false;
    var fixed = terms.map(function(t){
      if (t.raw.length < 4 || /\\d/.test(t.raw) || anywhere(t.v)) return t.raw;
      var max = t.raw.length >= 8 ? 2 : 1, best = null;
      words().forEach(function(w){ var dd = near(t.raw, w[0], max); if (dd <= max && (!best || dd < best[1] || (dd === best[1] && w[1] > best[2]))) best = [w[2], dd, w[1]]; });
      if (!best) return t.raw;
      changed = true; return best[0];
    });
    return changed ? fixed.join(' ') : null;
  }

  function render(){
    var terms = fold(q.value).split(/\\s+/).filter(Boolean).map(function(t){
      var v = variants(t);
      return {raw: t, v: v, key: /^[a-z]{1,2}\\d+$/.test(t) ? v[v.length - 1] : t};
    });
    if (!terms.length) { out.innerHTML = '<tr><td colspan="3" class="hero-meta">Kezdj el gépelni.</td></tr>'; n.textContent = ''; return; }
    if (failed) { out.innerHTML = '<tr><td colspan="3" class="hero-meta">A keresőindex (index.json) nem tölthető be — a listák külön oldalakon: irományok, képviselők, személyek.</td></tr>'; n.textContent = ''; return; }
    var hits = [];
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (kind !== 'all' && it.k !== kind) continue;
      if (cyc !== 'all' && String(it.c) !== cyc && it.k !== 'szemely') continue;
      var ok = true, score = 0;
      for (var j = 0; j < terms.length; j++) {
        // every term must still match (AND across terms); a term matches on any of its variants (OR within)
        var vs = terms[j].v, hit = false;
        for (var k = 0; k < vs.length; k++) if (it.f.indexOf(vs[k]) >= 0) { hit = true; break; }
        if (!hit) { ok = false; break; }
        // Ranking, and the reason it had to change with the expansion. `ft` is the item's SHORT field —
        // a person's name, but for the 12,713 motions only the number ("T/342"), never the title. So every
        // topical query scored zero on every motion, the sort fell back to date, and once "védelem" grew
        // past the 200-row cap the exact matches were pushed off the page by newer stem-only ones: 176 hits
        // all shown became 773 of which the newest 200 held 39 typed matches. More recall, fewer answers.
        // The typed word now scores wherever it appears, so an item that literally says what was asked
        // outranks one reached through an abbreviation or a stem, and the cap cuts the weaker tail.
        var t = terms[j].key;
        if (it.f.indexOf(t) >= 0) score += 4;
        if (it.ft === t) score += 3; else if (it.ft.indexOf(t) === 0) score += 2; else if (it.ft.indexOf(t) >= 0) score += 1;
      }
      if (ok) hits.push([score, it]);
    }
    hits.sort(function(a, b){ return b[0] - a[0] || (b[1].d || '').localeCompare(a[1].d || ''); });
    var shown = hits.slice(0, 200);
    out.innerHTML = shown.map(function(h){ var it = h[1]; return '<tr><td><a href="../' + esc(it.u) + '">' + esc(it.t) + '</a><span class="sub">' + esc(it.s) + '</span></td><td class="mono">' + esc(KIND[it.k] || it.k) + (it.n ? ' · ' + it.n + ' szavazás' : '') + '</td><td class="mono">' + (it.c ? it.c + '.' : '—') + '</td></tr>'; }).join('') || '<tr><td colspan="3" class="hero-meta">Nincs találat.</td></tr>';
    if (!hits.length) {
      var fix = suggestion(terms);
      if (fix) {
        out.innerHTML = '<tr><td colspan="3" class="hero-meta">Nincs találat. Erre gondoltál: <a href="?q=' + encodeURIComponent(fix) + '" id="sfix">' + esc(fix) + '</a>?</td></tr>';
        document.getElementById('sfix').addEventListener('click', function(e){ e.preventDefault(); q.value = fix; syncUrl(); render(); q.focus(); });
      }
    }
    n.textContent = hits.length + ' találat' + (hits.length > 200 ? ' (az első 200)' : '');
  }
  q.addEventListener('input', function(){ syncUrl(); load(render); });
  document.querySelectorAll('button[data-sk]').forEach(function(b){ b.addEventListener('click', function(){ kind = b.getAttribute('data-sk'); document.querySelectorAll('button[data-sk]').forEach(function(x){ var on = x === b; x.classList.toggle('on', on); x.setAttribute('aria-pressed', on ? 'true' : 'false'); }); load(render); }); });
  document.querySelectorAll('button[data-sc]').forEach(function(b){ b.addEventListener('click', function(){ cyc = b.getAttribute('data-sc'); document.querySelectorAll('button[data-sc]').forEach(function(x){ var on = x === b; x.classList.toggle('on', on); x.setAttribute('aria-pressed', on ? 'true' : 'false'); }); load(render); }); });
  if (location.search) { var m = /[?&]q=([^&]+)/.exec(location.search); if (m) { q.value = decodeURIComponent(m[1].replace(/\\+/g, ' ')); load(render); } }
})();
"""

JS_SQL = """
(function(){
  // @sql-block — tests/test_site.py finds the loader by this marker. It used to key on the line below,
  // which meant a guard fix silently unhooked ten tests at once; a marker is a promise, a line is not.
  var box = document.getElementById('q'), runBtn = document.getElementById('run');
  if (!box || !runBtn) return;                       // a cycle index has #q too — its filter — and no console
  var out = document.getElementById('out');
  var state = document.getElementById('sqlstate'), took = document.getElementById('took');
  var db = null, conn = null;
  document.querySelectorAll('button.ex').forEach(function(b){
    b.addEventListener('click', function(){ box.value = b.getAttribute('data-q'); box.focus(); });
  });

  // The query travels in the address. A journalist who publishes a number from this console can publish the
  // link that reproduces it, and the reader arrives at the same query over the same files — which is the
  // whole argument of the page: do not take the site's word for it. The site already carries state this way
  // on the search (?q=) and the month strip (?m=).
  var LINKMAX = 1800;                                   // beyond this the URL stops being one people can paste
  function shareUrl(){
    var q = box.value.trim();
    return location.origin + location.pathname + (q && q.length <= LINKMAX ? '?q=' + encodeURIComponent(q) : '');
  }
  function rememberQuery(){
    if (!history.replaceState) return;
    var q = box.value.trim();
    history.replaceState(null, '', q && q.length <= LINKMAX ? '?q=' + encodeURIComponent(q) : location.pathname);
  }
  function say(t){ if (state) state.textContent = t; }
  // Everything is loaded from this origin: the runtime, the worker and the Parquet files. The page calls
  // no third party, which is the reason the runtime is vendored rather than pulled from a CDN.
  // Two lifecycle defects lived here, and both told the reader something untrue.
  //
  // `db` is not assigned until after `await import(...)`, so a stop clicked during the module download found
  // `if (db)` false, terminated nothing, and let boot() carry on: the page said "megszakítva — a következő
  // futtatás újraindítja az adatbázist" and then rendered the answer to the query it had just disowned. And
  // because the handler re-enabled the run button, a second click passed the `if (conn)` guard and started a
  // whole second boot — another Worker, another 35 MB instantiate — orphaning the first.
  //
  // A generation counter fixes both without racing: stop bumps it, every await checks it, and one in-flight
  // promise is shared so a second click waits for the first boot rather than starting another. Terminating
  // mid-instantiate leaves the library's own promise pending for ever, so the check has to be ours, not its.
  var gen = 0, booting = null;
  function stale(mine){ return mine !== gen; }
  async function boot(){
    if (conn) return conn;
    if (booting) return booting;
    booting = (async function(){ try { return await bootOnce(gen); } finally { booting = null; } })();
    return booting;
  }
  async function bootOnce(mine){
    say('adatbázis betöltése…');
    // Absolute, all of them. A relative path here is resolved against whichever context does the fetching, and
    // the wasm is fetched by the worker rather than the page: '../assets/…' became '/assets/assets/…' and 404ed.
    var base = new URL('../assets/duckdb/', location.href).href;
    var duckdb = await import(base + 'duckdb.mjs');
    if (stale(mine)) throw new Error('__stopped');
    var worker = new Worker(base + 'duckdb-eh.worker.js');
    var d = new duckdb.AsyncDuckDB(new duckdb.ConsoleLogger(duckdb.LogLevel.WARNING), worker);
    if (stale(mine)) { worker.terminate(); throw new Error('__stopped'); }
    db = d;
    await db.instantiate(base + 'duckdb-eh.wasm');
    if (stale(mine)) { try { db.terminate(); } catch (e) {} db = null; throw new Error('__stopped'); }
    var c = await db.connect();
    if (stale(mine)) { try { db.terminate(); } catch (e) {} db = null; throw new Error('__stopped'); }
    // DuckDB fetches its parquet extension at run time, from extensions.duckdb.org, which the vendoring did not
    // cover and the static scan could not see: the CSP is what found it. Unblocked it would have meant every
    // reader of this page making a request to a third party — the exact thing vendoring the runtime prevents.
    // Ours is a mirror of the same layout, so the repository setting is all it takes.
    // `conn` is published only once the whole thing works. Assigning it here, before the extension and the
    // views, meant that a failed INSTALL or a missing Parquet file cached a half-built connection for the
    // life of the page: boot() handed it back on every later call, no views existed, and every query answered
    // "does not exist" until the reader reloaded — which nothing told them to do.
    try {
      await c.query("SET custom_extension_repository='" + base + "ext'");
      await c.query("INSTALL parquet; LOAD parquet;");
      say('táblák regisztrálása…');
      await views(c);
    } catch (e) {
      try { db.terminate(); } catch (e2) {}
      db = null;
      throw e;
    }
    if (stale(mine)) throw new Error('__stopped');
    conn = c;
    say('kész — a lekérdezés a te gépeden fut');
    return conn;
  }
  var TABLES = (document.getElementById('q').dataset.tables || '').split(',').filter(Boolean);
  async function views(conn) {
    for (var i = 0; i < TABLES.length; i++) {
      var name = TABLES[i];
      var url = new URL('../adatok/' + name + '.parquet', location.href).href;
      await db.registerFileURL(name + '.parquet', url, 4 /* HTTP */, false);
      await conn.query("CREATE OR REPLACE VIEW " + name + " AS SELECT * FROM read_parquet('" + name + ".parquet')");
    }
  }
  // A reader may DROP a view — it is their own database, in their own tab. Rebuilding the views costs a tenth
  // of a second, which is too much to pay on every query and nothing at all to pay on the one that failed.
  function droppedOne(msg) {
    var m = String(msg);
    if (!/Catalog Error/.test(m)) return false;
    // DuckDB appends 'Did you mean "szavazatok"?' to a plain typo, and the first version searched the whole
    // message — so `FROM szavazatokk` announced "a táblák visszaállítása…" and rebuilt all eight views to fix
    // a spelling mistake. Only the name the engine says is missing counts.
    var miss = m.match(/with name ([^\\s]+) does not exist/);
    if (!miss) return false;
    for (var i = 0; i < TABLES.length; i++) if (TABLES[i] === miss[1]) return true;
    return false;
  }
  // Everything that reaches innerHTML goes through this, including the column names. They did not, and
  // SELECT 1 AS "<img src=x onerror=…>" ran the handler: the query is the reader's own, so the reach is theirs
  // alone on an origin with no cookie and no session — but a known injection is not something to ship.
  function esc(v){
    return String(v).replace(/[&<>"']/g, function(m){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m];
    });
  }
  // Arrow hands a DECIMAL back as its unscaled integer, so 1.5 arrives as 15 and 0.0001 as 1. Printed raw that
  // is not a formatting blemish, it is a wrong number on the reader's screen with nothing to mark it — the worst
  // kind of defect this page could have, on a page whose whole claim is that the figures are the record's own.
  // DuckDB types a bare `1.5` as DECIMAL(2,1), so a reader meets this without going looking for it.
  // The bundle is minified, so the type's constructor is called `ti` and matching on its name finds nothing —
  // the first version of this did exactly that and silently kept printing 15 for 1.5. Arrow's numeric type id
  // survives minification; 7 is Decimal. Float64 also carries a `precision`, so `scale` alone would not do.
  var ARROW_DECIMAL = 7;
  function scales(tbl){
    var m = {};
    tbl.schema.fields.forEach(function(f){
      var t = f.type;
      if (t && t.typeId === ARROW_DECIMAL && typeof t.scale === 'number' && t.scale > 0) m[f.name] = t.scale;
    });
    return m;
  }
  function descale(v, sc){
    if (v === null || v === undefined || !sc) return v;
    var n = typeof v === 'bigint' ? Number(v) : (typeof v === 'number' ? v : Number(String(v)));
    return isFinite(n) ? n / Math.pow(10, sc) : v;
  }
  function render(tbl){
    var head = out.querySelector('thead'), body = out.querySelector('tbody');
    var cols = tbl.schema.fields.map(function(f){ return f.name; });
    var sc = scales(tbl);
    head.innerHTML = '<tr>' + cols.map(function(c){ return '<th>' + esc(c) + '</th>'; }).join('') + '</tr>';
    // The count printed to the reader used to be the loop counter, which stopped at 501: not the rows the query
    // returned, not the rows on screen, a third number that was neither. `numRows` is what the result holds.
    var rows = [], keep = [], n = 0, total = tbl.numRows;
    for (var row of tbl) {
      if (n++ >= SHOWN) break;
      var rec = {};
      cols.forEach(function(c){ rec[c] = sc[c] ? descale(row[c], sc[c]) : row[c]; });
      keep.push(rec);
      rows.push('<tr>' + cols.map(function(c){
        var v = rec[c];
        if (v === null || v === undefined) v = '';
        return '<td' + (typeof v === 'number' || typeof v === 'bigint' ? ' class="num mono"' : '') + '>'
             + esc(v) + '</td>';
      }).join('') + '</tr>');
    }
    body.innerHTML = rows.join('') || '<tr><td>nincs sor</td></tr>';
    last = { cols: cols, rows: keep, total: total };
    draw();
    return { total: total, shown: keep.length };
  }
  var stopBtn = document.getElementById('stop');
  if (stopBtn) stopBtn.addEventListener('click', function(){
    // SELECT count(*) FROM szavazatok a, szavazatok b is a trillion-row cross join and the worker will sit on it
    // for as long as it takes. Terminating is the only reliable brake; the next run boots a fresh one.
    gen++;                                   // whatever is in flight is now somebody else's; see boot()
    if (db) { try { db.terminate(); } catch (e) {} }
    db = null; conn = null; booting = null;
    runBtn.disabled = false; stopBtn.hidden = true;
    say('megszakítva — a következő futtatás újraindítja az adatbázist');
  });

  // ── the chart ─────────────────────────────────────────────────────────────────────────────────────
  // Drawn by hand in SVG rather than by a library, for the same reason the chamber and the day strip are: a
  // charting library brings its own palette, type and grid, and would look like a guest on the page. Here the
  // colours are the site's own variables and a faction gets the colour it has everywhere else.
  // The colours are the site's own, handed to the page from config/factions.yml. They were a second palette
  // typed out here, and every one of the twelve shared parties disagreed with the rest of the site: Fidesz was
  // #f97316 in a chart and #f36f21 in the chamber beside it. Three parties that exist in the data — FKGP, MIÉP,
  // Nemzetiségi képviselő — were missing entirely and drew grey, which reads as "no faction" and is a claim.
  var FAC = JSON.parse(document.getElementById('q').dataset.factions || '{}');
  var last = null, kind = 'oszlop';
  var SHOWN = 500;                       // rows put in the table; the chart takes fewer still
  function num(v){ return typeof v === 'bigint' ? Number(v) : (typeof v === 'number' ? v : null); }
  function shape(rows, cols){
    if (!rows.length || cols.length < 2) return null;
    // a column's kind is what its values are across the result, not what the first row happens to hold
    function kind(c){
      var seen = 0;
      for (var r = 0; r < rows.length && seen < 20; r++) {
        var v = rows[r][c];
        if (v === null || v === undefined) continue;
        seen++;
        if (num(v) === null) return 'text';
      }
      return seen ? 'num' : 'empty';
    }
    var labelCol = null, valueCol = null;
    for (var i = 0; i < cols.length; i++) {
      var k = kind(cols[i]);
      if (k === 'num' && valueCol === null && i > 0) valueCol = cols[i];
      else if (labelCol === null && k !== 'num') labelCol = cols[i];
    }
    if (labelCol === null) labelCol = cols[0];
    if (valueCol === null) for (var j = cols.length - 1; j >= 0; j--) if (kind(cols[j]) === 'num') { valueCol = cols[j]; break; }
    if (!valueCol) return null;
    // after valueCol is settled, never before: computed first, the fallback's own column could end up in the
    // label as well as on the axis. And by kind, not by row zero, for the same reason as everything else here.
    var also = cols.filter(function(c){ return c !== labelCol && c !== valueCol && kind(c) !== 'num'; })
                   .slice(0, 1);
    // Is the x axis ordered? A line drawn between faction names asserts a path from Fidesz to MSZP, and there is
    // none — the order is whatever ORDER BY happened to produce. A date or a number is ordered; a party is not,
    // and the page says so rather than drawing the claim anyway.
    var keys = rows.map(function(r){ var v = r[labelCol];
      return num(v) !== null ? num(v) : (/^\\d{4}(-\\d{2})?(-\\d{2})?$/.test(String(v)) ? String(v) : null); });
    // ORDER BY datum DESC is an axis with a direction, and the first version called it "names, not order"
    var up = keys[0] !== null, down = keys[0] !== null;
    for (var k = 1; k < keys.length; k++) {
      if (keys[k] === null) { up = down = false; break; }
      if (keys[k] < keys[k - 1]) up = false;
      if (keys[k] > keys[k - 1]) down = false;
    }
    var ordered = up || down;
    // the colour of a row: its own name if that is a faction, otherwise a faction column if the query has one
    var facCol = null;
    for (var f = 0; f < cols.length; f++) if (/^(frakcio|frakció|part|faction)$/i.test(cols[f])) facCol = cols[f];
    return { labelCol: labelCol, valueCol: valueCol, ordered: ordered, facCol: facCol, also: also };
  }
  function svgEl(t, a){ var e = document.createElementNS('http://www.w3.org/2000/svg', t);
    for (var k in a) e.setAttribute(k, a[k]); return e; }
  function label(r, sh){ return sh.also.reduce(function(t, c){
    return r[c] == null ? t : t + ' → ' + String(r[c]); },
    r[sh.labelCol] == null ? '—' : String(r[sh.labelCol])); }
  function fmt(v, st){
    var d = st && st < 1 ? Math.min(12, Math.ceil(-Math.log(st) / Math.LN10) + 1)
                         : (Math.abs(v) >= 1 || v === 0 ? 3 : 8);
    return Number(v).toLocaleString('hu-HU', {maximumFractionDigits: d});
  }
  function clip(v, n){ var t = String(v == null ? '' : v); return t.length > n ? t.slice(0, n - 1) + '…' : t; }
  function colourOf(r, sh){ return FAC[String(r[sh.labelCol])] ||
    (sh.facCol ? FAC[String(r[sh.facCol])] : null) || 'var(--dim3)'; }
  // ticks a reader can hold in their head: 0 / 2000 / 4000, not 0 / 1528 / 3057
  function step(range){ var raw = range / 4, mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
    var n = raw / mag; return (n > 5 ? 10 : n > 2 ? 5 : n > 1 ? 2 : 1) * mag; }
  function draw(){
    var fig = document.getElementById('fig'), wrap = document.getElementById('chartwrap');
    fig.innerHTML = '';
    if (!last) { wrap.hidden = true; return; }
    wrap.hidden = false;
    if (kind === 'nincs') return;
    var sh = shape(last.rows, last.cols);
    if (!sh) { fig.innerHTML = '<div class="hero-meta prose">Ehhez az eredményhez nem rajzolható ábra: ' +
      'egy megnevezés- és egy számoszlop kell hozzá.</div>'; return; }
    if ((kind === 'vonal') && !sh.ordered) {
      fig.innerHTML = '<div class="hero-meta prose"><b>Vonal itt nem rajzolható.</b> A vízszintes tengelyen ' +
        'megnevezések állnak, nem sorrend — két szomszédos pont közé húzott vonal olyan átmenetet állítana, ' +
        'ami nincs. Dátum vagy szám szerint rendezve a vonal működik; itt az oszlop vagy a pont a helyes ábra.</div>';
      return;
    }
    var rows = last.rows.slice(0, 40);
    var vals = rows.map(function(r){ return num(r[sh.valueCol]) || 0; });
    var max = Math.max.apply(null, vals.concat([0])), min = Math.min.apply(null, vals.concat([0]));
    var st = step((max - min) || 1);
    var lo = Math.floor(min / st) * st, hi = Math.ceil(max / st) * st;
    var W = 900, L = 190, Rr = 70, T = 14, rowH = 22, thin = 1;
    var H = kind === 'oszlop' ? T + rows.length * rowH + 24 : 430;
    var svg = svgEl('svg', {viewBox: '0 0 ' + W + ' ' + H, role: 'img',
      'aria-label': sh.valueCol + ' ' + sh.labelCol + ' szerint, ' + rows.length + ' sor'});
    var span = (hi - lo) || 1;
    if (kind === 'oszlop') {
      if (lo < 0) svg.appendChild(svgEl('line', {x1: (L + (0 - lo) / span * (W - L - Rr)).toFixed(1),
        y1: T, x2: (L + (0 - lo) / span * (W - L - Rr)).toFixed(1), y2: T + rows.length * rowH, class: 'ax'}));
      rows.forEach(function(r, i){
        var y = T + i * rowH, raw = num(r[sh.valueCol]), v = raw === null ? 0 : raw;
        var full = W - L - Rr, zero = L + (0 - lo) / span * full;
        var x1 = L + (Math.min(0, v) - lo) / span * full, w = Math.max(1, Math.abs(v) / span * full);
        // no bar at all where the record holds no number: a zero-length bar would read as a zero
        if (raw !== null) svg.appendChild(svgEl('rect', {x: x1.toFixed(1), y: y + 4, width: w,
          height: rowH - 9, class: 'bar', style: '--c:' + colourOf(r, sh)}));
        var t1 = svgEl('text', {x: L - 8, y: y + rowH / 2 + 2, 'text-anchor': 'end'});
        t1.textContent = clip(label(r, sh), 29); svg.appendChild(t1);
        var t2 = svgEl('text', {x: (x1 + w + 6).toFixed(1), y: y + rowH / 2 + 2, class: 'v'});
        t2.textContent = raw === null ? '—' : fmt(v, st); svg.appendChild(t2);
      });
    } else {
      // room under the axis for a full set of slanted labels: every point is named, not just the ends
      var x0 = 92, y0 = H - 132, plotW = W - x0 - Rr;
      // a 10-unit label needs ~12 units of clearance perpendicular to the axis; at -55° that is a pitch of 15
      var every = thin = Math.ceil(12 / (Math.max(1, plotW / Math.max(1, rows.length - 1)) * 0.82));
      var ticks = Math.max(1, Math.round(span / st));
      for (var g = 0; g <= ticks; g++) {
        var gy = y0 - g / ticks * (y0 - T), gv = lo + g * st;
        svg.appendChild(svgEl('line', {x1: x0, y1: gy.toFixed(1), x2: x0 + plotW, y2: gy.toFixed(1), class: 'grid'}));
        var gt = svgEl('text', {x: x0 - 8, y: (gy + 3).toFixed(1), 'text-anchor': 'end', class: g === ticks ? 'v' : ''});
        gt.textContent = fmt(gv, st); svg.appendChild(gt);
      }
      svg.appendChild(svgEl('line', {x1: x0, y1: y0, x2: x0 + plotW, y2: y0, class: 'ax'}));
      svg.appendChild(svgEl('line', {x1: x0, y1: T, x2: x0, y2: y0, class: 'ax'}));
      var pts = rows.map(function(r, i){
        return [x0 + (rows.length < 2 ? plotW / 2 : i / (rows.length - 1) * plotW),
                y0 - ((num(r[sh.valueCol]) || 0) - lo) / span * (y0 - T)];
      });
      if (kind === 'vonal') svg.appendChild(svgEl('path', {d: 'M' + pts.map(function(q){ return q[0].toFixed(1) + ' ' + q[1].toFixed(1); }).join('L'), class: 'ln'}));
      rows.forEach(function(r, i){
        if (num(r[sh.valueCol]) !== null)
          svg.appendChild(svgEl('circle', {cx: pts[i][0].toFixed(1), cy: pts[i][1].toFixed(1), r: 3.5,
                                           class: 'pt', style: '--c:' + colourOf(r, sh)}));
        if (i % every) return;
        var t = svgEl('text', {x: pts[i][0].toFixed(1), y: (y0 + 12).toFixed(1), 'text-anchor': 'end',
                               transform: 'rotate(-55 ' + pts[i][0].toFixed(1) + ' ' + (y0 + 12).toFixed(1) + ')'});
        t.textContent = clip(label(r, sh), 24);
        svg.appendChild(t);
      });
    }
    fig.appendChild(svg);
    var cap = document.createElement('figcaption');
    cap.className = 'hero-meta';
    cap.textContent = sh.valueCol + ' — ' + sh.labelCol + ' szerint' +
      ((last.total || last.rows.length) > rows.length
        ? ' · az első ' + rows.length + ' sor a ' + (last.total || last.rows.length).toLocaleString('hu-HU') + '-ból' : '') +
      (sh.also.length ? ' és ' + sh.also[0] : '') +
      (thin > 1 ? ' · minden ' + thin + '. címke fér ki' : '') +
      (sh.ordered ? '' : ' · a vízszintes tengely megnevezés, nem sorrend');
    fig.appendChild(cap);
  }
  document.querySelectorAll('button[data-chart]').forEach(function(b){
    b.addEventListener('click', function(){
      kind = b.getAttribute('data-chart');
      document.querySelectorAll('button[data-chart]').forEach(function(x){
        var on = x === b; x.classList.toggle('on', on); x.setAttribute('aria-pressed', on ? 'true' : 'false'); });
      draw();
    });
  });
  function svgText(){
    var el = document.querySelector('#fig svg'); if (!el) return null;
    // The same light treatment every other chart on the site exports with: a reader who saves one picture
    // from the console and one from a cycle page should get two pictures that look like they came from the
    // same place. The class is added for the read and removed immediately — see JS_FIGSAVE.
    var root = document.documentElement, added = !root.classList.contains('kz-export');
    if (added) { root.classList.add('kz-export'); void root.offsetWidth; }
    var c = el.cloneNode(true);
    c.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    c.setAttribute('style', 'background:#ffffff');
    // Read the computed style from the ORIGINAL node and write it onto the clone. Computing it on the clone
    // returns nothing, because the clone is detached from the document and CSS variables resolve against the
    // tree — the first version did that and produced a file with var(--c) in it, invisible outside this page.
    var src = el.querySelectorAll('*'), dst = c.querySelectorAll('*');
    for (var i = 0; i < src.length; i++) {
      var cs = getComputedStyle(src[i]), n = dst[i];
      if (n.classList.contains('bar') || n.classList.contains('pt')) n.setAttribute('fill', cs.fill);
      if (n.classList.contains('ln')) { n.setAttribute('stroke', cs.stroke); n.setAttribute('fill', 'none'); }
      if (n.classList.contains('ax') || n.classList.contains('grid')) n.setAttribute('stroke', cs.stroke);
      if (n.tagName === 'text') {
        n.setAttribute('fill', cs.fill);
        n.setAttribute('font-family', 'ui-monospace, SFMono-Regular, Menlo, monospace');
        n.setAttribute('font-size', '10');
      }
      n.removeAttribute('class'); n.removeAttribute('style');
    }
    if (added) root.classList.remove('kz-export');
    return '<?xml version="1.0" encoding="UTF-8"?>' + new XMLSerializer().serializeToString(c);
  }
  function save(blob, name){
    var u = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = u; a.download = name; a.click(); setTimeout(function(){ URL.revokeObjectURL(u); }, 2000);
  }
  var dsvg = document.getElementById('dlsvg'), dpng = document.getElementById('dlpng'), dpr = document.getElementById('dlprint');
  if (dsvg) dsvg.addEventListener('click', function(){
    var t = svgText(); if (t) save(new Blob([t], {type: 'image/svg+xml'}), 'karzat-riport.svg'); });
  if (dpng) dpng.addEventListener('click', function(){
    var t = svgText(); if (!t) return;
    var img = new Image();
    img.onload = function(){
      var cv = document.createElement('canvas');
      cv.width = 1800; cv.height = Math.round(1800 * img.height / img.width) || 900;
      var g = cv.getContext('2d');
      g.fillStyle = '#ffffff'; g.fillRect(0, 0, cv.width, cv.height);
      g.drawImage(img, 0, 0, cv.width, cv.height);
      cv.toBlob(function(b){ save(b, 'karzat-riport.png'); }, 'image/png');
    };
    img.src = 'data:image/svg+xml;base64,' + btoa(unescape(encodeURIComponent(t)));
  });
  if (dpr) dpr.addEventListener('click', function(){ window.print(); });
  // The share link, made visible. Without a button nobody learns that the address carries the query, and a
  // reader who publishes a number from this console has nothing to publish beside it. What it copies is the
  // page's own address with the query in it — the reader who follows it lands on the same question over the
  // same files, which is the argument of the whole page.
  var dlink = document.getElementById('dllink');
  if (dlink) dlink.addEventListener('click', function(){
    var self = this, url = shareUrl();
    function done(t){ self.textContent = t; setTimeout(function(){ self.textContent = 'link a lekérdezéshez'; }, 2200); }
    if (box.value.trim().length > LINKMAX) { done('túl hosszú lekérdezés'); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(function(){ done('másolva'); }, function(){ done('nem sikerült'); });
    } else { done('nem sikerült'); }
  });
  runBtn.addEventListener('click', async function(){
    runBtn.disabled = true; took.textContent = ''; rememberQuery();
    if (stopBtn) stopBtn.hidden = false;
    var mine = gen;
    try {
      var c = await boot();
      if (stale(mine)) return;
      var t0 = performance.now();
      var res;
      try {
        res = await c.query(box.value);
      } catch (e1) {
        if (!droppedOne(e1.message || e1)) throw e1;
        say('a táblák visszaállítása…');
        await views(c);
        t0 = performance.now();
        res = await c.query(box.value);
        say('kész — a táblák visszaálltak');
      }
      if (stale(mine)) return;
      var r = render(res);
      took.textContent = r.total.toLocaleString('hu-HU') + ' sor'
        + (r.total > r.shown ? ' · az első ' + r.shown + ' látszik' : '')
        + ' · ' + Math.round(performance.now() - t0) + ' ms';
      say('kész — a lekérdezés a te gépeden fut');
    } catch (e) {
      if (String(e && e.message) === '__stopped' || stale(mine)) return;
      out.querySelector('thead').innerHTML = '';
      out.querySelector('tbody').innerHTML = '<tr><td class="mono">' + esc(e.message || e) + '</td></tr>';
      // the previous query's chart used to stay on screen under the error, captioned with its own columns,
      // reading as though it answered the query that had just failed
      last = null; draw();
      say('hiba — a lekérdezés nem futott le');
    } finally { if (!stale(mine)) { runBtn.disabled = false; if (stopBtn) stopBtn.hidden = true; } }
  });

  // Arriving on a shared link: fill the box and run it, because the point of the link is the answer, not the
  // query text. Bounded by the same limit that writes it, and the stop button is already there for a query
  // that turns out to be expensive on the reader's machine.
  (function(){
    var m = /[?&]q=([^&]+)/.exec(location.search);
    if (!m) return;
    var q = '';
    try { q = decodeURIComponent(m[1].replace(/\\+/g, ' ')); } catch (e) { return; }
    if (!q || q.length > LINKMAX) return;
    box.value = q;
    if (runBtn) runBtn.click();
  })();
})();
"""


JS_CYCLESTRIP = """
(function(){
  // On a narrow screen the ten cycles are a strip that scrolls inside the top bar, and on an older cycle's page
  // the one you are reading sits off to the right where you cannot see it. This brings it into view. It is an
  // instant jump, not a scroll animation, so it is right for reduced-motion readers too and needs no guard; and
  // it is an enhancement only — without JavaScript every cycle is still a link, just possibly out of sight.
  // "here" is a <b aria-current> on a cycle page; the landing has no <b> and marks the current cycle .near
  var strip = document.querySelector('.kz-topbar .cyc');
  var here = strip && (strip.querySelector('[aria-current]') || strip.querySelector('a.near'));
  if (!strip || !here || strip.scrollWidth <= strip.clientWidth) return;
  strip.scrollLeft = Math.max(0, here.offsetLeft - (strip.clientWidth - here.offsetWidth) / 2);
})();
"""

JS_MONTHS = """
(function(){
  // The month strip is a row of real links; this makes hovering or focusing one worth doing before you
  // click it. The readout says what the House did that month and offers the two ways onward, so the charts
  // above stop being a picture you can only look at. Nothing here is required: without it every month is
  // still a link to that month's votes.
  var strip = document.querySelector('.mostrip'); if (!strip) return;
  var out = document.getElementById('moread'); if (!out) return;
  var hint = out.innerHTML, cur = null;
  function show(a){
    if (a === cur) return;
    if (cur) cur.classList.remove('on');
    cur = a; if (!a) { out.innerHTML = hint; return; }
    a.classList.add('on');   // a highlight, not aria-current: the mouse being over a link does not make it the current one
    // The link's own name, read back rather than reassembled. Writing the sentence twice meant writing the
    // rule for "a" against "az" twice as well — a rule about how a numeral is said, not how it is spelt —
    // and the second copy printed "a 1 döntésből". One sentence, built by hu_the() in the builder.
    var t = a.getAttribute('aria-label') || '', i = t.indexOf(' — ');
    var b = document.createElement('b');
    b.textContent = i < 0 ? t : t.slice(0, i);
    var link = document.createElement('a');
    link.href = a.getAttribute('href');
    link.textContent = 'a hónap szavazásai';
    out.textContent = '';
    out.appendChild(b);
    out.appendChild(document.createTextNode((i < 0 ? '' : t.slice(i)) + ' \u00a0\u2192 '));
    out.appendChild(link);
  }
  strip.addEventListener('mouseover', function(e){ var a = e.target.closest('.mo'); if (a) show(a); });
  strip.addEventListener('focusin', function(e){ var a = e.target.closest('.mo'); if (a) show(a); });
  strip.addEventListener('mouseleave', function(){ show(null); });
  strip.addEventListener('focusout', function(e){
    if (!strip.contains(e.relatedTarget)) show(null);   // the readout stopped naming a month nobody was on
  });

  // The arrow keys, because the panel promised them. The heading said "lépkedj a nyilakkal" and only
  // mouseover, focusin and mouseleave were ever bound, so the arrows scrolled the page — a control that is
  // dead WITH a script, which is worse than the no-JS case this project writes its rules against. The tag and
  // the readout hint are set here rather than in the markup, so the promise is made by the code that keeps it.
  var tag = document.getElementById('motag');
  if (tag) tag.textContent = 'vidd rá az egeret, vagy lépkedj a nyilakkal';
  out.textContent = 'Válassz egy hónapot: itt jelenik meg, mit csinált a Ház akkor — és innen tovább lehet '
                  + 'menni a hónap szavazásaihoz.';
  hint = out.innerHTML;
  var mos = Array.prototype.slice.call(strip.querySelectorAll('.mo'));
  strip.setAttribute('role', 'group');
  strip.setAttribute('aria-label', 'A ciklus hónapjai — ' + mos.length + ' hónap');
  // A roving tab stop, applied by the script: without it every month keeps its own, which is the right
  // fallback. 39 stops become one, and the arrows walk the rest.
  mos.forEach(function(a, i){ a.tabIndex = i ? -1 : 0; });
  strip.addEventListener('keydown', function(e){
    var i = mos.indexOf(document.activeElement);
    if (i < 0) return;
    var j = e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowLeft' ? i - 1
          : e.key === 'Home' ? 0 : e.key === 'End' ? mos.length - 1 : -1;
    if (j < 0 && e.key !== 'Home') return;
    // Clamped, not wrapped. The chamber's seat walker wraps because a chamber is a ring; this is a timeline,
    // and ArrowRight on the last month of a cycle must not land on the first.
    j = Math.max(0, Math.min(mos.length - 1, j));
    e.preventDefault();
    mos[i].tabIndex = -1; mos[j].tabIndex = 0; mos[j].focus();
  });
})();

(function(){
  // The legend is a colour key in the markup and becomes a filter here — a span upgraded to a button rather
  // than a button shipped and hoped for. Three of the five charts draw ten overlapping lines, which is a
  // hairball nobody can read; one click leaves one faction visible on all of them at once, because the
  // question is almost always about one faction and never about the tangle.
  // Two guards, because `.legend .f[data-f]` is not unique to this page and the first version was happy to
  // take either of the others. The cycle index carries the same legend as a plain colour key beside its
  // chamber and has no series at all — upgrading it would have produced ten buttons that do nothing, which is
  // the exact fault this round has been chasing. The landing page's legend already filters the seats, and its
  // entries are real buttons carrying data-hf; a second click handler on top of that is worse than useless.
  var page = document.querySelector('.kz-main') || document.body;
  if (!page.querySelector('[data-s]')) return;
  var legend = document.querySelector('.legend'); if (!legend) return;
  var items = Array.prototype.slice.call(legend.querySelectorAll('.f[data-f]'))
    .filter(function(b){ return b.tagName === 'SPAN' && !b.hasAttribute('data-hf'); });
  if (!items.length) return;
  var only = 'all', known = {};
  items.forEach(function(b){ known[b.getAttribute('data-f')] = 1; });
  function apply(){
    // Only what the legend names. The qualified-majority line is a series like any other but belongs to no
    // faction, and the first version dimmed it too: choosing Fidesz made an unrelated chart nearly vanish.
    page.querySelectorAll('[data-s]').forEach(function(el){
      var s = el.getAttribute('data-s');
      el.classList.toggle('dim', only !== 'all' && known[s] === 1 && s !== only);
    });
    items.forEach(function(b){ b.setAttribute('aria-pressed', String(only === b.getAttribute('data-f'))); });
  }
  legend.classList.add('pick');
  var hint = document.createElement('span');
  hint.className = 'lg-hint';
  hint.textContent = '— kattints egyre, és csak az marad az ábrákon';
  legend.appendChild(hint);
  items.forEach(function(b){
    b.setAttribute('role', 'button');
    b.setAttribute('tabindex', '0');
    b.setAttribute('aria-pressed', 'false');
    b.title = b.getAttribute('data-f') + ' kiemelése — még egy kattintás visszahozza mindet';
    function toggle(){ only = (only === b.getAttribute('data-f')) ? 'all' : b.getAttribute('data-f'); apply(); }
    b.addEventListener('click', toggle);
    b.addEventListener('keydown', function(e){ if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } });
  });
  apply();
})();
"""


JS_FIGSAVE = r"""
(function(){
  // Any chart on this site can leave it as a picture. Two things make that useful rather than merely possible:
  // the picture is rendered on a light ground (a studio cannot use the dark theme), and the source line is
  // burnt into the file itself — an attribution that lives in the page does not travel with the image, and an
  // image without one gets redrawn by the programme's own graphics desk, which is how a citation disappears.
  //
  // The controls are injected here rather than shipped in the markup, so a reader without a script is never
  // offered a button that cannot work, and a save button never pretends to be a toggle.
  if (!document.querySelector || !window.URL || !URL.createObjectURL) return;

  var PROPS = ['fill','fill-opacity','fill-rule','stroke','stroke-width','stroke-opacity','stroke-dasharray',
               'stroke-linecap','stroke-linejoin','opacity','font-family','font-size','font-weight',
               'font-style','letter-spacing','text-anchor','dominant-baseline','paint-order','vector-effect'];

  function figures(){
    return Array.prototype.slice.call(document.querySelectorAll('svg[viewBox]')).filter(function(s){
      if (s.closest('.legend') || s.closest('.kz-topbar') || s.closest('.figsave')) return false;
      var r = s.getBoundingClientRect();
      return r.width >= 240 && r.height >= 80;
    });
  }

  function titleOf(svg){
    var box = svg.closest('section, figure, .panel') || svg.parentNode;
    var h = box.querySelector('h2 span[data-kz-text], figcaption .label, h3');
    // Only a colon ends the label: Hungarian ordinals carry a full stop ("43. ciklus") and splitting on it
    // cut the caption at the number.
    var t = h ? h.textContent : (svg.getAttribute('aria-label') || '').split(':')[0];
    t = (t || 'ábra').replace(/\s+/g, ' ').trim();
    if (t.length > 78) {                              // cut on a word, never mid-word, and say it was cut
      var cut = t.slice(0, 78);
      t = cut.slice(0, Math.max(cut.lastIndexOf(' '), 40)).replace(/[,;:—-]$/, '') + '…';
    }
    return t;
  }

  function slug(t){
    return t.toLowerCase().replace(/[áàâ]/g,'a').replace(/[éè]/g,'e').replace(/[íì]/g,'i')
            .replace(/[óòöő]/g,'o').replace(/[úùüű]/g,'u').replace(/[^a-z0-9]+/g,'-')
            .replace(/^-|-$/g,'').slice(0, 48) || 'abra';
  }

  // The clone is detached, so computed style must be read from the ORIGINAL node: CSS variables resolve
  // against the tree, and reading the clone yields var(--c) — a file that is invisible anywhere but here.
  function inlined(svg){
    var c = svg.cloneNode(true);
    c.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    c.removeAttribute('class'); c.removeAttribute('style'); c.removeAttribute('tabindex');
    var src = svg.querySelectorAll('*'), dst = c.querySelectorAll('*'), drop = [];
    for (var i = 0; i < src.length; i++) {
      var cs = getComputedStyle(src[i]), n = dst[i];
      if (cs.display === 'none' || cs.visibility === 'hidden') { drop.push(n); continue; }
      // Transient opacity is state, not content. JS_BOOT fades every seat in on a staircase and the seat
      // inspector dims the unpinned ones; both write it inline, and copying the computed value burnt a
      // half-finished animation or one reader's click into a file meant to travel. The stylesheet's own
      // opacity (a dimmed series, a lighter mark) has no inline style and is copied as before.
      var skipOpacity = src[i].style && src[i].style.opacity !== '';
      for (var j = 0; j < PROPS.length; j++) {
        if (PROPS[j] === 'opacity' && skipOpacity) continue;
        var v = cs.getPropertyValue(PROPS[j]);
        // `none` is kept: for fill and stroke it is a value, not an absence. Dropping it let a line chart
        // inherit the default black fill and render as a solid blob, and the dissent ring the same.
        if (v && v !== 'normal' && v !== 'auto') n.setAttribute(PROPS[j], v);
      }
      n.removeAttribute('class'); n.removeAttribute('style');
      n.removeAttribute('tabindex'); n.removeAttribute('role');
    }
    for (var k = 0; k < drop.length; k++) if (drop[k].parentNode) drop[k].parentNode.removeChild(drop[k]);
    return c;
  }

  function stamp(){
    var b = document.querySelector('.kz-topbar .sync b');
    return b ? b.textContent.trim() : '';
  }

  // The caption band is added to the viewBox rather than around it, so the picture stays one SVG and one
  // aspect ratio whatever the host does with it.
  function framed(c, title, box){
    var vb = (c.getAttribute('viewBox') || '').split(/[\s,]+/).map(Number);
    if (vb.length !== 4 || !vb[2] || !vb[3]) return c;
    var x = vb[0], y = vb[1], w = vb[2], h = vb[3];
    // Crop to what is actually drawn. A chart's declared viewBox carries whatever margin suited the page it
    // sits on — for the chamber that is a fifth of the area — and in a picture headed for a studio those
    // pixels are better spent on the room. The measurement comes from the LIVE node, because a detached
    // clone has no layout and getBBox() on it returns zeros.
    if (box && box.width > 0 && box.height > 0) {
      var m = Math.max(box.width, box.height) * 0.02;
      x = box.x - m; y = box.y - m; w = box.width + m * 2; h = box.height + m * 2;
    }
    var pad = Math.max(w * 0.012, h * 0.012), band = Math.max(h * 0.085, w * 0.030), fs = band * 0.34;
    var NS = 'http://www.w3.org/2000/svg';
    var bg = document.createElementNS(NS, 'rect');
    bg.setAttribute('x', x - pad); bg.setAttribute('y', y - pad);
    bg.setAttribute('width', w + pad * 2); bg.setAttribute('height', h + band + pad * 2);
    bg.setAttribute('fill', '#ffffff');
    c.insertBefore(bg, c.firstChild);
    function line(t, dy, size, fill){
      var e = document.createElementNS(NS, 'text');
      e.setAttribute('x', x); e.setAttribute('y', y + h + dy);
      e.setAttribute('font-family', 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace');
      e.setAttribute('font-size', size); e.setAttribute('fill', fill);
      e.textContent = t; c.appendChild(e);
    }
    line(title, band * 0.42, fs * 1.05, '#111111');
    line('karzat · ogykarzat.hu · forrás: az Országgyűlés adatai' + (stamp() ? ' · szinkron ' + stamp() : ''),
         band * 0.82, fs * 0.8, '#52525b');
    c.setAttribute('viewBox', [x - pad, y - pad, w + pad * 2, h + band + pad * 2].join(' '));
    c.removeAttribute('width'); c.removeAttribute('height');
    return c;
  }

  function build(svg, frozenTitle){
    var root = document.documentElement, title = frozenTitle || titleOf(svg);
    // A pinned seat dims every other seat in the room. That is a reading aid for one reader at one moment,
    // not something a published picture should carry, so the pin is lifted for the read and put back.
    var pinned = svg.closest('.pinned');
    if (pinned) pinned.classList.remove('pinned');
    var box = null;
    try { box = svg.getBBox(); } catch (e) { box = null; }
    root.classList.add('kz-export');
    void root.offsetWidth;                       // let the light palette resolve before anything is read
    var c;
    try { c = inlined(svg); } finally {
      root.classList.remove('kz-export');
      if (pinned) pinned.classList.add('pinned');
    }
    c = framed(c, title, box);
    // The aspect must come from the FRAMED clone: framed() padded all four sides and added a caption band,
    // so the original viewBox describes a picture that no longer exists and every PNG came out stretched.
    var fb = (c.getAttribute('viewBox') || '').split(/[\s,]+/).map(Number);
    return {xml: '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(c),
            name: 'karzat-' + slug(title),
            w: fb.length === 4 ? fb[2] : 0, h: fb.length === 4 ? fb[3] : 0};
  }

  function save(blob, name){
    var u = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = u; a.download = name; document.body.appendChild(a); a.click();
    setTimeout(function(){ a.remove(); URL.revokeObjectURL(u); }, 2000);
  }

  function png(svg, btn, frozenTitle){
    var out = build(svg, frozenTitle), img = new Image();
    img.onload = function(){
      var W = 1920, H = Math.round(W * (img.height || 1) / (img.width || 1)) || 1080;
      var cv = document.createElement('canvas'); cv.width = W; cv.height = H;
      var g = cv.getContext('2d');
      g.fillStyle = '#ffffff'; g.fillRect(0, 0, W, H);
      g.drawImage(img, 0, 0, W, H);
      cv.toBlob(function(b){ if (b) save(b, out.name + '.png'); btn.textContent = btn.getAttribute('data-lbl'); }, 'image/png');
    };
    img.onerror = function(){ btn.textContent = 'nem sikerült'; };
    img.width = 1920; img.height = out.w ? Math.round(1920 * out.h / out.w) : 1080;
    img.src = 'data:image/svg+xml;base64,' + btoa(unescape(encodeURIComponent(out.xml)));
  }

  // One row per CONTAINER, not per chart, and the click picks whichever chart is visible inside it. The
  // Számok page renders a finished chart per faction and shows one at a time; a row bound to the chart that
  // happened to be visible at load would save the wrong picture the moment a reader filters.
  function visibleIn(host){
    return Array.prototype.slice.call(host.querySelectorAll('svg[viewBox]')).filter(function(s){
      var r = s.getBoundingClientRect();
      return r.width >= 240 && r.height >= 80;
    })[0];
  }
  // Hosts are collected from EVERY chart svg, not only the ones laid out right now: the Számok page ships a
  // finished chart per faction and hides all but one, so a size gate here left the hidden hosts without a
  // control that a reader would need the moment they filtered. The size check stays where it belongs — at
  // click time, choosing which chart inside the host is the visible one.
  var hosts = [];
  Array.prototype.slice.call(document.querySelectorAll('svg[viewBox]')).forEach(function(svg){
    if (svg.closest('.legend') || svg.closest('.kz-topbar')) return;
    var h = svg.closest('figure, .chart, .chartbox, .tswrap, .covwrap, .turnwrap, .stripwrap, .chamber-today');
    if (h && hosts.indexOf(h) < 0) hosts.push(h);
  });
  hosts.forEach(function(host){
    if (host.querySelector(':scope > .figsave')) return;
    // Captured now, before JS_BOOT starts scrambling every [data-kz-text] label: this block runs earlier in
    // the bundle, so the heading still reads what the builder wrote. A click during the animation would
    // otherwise burn "SZ4V9Z…" into the file.
    var frozen = titleOf(visibleIn(host) || host.querySelector('svg[viewBox]') || host);
    var row = document.createElement('div');
    row.className = 'figsave';
    row.innerHTML = '<button type="button" data-lbl="kép mentése">kép mentése</button>' +
                    '<button type="button" data-lbl="SVG">SVG</button>' +
                    '<span class="fs-note">világos háttérrel, a forrással a képen</span>';
    var bs = row.querySelectorAll('button');
    bs[0].addEventListener('click', function(){
      var svg = visibleIn(host); if (!svg) return;
      this.textContent = 'mentés…'; png(svg, this, frozen);
    });
    bs[1].addEventListener('click', function(){
      var svg = visibleIn(host); if (!svg) return;
      var out = build(svg, frozen);
      save(new Blob([out.xml], {type: 'image/svg+xml;charset=utf-8'}), out.name + '.svg');
    });
    host.appendChild(row);
  });
})();
"""

JS_COUNT = """
(function(){
  // The reader count (scripts/traffic_report.py). The access log alone could not tell a reader from a program:
  // on the first two logged days 97% of requests were crawlers, and the "browsers" left over were 8% mobile,
  // which no Hungarian audience is. Most programs download a page and never run it, so one request per page
  // a person actually opens is made here: for an empty file on this origin, so CloudFront's own log records
  // it. No cookie, nothing stored on the device, no third party; the path and, when the reader came from
  // another site, that site's name. First in the bundle, so no later script's failure can silence it.
  if (!window.fetch || !/^https?:$/.test(location.protocol)) return;
  var sent = false;
  function send(){
    if (sent || document.visibilityState !== 'visible') return;       // a tab opened in the background counts when it is looked at
    sent = true;
    var r = '';
    try { var h = new URL(document.referrer).hostname; if (h && h !== location.hostname) r = h; } catch (e) {}
    fetch('/assets/olvaso.txt?p=' + encodeURIComponent(location.pathname) + (r ? '&r=' + encodeURIComponent(r) : '') + '&n=' + Date.now().toString(36),
          {cache: 'no-store', credentials: 'omit', keepalive: true}).catch(function(){});
  }
  send();
  document.addEventListener('visibilitychange', send);
})();
"""

JS_BOOT = """
(function(){
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  if (document.hidden) return;                       // a background tab gets the finished page, not a stalled boot
  // once per visit: the intro greets a reader on the first page they open, and every page after it is simply
  // there — an animation seen on every click stops being a welcome and becomes a wait
  // Asked of the browser, not remembered by us: the tab's own history says whether this is the first page
  // of the visit. The first version kept a flag in the session store, and the site promises that nothing is
  // stored on the reader's device. Where the browser cannot say, the intro simply plays.
  try { if (window.navigation && navigation.entries && navigation.entries().length > 1) return; } catch (e) {}
  document.documentElement.classList.add('kz-boot');
  var CH = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  function rnd(){ return CH[Math.floor(Math.random()*CH.length)]; }
  function ease(t){ return 1 - Math.pow(1 - t, 3); }
  // panels: fade and settle in
  var panels = Array.prototype.slice.call(document.querySelectorAll('.panel, .counts .c, .fresh, .kz-terminal'));
  panels.forEach(function(p, i){ p.style.opacity = '0'; p.style.transform = 'scale(.985)'; p.style.transition = 'opacity .35s ease-out, transform .45s cubic-bezier(.2,.7,.2,1)'; setTimeout(function(){ p.style.opacity = ''; p.style.transform = ''; }, 60 + i * 35); });
  // seats: pop in, inner rows first
  var seats = Array.prototype.slice.call(document.querySelectorAll('.chart svg .seat'));
  if (seats.length && seats.length < 600) {
    seats.forEach(function(g){ g.style.transition = 'none'; g.style.opacity = '0'; g.style.transform = 'scale(.3)'; g.style.transformBox = 'fill-box'; g.style.transformOrigin = 'center'; });
    seats.forEach(function(g, i){ setTimeout(function(){ g.style.transition = 'opacity .28s ease-out, transform .38s cubic-bezier(.2,.8,.2,1.2)'; g.style.opacity = ''; g.style.transform = ''; setTimeout(function(){ g.style.transition = ''; g.style.transformBox = ''; g.style.transformOrigin = ''; }, 450); }, 250 + i * 4); });
  }
  // labels (mono, uppercase only): scramble in — digits and punctuation stay put
  document.querySelectorAll('[data-kz-text]').forEach(function(el, i){
    var txt = el.textContent, n = txt.length; if (!n || n > 120) return;
    var t0 = null, dur = 320 + Math.min(n, 40) * 8, delay = 200 + i * 40;
    function step(ts){ if (!t0) t0 = ts; var k = ease(Math.min(1, (ts - t0) / dur)) * n, out = ''; for (var j = 0; j < n; j++){ var c = txt[j]; out += (j < k || /[\\s\\d.,:;–—\\-\\/()·|%]/.test(c)) ? c : rnd(); } el.textContent = out; if (k < n) requestAnimationFrame(step); else el.textContent = txt; }
    setTimeout(function(){ requestAnimationFrame(step); }, delay);
  });
  // numbers: count up to the printed value, formatted exactly as printed
  document.querySelectorAll('[data-kz-number]').forEach(function(el, i){
    var text = el.textContent, m = /^([^\\d]*)(\\d[\\d\\s.,]*)(.*)$/.exec(text); if (!m) return;
    var target = parseFloat(m[2].replace(/[\\s,]/g, '')); if (isNaN(target)) return;
    var prefix = m[1], suffix = m[3], t0 = null, dur = 900, delay = 300 + i * 30, isInt = Math.round(target) === target;
    function fmt(v){ return prefix + (isInt ? String(Math.round(v)) : v.toFixed(1)) + suffix; }
    function step(ts){ if (!t0) { t0 = ts; } var p = ease(Math.min(1, (ts - t0) / dur)); el.textContent = p < 1 ? fmt(target * p) : text; if (p < 1) requestAnimationFrame(step); }
    setTimeout(function(){ requestAnimationFrame(function(ts){ el.textContent = fmt(0); step(ts); }); }, delay);
  });
  // terminal: type the log lines, cursor at the end of the last one
  var log = document.querySelector('.kz-terminal .log');
  if (log) {
    var spans = Array.prototype.slice.call(log.querySelectorAll('span')), lines = spans.map(function(s){ return s.textContent; });
    spans.forEach(function(s){ s.textContent = ''; });
    var cur = document.createElement('i'); cur.className = 'cursor';
    var li = 0, ci = 0;
    function tick(){ if (li >= lines.length){ if (spans.length) spans[spans.length - 1].appendChild(cur); return; } var line = lines[li]; ci++; spans[li].textContent = line.slice(0, ci); if (ci >= line.length){ li++; ci = 0; setTimeout(tick, 120); } else setTimeout(tick, 9); }
    setTimeout(tick, 500);
  }
})();
"""


# -- shared fragments -------------------------------------------------------------------------

SHARE_CARD = "assets/megosztas.png"     # drawn by scripts/make_share_images.py, like every vote card


def page_head(title: str, description: str, depth: int = 0, feeds: list[tuple[str, str]] = (), image: str = SHARE_CARD) -> str:
    """`feeds`: (href, title) pairs announced for feed-reader autodiscovery. `image`: the share picture, a path
    from the site root — a vote of the current cycle passes its own card, every other page gets the site's.

    A link shared on Facebook arrived as a bare address: no picture, no title. The Open Graph tags give it both;
    og:image has to be absolute, which is why it is the one place here that names SITE_URL."""
    rel = "../" * depth
    alt = "".join(f'\n<link rel="alternate" type="application/atom+xml" href="{esc(h)}" title="{esc(t)}">' for h, t in feeds)
    og = (f'\n<meta property="og:type" content="website">\n<meta property="og:site_name" content="karzat">'
          f'\n<meta property="og:locale" content="hu_HU">\n<meta property="og:title" content="{esc(title)}">'
          f'\n<meta property="og:description" content="{esc(description)}">'
          f'\n<meta property="og:image" content="{SITE_URL}/{esc(image)}">\n<meta property="og:image:width" content="1200">'
          f'\n<meta property="og:image:height" content="630">\n<meta name="twitter:card" content="summary_large_image">')
    return f"""<!doctype html>
<html lang="hu">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">{og}
<link rel="icon" href="{rel}assets/favicon.svg" type="image/svg+xml">
<link rel="alternate icon" href="{rel}assets/favicon.ico" sizes="32x32">
<link rel="apple-touch-icon" href="{rel}assets/apple-touch-icon.png">
<link rel="stylesheet" href="{rel}assets/karzat.css">{alt}
</head>
<body>"""


def topbar(inp: dict, crumbs: list[tuple[str, str | None]], depth: int = 0) -> str:
    """The top bar: brand square, breadcrumb, cycle and the sync time — no 'live' badge."""
    rel = "../" * depth
    depth = depth + inp["base_depth"]
    rel = "../" * depth
    parts = []
    # Six pages — riport, arcél, lefedettség, frakcióváltás, módszer, keresés — answer over all ten cycles, and
    # were built with the cycle pages' machinery, so they inherited its identity: the breadcrumb read
    # "43. ciklus / riport" and the strip marked 43 as where you are. Both were false. On these the trail starts
    # at the site, and no cycle is current — each of the ten is somewhere to go, not somewhere you are.
    wide = bool(inp.get("site_wide"))
    if not wide:
        crumbs = [(f'{inp["cycle"]}. ciklus',
                   f'{rel}{cycle_dir(inp["cycle"])}index.html' if crumbs else None)] + list(crumbs)
    crumbs = list(crumbs)
    for i, (name, href) in enumerate(crumbs):
        if i:
            parts.append('<span class="sl">/</span>')
        parts.append(f'<a href="{esc(href)}">{esc(name)}</a>' if href else f'<span class="cur" aria-current="page">{esc(name)}</span>')
    cur_i = inp["cycles"].index(inp["cycle"]) if inp["cycle"] in inp["cycles"] else 0
    def cyc_link(i: int, c: int) -> str:
        if c == inp["cycle"] and not wide:
            return f'<b aria-current="true">{c}</b>'
        near = ' class="near"' if abs(i - cur_i) == 1 and not wide else ""
        return f'<a href="{rel}{cycle_dir(c)}index.html"{near}>{c}</a>'
    switch = ' <span class="sl">·</span> '.join(cyc_link(i, c) for i, c in enumerate(inp["cycles"]))
    return (f'<header class="kz-topbar"><div class="l"><a class="brand" href="{rel}index.html"><i></i>karzat</a>'
            + (f'<span class="sep"></span><nav aria-label="Útvonal">{"".join(parts)}</nav>' if crumbs else "")
            + f'</div><div class="r"><nav class="kv cyc" aria-label="Ciklus"><span class="hide-xs">{"Ugrás a ciklusra " if wide else "Ciklus "}</span>{switch}</nav><span class="sep hide-sm"></span>'
            f'{topbar_search(rel)}{updated_html(inp)}</div></header>\n<main class="kz-main"><div class="wrap">')


ROBOTS = """# karzat — az Országgyűlés szavazásai. A tartalom közadat, a másolás szabad; a gépi olvasáshoz viszont
# ott vannak a letölthető táblák (adatok/) és a csatornák (feed/) — azokból egy kéréssel megvan, amiért itt
# tízezer oldalt kellene végigjárni.
User-agent: *
Allow: /
Crawl-delay: 2

Sitemap: {site}/sitemap.xml
"""


def sitemap(out_dir: Path) -> str:
    """The addresses worth finding, which is not the same as every address.

    160,395 pages are built and this lists a few thousand. A sitemap is a recommendation, not an inventory,
    and at the two-second crawl delay this site asks for, naming every vote page would be a request to spend
    four days fetching what `adatok/szavazatok.parquet` hands over in one — which is the same argument
    robots.txt already makes. So: the doors and the people.

    The doors are the landing page, the cross-cycle pages, and each cycle's index and tools. The people are
    the career pages under `szemely/`, one per human the record has ever named, because a name is what
    somebody types into a search engine and those pages are the durable answer — an MP's per-cycle page moves
    to a new address every election, and the career page does not.

    Everything else is reachable by following links from these, which is what a crawler is for.
    """
    def when(p: Path) -> str:
        return datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")

    urls: list[tuple[str, str, str]] = []                    # (path, lastmod, priority)
    for rel, pri in (("index.html", "1.0"), ("kereses/index.html", "0.7"), ("szemely/index.html", "0.7"),
                     ("modszer/index.html", "0.6"), ("sajto/index.html", "0.6"), ("felhasznalasi-feltetelek/index.html", "0.3"), ("arcel/index.html", "0.6"),
                     ("lefedettseg/index.html", "0.6"), ("frakciovaltas/index.html", "0.5"),
                     ("riport/index.html", "0.6")):
        f = out_dir / rel
        if f.exists():
            urls.append((rel, when(f), pri))
    for c in available_cycles():
        d = cycle_dir(c)
        for leaf, pri in (("index.html", "0.9"), ("kepviselo/index.html", "0.7"), ("iromany/index.html", "0.6"),
                          ("kohezio/index.html", "0.5"), ("szamok/index.html", "0.5"), ("szoros/index.html", "0.5"),
                          ("felszolalas/index.html", "0.6"), ("beszedido/index.html", "0.6"),
                          ("bizottsag/index.html", "0.5"), ("adatok/index.html", "0.5"),
                          ("feed/index.html", "0.4"), ("kepviselom/index.html", "0.6"), ("javadalmazas/index.html", "0.5"),
                          ("visszhang/index.html", "0.4"), ("kilogok/index.html", "0.6"), ("het/index.html", "0.7"), ("osszevetes/index.html", "0.5"),
                          ("kviz/index.html", "0.6")):
            f = out_dir / d / leaf
            if f.exists():
                urls.append((f"{d}{leaf}", when(f), pri))
    sd = out_dir / "szemely"
    if sd.is_dir():
        for f in sorted(sd.glob("*.html")):
            if f.name != "index.html":
                urls.append((f"szemely/{f.name}", when(f), "0.5"))
    base = SITE_URL or ""
    body = "".join(f"<url><loc>{esc(base)}/{esc(u)}</loc><lastmod>{m}</lastmod>"
                   f"<priority>{p}</priority></url>\n" for u, m, p in urls)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + body + "</urlset>\n")

# Where the site lives. This used to default to empty, and a build that forgot the environment variable shipped
# feeds whose entries linked to themselves relatively — correct in a reader that resolves against the feed's own
# address, useless in one that does not, and silent either way. The published origin is a fact about this project,
# so it is the default; KARZAT_SITE_URL overrides it, and KARZAT_SITE_URL="" restores relative links for a build
# that is going somewhere else.
#
# The site answers to six names — ogykarzat.hu and orszaggyuleskarzat.hu with their www forms, ogykarzat.com with
# its own — plus the distribution's d1pd6pxzgalwl6.cloudfront.net, which is where it lived until 2026-08-20. Five
# of those six 301 to the one below through a CloudFront Function, so a citation minted last week and one minted
# tomorrow lead to the same page. One address is the point: the citation on each page is a promise, and a site
# that answers to six names without choosing between them cannot keep it. The choice is .hu because the subject
# is the Hungarian Parliament and the reader is Hungarian; the .com is a redirect, not a second home.
SITE_URL = os.environ.get("KARZAT_SITE_URL", "https://ogykarzat.hu").rstrip("/")


def cite_html(inp: dict, path: str, title: str, key: str, json_href: str | None = None, csv_href: str | None = None) -> str:
    inp["_page_path"] = path                      # the page's own address: also the seed for its footer fact
    """A 'Hivatkozás' box: plain-text and BibTeX citations for this page, with a copy button, and the data twins."""
    url = f"{SITE_URL}/{path}" if SITE_URL else path
    stamp = sync_stamp(inp)
    year = stamp[:4] if stamp != "—" else "s. a."
    plain = f"karzat: {title}{'' if title[-1:] in '.?!' else '.'} Az Országgyűlés Web API-jának adataiból, frissítve {stamp}. {url}"
    bib = ("@misc{karzat-" + key + ",\n  title = {" + title.replace("{", "").replace("}", "") + "},\n  howpublished = {\\url{" + url + "}},\n"
           "  note = {karzat — az Országgyűlés szavazásai; az Országgyűlés Web API-jának adataiból, frissítve " + stamp + "},\n  year = {" + year + "}\n}")
    links = " · ".join(x for x in [f'<a href="{esc(json_href)}">JSON</a>' if json_href else "", f'<a href="{esc(csv_href)}">CSV</a>' if csv_href else ""] if x)
    # Folded by default: it is on every page, and open it was the longest thing under most of them. A <details>
    # needs no script, so a reader without one can still open it.
    kinds = " · ".join(n for n, h in (("JSON", json_href), ("CSV", csv_href)) if h)
    fmt_tag = f'<span class="tag">{kinds}</span>' if kinds else ""
    # The JSON/CSV links stay out of the <summary>: a link inside the control that opens the box is a control
    # inside a control, and a screen reader announces neither properly (axe: nested-interactive).
    return (f'<details class="panel cite fold" data-path="{esc(url)}">{CORNERS}<summary><h2><span data-kz-text>Hivatkozás</span>{fmt_tag}</h2></summary>'
            + (f'<p class="hero-meta" style="margin:0 0 4px">Adatként: {links}</p>' if links else "")
            + f'<div class="cite-row"><pre class="mono">{esc(plain)}</pre><button type="button" class="copy" data-copy>másolás</button></div>'
            f'<details><summary class="mono">BibTeX</summary><div class="cite-row"><pre class="mono">{esc(bib)}</pre><button type="button" class="copy" data-copy>másolás</button></div></details></details>')


def sync_stamp(inp: dict) -> str:
    """The last sync as a Budapest timestamp, or an honest dash: the derive time is not a sync."""
    ls = inp["idx"].get("last_sync_at")
    return datetime.fromisoformat(ls).astimezone(BUDAPEST).strftime("%Y-%m-%d %H:%M") if ls else "—"


def topbar_search(rel: str) -> str:
    """A search box in the top bar of every page. The search lived on its own page, reached from a menu, so a
    reader who arrived on a vote from Facebook had no way to look up anything else. It submits to that page,
    which reads ?q= and runs; without JavaScript the page still opens with the words in the box. On a phone
    the box gives way to a link, because the bar has no room for both it and the cycle strip."""
    return (f'<form class="tsearch" role="search" action="{rel}kereses/index.html" method="get">'
            f'<input type="search" name="q" placeholder="keresés: név, törvény, szám" aria-label="Keresés az oldalon" autocomplete="off">'
            f'<a href="{rel}kereses/index.html" class="tsearch-link">keresés</a></form><span class="sep hide-sm"></span>')


def updated_html(inp: dict) -> str:
    """The top bar's date: when this page's record was last refreshed from the House.

    It used to say "Szinkron 2026-11-08 04:20", and a blog citing a pályakép as its source wrote "publication
    date not shown" — the date was there, labelled in the pipeline's word rather than the reader's. Now it is
    "Frissítve" over a <time>, and the same instant is in a schema.org dateModified for citation managers and
    search engines. The JSON-LD sits in the body because the head is shared by pages that know no record;
    a data block is not a script, so the CSP's script-src does not touch it."""
    ls = inp["idx"].get("last_sync_at")
    if not ls:
        return '<span class="kv sync"><span class="dot"></span><span class="hide-xs">Frissítve</span><b>—</b></span>'
    at = datetime.fromisoformat(ls).astimezone(BUDAPEST)
    ld = json.dumps({"@context": "https://schema.org", "@type": "WebPage", "dateModified": at.isoformat(timespec="seconds"),
                     "inLanguage": "hu", "isPartOf": {"@type": "WebSite", "name": "karzat", "url": "https://ogykarzat.hu/"},
                     "author": {"@type": "Person", "name": "Bognár Attila"}}, ensure_ascii=False, separators=(",", ":"))
    return (f'<span class="kv sync"><span class="dot"></span><span class="hide-xs">Frissítve</span>'
            f'<b><time datetime="{at.isoformat(timespec="seconds")}">{esc(sync_stamp(inp))}</time></b></span>'
            f'<script type="application/ld+json">{ld}</script>')


def page_tail(inp: dict, depth: int = 0, extra_script: str = "", page: str = "") -> str:
    rel = "../" * (depth + inp["base_depth"])
    inp["_depth"] = depth
    inp["_page_path"] = page or inp.get("_page_path") or ""      # the seed for this page's fact; set by the callers that know it
    return f'</div></main>\n{terminal_html(inp)}{extra_script}<script src="{rel}assets/karzat.js"></script>\n</body>\n</html>\n'


def legend_html(view: dict, facs: list[dict], n_against: int = 0) -> str:
    fac_by_id = {f["id"]: f for f in facs}
    legend_f = "".join(
        f'<span class="f" data-f="{esc(t["faction"])}"><i style="background:{fac_by_id.get(t["faction"], {"colour": "#8a8a8a"})["colour"]}"></i>{esc(t["faction"])} <span class="mono">{esc(t["osszesen"])}</span></span>'
        for t in view.get("faction_tallies") or [])
    legend_p = ('<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="5" fill="currentColor"/></svg>igen</span>'
                '<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="4.6" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>nem</span>'
                '<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="4.6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M-4.6 0 A4.6 4.6 0 0 1 4.6 0Z" fill="currentColor"/></svg>tartózkodott</span>'
                '<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="4.6" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2.4 2"/></svg>jelen, nem szavazott</span>'
                '<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="4.6" fill="currentColor" fill-opacity=".35" stroke="currentColor" stroke-opacity=".6"/></svg>nem szavazott</span>'
                '<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="2.2" fill="currentColor" fill-opacity=".6"/></svg>előre bejelentett hiányzó</span>'
                + ('<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="4.6" fill="none" stroke="currentColor" stroke-opacity=".5"/><circle r="2.2" fill="currentColor" fill-opacity=".6"/></svg>igazoltan távol</span>'
                   if (view.get("position_counts") or {}).get("igazoltan_tavol") else "")
                + (f'<span class="f"><svg viewBox="-7 -7 14 14" aria-hidden="true" focusable="false"><circle r="6.2" fill="none" stroke="#fff" stroke-width="1"/><circle r="3.6" fill="currentColor"/></svg>frakciója többsége ellen <span class="mono">{n_against}</span></span>'
                   if n_against else ""))
    return f'<div class="legend">{legend_f}</div><div class="legend">{legend_p}</div>'


STREAK_LEN = 20


def inspector_data(view: dict, inp: dict) -> tuple[dict, dict]:
    """Per MP in this roll call: what the seat inspector shows without any network — name, faction, mandate,
    seat, this vote's position, the cycle record (cast / in roll / with / against) and the last 20 roll calls
    up to and including this one as a streak string (w = with faction, a = against, c = cast without a
    faction plurality, n = did not cast, . = not in that roll call). Also returns {azon: align} for this vote."""
    per_mp = inp["alignment"]["per_mp"]
    al = inp["alignment"]
    if "by_mp_ts" not in al:                                   # index each MP's votes by ts once per cycle, not once per page
        al["by_mp_ts"] = {azon: {v["ts"]: v for v in rec["votes"]} for azon, rec in per_mp.items()}
        al["roll_order"] = [t for t in inp["order"] if inp["store"]["positions"].get(t)]
        al["roll_pos"] = {t: i for i, t in enumerate(al["roll_order"])}
    ts = view["ts"]
    here = al["roll_pos"].get(ts)
    # the roll calls of the cycle up to and including this one, newest last
    window = al["roll_order"][max(0, here + 1 - STREAK_LEN):here + 1] if here is not None else []
    data, align_here = {}, {}
    for pnt in view["positions"]:
        azon = pnt.get("mp_azon")
        if not azon:
            continue
        rec = per_mp.get(azon) or {"votes": [], "cast": 0, "in_roll": 0, "with": 0, "against": 0}
        by_ts = al["by_mp_ts"].get(azon) or {}
        streak = ""
        for t in window:
            v = by_ts.get(t)
            if v is None:
                streak += "."
            elif v["align"] == "with":
                streak += "w"
            elif v["align"] == "against":
                streak += "a"
            elif v["position"] in CAST:
                streak += "c"
            else:
                streak += "n"
        mp = inp["mps"].get(azon) or {}
        align_here[azon] = (by_ts.get(ts) or {}).get("align")
        office = next((HOUSE_OFFICES[o["office"]] for o in (mp.get("offices") or []) if o.get("office") in HOUSE_OFFICES
                       and (not o.get("from") or o["from"] <= view["on_date"]) and (not o.get("to") or o["to"] >= view["on_date"])), "") if mp else ""
        data[azon] = [pnt["name"], pnt["faction"] or "", mandate_text(mp) if mp else "—",
                      seat_text(mp) if (mp and inp["plan"]) else None, pnt["position"],
                      rec["cast"], rec["in_roll"], rec["with"], rec["against"], streak,
                      ("az Országgyűlés " + office + "e") if office else ""]
    return data, align_here


def chart_block(view: dict, inp: dict) -> str:
    plan, facs = inp["plan"], inp["facs"]
    if not view["roll_call_available"]:
        return ('<div class="hero-meta" style="margin:14px 0">Titkos szavazás — nincs név szerinti lista.</div>'
                if view.get("secret") else '<div class="hero-meta" style="margin:14px 0">Nincs név szerinti lista.</div>')
    _, data, align_here = vote_bundle(inp, view["ts"])
    n_against = sum(1 for a in align_here.values() if a == "against")
    if plan:
        sz_seats, km_seats = szoszolo_seats(inp), kormany_seats(inp)
        pres = presidium(inp["mps"], view["on_date"])
        svg, info = seat_svg_real(view, facs, plan, align_here, sz_seats, km_seats, pres)
        geo = plan["geometry"]
        n_sz, n_km = len(sz_seats), len(km_seats)
        note = ((f'Az Országház alaprajza, mindenki a saját helyén. Az emelvény felől nézve balra az ellenzék, jobbra a kormányoldal. '
                 + (f'{hu_num(n_sz)} helyen nemzetiségi szószóló ül, {hu_num(n_km)} helyen pedig a kormány olyan tagja, aki nem képviselő — ők nem szavaznak. ' if n_sz or n_km else
                    'A nemzetiségi szószólók és a kormány nem képviselő tagjai nincsenek berajzolva: róluk az Országgyűlés csak a mai állapotról ad listát, ezért egy lezárt ciklusnál nem tudjuk, ki hol ült. ')
                 + f'{info.get("empty", 0) - n_sz - n_km} üres hely.')
                if info.get("seats_in_plan") else
                (f'Ülésrend a képviselői adatlapokból, az emelvény felől nézve: balra az ellenzék, jobbra a kormányoldal. Halvány karika: üres hely ({info.get("empty", 0)}).'))
    else:
        svg = seat_svg_fallback(view, facs, align_here, presidium(inp["mps"], view["on_date"]))
        note = ("Ezen a rajzon egy jel egy képviselő, de ez nem a valódi ülésrend: a képviselőket mi rendeztük el, frakciónként, azon belül szavazat szerint. "
                "A valódi ülésrendet az Országgyűlés csak a jelenlegi ciklusra adja meg.")
    if n_against:
        note += f' Fehér gyűrű: {n_against} képviselő a frakciója többsége ellen szavazott.'
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/").replace("<!--", "<\\u0021--")
    inspector = ('<div class="inspector" id="insp" aria-live="polite">'
                 f'<div class="insp-hint">{"Egy ülőhelyre" if plan else "Egy jelre"} mutatva vagy koppintva megjelenik, ki az és hogyan szavazott. Egy kattintás rögzíti; az <span class="mono">Esc</span> billentyű vagy a padlóra kattintás elengedi.</div></div>'
                 f'<script type="application/json" id="insp-data">{payload}</script>')
    return f'<div class="chart">{svg}</div>{inspector}{legend_html(view, facs, n_against)}<div class="hero-meta" style="margin-top:8px">{note}</div>'


def hu_list(xs: list[str]) -> str:
    """'a, b és c' — a Hungarian list, the way a sentence says it."""
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " és " + xs[-1]


def vote_sentence(view: dict, inp: dict) -> str:
    """The vote in two plain sentences, above everything else on its page: what was decided, by how much, and
    who voted which way. The panels below hold the same facts as figures; most readers read this and stop,
    and the panels are for the ones who do not. Nothing here that the panels do not show."""
    m = view.get("majority")
    if view["kind"] == "jelenlet" or not m or view.get("passed") is None:
        return ""
    ig, nem, tart = view["igen"], view["nem"], view["tartozkodott"]
    counts = f"{ig} igen, {nem} nem" + (f" és {tart} tartózkodás" if tart else "")
    rule = (RULES[Rule(m["rule"])].label_hu if m.get("rule") in {r.value for r in RULES} else rule_short(m["rule"])).lower()
    margin = m.get("margin")
    if view["passed"]:
        first = f"Elfogadták, {counts} mellett. {rule[:1].upper() + rule[1:]} kellett hozzá, {m['needed']} igen" + (
            f"; {margin} szavazattal több jött." if margin and margin > 0 else "; pontosan ennyi jött." if margin == 0 else ".")
    else:
        first = f"Elutasították, {counts} mellett. {rule[:1].upper() + rule[1:]} kellett volna, {m['needed']} igen" + (
            f"; {-margin} hiányzott." if margin is not None and margin < 0 else ".")
    # who voted which way: each faction by the plurality of the votes it cast; a dissenter is a member who cast
    # another — the same rule the MP pages count "a frakciója ellen" by
    by_pos: dict[str, list[str]] = {}
    dissent = 0
    for t in view.get("faction_tallies") or []:
        cast = {k: t.get(k) or 0 for k in ("igen", "nem", "tartozkodott")}
        if any(t.get(k) is None for k in cast) or not sum(cast.values()) or t["faction"] in ("független", "nemzetiségi szószóló"):
            continue
        top = max(cast, key=cast.get)
        if list(cast.values()).count(cast[top]) > 1:
            continue                                                    # a tied faction has no line to follow
        by_pos.setdefault(top, []).append(t["faction"])
        dissent += sum(cast.values()) - cast[top]
    second = ""
    if by_pos:
        word = {"igen": "igennel", "nem": "nemmel", "tartozkodott": "tartózkodással"}
        parts = [f"{hu_list(fs)} {word[k]}" for k, fs in sorted(by_pos.items(), key=lambda kv: ["igen", "nem", "tartozkodott"].index(kv[0]))]
        second = (" Frakciónként: " + "; ".join(parts) + ". "
                  + (f"{dissent} képviselő szavazott a saját frakciója többsége ellen." if dissent else "Minden frakció egységesen szavazott."))
    return f'<p class="lede summary">{esc(first)}{esc(second)}</p>'


def record_rows(in_roll: int, cast: int, against: int, where: str, has_line: bool = True) -> list[tuple[str, str]]:
    """A member's voting record as labelled rows of the profile list. Label form, so no number ever takes a
    suffix: "443 / 453", not "443-szor". The cycle page passes has_line=False: its dissent count is the
    panel right below, and the owner took the repeated row out (10 November 2026); the career page keeps it."""
    if not in_roll:
        return []
    pct = f"{100 * cast / in_roll:.0f}%".replace(".", ",")
    rows = [("Szavazott", f"{hu_num(cast)} / {hu_num(in_roll)} név szerinti szavazáson ({pct}), {esc(where)}")]
    if has_line and cast:
        rows.append(("Frakciója ellen", hu_num(against)))
    return rows


def verdict_block(view: dict, inp: dict) -> str:
    facs = inp["facs"]
    fac_by_id = {f["id"]: f for f in facs}
    m = view.get("majority") or {}
    rule_info = RULES[Rule(m["rule"])] if m else None
    counts = view.get("position_counts") or {}
    tally = (f'<div class="tally"><div><b class="mono" data-kz-number="{view["igen"]}">{view["igen"]}</b><span>igen</span></div><div><b class="mono" data-kz-number="{view["nem"]}">{view["nem"]}</b><span>nem</span></div>'
             f'<div><b class="mono" data-kz-number="{view["tartozkodott"]}">{view["tartozkodott"]}</b><span>tartózkodott</span></div></div>')
    if view["kind"] == "jelenlet":
        return tally + f'<div class="hero-meta">Ez jelenlét-megállapítás: a Ház itt csak azt rögzítette, ki van jelen a teremben — nem döntött semmiről. Jelen: {esc(view.get("present"))}.</div>'
    if not m:
        return tally + '<div class="hero-meta">Ehhez a szavazáshoz az API nem közli, hányan szavaztak igennel, ezért az oldal nem tud küszöböt számolni.</div>'
    share = round(100 * view["igen"] / m["base"], 1) if m.get("base") else 0
    need_pct = round(100 * m["needed"] / m["base"], 1) if m.get("base") else 50
    verdict_ok = m.get("agrees_with_source")
    fb = []
    for t in view.get("faction_tallies") or []:
        if all(t.get(k) is None for k in ("igen", "nem", "tartozkodott")):
            continue                                   # secret ballot: the API gives no per-position faction counts
        f = fac_by_id.get(t["faction"], {"colour": "#8a8a8a"})
        n = t["osszesen"] or 1
        seg = lambda k, op: f'<i style="width:{100*(t[k] or 0)/n:.1f}%;background:{f["colour"]};opacity:{op}" title="{esc(t["faction"])} {POSITION_LABEL.get(k,k)}: {t[k]}"></i>'
        rest = n - (t["igen"] or 0) - (t["tartozkodott"] or 0) - (t["nem"] or 0)
        ai = an.agreement_index(t["igen"] or 0, t["nem"] or 0, t["tartozkodott"] or 0)
        fb.append(f'<div class="row"><span>{esc(t["faction"])}</span><span class="stack">{seg("igen",1)}{seg("tartozkodott",.6)}{seg("nem",.35)}'
                  f'<i style="width:{100*rest/n:.1f}%;background:transparent" title="{esc(t["faction"])} nem szavazott / hiányzó: {rest}"></i></span>'
                  f'<span class="mono" style="text-align:right">{t["igen"]} – {t["nem"]} – {t["tartozkodott"]}<span class="sub" title="egyetértési index (Hix–Noury–Roland): 1 = egyhangú">{hu_dec(ai) if ai is not None else ""}</span></span></div>')
    base_word = "képviselő" if rule_info and rule_info.base == "seats" else "jelenlévő"
    base_note = ""
    return (tally +
            f'<div class="bar"><i style="width:{share}%"></i><em style="left:{need_pct}%"></em></div>'
            f'<div class="hero-meta mono">{view["igen"]} igen · szükséges {m.get("needed")} / {m.get("base")} · különbség {("+" if (m.get("margin") or 0) >= 0 else "") + str(m.get("margin"))}</div>'
            '<dl class="verdict">'
            f'<dt>Szavazási mód</dt><dd>{def_term(view["mode"], MODE_DEFS)}</dd>'
            f'<dt>Szabály</dt><dd>{def_term(rule_info.label_hu, RULE_DEFS) if rule_info else "—"}</dd>'
            f'<dt>Alap</dt><dd class="mono">{m.get("base")} {base_word}{base_note}</dd>'
            f'<dt>Eredmény</dt><dd>{result_badge(view)} <span class="hero-meta">{"az oldal újraszámolta: egyezik a forrás szerinti eredménnyel" if verdict_ok else ("az oldal újraszámolta: eltér a forrás szerinti eredménytől" if verdict_ok is False else "—")}</span></dd>'
            + (f'<dt>Nem szavazott</dt><dd class="mono">{counts.get("nem_szavazott", 0)} · jelen, nem szavazott {counts.get("jelen_nem_szavazott", 0)} · előre bejelentett hiányzó {counts.get("bejelentett_hianyzo", 0)}' + (f' · igazoltan távol {counts["igazoltan_tavol"]}' if counts.get("igazoltan_tavol") else "") + '</dd>' if view["roll_call_available"] else '')
            + '</dl>'
            + (f'<div class="fbars"><div class="row hdr"><span></span><span></span><span class="mono" style="text-align:right">igen – nem – tart.<span class="sub">egyetértési index · 1 = egyhangú</span></span></div>{"".join(fb)}</div>' if fb else '')
            + def_glossary(
                [(view["mode"], MODE_DEFS.get(view["mode"]))]
                + ([(rule_info.label_hu, RULE_DEFS.get(rule_info.label_hu))] if rule_info else [])
                + [(lbl, POSITION_DEFS.get(lbl)) for code, lbl in POSITION_LABEL.items() if counts.get(code)]
                + [(rl, RESULT_DEFS.get(rl)) for rl in [
                      "Elfogadva" if view.get("passed") is True else
                      "Elutasítva" if view.get("passed") is False else (view.get("result_raw") or "")]],
                "Mit jelentenek a szavazási fogalmak?"))


def needed_tag(view: dict) -> str:
    m = view.get("majority") or {}
    if view["kind"] == "jelenlet":
        return "jelenlét"
    return f'szükséges {m["needed"]} / {m["base"]}' if m.get("needed") and m.get("base") else "—"


def motion_title_html(view: dict, up: str = "../") -> tuple[str, str]:
    """`up` = path from the page to the cycle root ('' on the directory, '../' on a vote page)."""
    mo = view["motions"][0] if view.get("motions") else {}
    if not mo:
        title = "Jelenlét megállapítása" if view["kind"] == "jelenlet" else (view.get("remark") or "Szavazás")
        return f'<div class="hero-title">{esc(title)}</div>', ""
    n, _ = an.bill_key(mo.get("iromany"))
    link = (f'<a href="{up}iromany/{n}.html" title="az iromány adatlapja és szavazásai">{esc(mo.get("iromany"))}</a> ' if n is not None else esc(mo.get("iromany", "")) + " ")
    meta = f'{esc(mo.get("outcome", ""))} · benyújtó: {esc(", ".join(mo.get("submitters") or []))}' if mo.get("submitters") else esc(mo.get("outcome", ""))
    if mo.get("href"):
        meta += f' · <a href="{esc(mo["href"])}" target="_blank" rel="noopener">parlament.hu ↗</a>'
    return f'<div class="hero-title">{link}{esc(mo.get("title", ""))}</div>', f'<div class="hero-meta">{meta}</div>'


def first_sentence(text: str, room: int = 240) -> str:
    """The lede's opening sentence — and the next one too while both fit in `room`, because an opener like
    "több törvényt módosít egyszerre" says nothing until the sentence after it."""
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÖŐÚÜŰ„])", (text or "").strip())
    out = parts[0]
    for p in parts[1:]:
        if len(out) >= 90 and len(out) + 1 + len(p) > room:
            break
        out += " " + p
    return out


def vote_summary_html(inp: dict, view: dict) -> str:
    """On a vote page, the first sentence of the bill's summary — labelled as being about the bill as a whole,
    because the vote itself may be on one amendment of it — and a link to the full panel."""
    mo = view["motions"][0] if view.get("motions") else {}
    n, _ = an.bill_key(mo.get("iromany")) if mo else (None, None)
    rec = (inp.get("bill_recs_by_num") or {}).get(n) or {}
    entry = (inp.get("summaries") or {}).get(rec.get("szam") or "")
    if not entry:
        return ""
    return (f'<p class="vote-sum"><span class="label">Miről szól · a javaslat egészéről</span> '
            f'{esc(first_sentence(entry["summary"]["lede"]))} '
            f'<a href="../iromany/{n}.html#mirol-szol">a teljes összefoglaló →</a></p>')


def _glyph(pos: str, c: str) -> str:
    """The position glyph as a CSS-drawn element (thousands per page; the legend keeps the SVG originals)."""
    return f'<i class="g g-{esc(pos)}" style="--c:{c}" aria-hidden="true"></i>'


def roll_call_table(view: dict, inp: dict) -> str:
    plan, facs = inp["plan"], inp["facs"]
    if not view["roll_call_available"]:
        return ""
    colour = {f["id"]: f["colour"] for f in facs}
    coords = (plan or {}).get("coords", {})
    order = {f["id"]: f["sort_order"] for f in facs}
    pos_rank = {p: i for i, p in enumerate(POSITION_ORDER)}
    rows = sorted(view["positions"], key=lambda p: (order.get(p["faction"] or "", 999), pos_rank.get(p["position"], 9), name_key(p["name"])))
    trs = []
    for p in rows:
        xy = coords.get(p.get("mp_azon") or "")
        if xy:
            place = "miniszteri pad" if xy.get("front_bench") else f'{xy["sector"]}. szektor'
            seat_full = f'{place}, {xy["row"]}. sor, {xy["seat"]}. szék'
            seatkey = f'{xy["sector"]:02d}{xy["row"]:02d}{xy["seat"]:02d}'
        else:
            seat_full, seatkey = "—", "999999"
        c = colour.get(p["faction"] or "", "#8a8a8a")
        name_html = f'<a href="../kepviselo/{esc(p["mp_azon"])}.html">{esc(p["name"])}</a>' if p.get("mp_azon") else esc(p["name"])
        trs.append(f'<tr data-f="{esc(p["faction"])}" data-p="{esc(p["position"])}" data-posrank="{pos_rank.get(p["position"], 9)}" data-name="{esc(name_key(p["name"]))}"' + (f' data-seat="{seatkey}"' if plan else "") + (f' data-az="{esc(p["mp_azon"])}"' if p.get("mp_azon") else "") + '>'
                   f'<td>{name_html}</td><td><span class="pos"><i class="d" style="--c:{c}"></i>{esc(p["faction"])}</span></td>'
                   f'<td><span class="pos">{_glyph(p["position"], c)}{esc(POSITION_LABEL.get(p["position"], p["position"]))}</span></td>' + (f'<td class="mono">{esc(seat_full)}</td>' if plan else '') + '</tr>')
    fac_buttons = '<button type="button" data-fac="all" class="on">minden frakció</button>' + "".join(f'<button type="button" data-fac="{esc(t["faction"])}">{esc(t["faction"])}</button>' for t in view.get("faction_tallies") or [])
    pos_buttons = '<button type="button" data-posf="all" class="on">minden szavazat</button>' + "".join(f'<button type="button" data-posf="{p}" title="{esc(POSITION_DEFS.get(POSITION_LABEL[p]) or "")}">{esc(POSITION_LABEL[p])}</button>' for p in POSITION_ORDER if (view.get("position_counts") or {}).get(p))
    dl = f' · <a href="{esc(view["slug"])}.csv">CSV</a> · <a href="{esc(view["slug"])}.json">JSON</a>'
    return (f'<section class="panel deep">{CORNERS}<h2><span data-kz-text>Név szerinti lista</span><span class="tag">{len(rows)} képviselő{dl}</span></h2>'
            f'<div class="filters" role="group" aria-label="Szűrés frakció szerint">{fac_buttons}</div><div class="filters" role="group" aria-label="Szűrés szavazat szerint">{pos_buttons}<input type="search" data-filter-table="roll" placeholder="név" aria-label="Szűrés névre" style="min-width:140px"><span class="n" id="rn" aria-live="polite"></span></div>'
            '<div class="tablewrap" tabindex="0"><table id="roll" data-page-size="25" data-counter="rn"><thead><tr><th scope="col" class="sortable" data-key="name">Képviselő</th><th scope="col" class="sortable" data-key="f">Frakció</th>'
            '<th scope="col" class="sortable" data-key="posrank">Szavazat</th>' + ('<th scope="col" class="sortable" data-key="seat">Ülőhely</th>' if plan else '') + '</tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table></div>'
            '</section>')


def rel_root_for_footer(inp: dict) -> str:
    """The footer is emitted at every depth; the caller sets inp['_depth'] before rendering (build functions do)."""
    return "../" * (inp.get("_depth", 0) + inp["base_depth"])


FACTS_FILE = DERIVED / "tenyek.json"


_FACTS: list[dict] | None = None


def facts() -> list[dict]:
    """The footer's facts, computed by scripts/derive_facts.py from the corpus (empty when the file is absent).

    Its own cache, deliberately. It used to keep them under a key in `_TOTALS`, whose emptiness is what tells
    `site_totals()` whether it has work to do — so whichever of the two ran first decided whether the other
    returned anything. That stayed hidden only because the terminal happened to ask for the totals before the
    fact; the moment it stopped, the landing page lost every number it had."""
    global _FACTS
    if _FACTS is None:
        _FACTS = (json.loads(FACTS_FILE.read_text(encoding="utf-8")).get("facts") or []) if FACTS_FILE.exists() else []
    return _FACTS


def closed_facts() -> list[dict]:
    """The facts a closed cycle's pages may carry: records currently held by a closed cycle.

    Every fact is a corpus-wide record, so even these can move — "the busiest sitting day" is cycle 38's
    until the open cycle has a busier one. What they do not do is move every night. The facts that total the
    whole corpus did, and since a page picks its fact by its own address from the whole pool, one new vote
    by one member rewrote roughly a twelfth of the site: about 13,000 pages of closed cycles per changed
    fact, re-built and re-uploaded nightly for a counter that ticked in 2026. On the 7 November deploy that
    was most of 49,522 objects. The night one of these does change, the closed cycles' input digest changes
    and the nightly builds the whole tree (scripts/nightly.py: closed_inputs_digest)."""
    return closed_facts_from(facts())


def closed_facts_from(pool: list[dict]) -> list[dict]:
    """The one definition of which facts a closed cycle's pages may show — the builder and the nightly's
    digest of what those pages depend on must never disagree about it."""
    return [f for f in pool if f.get("holder_cycle") and f["holder_cycle"] != CURRENT_CYCLE]


# What a closed cycle's pages are built from, measured rather than assumed. On 7 November a build of cycles 35
# and 42 was traced for every file it opened, and then rebuilt with each open-cycle input swapped for its real
# state of 3 September: not one of 53,339 output files changed. So those inputs are read and not used, and the
# closed tree depends on exactly the builder's code, these files, the open roster's ids (cross-links to the
# other cycles a member sat in) and closed_facts(). tests/test_site.py traces a closed build and fails if it
# ever opens a file this list does not account for.
CLOSED_PAGE_INPUTS = ("reference/parlament/listakorlat.json", "reference/valasztas/iranyitoszam.json",
                      "reference/valasztas/oevk_telepules.json")
CLOSED_PAGE_SEMANTIC = {"data/derived/mps.json": "the open roster's ids, for cross-cycle links",
                        "data/derived/tenyek.json": "closed_facts() only"}
CLOSED_PAGE_UNUSED = ("data/derived/echo.json", "data/derived/faction_switches.json", "data/derived/idealpoints.json",
                      "data/derived/iromany_records.json", "data/derived/parquet.json", "data/derived/receipt.json",
                      "data/derived/search_bench.json", "data/derived/portre.json")


def closed_cycle_files() -> list[Path]:
    """Every derived file that belongs to a closed cycle — its own data, which nothing should rewrite."""
    out = []
    for c in available_cycles():
        if c != CURRENT_CYCLE:
            out += sorted(DERIVED.glob(f"*_ckl{c}.*"))
    return out


def fact_for(page_path: str, depth: int, closed: bool = False) -> str:
    """One fact per page, chosen by the page's own address so the build stays reproducible and a reader who walks
    the site meets a different one each time. The link points at the page that proves it; the script rotates the
    line on a click, drawing from the whole pool. A closed cycle's pages draw only from closed_facts()."""
    pool = closed_facts() if closed else facts()
    if not pool:
        return ""
    f = pool[int(hashlib.sha1(page_path.encode("utf-8")).hexdigest(), 16) % len(pool)]
    rel = "../" * depth
    text = esc(f["hu"])
    if f.get("href"):
        text = f'<a href="{esc(rel + f["href"])}">{text}</a>'
    return f'<span class="fact" data-fact>{text} <i class="sub">{esc(f.get("scope") or "")}</i></span>'


def terminal_html(inp: dict, lines: list[str] | None = None, open_method: bool = False) -> str:
    """The footer as a terminal, and one line in it. It used to print a boot log — the corpus totals, this page's
    cycle, the rule-versus-record check, the sync stamp — four lines of true numbers that every page repeated and
    nobody read twice. All four are on the pages that own them: the totals on the landing page, the freshness
    sentence above the fold, the disagreement count on the method page. What is left is the one line that is
    different on every page and worth stopping for: a fact from the corpus, with the page that proves it.

    `lines` is accepted and ignored: the 404 page used to pass its own, and the signature stays so that a caller
    which has something to say can be given a home for it deliberately rather than by accident."""
    fact = fact_for(inp.get("_page_path") or f'c{inp["cycle"]}d{inp.get("_depth", 0)}', inp.get("_depth", 0) + inp["base_depth"],
                    closed=bool(inp.get("closed")) and not inp.get("site_wide"))
    log = (f'<span class="factline">&gt; {fact}<button type="button" class="more" data-fact-next title="másik tény">↻</button></span>'
           if fact else "")
    return f"""<footer class="kz-terminal"><div class="scan"></div>{CORNERS}
  <div class="log">{log}</div>
  <details class="method"{" open" if open_method else ""}><summary>Honnan · ki készíti · mit nem</summary>
    <h3>Honnan</h3>
    Az adatok forrása az Országgyűlés nyilvános adatszolgáltatása, a Web API. Onnan jön minden szavazás, és ahol a Ház név szerint rögzítette, a név szerinti lista is. A képviselőket a Wikidata azonosítói kötik össze a ciklusokon át. A szükséges többséget minden szavazásnál maga az Országgyűlés jelöli meg — az oldal csak utánaszámol. Jelenlévőnek azt vesszük, aki igennel, nemmel vagy tartózkodással szavazott: ez a leadott szavazatok száma, így számol az Országgyűlés is.
    <h3>Ki készíti</h3>
    A karzatot Bognár Attila készíti, függetlenül; nincs mögötte szerkesztőség, párt vagy hirdető, és az oldal
    nem használ sütit vagy külső mérőkódot: a látogatókat csak összesítve számolja. Az <a href="{"../" * (inp.get("_depth", 0) + inp["base_depth"])}sajto/index.html">impresszum és a sajtóoldal</a> megmondja, mit
    szabad az oldalról átvenni, hogyan kell hivatkozni, és mit nem ad ez az oldal; a részletek a
    <a href="{"../" * (inp.get("_depth", 0) + inp["base_depth"])}felhasznalasi-feltetelek/index.html">felhasználási feltételekben</a>.
    A képviselői fényképek forrása: parlament.hu.
    <h3>Mit nem</h3>
    Az oldal számol, nem ítél: ki hogyan szavazott, hányszor, a frakciójával vagy ellene. Hogy miért, azt nem tudja. A színek a pártok saját színeit követik, ahogy a Wikipédia nyilvántartja őket. Minden számítás leírása: <a href="{rel_root_for_footer(inp)}modszer/index.html">módszer</a>.
  </details>
</footer>"""


# -- pages ------------------------------------------------------------------------------------

def freshness_html(inp: dict) -> str:
    idx = inp["idx"]
    derived_at = datetime.fromisoformat(idx["derived_at"]).astimezone(BUDAPEST)
    last_sync = datetime.fromisoformat(idx["last_sync_at"]).astimezone(BUDAPEST) if idx.get("last_sync_at") else None
    newest = max((v["ts"] for v in idx["votes"]), default=None)
    newest_dt = datetime.strptime(newest, "%Y.%m.%d.%H:%M:%S").replace(tzinfo=BUDAPEST) if newest else None
    fr = assess(sitting_days=[_date.fromisoformat(d["date"]) for d in idx["sitting_days"] if d.get("date")],
                newest_vote_at=newest_dt, last_sync_at=last_sync, now=derived_at, absolute_sync=True)
    return f'<div class="fresh">{CORNERS}<span class="hu">{esc(fr.sentence_hu)}</span></div>'


def roster_summary(inp: dict) -> dict:
    """Who sat in this cycle: the current list for the current cycle; the roll-call roster (mps_ckl<N>) for a closed one."""
    if not inp["closed"]:
        return {"total": inp["fl"]["mps"]["total"], "by_faction": inp["fl"]["mps"]["by_faction"], "note": "a jelenlegi névsor"}
    order = {f["id"]: f["sort_order"] for f in inp["facs"]}
    by_f: dict[str, int] = {}
    for m in inp["mps"].values():
        by_f[m.get("faction") or "—"] = by_f.get(m.get("faction") or "—", 0) + 1
    by_f = dict(sorted(by_f.items(), key=lambda kv: (order.get(kv[0], 999), kv[0])))
    return {"total": len(inp["mps"]), "by_faction": by_f, "note": "a ciklus névsoraiban szereplők, a pótlásokkal, utolsó frakciójuk szerint"}


def directory_row(v: dict) -> str:
    """One row of the vote directory, rendered at build time (the JS only hides/shows rows)."""
    m = v.get("majority") or None
    rule = m["rule"] if m else ("jelenlet" if v["kind"] == "jelenlet" else "none")
    mo = v["motions"][0] if v.get("motions") else None
    if mo:
        full = mo.get("title") or ""
        bn, _ = an.bill_key(mo.get("iromany"))
        subj = ((f'<a href="iromany/{bn}.html">{esc(mo.get("iromany") or "")}</a>' if bn is not None else esc(mo.get("iromany") or ""))
                + " " + esc(full[:110]) + (f'<span class="more" title="{esc(full)}">…</span>' if len(full) > 110 else "")
                + f'<span class="sub">{esc(mo.get("outcome") or "")}</span>')
    else:
        subj = "<em>Jelenlét megállapítás</em>" if v["kind"] == "jelenlet" else esc(v.get("remark") or "—")
    need = f'{esc(rule_short(m["rule"]))} <span class="sub mono">{m["needed"]} / {m["base"]}</span>' if m else "—"
    res = result_badge(v)
    margin = ("+" if m["margin"] >= 0 else "") + str(m["margin"]) if m and m.get("margin") is not None else ""
    flag = ' <span class="badge hi" title="a számított és a forrás szerinti eredmény eltér">?</span>' if m and m.get("agrees_with_source") is False else ""
    return (f'<tr data-rule="{esc(rule)}" data-result="{esc(v["result_raw"])}" data-y="{esc(v["on_date"][:4])}" data-m="{esc(v["on_date"][:7])}">'
            f'<td class="ts mono"><a href="szavazas/{esc(v["slug"])}.html">{esc(v["on_date"])} {esc(v["time"])}</a></td><td>{subj}</td><td>{need}</td>'
            f'<td class="num mono">{v["igen"]} – {v["nem"]} – {v["tartozkodott"]}</td><td class="num mono">{margin}</td><td>{res}{flag}</td></tr>')


# A closed cycle's directory was every vote of four years in one page: 21,674 rows and 785 kB gzipped for the
# 34th, 8.7 MB for a browser to parse before the first filter answered. Past this many rows the page carries
# the newest hundred and the rest arrive as one file the pager reads; the CSV beside it stays the complete,
# script-free copy.
#
# The open cycle stayed whole in its page until 29 December 2026, when 710 rows took it to 270 kB over the wire
# and 10,224 nodes, past its budget. It uses the same pager now, from 300 rows on. Its rest file changes with
# every sitting day while the page names it, and a .json is cached for a day where the page is cached for five
# minutes — so the page asks for it by a content hash (?v=), or a reader would get today's newest hundred
# stitched to yesterday's rest, with the votes between them missing.
LAZY_ROWS_AFTER = 300
LAZY_ROWS_INLINE = 100
LAZY_ROWS_FILE = "szavazasok-sorai.json"


def lazy_rows_json(rest_rows: list[str]) -> str:
    """The rest file's exact bytes — one function, so the page's ?v= hash and the written file cannot disagree."""
    return json.dumps(rest_rows, ensure_ascii=False, separators=(",", ":"))


def lazy_rows_href(rest_rows: list[str]) -> str:
    return f'{LAZY_ROWS_FILE}?v={hashlib.sha256(lazy_rows_json(rest_rows).encode("utf-8")).hexdigest()[:12]}'


def directory_rows(inp: dict) -> tuple[list[str], list[str]]:
    """(rows in the page, rows in LAZY_ROWS_FILE), newest first; the second is empty for a short directory."""
    if "_dir_rows" not in inp:
        rows = [directory_row(r) for r in reversed(inp["idx"]["votes"])]
        inp["_dir_rows"] = (rows, []) if len(rows) <= LAZY_ROWS_AFTER else (rows[:LAZY_ROWS_INLINE], rows[LAZY_ROWS_INLINE:])
    return inp["_dir_rows"]


def cycle_title(cycle: int) -> str:
    """'2014. május 6. — 2018. május 7.' for a closed cycle; '2026. május 9. óta' for the open one."""
    span = CYCLE_SPAN.get(cycle, "")
    a, _, b = span.partition(" –")
    a, b = a.strip(), b.strip()
    try:
        return f"{hu_date(a)} — {hu_date(b)}" if b else f"{hu_date(a)} óta"
    except ValueError:
        return span


def build_index(inp: dict, hero_ts: str) -> str:
    idx, fl = inp["idx"], inp["fl"]
    hero, _, _ = vote_bundle(inp, hero_ts)
    title_html, meta_html = motion_title_html(hero, up="")
    roster = roster_summary(inp)
    sd = fl.get("sitting_days") or {"count": 0, "by_session": {}}     # no ulesnap before 1998
    sessions = sd.get("by_session") or {}
    dated = [d for d in idx["sitting_days"] if d.get("date")]                # date-sorted by the derive
    sessions_txt = (" · ".join(f'{k}: {v}' for k, v in sessions.items()) if len(sessions) <= 4
                    else f'{len(sessions)} ülésszak, {dated[0]["session"]} … {dated[-1]["session"]}' if dated else f'{len(sessions)} ülésszak')
    no_ulesnap = not sd.get("count")
    n_rolls = sum(1 for v in inp["idx"]["votes"] if (v.get("position_counts") or {}))
    counts_cards = [
        (fl["votes"], "szavazás", f'{hu_date(fl["window"]["from"])} – {hu_date(fl["window"]["to"])}'),
        (sd["count"] if not no_ulesnap else "—", "ülésnap", sessions_txt if not no_ulesnap else "ülésnap-lista az API-ban csak 1998-tól"),
        (fl["qualified_majority_votes"], "minősített többségű szavazás", f'{hu_num(fl["decisions"])} döntésből'),
        (fl["kiveteles_votes"], "kivételes eljárás elrendelése", f'{fl["surgos_votes"]} sürgős tárgyalás'),
        (fl["hazszabalytol_elteres_votes"], "Házszabálytól eltérés", f'{fl["interpellation_answers"]} interpellációs válasz elfogadva'),
        (roster["total"], "képviselő", " · ".join(f'{k}: {v}' for k, v in roster["by_faction"].items())),
    ]
    counts_html = "".join(f'<div class="c">{CORNERS}<b class="mono" data-kz-number="{c}">{hu_num(c)}</b><span data-kz-text>{esc(l)}</span><span class="sub">{esc(s)}</span></div>' for c, l, s in counts_cards)
    if inp["closed"]:
        counts_html += f'<div class="c" style="grid-column:1/-1;padding:8px 16px"><span class="sub">{esc(roster["note"])}</span></div>'
    mode_rows = "".join(f'<tr><td>{esc(k)}</td><td class="num mono">{hu_num(v)}</td></tr>' for k, v in fl["by_mode"].items())
    rules_present = sorted({(v["majority"] or {}).get("rule") for v in idx["votes"] if v.get("majority")}, key=lambda r: list(Rule).index(Rule(r)) if r else 99)
    rule_buttons = '<button type="button" data-rule="all" class="on">mind</button>' + "".join(f'<button type="button" data-rule="{r}" title="{esc(RULE_DEFS.get((RULES[r].label_hu if r in RULES else "")) or "")}">{esc(rule_short(r))}</button>' for r in rules_present) + '<button type="button" data-rule="jelenlet">jelenlét</button>'
    result_buttons = '<button type="button" data-result="all" class="on">minden eredmény</button><button type="button" data-result="Elfogadva">elfogadva</button><button type="button" data-result="Elutasítva">elutasítva</button>'
    years = sorted({v["on_date"][:4] for v in idx["votes"]}, reverse=True)
    year_buttons = ('<div class="filters" role="group" aria-label="Szűrés év szerint"><button type="button" data-year="all" class="on">minden év</button>'
                    + "".join(f'<button type="button" data-year="{y}">{y}</button>' for y in years) + '</div>') if len(years) > 1 else ""
    inline_rows, rest_rows = directory_rows(inp)                                      # newest first
    dir_rows = "".join(inline_rows)
    lazy_attr = f' data-rest="{lazy_rows_href(rest_rows)}" data-total="{len(inline_rows) + len(rest_rows)}"' if rest_rows else ""
    lazy_note = (f'<noscript><p class="hero-meta prose">Itt a legfrissebb {LAZY_ROWS_INLINE} szavazás látszik. A többi {hu_num(len(rest_rows))} a lapozóval töltődik be; '
                 f'script nélkül mind megvan a <a href="adatok/szavazasok.csv">CSV-ben</a>.</p></noscript>') if rest_rows else ""
    hero_date = hu_date(hero["on_date"])
    if inp["closed"]:
        result_rows = "".join(f'<tr><td>{esc(k)}</td><td class="num mono">{hu_num(v)}</td></tr>' for k, v in fl["by_result"].items())
        month_rows = sorted(fl["by_month"].items())
        top = max((v for _, v in month_rows), default=1)
        months = "".join(f'<div class="row"><span>{esc(m)}</span><span class="stack"><i style="width:{100*v/top:.1f}%;background:var(--dim)"></i></span><span class="mono" style="text-align:right">{hu_num(v)}</span></div>' for m, v in month_rows)
        second_panel = (f'<section class="panel">{CORNERS}<h2><span data-kz-text>Eredmények és a ciklus ritmusa</span><span class="tag">{hu_num(fl["decisions"])} döntés</span></h2>'
                        f'<div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Eredmény</th><th scope="col" class="num">db</th></tr></thead><tbody>{result_rows}</tbody></table></div>'
                        f'<div class="hero-meta" style="margin-top:10px"><span class="lbl">szavazás havonta</span></div><div class="fbars" tabindex="0" style="max-height:260px;overflow:auto;margin-top:4px">{months}</div></section>')
    else:
        second_panel = (f'<section class="panel">{CORNERS}<h2><span data-kz-text>Egy törvény útja</span><span class="tag">T/71</span></h2>'
                        '<div class="hero-title" style="font-size:17px">A Nemzetközi Büntetőbíróság Statútumából való kilépés visszavonása — 2026. évi XV. törvény</div>'
                        '<div class="timeline"><div><b>máj. 25.</b>benyújtva (kormány)</div><div><b>máj. 26.</b>kivételes eljárás elrendelve</div><div><b>máj. 27.</b>zárószavazás</div><div><b>máj. 28.</b>kihirdetve, Magyar Közlöny 60</div></div>'
                        '<div class="hero-meta prose" style="margin-top:8px">3 nap a benyújtástól a kihirdetésig.</div></section>')
    cyc = f'{inp["cycle"]}. ciklus ({CYCLE_SPAN.get(inp["cycle"], "")})'
    short = truncated_days(inp["cycle"])
    if not inp["closed"]:
        closed_line = freshness_html(inp)
    elif short:
        # the API's listing cap cuts these days short and no parameter reaches the rest: say it, do not imply completeness
        closed_line = (f'<div class="fresh">{CORNERS}<span class="hu">Lezárt ciklus, {esc(CYCLE_SPAN.get(inp["cycle"], ""))}: {hu_num(fl["votes"])} szavazás. '
                       f'{hu_num(len(short))} ülésnap hiányos — ezeken a napokon 400-nál több szavazás volt, és a lista szolgáltatás egy kérésre legfeljebb 400-at ad, a nap utolsó 400-át '
                       f'(<a href="{"../" * inp["base_depth"]}modszer/index.html#listakorlat">módszer</a>): {esc(", ".join(hu_date(d) for d in short[:6]))}{"…" if len(short) > 6 else ""}</span></div>')
    else:
        closed_line = (f'<div class="fresh">{CORNERS}<span class="hu">Lezárt ciklus, {esc(CYCLE_SPAN.get(inp["cycle"], ""))}: mind a {hu_num(fl["votes"])} szavazás itt van.</span></div>')
    return page_head((f'karzat — a {inp["cycle"]}. ciklus szavazásai, név szerint' if not inp["closed"] else f'karzat — {inp["cycle"]}. ciklus, az Országgyűlés szavazásai'),
                     f"Az Országgyűlés szavazásai a {inp['cycle']}. ciklusban: minden szavazás a saját szükséges többségével, egy szavazás {'név szerint, az ülésterem rendje szerint' if not inp['closed'] else 'név szerint, frakciónként rendezve'} kirajzolva. Forrás: parlament.hu Web API.", inp["base_depth"],
                     feeds=[("feed/kulonvelemeny.xml", f'karzat · különvélemények · {inp["cycle"]}. ciklus'), ("feed/szavazasok.xml", f'karzat · szavazások · {inp["cycle"]}. ciklus'), ("feed/heti.xml", f'karzat · a hét számokban · {inp["cycle"]}. ciklus')]) + topbar(inp, [], 0) + f"""
<div class="cyc-head">
  <div class="cyc-title"><span class="kicker" data-kz-text>{inp["cycle"]}. ciklus{"" if inp["closed"] else " · folyamatban"}</span><h1>{esc(cycle_title(inp["cycle"]))}</h1>
    <p class="lede">{hu_num(fl["votes"])} szavazás{" az első " + hu_num(sd["count"]) + " ülésnapról" if not inp["closed"] else ""}, mindegyik a saját oldalán: {"ki hogyan szavazott, és mennyi kellett hozzá" if not inp["archive"] else ("az arányok frakciónként és a szükséges többség; a név szerinti listák az adatállományban" if n_rolls > len(inp["order"]) // 10 else "az arányok frakciónként és a szükséges többség — név szerinti listát és tárgyat az API 1998 előtt nem ad")}.</p></div>
  <nav class="cyc-nav" aria-label="A ciklus oldalai">
    <div class="grp"><span class="lbl">szavazások</span>{f'<a href="{"../" * inp["base_depth"]}mijon/index.html">mi jön</a>' if not inp["closed"] and inp.get("bill_recs") else ""}<a href="#dir">lista</a>{'<a href="het/index.html">hétről hétre</a>' if not inp["closed"] else ""}<a href="szoros/index.html">szoros szavazások</a><a href="kohezio/index.html">kohézió</a>{'<a href="kilogok/index.html">kilógók</a>' if not inp["closed"] else ""}<a href="szamok/index.html">számok</a></div>
    <div class="grp"><span class="lbl">viták</span><a href="iromany/index.html">irományok</a>{'<a href="beszedido/index.html">beszédidő</a>' if has_floor(inp) else ""}<a href="felszolalas/index.html">felszólalások</a>{'<a href="visszhang/index.html">visszhang</a>' if (inp.get("echo") or {}).get("items") else ""}</div>
    <div class="grp"><span class="lbl">emberek</span><a href="kepviselo/index.html">képviselők</a><a href="{"../" * inp["base_depth"]}szemely/index.html">pályaképek</a><a href="bizottsag/index.html">bizottságok</a><a href="kepviselom/index.html">képviselőm</a>{'<a href="osszevetes/index.html">összevetés</a><a href="kviz/index.html">kivel szavaznál?</a>' if not inp["closed"] else ""}</div>
    <div class="grp"><span class="lbl">eszközök</span><a href="feed/index.html">értesítések</a><a href="adatok/index.html">adatok</a><a href="{"../" * inp["base_depth"]}kereses/index.html">keresés</a><a href="{"../" * inp["base_depth"]}modszer/index.html">módszer</a></div>
  </nav>
</div>
{closed_line}
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>{"Egy szavazás az ülésteremben" if not inp["closed"] else "Egy szavazás, frakciónként"}</span><span class="tag"><a href="szavazas/{esc(hero["slug"])}.html">{esc(hero_date)} {esc(hero["ts"][11:16])} ↗</a></span></h2>
    {title_html}{meta_html}
    {chart_block(hero, inp)}
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Eredmény és a szükséges többség</span><span class="tag">{esc(needed_tag(hero))}</span></h2>
    {verdict_block(hero, inp)}
  </section>
</section>
<section class="counts">{counts_html}</section>
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Szavazási módok</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Szavazási mód</th><th class="num">db</th></tr></thead><tbody>{mode_rows}</tbody></table></div>
  </section>
  {second_panel}
</section>
<section class="panel deep" id="dir">{CORNERS}
  <h2><span data-kz-text>Szavazások</span><span class="tag">{hu_num(fl["votes"])} tétel · a legfrissebb elöl · <a href="adatok/szavazasok.csv">CSV</a> · <a href="adatok/szavazasok.json">JSON</a> · <a href="adatok/index.html">minden adat</a></span></h2>
  {year_buttons}
  <div class="filters" role="group" aria-label="Szűrés szükséges többség szerint">{rule_buttons}</div>
  <div class="filters" role="group" aria-label="Szűrés eredmény szerint">{result_buttons}<input id="q" type="search" placeholder="keresés --tárgy" aria-label="Keresés a tárgyban"><span class="n" id="n" aria-live="polite"></span></div>
  <div class="tablewrap" tabindex="0"><table data-page-size="10" data-counter="n"><thead><tr><th scope="col">Időpont</th><th scope="col">Tárgy</th><th scope="col">Szükséges többség</th><th scope="col" class="num">igen – nem – tart.</th><th scope="col" class="num">különbség</th><th scope="col">Eredmény</th></tr></thead><tbody id="rows"{lazy_attr}>{dir_rows}</tbody></table></div>
  {lazy_note}
</section>
""" + page_tail(inp, 0)


def vote_bundle(inp: dict, ts: str) -> tuple[dict, dict, dict]:
    """(view, inspector data, align) for one vote — computed once, shared by the page and its exports."""
    cache = inp.setdefault("_bundle", {})
    if ts not in cache:
        view = vote_view(inp, ts)
        data, align_here = inspector_data(view, inp)
        cache.clear()                                        # one vote at a time is all a build needs
        cache[ts] = (view, data, align_here)
    return cache[ts]


def vote_exports(inp: dict, ts: str) -> tuple[str, str]:
    """(json, csv) for one vote, from the same view the page renders."""
    view, _, align_here = vote_bundle(inp, ts)
    return ex.vote_export(view, inp["cycle"], align_here, (inp["plan"] or {}).get("coords") if inp["plan"] else None)


def archive_note(inp: dict, view: dict) -> str:
    """What an archive cycle's vote page says instead of the chamber and the roll call."""
    if view.get("roll_call_available"):
        return (f'<div class="hero-meta prose" style="margin-top:14px">Archív ciklus: ezen az oldalon a frakciónkénti számok látszanak. A név szerinti lista ({hu_num(len(view["positions"]))} sor) is megvan, csak nem itt, hanem a ciklus '
                f'<a href="../adatok/index.html">adatállományában</a> (<span class="mono">nevsorok.csv.gz</span>) és az adatbázisban.</div>')
    return '<div class="hero-meta prose" style="margin-top:14px">Archív ciklus, és ehhez a szavazáshoz nincs név szerinti lista: az API nem közli, ki hogyan szavazott. 1998 előtti szavazásnál ez a rendes állapot — abból az időből egyetlen név szerinti lista maradt fenn.</div>'


STRIP_MAX = 160          # bars drawn around the current vote; a long sitting day is windowed, and the page says so


def day_strip(inp: dict, ts: str) -> str:
    """The sitting day as one strip: a bar per vote in the order they were taken, the margin above the axis when the
    decision passed and below when it did not, the vote you are reading marked. It answers the question a single vote
    page cannot — was this one decision, or the fortieth of an afternoon that all went the same way.

    The height is the margin (igen − szükséges) scaled to the day's largest; a quorum check has no margin and gets a
    tick on the axis. Every bar links to its own page. Nothing here is new data: it is the cycle's own index, read
    day by day."""
    day = inp["by_ts"][ts]["on_date"]
    votes = [v for v in inp["idx"]["votes"] if v["on_date"] == day]
    if len(votes) < 2:
        return ""
    votes.sort(key=lambda v: v["ts"])
    here = next(i for i, v in enumerate(votes) if v["ts"] == ts)
    total = len(votes)
    if total > STRIP_MAX:                                   # window it around the vote being read, keeping the order
        lo = max(0, min(here - STRIP_MAX // 2, total - STRIP_MAX))
        votes, here = votes[lo:lo + STRIP_MAX], here - lo
    n = len(votes)
    peak = max((abs((v.get("majority") or {}).get("margin") or 0) for v in votes), default=0) or 1
    w, h, gap = 6.0, 34.0, 1.6                              # one bar's cell; the axis sits in the middle
    width = n * w
    bars = []
    for i, v in enumerate(votes):
        m = (v.get("majority") or {}).get("margin")
        x = i * w
        cls = "b now" if i == here else "b"
        title = (f'{v["time"]} · {cut((v["motions"][0].get("iromany") + " " + (v["motions"][0].get("title") or "")).strip() if v.get("motions") else (v.get("remark") or ""), 70) or "szavazás"}'
                 f' · {v["result_raw"] or ""}{f" · különbség {m:+d}" if m is not None else ""}')
        if m is None:                                        # a quorum check: no threshold, no margin
            cur_attr = ' aria-current="page"' if "now" in cls.split() else ''
            bars.append(f'<a href="{esc(v["slug"])}.html" class="{cls} q"{cur_attr}><rect x="{x:.1f}" y="{h / 2 - 1:.1f}" width="{w - gap:.1f}" height="2"/><title>{esc(title)}</title></a>')
            continue
        frac = min(1.0, abs(m) / peak)
        bh = max(1.6, frac * (h / 2 - 2))
        y = (h / 2 - bh) if m >= 0 else h / 2
        state = "pass" if m >= 0 else "fail"
        # "you are here" was a CSS class and nothing more, on 79,829 pages: the bar for the vote you are
        # reading is a link back to the same page, and nothing in the accessibility tree said which one.
        cur_attr = ' aria-current="page"' if "now" in cls.split() else ''
        bars.append(f'<a href="{esc(v["slug"])}.html" class="{cls} {state}"{cur_attr}><rect x="{x:.1f}" y="{y:.1f}" width="{w - gap:.1f}" height="{bh:.1f}"/>'
                    f'<rect x="{x:.1f}" y="0" width="{w - gap:.1f}" height="{h:.1f}" class="hit"/><title>{esc(title)}</title></a>')
    shown = f'{hu_num(n)} szavazás' if n == total else f'a nap {hu_num(total)} szavazásából {hu_num(n)}'
    return (f'<section class="panel strip">{CORNERS}'
            f'<h2><span data-kz-text>A nap menete</span><span class="tag">{esc(hu_date(day))} · {shown} · a sáv fölött elfogadva, alatta elutasítva</span></h2>'
            f'<div class="stripwrap" tabindex="0"><svg viewBox="0 0 {width:.0f} {h:.0f}" preserveAspectRatio="none" role="group" '
            f'aria-label="A nap {hu_num(total)} szavazása időrendben; az oszlop magassága a különbség a szükséges többséghez képest, ez a szavazás kiemelve">'
            f'<line x1="0" y1="{h / 2:.1f}" x2="{width:.0f}" y2="{h / 2:.1f}" class="axis"/>{"".join(bars)}</svg></div>'
            f'<div class="hero-meta">Az oszlop magassága a különbség: mennyivel lett több (vagy kevesebb) az igen, mint amennyi kellett. A legnagyobb oszlop a napon {hu_num(peak)} szavazat.</div>'
            f'</section>')


def build_vote_page(inp: dict, ts: str) -> str:
    order = inp["order"]
    i = order.index(ts)
    prev_ts = order[i - 1] if i > 0 else None
    next_ts = order[i + 1] if i + 1 < len(order) else None
    view, _, _ = vote_bundle(inp, ts)
    title_html, meta_html = motion_title_html(view)
    mo = view["motions"][0] if view.get("motions") else {}
    label = f'{mo.get("iromany") or ""} {cut(mo.get("title") or "", 90)}'.strip() if mo else ("Jelenlét megállapítása" if view["kind"] == "jelenlet" else "Szavazás")
    # minute precision, unless another vote of the cycle fell in the same minute (then the seconds tell them apart)
    mc = inp.get("_minute_counts")
    if mc is None:
        mc = inp["_minute_counts"] = Counter(t[:16] for t in inp["order"])
    when = f'{hu_date(view["on_date"])} {view["ts"][11:16]}{":" + view["ts"][17:19] if mc[view["ts"][:16]] > 1 else ""}'

    def pager_link(t, arrow_left):
        if not t:
            return "<span></span>"
        vv = inp["by_ts"][t]
        m0 = vv["motions"][0] if vv["motions"] else {}
        txt = f'{vv["on_date"]} {vv["time"]} · {(m0.get("iromany") or "")} {cut(m0.get("title") or vv.get("remark") or "", 60)}'
        return f'<a href="{esc(vv["slug"])}.html">{"← " if arrow_left else ""}{esc(txt)}{"" if arrow_left else " →"}</a>'

    return page_head(f'{when} — {label}{" · " + str(inp["cycle"]) + ". ciklus" if inp["closed"] else ""} · karzat', f'Az Országgyűlés {when} szavazása név szerint{", székenként" if inp["plan"] else ""}, a szükséges többséggel: {label}', 1 + inp["base_depth"],
                     image=f'{cycle_dir(inp["cycle"])}szavazas/{view["slug"]}.png' if inp["cycle"] == CURRENT_CYCLE else SHARE_CARD) + \
        topbar(inp, [("szavazások", "../index.html#dir"), (f'{view["on_date"]} {view["ts"][11:16]}', None)], 1) + f"""
<div class="hero-h"><h1>{esc(when)}</h1><small class="label" data-kz-text>{esc(view["mode"])}</small></div>
{vote_sentence(view, inp)}
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>A szavazás</span><span class="tag">{esc(view["ts"])}</span></h2>
    {title_html}{meta_html}{vote_summary_html(inp, view)}
    {chart_block(view, inp) if not inp["archive"] else archive_note(inp, view)}
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Eredmény és a szükséges többség</span><span class="tag">{esc(needed_tag(view))} · <a href="{"../" * (1 + inp["base_depth"])}modszer/index.html#tobbseg">módszer</a></span></h2>
    {verdict_block(view, inp)}
  </section>
</section>
{day_strip(inp, ts)}
{roll_call_table(view, inp) if not inp["archive"] else ""}
{embed_box(inp, view)}
{cite_html(inp, f'{cycle_dir(inp["cycle"])}szavazas/{view["slug"]}.html', f'{when} — {label}', f'{inp["cycle"]}-{view["slug"]}', None if inp["archive"] else f'{view["slug"]}.json', f'{view["slug"]}.csv' if (view["roll_call_available"] and not inp["archive"]) else None)}
<nav class="pager" aria-label="Előző és következő szavazás">{pager_link(prev_ts, True)}{pager_link(next_ts, False)}</nav>
""" + page_tail(inp, 1, page=f'{cycle_dir(inp["cycle"])}szavazas/{view["slug"]}')


# -- the embeddable card ----------------------------------------------------------------------

EMBED_W, EMBED_H = 480, 340
EMBED_CSS = """*{box-sizing:border-box}html,body{margin:0;background:#050505}
body{font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;color:#e4e4e7;-webkit-font-smoothing:antialiased}
.m,.f,.src{font-family:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace}
a{color:#e4e4e7;text-underline-offset:3px}
.c{position:relative;display:flex;flex-direction:column;gap:10px;min-height:100vh;padding:16px 18px;border:1px solid #27272a;background:rgba(10,10,10,.9)}
.q{position:absolute;width:16px;height:16px;border:0 solid #777}
.q.tl{top:-1px;left:-1px;border-top-width:1px;border-left-width:1px}.q.tr{top:-1px;right:-1px;border-top-width:1px;border-right-width:1px}
.q.bl{bottom:-1px;left:-1px;border-bottom-width:1px;border-left-width:1px}.q.br{bottom:-1px;right:-1px;border-bottom-width:1px;border-right-width:1px}
.m{font-size:11px;letter-spacing:.3em;text-transform:uppercase;color:#9b9ba4;margin:0}
.t{font-size:17px;line-height:1.3;font-weight:600;color:#fff;margin:0;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.s{margin:0;color:#a1a1aa}.s b{font-weight:600;color:#34d399}.s b.no{color:#f87171}
.f{list-style:none;margin:2px 0 0;padding:0;font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:#a1a1aa}
.f li{display:grid;grid-template-columns:96px 1fr 124px;gap:8px;align-items:center;margin:5px 0}
.f li>span:first-child{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.f .h{color:#9b9ba4;letter-spacing:.04em}.f .bar{display:flex;height:6px;overflow:hidden;background:#18181b}.f .bar i{display:block;height:100%}
.f .num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.src{margin:auto 0 0;padding-top:10px;border-top:1px solid #27272a;font-size:11px;letter-spacing:.06em;color:#9b9ba4;display:flex;justify-content:space-between;gap:8px}
@media (max-width:379px){.c{gap:8px;padding:12px 14px}.f{letter-spacing:.04em}.f li{grid-template-columns:78px 1fr 108px}.f .h{letter-spacing:0}.m{letter-spacing:.16em}.src span{display:none}}"""


def embeddable(view: dict) -> bool:
    """A vote gets a card when it decided something and the tallies by faction are on record.

    A quorum check decides nothing, and a secret ballot has no faction tallies; a card for either would be a
    frame around one number."""
    return (view["kind"] != "jelenlet" and view.get("passed") is not None and bool(view.get("majority"))
            and any(all(t.get(k) is not None for k in ("igen", "nem", "tartozkodott")) for t in view.get("faction_tallies") or []))


def embed_snippet(inp: dict, view: dict) -> str:
    """The line a newsroom pastes: an iframe on the card, titled, lazy, and with no permissions asked."""
    when = f'{view["on_date"]} {view["ts"][11:16]}'
    return (f'<iframe src="{SITE_URL}/{cycle_dir(inp["cycle"])}beagyaz/{view["slug"]}.html" width="{EMBED_W}" height="{EMBED_H}" '
            f'title="Országgyűlési szavazás, {when} — ogykarzat.hu" loading="lazy" style="border:0;max-width:100%"></iframe>')


def embed_box(inp: dict, view: dict) -> str:
    """The fold on a vote's page that hands out the card. Same shape as the citation box below it."""
    if inp["closed"] or not embeddable(view):
        return ""
    return (f'<details class="panel cite fold">{CORNERS}<summary><h2><span data-kz-text>Beágyazás</span><span class="tag">kártya más oldalra</span></h2></summary>'
            f'<p class="hero-meta" style="margin:0 0 4px">Ezt a sort a saját oldalad forrásába másolva a szavazás eredménye kártyaként jelenik meg. '
            f'A kártya nem követ senkit, és nem tölt be semmit máshonnan. <a href="../beagyaz/{esc(view["slug"])}.html">Így néz ki.</a></p>'
            f'<div class="cite-row"><pre class="mono">{esc(embed_snippet(inp, view))}</pre><button type="button" class="copy" data-copy>másolás</button></div></details>')


def build_embed_page(inp: dict, ts: str) -> str:
    """beagyaz/{slug}.html — one vote as a card for somebody else's page.

    It stands alone: its own few lines of style, no script, no font, no image, nothing fetched. A page that
    frames it gets the result, the faction split and a link back, and the reader of that page is asked for
    nothing. It is the one path the distribution allows to be framed (scripts/apply_csp.py); search engines
    are told not to index it and pointed at the vote's own page."""
    view, _, _ = vote_bundle(inp, ts)
    mo = view["motions"][0] if view.get("motions") else {}
    title = f'{mo.get("iromany") or ""} {cut(mo.get("title") or "", 110)}'.strip() or "Szavazás"
    when = f'{hu_date(view["on_date"])} {view["ts"][11:16]}'
    url = f'{SITE_URL}/{cycle_dir(inp["cycle"])}szavazas/{view["slug"]}.html'
    m = view["majority"]
    verdict = ('<b>Elfogadták.</b>' if view["passed"] else '<b class="no">Elutasították.</b>')
    counts = f'{view["igen"]} igen, {view["nem"]} nem' + (f', {view["tartozkodott"]} tartózkodás' if view["tartozkodott"] else "")
    need = f' {m["needed"]} igen kellett.' if m.get("needed") is not None else ""
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    # The rows are the vote page's own faction bars, to the pixel: the faction's colour, solid for igen,
    # fainter for an abstention, faintest for nem, and the unlit remainder is who did not vote.
    rows = ['<li class="h" aria-hidden="true"><span></span><span></span><span class="num">igen – nem – tart.</span></li>']
    for t in view["faction_tallies"]:
        y, n, a = (t.get(k) for k in ("igen", "nem", "tartozkodott"))
        if y is None or n is None or a is None or not (y + n + a):
            continue
        tot = t.get("osszesen") or (y + n + a)
        c = esc(colour.get(t["faction"], "#8a8a8a"))
        seg = "".join(f'<i style="width:{100 * v / tot:.2f}%;background:{c};opacity:{op}"></i>' for v, op in ((y, 1), (a, .6), (n, .35)) if v)
        said = f'{y} igen, {n} nem' + (f', {a} tartózkodás' if a else "")
        rows.append(f'<li><span>{esc(t["faction"])}</span>'
                    f'<span class="bar" role="img" aria-label="{esc(t["faction"])}: {said}, {tot} képviselőből">{seg}</span>'
                    f'<span class="num">{y} – {n} – {a}</span></li>')
    return f"""<!doctype html>
<html lang="hu"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(when)} — {esc(title)} · karzat</title>
<meta name="robots" content="noindex"><link rel="canonical" href="{esc(url)}"><meta name="color-scheme" content="dark">
<style>{EMBED_CSS}</style></head>
<body><main class="c"><span class="q tl"></span><span class="q tr"></span><span class="q bl"></span><span class="q br"></span>
<p class="m">Országgyűlés · {esc(view["on_date"])} {esc(view["ts"][11:16])}</p>
<h1 class="t" title="{esc(mo.get("title") or title)}">{esc(title)}</h1>
<p class="s">{verdict} {esc(counts)}.{esc(need)}</p>
<ul class="f">{"".join(rows)}</ul>
<p class="src"><a href="{esc(url)}" target="_blank" rel="noopener">a teljes szavazás név szerint →</a><span>karzat · ogykarzat.hu</span></p>
</main></body></html>
"""


# -- MP pages ---------------------------------------------------------------------------------

def chamber_mini_svg(inp: dict, azon: str) -> str:
    """The whole chamber in faint dots with this MP's seat highlighted."""
    plan = inp["plan"]
    if not plan or azon not in plan["coords"]:
        return ""
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    geo = plan["geometry"]
    R = (geo["outer_radius"] + 14) if "outer_radius" in geo else (-geo["y_min"] + 10)
    parts = []
    k = geo.get("node_radius", 5.2) / 5.2
    for a, xy in plan["coords"].items():
        if a == azon:
            continue
        parts.append(f'<circle cx="{xy["x"]}" cy="{xy["y"]}" r="{3.6*k:.2f}" fill="#a1a1aa" fill-opacity=".16"/>')
    outlines = plan.get("seat_outlines")
    if outlines:
        parts = [f'<polygon points="{o["points"]}" class="seatshape"/>' for o in outlines] + parts
        R = -geo["y_min"] + 10
    else:
        for e in plan.get("empty_seats") or []:
            parts.append(f'<circle cx="{e["x"]}" cy="{e["y"]}" r="{3.6*k:.2f}" class="seat-empty"/>')
    me = plan["coords"][azon]
    c = colour.get(inp["mps"].get(azon, {}).get("faction") or "", "#8a8a8a")
    parts.append(f'<circle cx="{me["x"]}" cy="{me["y"]}" r="{9*k:.2f}" fill="{c}" fill-opacity=".25"/><circle cx="{me["x"]}" cy="{me["y"]}" r="{5*k:.2f}" fill="{c}"/>')
    W = (max(abs(geo["x_min"]), abs(geo["x_max"])) + 22) if outlines else R + 20
    return (f'<svg viewBox="{-W:.0f} -{R+8:.0f} {2*W:.0f} {R+24:.0f}" role="img" aria-label="Ülőhely az ülésteremben">'
            + room_floor(geo) + PODIUM + "".join(parts) + '</svg>')


def mandate_text(mp: dict) -> str:
    if mp.get("mandate_kind") == "egyeni":
        return f'egyéni választókerület — {mp.get("county")} {mp.get("constituency_no")}. OEVK'
    if mp.get("mandate_kind") == "lista":
        return (mp.get("list_label") or "országos lista").lower() if mp.get("list_label") else "országos lista"
    return "—"


def mandate_html(mp: dict) -> str:
    """mandate_text with its term wrapped for the hover box — a closed template set, so the substring match
    the open families were refused is safe here: every string this wraps comes from mandate_text's own three
    branches, not from the record's open vocabulary."""
    t = mandate_text(mp)
    low = t.lower()
    for k, d in MANDATE_DEFS.items():
        i = low.find(k.lower())
        if i >= 0:
            return esc(t[:i]) + f'<span class="term" data-def="{esc(d)}">{esc(t[i:i + len(k)])}</span>' + esc(t[i + len(k):])
    return esc(t)


def seat_text(mp: dict) -> str:
    s = mp.get("seat") or {}
    if s.get("sector") is None:
        return "nincs ülőhely-adat"
    if s["sector"] == 0:
        return f'miniszteri pad, {s["seat"]}. szék'
    return f'{s["sector"]}. szektor, {s["row"]}. sor, {s["seat"]}. szék'


def mp_exports(inp: dict, azon: str) -> tuple[str, str]:
    mp = inp["mps"][azon]
    rec = inp["alignment"]["per_mp"].get(azon) or {"votes": [], "counts": {}, "with": 0, "against": 0, "cast": 0, "in_roll": 0}
    return ex.mp_export(mp, rec, inp["by_ts"], inp["cycle"])


def mp_name(inp: dict, azon: str) -> str:
    return ((inp.get("mps") or {}).get(azon) or {}).get("name") or azon


def mp_axis_panel(inp: dict, azon: str) -> str:
    """Where this member sits on the cycle's axis, and where that is relative to their own group.

    The cohesion page shows the groups; this shows the person, which is what a reader came for. The number
    that matters is not the position but the distance from the member's own faction: a group whose members
    all sit within a tenth of each other has no interior, and one where somebody sits two standard deviations
    out has a name worth knowing.

    The interval is a bootstrap over resampled votes, and it is drawn rather than hidden because a member who
    cast forty votes and one who cast four thousand are not known to the same accuracy."""
    ip = ((inp.get("idealpoints") or {}).get("cycles") or {}).get(str(inp["cycle"])) or {}
    me = (ip.get("positions") or {}).get(azon)
    if not me:
        return ""
    fac = me.get("faction")
    peers = [v["x"] for v in ip["positions"].values() if v.get("faction") == fac] if fac else []
    n = len(peers)
    mean = sum(peers) / n if n else me["x"]
    sd = (sum((q - mean) ** 2 for q in peers) / n) ** 0.5 if n > 1 else 0.0
    z = (me["x"] - mean) / sd if sd > 1e-6 else 0.0
    rank = sorted(peers).index(me["x"]) + 1 if n > 1 and me["x"] in peers else None
    # What a reader came for is not a coordinate. It is whether their member votes with their group or not,
    # and how unusual that makes them — so the sentence leads with the ordering and mentions the number last.
    # Distance from the group's centre and the count of votes against it correlate at about +0.6 across the
    # cycles: related, and not the same thing, which is why both are on this page.
    where = ("a frakciója közepe táján áll" if abs(z) < 1 else
             "a frakciója szélén áll" if abs(z) < 2 else "szokatlanul messze áll a frakciójától")
    if n > 1 and rank:
        sentence = (f'A szavazatai alapján <b>{esc(where)}</b>: ha a {esc(fac)} {hu_num(n)} képviselőjét ezen '
                    f'a vonalon sorba rendezzük, ő {hu_the(rank)} {hu_num(rank)}. Aki a frakciója szélén van, '
                    f'gyakrabban szavazott a saját többsége ellen — de nem mindig, és a lap fentebb külön is '
                    f'megszámolja, hányszor. A helye {hu_dec(me["x"], 2)}, a frakció átlaga {hu_dec(mean, 2)}.')
    else:
        sentence = (f'A helye ezen a vonalon {hu_dec(me["x"], 2)}. Frakciótárs nélkül nincs mihez mérni, '
                    f'ezért itt csak az látszik, hol áll a Házon belül.')
    xs = sorted(ip["positions"].values(), key=lambda v: v["x"])
    lo, hi = xs[0]["x"], xs[-1]["x"]
    span = (hi - lo) or 1.0
    W, H = 900, 64
    marks = []
    for v in ip["positions"].values():
        cx = 20 + (v["x"] - lo) / span * (W - 40)
        same = v.get("faction") == fac
        marks.append(f'<circle cx="{cx:.1f}" cy="34" r="{3 if same else 2}" class="pt" '
                     f'style="--c:{"var(--white)" if same else "var(--dim3)"};opacity:{0.9 if same else 0.35}"/>')
    cx = 20 + (me["x"] - lo) / span * (W - 40)
    e1 = 20 + (me["x"] - me["sd"] - lo) / span * (W - 40)
    e2 = 20 + (me["x"] + me["sd"] - lo) / span * (W - 40)
    marks.append(f'<line x1="{e1:.1f}" y1="34" x2="{e2:.1f}" y2="34" class="ax" style="stroke-width:2"/>')
    marks.append(f'<circle cx="{cx:.1f}" cy="34" r="6" style="fill:none;stroke:var(--white);stroke-width:2"/>')
    return f"""<section class="panel">{CORNERS}
  <h2><span data-kz-text>Hol áll a tengelyen</span><span class="tag">{hu_num(me["votes"])} igen/nem szavazatból</span></h2>
  <figure class="chartbox" tabindex="0"><svg viewBox="0 0 {W} {H}" role="img"
    aria-label="{esc(mp_name(inp, azon))} helye a {inp["cycle"]}. ciklus becsült tengelyén">{"".join(marks)}</svg>
    <figcaption class="hero-meta">Minden pont egy képviselő; a világosak a frakciótársak, a karika ő maga, a
    vonal a becslés bizonytalansága.</figcaption></figure>
  <div class="hero-meta prose" style="margin-top:8px">{sentence}
  A helyek csak ezen a rajzon belül jelentenek valamit: más ciklus számaival nem vethetők össze.
  <a href="../../modszer/index.html#tengely">Mit mér és mit nem</a>.</div>
</section>
"""


def build_mp_page(inp: dict, azon: str) -> str:
    mp = inp["mps"][azon]
    # an MP has a dissent channel when a faction plurality exists to differ from: not for a person who ended the
    # cycle as an independent — unless they dissented from a faction earlier in the cycle
    has_channel = mp.get("faction") != fd.INDEPENDENT or any(d["azon"] == azon and d["faction"] != fd.INDEPENDENT for e in dissent_events(inp) for d in e["dissents"])
    al = inp["alignment"]["per_mp"].get(azon) or {"votes": [], "counts": {}, "with": 0, "against": 0, "cast": 0, "in_roll": 0}
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    c = colour.get(mp.get("faction") or "", "#8a8a8a")
    counts = al["counts"]
    in_roll = al["in_roll"] or 0
    cast = al["cast"]
    aligned_total = al["with"] + al["against"]
    with_pct = f"{100*al['with']/aligned_total:.0f}%" if aligned_total else "—"
    devs = [v for v in al["votes"] if v["align"] == "against"]

    def vote_row(v, flagged=True):      # flagged: the last cell says with or against the faction — noise in a table that is all against
        vv = inp["by_ts"][v["ts"]]
        mo = vv["motions"][0] if vv["motions"] else {}
        subj = f'{esc(mo.get("iromany") or "")} {esc(cut(mo.get("title") or vv.get("remark") or ("Jelenlét megállapítása" if vv["kind"] == "jelenlet" else ""), 80))}'
        pos_html = f'<span class="pos">{_glyph(v["position"], c)}{esc(POSITION_LABEL.get(v["position"], v["position"]))}</span>'
        fp = POSITION_LABEL.get(v["faction_plurality"] or "", "—") if v["faction_plurality"] else "—"
        flag = {"with": '<span class="badge">frakcióval</span>', "against": '<span class="badge hi">frakció ellen</span>'}.get(v["align"] or "", '<span class="badge mid">nem szavazott</span>' if v["position"] not in CAST else "")
        return (f'<tr data-al="{esc(v["align"] or "none")}" data-p="{esc(v["position"])}" data-y="{esc(vv["on_date"][:4])}"><td class="ts mono"><a href="../szavazas/{esc(vv["slug"])}.html">{esc(vv["on_date"])} {esc(vv["time"])}</a></td>'
                f'<td>{subj}<span class="sub">{esc(rule_short((vv.get("majority") or {}).get("rule")))} · {esc(vv["result_raw"])}</span></td><td>{pos_html}</td><td>{esc(fp)}</td>{f"<td>{flag}</td>" if flagged else ""}</tr>')
    dev_rows = "".join(vote_row(v, flagged=False) for v in reversed(devs))
    all_rows = "".join(vote_row(v) for v in reversed(al["votes"])) if not inp["archive"] else ""     # an archive MP's votes: in the cycle's data files, not on the page
    all_votes_panel = ""      # filled below once the year buttons exist
    mp_years = sorted({inp["by_ts"][v["ts"]]["on_date"][:4] for v in al["votes"]}, reverse=True)
    mp_year_buttons = ('<div class="filters" role="group" aria-label="Szűrés év szerint"><button type="button" data-yf="all" class="on">minden év</button>'
                       + "".join(f'<button type="button" data-yf="{y}">{y}</button>' for y in mp_years) + '</div>') if len(mp_years) > 1 else ""
    # this cycle's own count only: the table of every cycle is the person's history, on the career page
    m_now = next((m for m in mp.get("motion_stats") or [] if CYCLE_BY_LABEL.get(m.get("ciklus")) == inp["cycle"]), None)
    motions_tag = f'<span class="tag">{esc(m_now["onallo"])} önálló · {esc(m_now["nem_onallo"])} nem önálló</span>' if m_now else ""
    career_link = f'A korábbi ciklusok számai a <a href="{"../" * (1 + inp["base_depth"])}szemely/{esc(azon)}.html">pályakép</a> oldalon.'
    items = mp.get("motions") or []
    kinds = {}
    for it in items:
        kinds[it.get("kind") or "?"] = kinds.get(it.get("kind") or "?", 0) + 1
    kind_txt = " · ".join(f'{esc(k)}/ {n}' for k, n in sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0])))
    stat_now = next((x["onallo"] for x in mp.get("motion_stats") or [] if x.get("ciklus") == "2026-"), None)
    def item_row(it: dict) -> str:
        num = f'<a href="{esc(it["href"])}" target="_blank" rel="noopener">{esc(it["szam"])}</a>' if it.get("href") else esc(it["szam"])
        co = f'<span class="sub">+{it["co_submitters"]} további benyújtó</span>' if it.get("co_submitters") else ""
        badge = "badge mid" if it.get("status") == "lezárt" else "badge"
        return f'<tr><td class="ts mono">{num}</td><td>{esc(it["title"] or "")}{co}</td><td><span class="{badge}">{esc(it.get("status") or "—")}</span></td></tr>'
    item_rows = "".join(item_row(it) for it in items)
    if inp["closed"]:
        motions_note = "A tételek listája csak a jelenlegi ciklusból érhető el. " + career_link
        items_html = ""
    else:
        motions_note = ("" if stat_now is None or stat_now == len(items) else
                        f'Eltérés: a parlament.hu adatlapja {stat_now} önálló indítványt számol, az itteni lista {len(items)} tételt talál. ') + career_link
        items_html = (f'<div class="hero-meta" style="margin:10px 0 4px"><span class="lbl">a jelenlegi ciklusban</span> {len(items)} iromány' + (f' · {kind_txt}' if kind_txt else '') + '</div>'
                      f'<div class="tablewrap" tabindex="0"><table data-page-size="5"><thead><tr><th scope="col">Szám</th><th scope="col">Cím</th><th scope="col">Állapot</th></tr></thead><tbody>'
                      + (item_rows or '<tr><td colspan="3">Ebben a ciklusban nincs benyújtott irománya.</td></tr>') + '</tbody></table></div>') if not inp["closed"] else ""
    rel_root = "../" * (1 + inp["base_depth"])
    other_links = " · ".join([f'<a href="{rel_root}szemely/{esc(azon)}.html">pályakép ↗</a>']
                             + [f'<a href="{rel_root}{cycle_dir(c)}kepviselo/{esc(azon)}.html">{c}. ciklus ↗</a>' for c, members in inp["also_in"].items() if azon in members])
    if inp["closed"]:
        ended = mp.get("mandate_to") or mp.get("wikidata_end")            # the record's own row for the cycle first
        former_note = (f'<div class="hero-meta">A {inp["cycle"]}. ciklus lezárult · '
                       + ("ma is képviselő" if mp.get("current") else (f"mandátum vége: {hu_date(ended)}" if ended else "mandátuma megszűnt"))
                       + '</div>')
    else:
        former_note = ("" if mp.get("current") else f'<div class="hero-meta">{("Mandátum vége: " + hu_date(mp["wikidata_end"])) if mp.get("wikidata_end") else "Mandátuma megszűnt."}</div>')
    # Under the name: only the same person's other pages — the career page and their pages in other cycles. The
    # parlament.hu record, the photo and the Wikidata item were links out of the site in the place a reader
    # looks first; the owner took them out (10 November 2026). The photo's credit stays on the image itself.
    links = other_links
    shown = [p for p in POSITION_ORDER if p != "igazoltan_tavol" or counts.get(p)]     # the seventh state only when it occurs
    pos_cells = "".join(f'<div><b class="mono" data-kz-number="{counts.get(p, 0)}">{hu_num(counts.get(p, 0))}</b><span>{def_term(POSITION_LABEL[p], POSITION_DEFS)}</span></div>' for p in shown)
    tally_cls = "tally seven" if len(shown) == 7 else "tally six"
    seat_panel = (f"""  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Ülőhely az ülésteremben</span><span class="tag">az emelvény felől nézve</span></h2>
    <div class="hero-meta">{esc(seat_text(mp))}</div>
    <div class="chart">{chamber_mini_svg(inp, azon) or '<div class="hero-meta">Nincs ülőhely-adat.</div>'}</div>
  </section>""" if not inp["closed"] else "")
    # The faction-and-mandate tables are on the career page only (10 November 2026): they are the person's
    # whole history, not this cycle's, and the link to that page is under the name.
    # -- speeches and committees. The week-by-week panel that opened the page is gone (10 November 2026): in a
    # week with a sitting day and no roll call it was a row of zeros, which read as a placeholder. The weekly
    # digest stays an Atom channel (linked in the head and on feed/) and a CSV under adatok/.
    sp_rows = speeches_by_mp(inp).get(azon, [])
    sp_sub = [r for r in sp_rows if not r["technical"]]
    rec_stat = next((st for st in (mp.get("speech_stats") or []) if st.get("ciklus") == CYCLE_LABELS_.get(inp["cycle"])), None)
    sp_note = ""
    if inp["speeches"] is None:
        sp_note = "A ciklus felszólalás-listái nincsenek betöltve."
    elif rec_stat and rec_stat.get("speeches") is not None and rec_stat["speeches"] != len(sp_sub):
        sp_note = f'A parlament.hu adatlapja erre a ciklusra {hu_num(rec_stat["speeches"])} felszólalást és {hu_num(rec_stat["technical"] or 0)} eljárási sort számol; a napi listák szerint itt {hu_num(len(sp_sub))} érdemi és {hu_num(len(sp_rows) - len(sp_sub))} eljárási sor van. A két forrás itt nem ugyanazt a számot adja; a lenti táblázat a napi listákat követi.'
    sp_trs = "".join(f'<tr><td class="ts mono"><a href="{speech_href(inp, r, "../felszolalas/")}">{esc(r["date"] or "")}</a></td><td>{esc(cut(r["event"] or "—", 120))}{(" <span class=" + chr(34) + "sub" + chr(34) + ">" + esc(r["iromany"]) + "</span>") if r.get("iromany") else ""}</td>'
                     f'<td>{term(r["kind"] or "")}</td><td class="mono">{esc(r["role"] or "")}</td><td class="num mono">{hu_mmss(r["duration_s"]) if r.get("duration_s") else "—"}</td></tr>' for r in sp_sub)
    coms = committees_in_cycle(mp, inp["cycle"])
    com_rows = "".join(f'<tr><td><a href="../bizottsag/{cslug(c["committee"])}.html">{esc(c["committee"] or "")}</a>{(" <span class=" + chr(34) + "sub" + chr(34) + ">" + esc(c["subcommittee"]) + "</span>") if c.get("subcommittee") else ""}</td><td>{esc(c.get("role") or "")}</td>'
                       f'<td class="ts mono">{esc(c.get("from") or "")}{" – " + esc(c["to"]) if c.get("to") else " –"}</td></tr>' for c in coms)
    # The exports are written only for the live cycles, and the page linked them regardless: two dead links
    # on every archive member's page. Nothing failed, because nothing checks a link that only exists on a
    # page nobody had reason to open twice.
    twin_links = ("" if inp["archive"] else
                  f' · <a href="{esc(azon)}.csv">CSV</a> · <a href="{esc(azon)}.json">JSON</a>')
    all_votes_panel = ("" if inp["archive"] else f'''<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Minden szavazása</span><span class="tag">{hu_num(in_roll)} tétel · a legfrissebb elöl{twin_links}</span></h2>
  {mp_year_buttons}
  <div class="filters" role="group" aria-label="Szűrés egyezés szerint"><button type="button" data-alf="all" class="on">mind</button><button type="button" data-alf="with">frakcióval</button><button type="button" data-alf="against">frakció ellen</button><button type="button" data-alf="none">nem adott le szavazatot</button><input type="search" data-filter-table="mine" placeholder="tárgy, szám" aria-label="Szűrés tárgyra" style="min-width:160px"><span class="n" id="rn" aria-live="polite"></span></div>
  <div class="tablewrap" tabindex="0"><table id="mine" data-page-size="10" data-counter="rn"><thead><tr><th>Időpont</th><th>Tárgy</th><th>Szavazata</th><th>Frakció többsége</th><th><span class="vh">A szavazás lapja</span></th></tr></thead><tbody>{all_rows}</tbody></table></div>
</section>''')
    if inp["archive"]:
        all_votes_panel = (f'<section class="panel deep">{CORNERS}<h2><span data-kz-text>Minden szavazása</span><span class="tag">{hu_num(in_roll)} tétel</span></h2>'
                           f'<div class="hero-meta prose">Archív ciklus: itt nem az összes szavazata látszik, hanem csak azok, ahol a frakciója többségével szemben szavazott. Minden név szerinti szavazata megvan a ciklus <a href="../adatok/index.html">adatállományában</a> — a <span class="mono">nevsorok.csv.gz</span> fájlban, a képviselő p_azon kódja szerint szűrhető — és az adatbázisban is.</div></section>')
    # Open cycle: the list of motions sits beside the speeches. A closed cycle has only the two counts,
    # so the panel is a few lines and goes under the committees instead of leaving a tall empty box.
    motions_panel = f"""  <section class="panel" id="inditvanyok">{CORNERS}
    <h2><span data-kz-text>Benyújtott indítványok</span>{motions_tag}</h2>
    {items_html}
    <div class="hero-meta prose" style="margin-top:8px">{motions_note}</div>
  </section>
"""
    return page_head(f'{mp["name"]} ({mp.get("faction") or "—"}){" · " + str(inp["cycle"]) + ". ciklus" if inp["closed"] else ""} · karzat',
                     f'{mp["name"]} — {mp.get("faction") or ""}, {mandate_text(mp)}: szavazási részvétel és a frakcióval való egyezés a {inp["cycle"]}. ciklusban.', 1 + inp["base_depth"],
                     feeds=([(f"{azon}.xml", f'karzat · {mp["name"]} — különvéleményei · {inp["cycle"]}. ciklus')] if has_channel else []) + [(f"{azon}-heti.xml", f'karzat · {mp["name"]} — heti összefoglaló · {inp["cycle"]}. ciklus')]) + \
        topbar(inp, [("képviselők", "index.html"), (mp["name"], None)], 1) + f"""
<div class="who-top"><div class="hero-h withpic">{portrait_figure(mp)}<div><h1>{esc(mp["name"])}</h1><small class="label"><span class="pos"><i class="d" style="--c:{c}"></i>{esc(mp.get("faction") or "—")}</span> · {mandate_html(mp)}</small>
<p class="hero-meta">{links}</p></div></div>
{profile_html(mp, [], lead=False, extra=record_rows(in_roll, cast, 0, f'a {inp["cycle"]}. ciklusban', has_line=False))}</div>
{former_note}
{mp_week_block(inp, azon)}
<section class="grid">
{'<div class="stack">' if not inp["closed"] else ""}
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Szavazási részvétel a {inp["cycle"]}. ciklusban</span><span class="tag">{hu_num(in_roll)} név szerinti szavazás</span></h2>
    <div class="{tally_cls}">{pos_cells}</div>
    <dl class="verdict">
      <dt>Egyezés a frakcióval</dt><dd class="mono">{with_pct} · {al["with"]} egyező, {al["against"]} ellene</dd>
    </dl>
    <div class="hero-meta prose" style="margin-top:8px">Egyező: azt szavazta, amit a frakciójából szavazatot leadók közül a legtöbben; ellene: mást. Az egyezés az egyező szavazatok aránya a kettő együttes számában. A leadott szavazatok száma fent, a név mellett áll.</div>
  </section>
{'<div class="stack">' if inp["closed"] else ""}
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Bizottságok</span><span class="tag">{len(coms)} tagság a ciklusban</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Bizottság</th><th scope="col">Tisztség</th><th scope="col">Időszak</th></tr></thead><tbody>{com_rows or '<tr><td colspan="3">—</td></tr>'}</tbody></table></div>
  </section>
{motions_panel if inp["closed"] else ""}
</div>
{seat_panel}
</section>
<section class="panel deep" id="frakcio-ellen">{CORNERS}
  <h2><span data-kz-text>Szavazatok a frakció többségével szemben</span><span class="tag">{len(devs)}{f' · <a href="{esc(azon)}.xml" type="application/atom+xml" title="a képviselő különvéleményei Atom-csatornaként">Atom</a>' if has_channel else " · függetlenként nincs frakciótöbbség — csatorna nincs"}</span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="10"><thead><tr><th>Időpont</th><th>Tárgy</th><th>Szavazata</th><th>Frakció többsége</th></tr></thead><tbody>{dev_rows or '<tr><td colspan="4">Nincs ilyen szavazás.</td></tr>'}</tbody></table></div>
</section>
{mp_axis_panel(inp, azon)}
{all_votes_panel}
{"" if inp["closed"] else '<section class="grid">'}
  <section class="{"panel deep" if inp["closed"] else "panel"}">{CORNERS}
    <h2><span data-kz-text>Felszólalásai</span><span class="tag">{hu_num(len(sp_sub))} érdemi · {hu_num(len(sp_rows) - len(sp_sub))} eljárási sor{" · mikrofonnál " + hu_hours((speaking_time(inp)["per_mp"].get(azon) or {}).get("seconds")) if (speaking_time(inp)["per_mp"].get(azon) or {}).get("seconds") else ""} · <a href="../felszolalas/index.html">a ciklus felszólalásai</a></span></h2>
    <div class="hero-meta prose">A lista az érdemi felszólalásait mutatja, a legfrissebb elöl. Érdemi: a tárgyhoz szólás, kérdés, interpelláció és válaszaik, napirend előtti és utáni, ügyrendi; eljárási: ülésvezetés, bejelentés, eredmény kihirdetése.{(" " + esc(sp_note)) if sp_note else ""}</div>
    {transcript_note(inp)}
    <div class="filters"><input type="search" data-filter-table="speeches" placeholder="tárgy, fajta" aria-label="Szűrés tárgyra vagy fajtára" style="min-width:160px"><span class="n" id="sn" aria-live="polite"></span></div>
    <div class="tablewrap" tabindex="0"><table id="speeches" data-page-size="{10 if inp["closed"] else 5}" data-counter="sn"><thead><tr><th scope="col">Nap</th><th scope="col">Napirendi pont</th><th scope="col">Fajta</th><th scope="col">Szerep</th><th scope="col" class="num">Hossz</th></tr></thead><tbody>{sp_trs or ('<tr><td colspan="5">A felszólalás-listák nincsenek betöltve.</td></tr>' if inp["speeches"] is None else '<tr><td colspan="5">Ebben a ciklusban nem volt.</td></tr>')}</tbody></table></div>
  </section>
{"" if inp["closed"] else motions_panel + "</section>"}
{cite_html(inp, f'{cycle_dir(inp["cycle"])}kepviselo/{azon}.html', f'{mp["name"]} ({mp.get("faction") or "—"}), {inp["cycle"]}. ciklus', f'{inp["cycle"]}-{azon}', *(() if inp["archive"] else (f'{azon}.json', f'{azon}.csv')))}
""" + page_tail(inp, 1)


def build_mp_index(inp: dict) -> str:
    facs = inp["facs"]
    colour = {f["id"]: f["colour"] for f in facs}
    order = {f["id"]: f["sort_order"] for f in facs}
    mps = sorted(inp["mps"].values(), key=lambda m: (not m["current"], order.get(m.get("faction") or "", 999), name_key(m["name"])))
    trs = []
    for mp in mps:
        al = inp["alignment"]["per_mp"].get(mp["p_azon"]) or {"with": 0, "against": 0, "cast": 0, "in_roll": 0}
        c = colour.get(mp.get("faction") or "", "#8a8a8a")
        part = f'{100*al["cast"]/al["in_roll"]:.0f}%' if al["in_roll"] else "—"
        former_badge = ((' <span class="badge mid">ma is képviselő</span>' if mp["current"] else "") if inp["closed"]
                        else ("" if mp["current"] else ' <span class="badge mid">volt képviselő</span>'))
        part_key = f'{al["cast"]/al["in_roll"]:.4f}' if al["in_roll"] else "-1"
        trs.append(f'<tr data-f="{esc(mp.get("faction") or "")}" data-name="{esc(name_key(mp["name"]))}" data-part="{part_key}" data-cast="{al["cast"]}" data-against="{al["against"]}" data-cur="{1 if mp["current"] else 0}">'
                   f'<td class="withthumb">{portrait_html(mp, "thumb")}<a href="{esc(mp["p_azon"])}.html">{esc(mp["name"])}</a>{former_badge}</td>'
                   f'<td><span class="pos"><i class="d" style="--c:{c}"></i>{esc(mp.get("faction") or "—")}</span></td>'
                   f'<td>{mandate_html(mp)}</td>' + ('' if inp["closed"] else f'<td class="mono">{esc(seat_text(mp))}</td>') +
                   f'<td class="num mono">{al["cast"]} / {al["in_roll"]}</td><td class="num mono">{part}</td><td class="num mono">{al["against"]}</td></tr>')
    fac_buttons = '<button type="button" data-fac="all" class="on">minden frakció</button>' + "".join(f'<button type="button" data-fac="{esc(f["id"])}">{esc(f["id"])}</button>' for f in facs if any(m.get("faction") == f["id"] for m in mps))
    n_cur = sum(1 for m in mps if m["current"]); n_former = len(mps) - n_cur
    return page_head(f'Képviselők{" · " + str(inp["cycle"]) + ". ciklus" if inp["closed"] else ""} · karzat', f"Az Országgyűlés képviselői a {inp['cycle']}. ciklusban: mandátum, {'ülőhely, ' if not inp['closed'] else ''}szavazási részvétel és a frakcióval való egyezés.", 1 + inp["base_depth"]) + \
        topbar(inp, [("képviselők", None)], 1) + f"""
<div class="hero-h"><h1>Képviselők</h1><small class="label" data-kz-text>{(f"{n_cur} jelenlegi és {n_former} volt képviselő a névsorokból") if not inp["closed"] else (f"{len(mps)} képviselő a {inp['cycle']}. ciklus névsoraiból, közülük {n_cur} ma is képviselő")}</small></div>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Névsor</span><span class="tag">a fejlécre kattintva rendezhető · <a href="../adatok/kepviselok.csv">CSV</a> · <a href="../adatok/kepviselok.json">JSON</a></span></h2>
  <div class="filters" role="group" aria-label="Szűrés frakció szerint">{fac_buttons}<input type="search" data-filter-table="roll" placeholder="név" aria-label="Szűrés névre" style="min-width:140px"><span class="n" id="rn" aria-live="polite"></span></div>
  <div class="tablewrap" tabindex="0"><table id="roll" data-page-size="25" data-counter="rn"><thead><tr><th scope="col" class="sortable" data-key="name">Képviselő</th><th scope="col" class="sortable" data-key="f">Frakció</th><th scope="col">Mandátum</th>{'' if inp["closed"] else '<th scope="col">Ülőhely</th>'}<th scope="col" class="sortable num" data-key="cast">Leadott / névsorban</th><th scope="col" class="sortable num" data-key="part">Részvétel</th><th scope="col" class="sortable num" data-key="against">Frakció ellen</th></tr></thead><tbody>{"".join(trs)}</tbody></table></div>
</section>
""" + page_tail(inp, 1)


# -- main -------------------------------------------------------------------------------------

HERO_TS = "2026.06.15.17:20:04"                                     # cycle 43: the 16th Alaptörvény amendment
HERO_BY_CYCLE = {43: HERO_TS, 42: "2025.04.14.17:20:48"}                # cycle 42: the 15th, final vote 140–21–0


def pick_hero(inp: dict) -> str:
    """The hero vote of a cycle without a hand-picked one: the cycle's last decision passed with two thirds of
    all MPs (a constitutional-majority moment); failing that, the last roll call; failing that, the last vote."""
    if inp["cycle"] in HERO_BY_CYCLE and HERO_BY_CYCLE[inp["cycle"]] in inp["by_ts"]:
        return HERO_BY_CYCLE[inp["cycle"]]
    for ts in reversed(inp["order"]):
        v = inp["by_ts"][ts]
        m = v.get("majority") or {}
        if m.get("rule") == "ketharmad_osszes" and v.get("passed") and inp["store"]["positions"].get(ts):
            return ts
    for ts in reversed(inp["order"]):
        if inp["store"]["positions"].get(ts):
            return ts
    return inp["order"][-1]


def build() -> str:
    """The site root — the landing page (the name tests and --check use)."""
    return build_landing()


# The mark: the chamber as the gallery sees it — a dome of seats with the Speaker's platform notched out of its
# base. One shape, no letters, no gradient; it survives 16 pixels, which is the only test a favicon has to pass.
# Dark ground by default, inverted under a light UI (SVG favicons honour prefers-color-scheme).
FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="karzat">
<style>
  .bg{fill:#050505}.fg{fill:#fafafa}
  @media (prefers-color-scheme: light){.bg{fill:#fafafa}.fg{fill:#050505}}
</style>
<rect class="bg" width="64" height="64" rx="13"/>
<path class="fg" d="M12 40a20 20 0 0 1 40 0h-9a11 11 0 0 0-22 0z"/>
<rect class="fg" x="27" y="44" width="10" height="6" rx="2"/>
</svg>
"""


def gate_hover(css: str) -> str:
    """Hover styles only where there is a pointer that hovers. A tap on a phone leaves :hover stuck on the thing
    tapped until the next tap elsewhere, so every :hover selector moves into `@media (hover:hover)`; whatever
    shared its rule (:focus-visible, .hl, [open]) stays outside, in the same place in the cascade."""
    def split(m):
        sels = [x.strip() for x in m.group(1).split(",")]
        hov = [x for x in sels if ":hover" in x]
        if not hov:
            return m.group(0)
        lead = m.group(1)[:len(m.group(1)) - len(m.group(1).lstrip())]
        rest = [x for x in sels if ":hover" not in x]
        body = "{" + m.group(2) + "}"
        return lead + (",".join(rest) + body if rest else "") + "@media (hover:hover){" + ",".join(hov) + body + "}"
    return re.sub(r"([^{}]+)\{([^{}]*)\}", split, css)


def build_assets() -> dict[str, str]:
    """The shared stylesheet, script and favicon (committed, checked, never hand-edited)."""
    return {"olvaso.txt": "", "favicon.svg": FAVICON_SVG, "karzat.css": gate_hover(CSS.strip()) + "\n", "karzat.js": (JS_COUNT + "\n" + JS_HASJS + "\n" + JS_MONTHS + "\n" + JS_TSTIP + "\n" + JS_FLOORF + "\n" + JS_PAGER + "\n" + JS_FACT + "\n" + JS_TEXTFILTER + "\n" + JS_SPEECHSEARCH + "\n" + JS_TOWN + "\n" + JS_TOPIC + "\n" + JS_MATRIX + "\n" + JS_HALL + "\n" + JS_INDEX + "\n" + JS_INSPECT + "\n" + JS_VOTE + "\n" + JS_MP + "\n" + JS_CITE + "\n" + JS_SEARCH + "\n" + JS_SQL + "\n" + JS_CYCLESTRIP + "\n" + JS_FIGSAVE + "\n" + JS_BOOT).strip() + "\n"}


def _pct(x, digits=0) -> str:
    return "—" if x is None else f"{100 * x:.{digits}f}%".replace(".", ",")


def _f2(x) -> str:
    return hu_dec(x, 2)


def axis_section(inp: dict) -> str:
    """The cohesion page's last section: the one axis the roll calls describe, and how well it describes them.

    The agreement matrix above it is a grid of numbers, and the question it cannot answer is whether the grid
    is really a line. If it is, every figure in it follows from one position per member. That is the whole
    reason this sits here rather than on a page of its own — and the reason it sits on a per-cycle page is
    that the positions are not comparable between cycles, so a page showing all ten at once would invite the
    one comparison the method does not licence.

    The fit is printed beside the picture, not under it. A model that calls 92% of votes right where guessing
    the majority already calls 82% has found much less than the first number suggests, and the 39th cycle is
    exactly that case."""
    ip = ((inp.get("idealpoints") or {}).get("cycles") or {}).get(str(inp["cycle"]))
    if not ip:
        return f"""<section class="panel">{CORNERS}
  <h2><span data-kz-text>Egy tengely</span><span class="tag">nem becsülhető</span></h2>
  <div class="hero-meta prose">Ebben a ciklusban nincs név szerinti szavazás, amiből a képviselők helyzetét
  meg lehetne becsülni — a jegyzőkönyv csak frakciónkénti összesítést őrzött meg. Hogy meddig ér el a
  névsoros rekord és hol szakad meg, azt a <a href="{"../" * (1 + inp["base_depth"])}lefedettseg/index.html">lefedettség</a>
  lapja rajzolja meg.</div>
</section>"""

    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    facs = list(ip["factions"].items())
    lo = min(v["mean"] - v["sd"] for _, v in facs)
    hi = max(v["mean"] + v["sd"] for _, v in facs)
    span = (hi - lo) or 1.0
    W, ROW = 900, 26
    H = 26 + ROW * len(facs)
    bars = []
    for i, (f, v) in enumerate(facs):
        y = 18 + i * ROW
        x1 = 150 + (v["mean"] - v["sd"] - lo) / span * (W - 210)
        x2 = 150 + (v["mean"] + v["sd"] - lo) / span * (W - 210)
        cx = 150 + (v["mean"] - lo) / span * (W - 210)
        c = colour.get(f, "#8a8a8a")
        bars.append(
            f'<line x1="{x1:.1f}" y1="{y}" x2="{x2:.1f}" y2="{y}" class="ax" style="stroke:{c};stroke-width:2;opacity:.5"/>'
            f'<circle cx="{cx:.1f}" cy="{y}" r="4" style="fill:{c}"/>'
            f'<text x="142" y="{y + 3}" text-anchor="end">{esc(f)}</text>'
            f'<text x="{cx:.1f}" y="{y - 8}" text-anchor="middle" class="v">{hu_dec(v["mean"], 2)}</text>')
    # a fit this weak is not a picture to be read straight; say so above it, not in a footnote
    # The lede names what the axis turned out to be — except where it did not turn out to be that. Claiming
    # "the two ends are government and opposition" above a paragraph that says the opposite is worse than
    # saying nothing, and the 39th cycle is exactly that case.
    second = 100 * ip["second_dimension"]
    second_line = (f'Egy második vonal ehhez már csak {hu_dec(second, 1)}%-ot tenne hozzá, ezért csak egy van.'
                   if second < 2 else
                   f'Egy második vonal még {hu_dec(second, 1)}%-ot tenne hozzá — itt tehát nem elég egy.')
    # Told before the picture, not after it. A reader who has already read the chart as a finding will not
    # unread it because of a caveat underneath.
    weak = ip["apre"] < 0.75 or ip["second_dimension"] > 0.02
    # This sentence used to read "the two ends of the line are the governing parties and the opposition",
    # printed on seven of ten cycles and gated on nothing but how well the model fitted. It was the one
    # sentence on the site that interpreted rather than counted — the record holds no government/opposition
    # mapping, so the label was mine, and the methodology page two clicks away says the axis's meaning is not
    # given in advance.
    #
    # There is a comparison that is not mine to make up: the order the votes produced, against the order the
    # factions physically sit in. The seating comes from the House's own floor plan, and the axis comes from
    # the roll calls, and neither knows about the other. Where they agree, the page says so and the reader
    # draws the conclusion; where they do not, that is the more interesting fact and it says that instead.
    seat_order = [f["id"] for f in inp["facs"] if f["id"] in ip["factions"]]
    axis_order = [f for f, _ in facs]
    # Pairwise, not exact: with ten factions an identical ordering essentially never happens, and it would
    # not be the interesting question anyway. What is interesting is how much of the seating the votes
    # reproduce — so count the faction pairs the two orders put the same way round, in whichever direction
    # agrees better, since the axis has no inherent left and right.
    pos_s = {f: i for i, f in enumerate(seat_order)}
    pos_a = {f: i for i, f in enumerate(axis_order)}
    pairs = [(a, b) for i, a in enumerate(seat_order) for b in seat_order[i + 1:] if b in pos_a and a in pos_a]
    agree = sum(1 for a, b in pairs if (pos_s[a] < pos_s[b]) == (pos_a[a] < pos_a[b]))
    agree = max(agree, len(pairs) - agree)
    strong = not (ip["apre"] < 0.75 or ip["second_dimension"] > 0.02)
    # The seating comparison is an independent witness on exactly one cycle: the current one, where every
    # seat comes from the record's own ulohely. For the archive cycles inp["facs"] is config/factions.yml —
    # this project's hand-assigned order — and the QA round caught the page comparing the votes against our
    # own configuration while calling the two independent. There the sentence stays silent about seating.
    seat_is_record = not inp["closed"]
    found = (f'A sorrendet senki nem adta meg előre — a szavazatokból jött ki. És nagyrészt <b>ugyanaz a '
             f'sorrend, ahogy a frakciók az ülésteremben ülnek</b>: {hu_num(len(pairs))} frakciópárból '
             f'{hu_num(agree)} áll ugyanúgy. A Ház ülésrendje és a szavazatokból becsült vonal egymásról nem '
             f'tud semmit.'
             if seat_is_record and strong and pairs and agree / len(pairs) >= 0.8 else
             f'A sorrendet senki nem adta meg előre — a szavazatokból jött ki, és <b>nem követi</b> az '
             f'ülésrendet: {hu_num(len(pairs))} frakciópárból csak {hu_num(agree)} áll ugyanúgy.'
             if seat_is_record and strong and pairs else
             'A sorrendet senki nem adta meg előre — a szavazatokból jött ki.')
    fit_line = ("" if weak else                       # the warning above already carries these numbers
                f'Ha minden szavazásnál a többségre tippelnél, a leadott szavazatok '
                f'<b>{hu_dec(100 * ip["null"], 1)}%-át</b> találnád el. Ezzel a sorrenddel '
                f'<b>{hu_dec(100 * ip["correct"], 1)}%-át</b> — ennyit tesz hozzá ez az egy vonal. '
                f'{second_line} ')
    warn = ("" if not weak else
            '<div class="hero-meta prose" data-axis="weak" style="margin-top:8px">'
            '<b>Ebben a ciklusban egy vonal kevés.</b> '
            f'A többségre tippelve a szavazatok {hu_dec(100 * ip["null"], 1)}%-át találnád el, ezzel a '
            f'sorrenddel {hu_dec(100 * ip["correct"], 1)}%-át — jóval kisebb a különbség, mint a többi '
            f'ciklusban, és egy második vonal még {hu_dec(second, 1)}%-ot tenne hozzá. Ami itt kijött, az nem '
            'is a kormány–ellenzék határ: a legerősebb szembenállás egyetlen frakció és az összes többi '
            'között húzódik.</div>')
    return f"""<section class="panel">{CORNERS}
  <h2><span data-kz-text>Egy tengely</span><span class="tag">{hu_num(ip["members"])} képviselő · {hu_num(ip["votes"])} megosztott szavazás</span></h2>
  <p class="lede">Amit itt látsz: minden frakció kapott egy helyet egy vonalon — akik együtt szavaznak,
  egymás mellé kerülnek. {found}</p>
  {warn}
  <figure class="chartbox" tabindex="0" style="margin-top:12px"><svg viewBox="0 0 {W} {H}" role="img"
    aria-label="A frakciók helye a becsült tengelyen, {inp["cycle"]}. ciklus">{"".join(bars)}</svg>
    <figcaption class="hero-meta" data-axis="scale">A pont a frakció átlagos helye, a mellette lévő csík azt mutatja, mennyire
    szórtak szét a tagjai: a rövid csík egységes frakció, a hosszú megosztott. A számok önmagukban nem
    jelentenek semmit, csak a távolságok — és <b>csak ezen az egy rajzon belül</b>, mert minden ciklus vonala
    a saját szavazásaiból készül.</figcaption>
  </figure>
  <div class="hero-meta prose" style="margin-top:8px">{fit_line}<a href="{"../" * (1 + inp["base_depth"])}modszer/index.html#tengely">A módszer és a korlátai</a>.</div>
</section>
"""


def build_cohesion_page(inp: dict, co: dict) -> str:
    """kohezio/index.html — per faction Rice and AI over the cycle, the faction × faction agreement matrix, and per
    faction the least-agreeing MP pairs; formulas named on the page; CSVs beside it."""
    pf = co["per_faction"]
    facs = sorted(pf, key=lambda f: -pf[f]["cast"])
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    rows = "".join(
        f'<tr><td><span class="pos"><i class="d" style="--c:{colour.get(f, "#8a8a8a")}"></i>{esc(f)}</span></td>'
        f'<td class="num mono">{hu_num(v["votes"])}</td><td class="num mono">{hu_num(v["cast"])}</td><td class="num mono">{_f2(v["ai"])}</td><td class="num mono">{_f2(v["rice"])}</td>'
        f'<td class="num mono">{hu_num(v["unanimous_votes"])}<span class="sub">{_pct(v["unanimous_votes"] / v["votes"] if v["votes"] else None)}</span></td>'
        f'<td class="num mono">{hu_num(v["votes_with_dissent"])}</td><td class="num mono">{hu_num(v["dissenting_votes"])}</td></tr>'
        for f, v in ((f, co["per_faction"][f]) for f in facs))
    # matrix
    head = "".join(f'<th scope="col" class="num">{esc(b)}</th>' for b in facs)
    mrows = []
    for a in facs:
        cells = []
        for b in facs:
            if a == b:
                cells.append('<td class="num mono" style="color:var(--dim3)">·</td>')
            else:
                x = (co["faction_pairs"].get(a, {}).get(b) or co["faction_pairs"].get(b, {}).get(a))
                sh = x["share"] if x else None
                bg = f'background:rgba(255,255,255,{0.03 + 0.25 * sh:.2f})' if sh is not None else ""
                cells.append(f'<td class="num mono" style="{bg}" title="{x["same"] if x else 0} / {x["votes"] if x else 0} szavazás">{_pct(sh)}</td>')
        mrows.append(f'<tr><th scope="row">{esc(a)}</th>{"".join(cells)}</tr>')
    # least agreeing pairs per faction (top 8), plus most against
    pair_blocks = []
    names = {a: m["name"] for a, m in inp["mps"].items()}
    for f in facs:
        pairs = sorted(co["mp_pairs"].get(f) or [], key=lambda r: r["share"])[:8]
        if not pairs:
            continue
        prs = "".join(f'<tr><td><a href="../kepviselo/{esc(r["a"])}.html">{esc(names.get(r["a"], r["a"]))}</a> – <a href="../kepviselo/{esc(r["b"])}.html">{esc(names.get(r["b"], r["b"]))}</a></td>'
                      f'<td class="num mono">{r["same"]} / {r["shared"]}</td><td class="num mono">{_pct(r["share"])}</td></tr>' for r in pairs)
        pair_blocks.append(f'<h3 class="mono" style="font-size:11px;letter-spacing:.2em;color:var(--dim2);margin:12px 0 4px">{esc(f)} — a legkevésbé egyező párok</h3>'
                           f'<div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Pár</th><th scope="col" class="num">Egyező / közös</th><th scope="col" class="num">Egyezés</th></tr></thead><tbody>{prs}</tbody></table></div>')
    return page_head(f'Kohézió · {inp["cycle"]}. ciklus · karzat', f'Frakciók összetartása a {inp["cycle"]}. ciklusban: Rice-index, egyetértési index, frakciók közti egyezés, képviselőpárok.', 1 + inp["base_depth"]) + \
        topbar(inp, [("kohézió", None)], 1) + f"""
<div class="hero-h"><h1>Kohézió</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · frakciók összetartása a név szerinti szavazásokon</small></div>
<p class="lede">Ez az oldal azt méri, mennyire szavazott egyben egy-egy frakció. Két szokásos mérőszámot használ, mindkettő csak számolás. A Rice-index csak az igeneket és a nemeket nézi: a kettő különbsége, osztva a kettő összegével — ez az igen–nem egyöntetűség. Az egyetértési index mindhárom leadott opciót nézi, a tartózkodást is: a legnagyobb tábor, mínusz a maradék fele, osztva az összes leadott szavazattal. Ezt a szakirodalom Hix–Noury–Roland-indexnek hívja. Mindkettő 1,00, ha mindenki, aki szavazott, ugyanúgy szavazott. Minél megosztottabb a frakció, annál kisebb a szám.</p>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Frakciónként</span><span class="tag">leadott szavazatokkal súlyozott átlagok · <a href="frakciok.csv">CSV</a> · szavazásonként: <a href="szavazasonkent.csv">CSV</a> · különvélemények csatornaként: <a href="../feed/index.html">értesítések</a></span></h2>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Frakció</th><th scope="col" class="num">Szavazás</th><th scope="col" class="num">Leadott</th><th scope="col" class="num">Egyetértési index</th><th scope="col" class="num">Rice</th><th scope="col" class="num">Egyhangú</th><th scope="col" class="num">Nem egyhangú</th><th scope="col" class="num">Kisebbségi szavazatok</th></tr></thead><tbody>{rows}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">„Kisebbségi szavazat”: egy képviselő mást nyom, mint a frakciója többsége — a többség igennel szavaz, ő nemmel. Egy kivétel van: döntetlennél nincs többség, így kisebbségi szavazat sincs. A képviselőoldalak ugyanezt „frakció ellen” néven számolják; az ott kiírt számok összege adja ki ezt az oszlopot. „Egyhangú”: olyan szavazás, ahol kisebbségi szavazat nem esett. A jelenlét-megállapítás — amikor a Ház csak azt rögzíti, ki van jelen a teremben — ezekbe a számokba nem számít bele.{" A „független” sor nem frakció — egymástól független képviselők összesítése, a száma nem összetartás." if "független" in pf else ""}</div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Frakciók egymással</span><span class="tag">a többségi álláspontok egyezése · <a href="frakcio_parok.csv">CSV</a></span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col"><span class="vh">Frakció</span></th>{head}</tr></thead><tbody>{"".join(mrows)}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Minden cella egy arány: hány szavazáson szavazta a két frakció többsége ugyanazt, osztva azzal, hány szavazáson volt mindkét frakciónak többsége. Ahol az egyik frakció nem szavazott, vagy döntetlenre oszlott, az a szavazás nem számít.</div>
</section>
{axis_section(inp)}
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Képviselőpárok</span><span class="tag">frakción belül · legalább 20 közös szavazás · <a href="kepviselo_parok.csv">CSV</a></span></h2>
  {"".join(pair_blocks)}
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}kohezio/index.html', f'Kohézió — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-kohezio')}
""" + page_tail(inp, 1)


def normalise_echo_words(paragraphs: list[str]) -> list[str]:
    """The same normalisation scripts/derive_echo.py compares with — imported by the test that re-checks a claimed
    repetition against the transcript, so the two cannot drift into agreeing by accident."""
    from scripts.derive_echo import normalise
    return normalise(paragraphs)


VERDICT_ORDER = ("egyezik", "a váltás napján még a régi", "tovább tartja a régit",
                 "más frakciót nevez meg", "nincs név szerinti lista")


def build_switch_page(inp: dict) -> str:
    """frakciovaltas/index.html — every change of faction inside a mandate, and whether the two records agree.

    The House keeps the same fact twice and never reconciles the two: the member's own record carries dated
    faction rows, and every roll-call name list labels them independently at every vote. Where both exist the
    claim is checkable, which is the whole reason to publish it — and where they differ the difference is printed
    with the name on it rather than smoothed away, because a reconciliation nobody can audit is worth nothing."""
    sw = inp.get("switches") or {}
    items = sw.get("items") or []
    if not items:
        return ""
    facs = {f["id"]: f["colour"] for c in available_cycles() for f in factions(c)}
    v = sw.get("verdicts") or {}
    rows = []
    for it in items:
        dot = lambda x: f'<i class="d" style="--c:{facs.get(x, "#8a8a8a")}"></i>{esc(x)}'
        lag = f'<span class="sub">{hu_num(it["lag_days"])} nap</span>' if it.get("lag_days") else ""
        listed = ", ".join(it.get("listed_after") or []) or "—"
        rows.append(
            f'<tr data-p="{esc(it["verdict"])}" data-f="{esc(it["ciklus"] or "")}" data-num="{esc((it["on"] or "").replace("-", ""))}">'
            f'<td class="ts mono">{esc(hu_date(it["on"]) if it.get("on") else "—")}</td>'
            f'<td><a href="../szemely/{esc(it["azon"])}.html">{esc(it["name"] or "—")}</a><span class="sub">{esc(it["ciklus"] or "")}</span></td>'
            f'<td>{dot(it["from"])} → {dot(it["to"])}</td>'
            f'<td>{esc(it["verdict"])}{lag}</td>'
            f'<td class="mono">{esc(listed)}</td></tr>')
    tally = " · ".join(f'{hu_num(v[k])} {k}' for k in VERDICT_ORDER if v.get(k))
    return page_head("Frakcióváltás · karzat",
                     f'Minden mandátum közbeni frakcióváltás {hu_num(1990)} óta — {hu_num(sw["switches"])} eset —, '
                     f'és hogy a képviselő adatlapja meg a név szerinti listák ugyanazt mondják-e róla.', 1) + \
        topbar(inp, [("frakcióváltás", None)], 1) + f"""
<div class="hero-h"><h1>Frakcióváltás</h1><small class="label" data-kz-text>{hu_num(sw["switches"])} váltás · {hu_num(sw["people"])} ember · 1990 óta</small></div>
<p class="lede">Amikor egy képviselő a mandátuma alatt frakciót vált, ezt két nyilvántartás is rögzíti — az
adatlapja dátumozott frakciósorai, és a név szerinti szavazások listái, amelyek minden szavazásnál külön
megcímkézik. A kettőt senki nem veti össze. Ez az oldal összeveti.</p>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mit jelentenek a számok</span></h2>
  <div class="prose hero-meta">
    <p><b>{hu_num(sw["switches"])} váltás</b> {hu_num(sw["people"])} embernél, {hu_num(sw["person_cycles"])} mandátumban. A három szám három
    különböző kérdésre válaszol, és könnyű összekeverni őket: aki egy cikluson belül kétszer vált, az egy ember,
    egy mandátum, két váltás.</p>
    <p><b>Váltásnak az számít, ha egy mandátumon belül változik a frakció.</b> Aki nyolc választás után nyolcadszor
    ül be ugyanabba a frakcióba, annak hét ciklushatára van és nulla váltása — a határokat is beszámítva
    {hu_num(985)} jönne ki {hu_num(sw["switches"])} helyett.</p>
    <p><b>{hu_num(sw["testable"])} váltás ellenőrizhető</b> a név szerinti listákon: ennyinél van szavazás a váltás előtt is és után is.
    A többinél a lista vagy nem létezik (1998 előtt), vagy nem esett szavazás a két időpont közé.</p>
  </div>
</section>

<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Egyetért-e a két nyilvántartás</span><span class="tag">{esc(tally)}</span></h2>
  <div class="prose hero-meta" style="margin-bottom:10px">
    <p><b>„Egyezik”</b> — a váltás utáni első szavazástól a lista már az új frakciót írja.
    <b>„A váltás napján még a régi”</b> — aznap még a régit, utána az újat; a változás a nap közben lépett életbe.
    <b>„Tovább tartja a régit”</b> — a lista a régi frakciót írja még hónapokkal a rekord dátuma után is.
    <b>„Más frakciót nevez meg”</b> — a lista olyat ír, amit a rekord egyik sora sem említ.</p>
    <p>Az utolsó két csoport nem hiba az oldalon: a két forrás mond mást. Név szerint ki vannak írva.</p>
  </div>
  <div class="filters" role="group" aria-label="Szűrés az ítélet szerint">
    <button type="button" data-posf="all" class="on">mind</button>
    {"".join(f'<button type="button" data-posf="{esc(k)}">{esc(k)} {hu_num(v[k])}</button>' for k in VERDICT_ORDER if v.get(k))}
    <input type="search" data-filter-table="sw" placeholder="név vagy frakció" aria-label="Szűrés" style="min-width:150px"><span class="n" id="swn" aria-live="polite"></span>
  </div>
  <div class="tablewrap" tabindex="0"><table id="sw" data-page-size="30" data-counter="swn"><thead><tr>
    <th scope="col" class="sortable" data-key="num">Mikor</th><th scope="col">Ki</th>
    <th scope="col">Miből mibe</th><th scope="col">A két forrás</th><th scope="col">A lista szerint utána</th>
  </tr></thead><tbody>{"".join(rows)}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A dátum és a két frakció a képviselő adatlapjáról való; az
  utolsó oszlop az, amit a név szerinti listák írtak róla a váltás után, a következő váltásáig. A módszer és a
  három hibás mérés, ami idáig vezetett: <a href="../modszer/index.html#frakciovaltas">módszer</a>.</div>
</section>
{cite_html(inp, 'frakciovaltas/index.html', 'Frakcióváltás 1990 óta', 'frakciovaltas')}
""" + page_tail(inp, 1)


TABLE_NOTE = {
    "szavazasok": "egy szavazás",
    "szavazatok": "egy képviselő egy szavazata",
    "kepviselok": "egy képviselő egy ciklusban",
    "szavazas_iromany": "egy szavazás egy irománya",
    "felszolalasok": "egy felszólalás az ülésteremben",
    "iromanyok": "egy benyújtott iromány",
    "frakciovaltasok": "egy frakcióváltás",
    "bizottsagi_tagsag": "egy bizottsági tisztség",
}

SQL_EXAMPLES = [
    ("Frakciónként hány szavazatot adtak le 1990 óta",
     "SELECT frakcio, count(*) AS szavazat\nFROM szavazatok\nWHERE frakcio IS NOT NULL\nGROUP BY 1 ORDER BY 2 DESC\nLIMIT 20;"),
    ("A hétféle szavazat megoszlása — a Ház ennyit különböztet meg",
     "SELECT szavazat, count(*) AS db,\n       round(100.0*count(*)/sum(count(*)) OVER (), 2) AS szazalek\nFROM szavazatok GROUP BY 1 ORDER BY 2 DESC;"),
    ("Ki szavazott a legtöbbször a frakciója többsége ellen a 43. ciklusban",
     "WITH tobbseg AS (\n  SELECT szavazas_id, frakcio, szavazat,\n         row_number() OVER (PARTITION BY szavazas_id, frakcio ORDER BY count(*) DESC) AS r\n  FROM szavazatok WHERE ciklus = 43 AND szavazat IN ('igen','nem','tartozkodott')\n  GROUP BY 1,2,3)\nSELECT k.nev, k.frakcio, count(*) AS ellene\nFROM szavazatok v\nJOIN tobbseg t ON t.szavazas_id = v.szavazas_id AND t.frakcio = v.frakcio AND t.r = 1\nJOIN kepviselok k ON k.kepviselo_id = v.kepviselo_id AND k.ciklus = v.ciklus\nWHERE v.ciklus = 43 AND v.szavazat IN ('igen','nem','tartozkodott')\n  AND v.szavazat <> t.szavazat\nGROUP BY 1,2 ORDER BY 3 DESC LIMIT 15;"),
    ("A legszorosabb döntések: hány szavazaton múltak",
     "SELECT datum, targy, igen, nem, szukseges, igen - szukseges AS kulonbseg\nFROM szavazasok\nWHERE szukseges IS NOT NULL AND igen IS NOT NULL\nORDER BY abs(igen - szukseges) ASC\nLIMIT 20;"),
    ("Ki beszélt a legtöbbet a 43. ciklusban — órában",
     "SELECT nev, frakcio,\n       round(sum(hossz_mp)/3600.0, 1) AS ora,\n       count(*) AS felszolalas\nFROM felszolalasok\nWHERE ciklus = 43 AND NOT technikai AND hossz_mp IS NOT NULL\nGROUP BY 1,2 ORDER BY 3 DESC LIMIT 15;"),
    ("Beszéd és szavazat: ki szólalt fel sokat, és ki csak gombot nyomott",
     "WITH b AS (\n  SELECT kepviselo_id, count(*) AS felszolalas\n  FROM felszolalasok WHERE ciklus = 43 AND NOT technikai\n  GROUP BY 1),\nsz AS (\n  SELECT kepviselo_id, count(*) AS szavazat\n  FROM szavazatok WHERE ciklus = 43 AND szavazat IN ('igen','nem','tartozkodott')\n  GROUP BY 1)\nSELECT k.nev, k.frakcio, coalesce(b.felszolalas, 0) AS felszolalas, sz.szavazat\nFROM kepviselok k\nLEFT JOIN b ON b.kepviselo_id = k.kepviselo_id\nJOIN sz ON sz.kepviselo_id = k.kepviselo_id\nWHERE k.ciklus = 43\nORDER BY 3 DESC LIMIT 20;"),
    ("Melyik irományról szavazott a legtöbbször a Ház",
     "SELECT i.iromany, count(DISTINCT i.szavazas_id) AS szavazas, any_value(i.targy) AS targy\nFROM szavazas_iromany i\nWHERE i.iromany IS NOT NULL\nGROUP BY 1 ORDER BY 2 DESC LIMIT 15;"),
    ("Frakcióváltások: honnan hová, és hányan",
     "SELECT honnan, hova, count(*) AS db\nFROM frakciovaltasok\nGROUP BY 1,2 ORDER BY 3 DESC LIMIT 20;"),
    # Added December 2026: the questions people actually ask first. SQL is a wall to most readers, so the
    # buttons are the product and the text box is for whoever wants to change one word in them.
    ("Ki hagyta ki a legtöbb szavazást a 43. ciklusban",
     "SELECT k.nev, k.frakcio, count(*) AS nevsorban,\n       count(*) FILTER (WHERE s.szavazat NOT IN ('igen','nem','tartozkodott')) AS nem_szavazott,\n       round(100.0 * count(*) FILTER (WHERE s.szavazat NOT IN ('igen','nem','tartozkodott')) / count(*), 1) AS szazalek\nFROM szavazatok s JOIN kepviselok k ON k.ciklus = s.ciklus AND k.kepviselo_id = s.kepviselo_id\nWHERE s.ciklus = 43\nGROUP BY 1,2 HAVING count(*) >= 50\nORDER BY szazalek DESC LIMIT 25;"),
    ("Mi ment át ellenszavazat nélkül a 43. ciklusban",
     "SELECT datum, iromany, targy, igen, tartozkodott\nFROM szavazasok\nWHERE ciklus = 43 AND fajta = 'dontes' AND nem = 0 AND igen > 0\nORDER BY datum DESC LIMIT 100;"),
    ("Hány szavazás volt évente",
     "SELECT substr(CAST(datum AS VARCHAR), 1, 4) AS ev, count(*) AS szavazas\nFROM szavazasok GROUP BY 1 ORDER BY 1;"),
    ("Hogyan szavazott egy képviselő egy témában — írd át a nevet és a szót",
     "SELECT s.datum, z.iromany, z.targy, s.szavazat\nFROM szavazatok s\nJOIN kepviselok k ON k.ciklus = s.ciklus AND k.kepviselo_id = s.kepviselo_id\nJOIN szavazasok z ON z.ciklus = s.ciklus AND z.szavazas_id = s.szavazas_id\nWHERE s.ciklus = 43 AND k.nev ILIKE '%Toroczkai%' AND z.targy ILIKE '%költségvetés%'\nORDER BY s.datum DESC LIMIT 200;"),
    ("Ki nyújtotta be a legtöbb törvényjavaslatot a 43. ciklusban",
     "SELECT benyujto, count(*) AS javaslat\nFROM iromanyok\nWHERE ciklus = 43 AND iromany LIKE 'T/%' AND benyujto IS NOT NULL\nGROUP BY 1 ORDER BY 2 DESC LIMIT 25;"),
    ("Frakcióváltások évente 1990 óta",
     "SELECT substr(CAST(valtas_napja AS VARCHAR), 1, 4) AS ev, count(*) AS valtas\nFROM frakciovaltasok WHERE valtas_napja IS NOT NULL\nGROUP BY 1 ORDER BY 1;"),
]



def coverage(v: dict) -> str:
    """Which cycles a table actually holds.

    Three of the eight do not reach 1990 — the bills are the current cycle only, the committee
    seats are today's — and a listing that gave sizes but no span let all eight read as though they
    covered the whole corpus. The reader should not have to run a GROUP BY to find the edge."""
    c = v.get("cycles")
    if not c:
        return "jelenlegi állapot"
    return f"{c[0]}. ciklus" if c[0] == c[1] else f"{c[0]}–{c[1]}. ciklus"


def file_size(n: int) -> str:
    """A 33 kB file is not "0,0 MB". Three of the eight tables printed a size nothing has."""
    return f"{hu_dec(n / 1e6, 1)} MB" if n >= 100_000 else f"{hu_num(round(n / 1000))} kB"


def chart_colours(inp: dict) -> dict:
    """Every faction the corpus names, with the colour the rest of the site gives it.

    `facs_all` is built across all ten cycles by the caller; a faction that appears only in an old one still
    needs a colour here, because the Riport queries all of them at once."""
    out = dict(inp.get("facs_all") or {})
    for c in inp.get("cycles") or []:
        for f in factions(c):
            out.setdefault(f["id"], f["colour"])
    return out


def runtime_wire_bytes() -> int:
    """What a first visit really pulls down for the query engine, compressed the way the deploy serves it.

    The page used to promise "~6 MB" from a number somebody had measured once. It was the gzipped size of the
    engine, and the engine was not being served gzipped — CloudFront refuses to compress an object over 10 MB,
    so 35.7 MB crossed the wire while the 2.8 MB extension beside it got brotli. Both halves are fixed: the
    deploy pre-compresses it, and the sentence counts rather than remembers."""
    import gzip as _gz
    d = SITE_DIR / "assets" / "duckdb"
    total = 0
    for name in ("duckdb.mjs", "apache-arrow.mjs", "tslib.mjs", "flatbuffers.mjs", "duckdb-eh.worker.js",
                 "duckdb-eh.wasm", "ext/v1.1.1/wasm_eh/parquet.duckdb_extension.wasm"):
        f = d / name
        if f.exists():
            total += len(_gz.compress(f.read_bytes(), 9))     # every one of them is compressed in transit
    return total


def build_moved_page(inp: dict, href: str, name: str) -> str:
    """A page that used to be somewhere else, saying so and pointing at where it went.

    A static site cannot answer 301, and a bare 404 tells a reader with an old link nothing about whether the
    thing still exists. This says both: the address changed, the page did not."""
    return page_head(f"{name} · karzat", f"Ez az oldal átköltözött: {name}.", 1) + \
        topbar(inp, [(name.lower(), None)], 1) + f"""
<div class="hero-h"><h1>Átköltözött</h1></div>
<p class="lede">Ez az oldal új címre került: <a href="{esc(href)}">{esc(name)}</a>. A tartalom megvan, csak
máshol — és többet tud, mint amikor itt volt.</p>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Hova tovább</span></h2>
  <div class="hero-meta prose"><a href="{esc(href)}">{esc(name)}</a> — a teljes név szerinti szavazási rekord
  SQL-lel kérdezve a saját böngésződben. Ha könyvjelződ volt ide, érdemes frissíteni.</div>
</section>
<meta http-equiv="refresh" content="5; url={esc(href)}">
""" + page_tail(inp, 1)


def build_report_page(inp: dict) -> str:
    """riport/index.html — the corpus queried in the reader's own browser, with no server anywhere.

    The database is WebAssembly and the Parquet tables are ordinary static objects, so a question that would
    normally need an API and a backend is answered by the reader's laptop against files on a CDN. That is not a
    trick: it is what a seven-megabyte corpus makes possible, and the reason the export was worth building first.

    Two honesties the page owes. The runtime is a download before anybody can ask anything, and the page says how
    big before they wait for it. That figure is measured here rather than typed: it said "~6 MB" while the file
    went out uncompressed at 35.7, because 6 MB was its gzipped size and CloudFront declines to compress anything
    over ten. The deploy sends it pre-gzipped now, and this counts the bytes that will actually cross the wire.
    And it is served from our own origin rather than a public CDN, because a site that sets no cookie and calls no
    third party should not start doing so on one page."""
    pq = {n: v for n, v in ((inp.get("parquet") or {}).get("tables") or {}).items()
          if (SITE_DIR / "adatok" / f"{n}.parquet").exists()}   # the manifest is committed; the files are not
    have = (SITE_DIR / "assets" / "duckdb" / "duckdb-eh.wasm").exists()   # SITE is the index file, not the tree
    runtime_mb = (f"~{hu_dec(runtime_wire_bytes() / 1e6, 1)} MB" if have
                  else "nincs telepítve")     # a clone without it used to quote a size for a file it lacks
    ex = "".join(
        f'<button type="button" class="ex" data-q="{esc(q)}">{esc(t)}</button>' for t, q in SQL_EXAMPLES)
    rows = "".join(
        f'<tr><td class="mono">{esc(n)}</td><td class="sub">{esc(TABLE_NOTE.get(n, ""))}</td>'
        f'<td class="sub mono">{esc(coverage(v))}</td>'
        f'<td class="num mono">{hu_num(v["rows"])}</td>'
        f'<td class="num mono">{file_size(v["bytes"])}</td>'
        f'<td class="mono sub">{esc(", ".join(v["columns"]))}</td></tr>'
        for n, v in pq.items())
    warn = "" if have else (
        '<div class="hero-meta prose"><b>A lekérdező nincs telepítve ebben a példányban.</b> '
        'A futtatókörnyezet nincs a repóban (35 MB); egy klón a <span class="mono">python3 -m scripts.fetch_duckdb</span> '
        'paranccsal tölti le. A Parquet-fájlok addig is letölthetők, és bármelyik DuckDB-vel lekérdezhetők.</div>')
    return page_head("Riport · karzat",
                     "A teljes név szerinti szavazási rekord 1990 óta, SQL-lel kérdezve a saját "
                     "böngésződben — kiszolgáló nélkül, a lekérdezés nem hagyja el a gépedet.", 1) + \
        topbar(inp, [("riport", None)], 1) + f"""
<div class="hero-h"><h1>Riport</h1><small class="label" data-kz-text>{hu_num(sum(v["rows"] for v in pq.values()))} sor · a lekérdezés a te gépeden fut</small></div>
<p class="lede">A teljes név szerinti szavazási rekord 1990 óta — a szavazások, a leadott szavazatok, a
képviselők, a felszólalások és ami hozzájuk tartozik — {hu_num(len(pq))} fájlban van, összesen
{hu_dec(sum(v["bytes"] for v in pq.values()) / 1e6, 1)} MB. Az oldal betölti őket egy adatbázisba, ami a te
böngésződben fut, és onnantól SQL-lel kérdezhető. Kiszolgáló nincs mögötte: a lekérdezés a saját gépeden fut le,
és nem megy el sehová.</p>
{warn}
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Kérdezz</span><span class="tag" id="sqlstate">a futtatókörnyezet betöltése {runtime_mb}, első használatkor</span></h2>
  <div class="filters" role="group" aria-label="Példák">{ex}</div>
  <label class="lbl" for="q">Lekérdezés</label>
  <textarea id="q" rows="8" spellcheck="false" data-tables="{esc(",".join(pq))}" data-factions="{esc(json.dumps(chart_colours(inp), ensure_ascii=False, separators=(",", ":")))}" style="width:100%;background:rgba(0,0,0,.45);color:var(--text);border:1px solid var(--border);font-family:var(--mono);font-size:13px;padding:10px">{esc(SQL_EXAMPLES[0][1])}</textarea>
  <div style="margin-top:8px"><button type="button" id="run">futtatás</button> <button type="button" id="stop" hidden>megszakítás</button> <button type="button" id="dllink" title="a lekérdezést a cím hordozza — a link ugyanide, ugyanezzel a kérdéssel nyílik">link a lekérdezéshez</button> <span class="sub" id="took"></span></div>
  <div class="tablewrap" tabindex="0" style="margin-top:12px"><table id="out"><thead></thead><tbody></tbody></table></div>
  <div id="chartwrap" hidden style="margin-top:14px">
    <div class="filters" role="group" aria-label="Ábra">
      <button type="button" data-chart="oszlop" class="on">oszlop</button>
      <button type="button" data-chart="vonal">vonal</button>
      <button type="button" data-chart="pont">pont</button>
      <button type="button" data-chart="nincs">csak tábla</button>
      <span class="sep"></span>
      <button type="button" id="dlsvg">SVG</button>
      <button type="button" id="dlpng">PNG</button>
      <button type="button" id="dlprint">nyomtatás / PDF</button>
    </div>
    <figure id="fig" class="chartbox" tabindex="0"></figure>
  </div>
  <div class="hero-meta prose" style="margin-top:8px">{len(pq)} tábla áll rendelkezésre; a lista alább, a
  <i>táblák</i> szakaszban. A leggyakrabban használt három: <span class="mono">szavazasok</span> (egy sor egy
  szavazás), <span class="mono">szavazatok</span> (egy sor egy leadott szavazat) és
  <span class="mono">kepviselok</span> (egy sor egy képviselő egy ciklusban). A
  <span class="mono">szavazat</span> oszlop mind a hét értéket megtartja, amit a Ház megkülönböztet; ezek
  igen–nem–tartózkodásra egyszerűsítése a leggyakoribb félreolvasás ezen az adaton.</div>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>A táblák</span></h2>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th>Fájl</th><th>Egy sor</th><th>Meddig ér</th><th class="num">Sor</th><th class="num">Méret</th><th>Oszlopok</th></tr></thead><tbody>{rows}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Ugyanez a {hu_num(len(pq))} fájl böngésző nélkül, a saját gépeden is használható:
  <span class="mono">duckdb -c "SELECT * FROM 'https://ogykarzat.hu/adatok/szavazatok.parquet' LIMIT 5"</span>.
  Az adatbázist maga a böngésződ futtatja, és ugyanarról a kiszolgálóról tölti le, ahonnan ez a lap jött —
  nem egy idegen CDN-ről. Ez az oldal nem hív harmadik felet.</div>
</section>
<noscript><div class="hero-meta prose" style="margin-top:14px">Ez a lap egy adatbázist futtat a
böngésződben, tehát JavaScript nélkül nem működik — a mező és a gombok itt vannak, de nem csinálnak semmit.
A teljes rekord így is letölthető: a <a href="../adatok/szavazatok.parquet">szavazatok</a>, a
<a href="../adatok/szavazasok.parquet">szavazások</a> és a <a href="../adatok/kepviselok.parquet">képviselők</a>
táblája Parquetben, és minden ciklus <span class="mono">adatok/</span> lapján CSV-ben is. Hogy mi van bennük:
<a href="../modszer/index.html">a módszer</a>.</div></noscript>
{cite_html(inp, 'riport/index.html', 'Riport a korpusz fölött', 'riport')}
""" + page_tail(inp, 1)


def build_echo_page(inp: dict) -> str:
    """visszhang/index.html — the passages that appear word for word in more than one member's speech.

    The framing is the feature. A matcher cannot tell a committee template from a quotation from a talking point,
    and the page must not pretend otherwise, so it sorts nothing into those boxes: it prints what is measurable —
    who said it first, who repeated it, how many days later, whether they share a faction — and lets the reader
    see which of the three they are looking at. Nothing here says the word for what it might mean."""
    e = inp.get("echo") or {}
    items = e.get("items") or []
    if not items:
        return ""
    facs = {f["id"]: f["colour"] for f in inp["facs"]}
    rows = []
    for i, f in enumerate(items):
        who = []
        for sp in f["speeches"]:
            fac = sp.get("faction") or ""
            dot = f'<i class="d" style="--c:{facs.get(fac, "#8a8a8a")}"></i>' if fac else ""
            who.append(f'<a href="../felszolalas/{esc(sp["id"])}.html">{dot}{esc(sp["speaker"] or "—")}</a>'
                       f'<span class="sub">{esc(fac)} · {esc(hu_date(sp["date"]) if sp["date"] else "")}</span>')
        lag = ("egy ülésnapon" if f["same_day"] else
               f'{hu_num(f["lag_days"])} nap' if f.get("lag_days") is not None else "")
        scope = "egy frakción belül" if f.get("one_faction") else ("több frakció" if len(f.get("factions") or []) > 1 else "")
        scope_html = f'<span class="sub">{esc(scope)}</span>' if scope else ""
        rows.append(
            f'<tr data-p="{"egy" if f.get("one_faction") else ("tobb" if len(f.get("factions") or []) > 1 else "")}"'
            f' data-f="{"aznap" if f["same_day"] else "kesobb"}" data-num="{f["words"]}" data-nv="{f["speakers"]}">'
            f'<td class="num mono">{hu_num(f["words"])}</td>'
            f'<td class="prose">„{esc(cut(f["passage"], 340))}”</td>'
            f'<td>{"".join(f"<div>{w}</div>" for w in who)}</td>'
            f'<td class="mono">{esc(lag)}{scope_html}</td></tr>')
    n_same = e.get("same_day", 0)
    n_later = e.get("later_day", 0)
    n_one = e.get("one_faction_later_day", 0)
    n_across = e.get("across_factions", 0)
    return page_head(f'Visszhang · {inp["cycle"]}. ciklus · karzat',
                     f'A {inp["cycle"]}. ciklus jegyzőkönyvében szó szerint megismételt, legalább {hu_num(inp.get("echo", {}).get("words", 30))} szavas szövegrészek: ki mondta előbb, ki ismételte, mennyivel később.',
                     1 + inp["base_depth"]) + \
        topbar(inp, [("visszhang", None)], 1) + f"""
<div class="hero-h"><h1>Visszhang</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {hu_num(len(items))} szövegrész, amely két vagy több képviselő szájából hangzott el szó szerint</small></div>
{transcript_note(inp)}
<p class="lede">A ciklus jegyzőkönyvéből minden olyan, legalább {hu_num(ECHO_WORDS)} szavas rész, amely szó szerint
megismétlődik egy másik képviselő felszólalásában. A hossz nem véletlen: tíz szónál a lista tele volt
udvariassági fordulattal, harmincnál már nem az.</p>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mit jelent, ha ketten ugyanazt mondják</span></h2>
  <div class="prose hero-meta">
    <p>Háromfélét, és a keresés nem tudja megkülönböztetni őket — ezért ez az oldal nem is dönti el.</p>
    <p><b>Sablon.</b> A bizottsági előadók ugyanazt a jelentést olvassák fel, mert a szöveg a bizottságé, nem az
    övék. Ez váltás egy feladaton, nem összehangolás.</p>
    <p><b>Idézés.</b> A leggyakoribb ok: az egyik képviselő felolvassa a másikat, rendszerint azért, hogy vitatkozzon
    vele. Ez egyikükről sem állítás.</p>
    <p><b>Átvett mondat.</b> Ugyanaz a szövegrész napokkal később, másik felszólalásban, másik szájból.</p>
    <p>Amit az oldal ehelyett közöl: hány szó, kik mondták, milyen frakcióban, melyik napon, és mennyi idő telt el
    köztük. A minősítés az olvasóé.</p>
  </div>
</section>

<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>A szövegrészek</span><span class="tag">{hu_num(n_same)} egy ülésnapon · {hu_num(n_later)} később · {hu_num(n_one)} egy frakción belül és később · {hu_num(n_across)} frakciók között</span></h2>
  <div class="filters" role="group" aria-label="Szűrés">
    <button type="button" data-posf="all" class="on">mind</button>
    <button type="button" data-posf="egy">egy frakción belül</button>
    <button type="button" data-posf="tobb">több frakció</button>
    <span class="sep"></span>
    <button type="button" data-fac="all" class="on">bármikor</button>
    <button type="button" data-fac="aznap">egy ülésnapon</button>
    <button type="button" data-fac="kesobb">később</button>
    <input type="search" data-filter-table="echo" placeholder="szó a szövegrészben" aria-label="Szűrés a szövegrészre" style="min-width:160px"><span class="n" id="en" aria-live="polite"></span>
  </div>
  <div class="tablewrap" tabindex="0"><table id="echo" data-page-size="25" data-counter="en"><thead><tr>
    <th scope="col" class="sortable num" data-key="num">Szó</th><th scope="col">A szövegrész</th>
    <th scope="col">Kik mondták</th><th scope="col" class="sortable" data-key="nv">Eltelt idő</th>
  </tr></thead><tbody>{"".join(rows)}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A szövegrész a jegyzőkönyv szava, kisbetűsítve és
  központozás nélkül — így hasonlítja össze a keresés. A jegyzőkönyvvezető zárójeles közbevetései
  („<span class="mono">Taps a kormánypártok soraiban.</span>”) nem számítanak bele: azok nem hangzottak el.
  Ugyanaz a képviselő önmagát ismételve nem visszhang. A módszer leírása:
  <a href="{"../" * (1 + inp["base_depth"])}modszer/index.html#visszhang">módszer</a>.</div>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}visszhang/index.html', f'Visszhang — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-visszhang')}
""" + page_tail(inp, 1)


def build_close_page(inp: dict, cl: dict) -> str:
    """szoros/index.html — the closest decisions, qualified thresholds that sank a yes-majority, and (a labelled
    counterfactual) outcomes that would flip if every non-caster had voted with their faction's plurality."""
    def row(r, extra=""):
        m = ("+" if r["margin"] >= 0 else "") + str(r["margin"])
        subj = f'{esc(r["iromany"] or "")} {esc(cut(r["title"] or "", 90))}'
        badge = '<span class="badge ok">Elfogadva</span>' if r["passed"] else '<span class="badge no">Elutasítva</span>'
        return (f'<tr><td class="ts mono"><a href="../szavazas/{esc(r["slug"])}.html">{esc(r["date"])} {esc(r["time"] or "")}</a></td><td>{subj}</td>'
                f'<td class="mono">{esc(rule_short(r["rule"]))}<span class="sub">{r["needed"]} / {r["base"]}</span></td>'
                f'<td class="num mono">{r["igen"]} – {r["nem"]} – {r["tartozkodott"]}</td><td class="num mono">{m}</td><td>{badge}</td>{extra}</tr>')
    closest = "".join(row(r) for r in cl["closest"][:100])
    sunk = "".join(row(r) for r in cl["sunk_by_threshold"])
    flips = "".join(row(r, f'<td class="num mono">{r["hypo_igen"]}</td>') for r in cl["absence_decisive"])
    n = len(cl["decisions"])
    return page_head(f'Szoros szavazások · {inp["cycle"]}. ciklus · karzat', f'A {inp["cycle"]}. ciklus legszorosabb döntései, a minősített küszöbön elbukott igen-többségek, és a hiányzókon múló kimenetelek.', 1 + inp["base_depth"]) + \
        topbar(inp, [("szoros", None)], 1) + f"""
<div class="hero-h"><h1>Szoros szavazások</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {hu_num(n)} döntés a küszöbéhez mérve</small></div>
<p class="lede">Minden döntésnél az igenek és a szükséges többség különbsége (a „különbség” oszlop): mennyivel ment át, vagy mennyi hiányzott.</p>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>A legszorosabbak</span><span class="tag">a 100 legkisebb különbség · <a href="dontesek.csv">CSV, mind a {hu_num(n)}</a></span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="25"><thead><tr><th scope="col">Időpont</th><th scope="col">Tárgy</th><th scope="col">Szükséges</th><th scope="col" class="num">igen – nem – tart.</th><th scope="col" class="num">Különbség</th><th scope="col">Eredmény</th></tr></thead><tbody>{closest or '<tr><td colspan="6">—</td></tr>'}</tbody></table></div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Több igen, mint nem — mégis elutasítva</span><span class="tag">{len(cl["sunk_by_threshold"])} döntés</span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="25"><thead><tr><th scope="col">Időpont</th><th scope="col">Tárgy</th><th scope="col">Szükséges</th><th scope="col" class="num">igen – nem – tart.</th><th scope="col" class="num">Különbség</th><th scope="col">Eredmény</th></tr></thead><tbody>{sunk or '<tr><td colspan="6">Ebben a ciklusban nem volt ilyen.</td></tr>'}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Minősített többséget kívánó döntések, ahol az igenek meghaladták a nemeket, de a küszöböt nem érték el.</div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Ahol a hiányzók döntöttek</span><span class="tag">{len(cl["absence_decisive"])} döntés · feltevés, nem tény</span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="25"><thead><tr><th scope="col">Időpont</th><th scope="col">Tárgy</th><th scope="col">Szükséges</th><th scope="col" class="num">igen – nem – tart.</th><th scope="col" class="num">Különbség</th><th scope="col">Eredmény</th><th scope="col" class="num">Igen, ha mindenki szavaz</th></tr></thead><tbody>{flips or '<tr><td colspan="7">Ebben a ciklusban nem volt ilyen.</td></tr>'}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Számított feltevés: ha a névsorban szereplő, de szavazatot le nem adó képviselők mind a frakciójuk többségével szavaztak volna, más lett volna-e a kimenetel. Jelenléthez kötött küszöbnél a jelenlét is nő velük.</div>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}szoros/index.html', f'Szoros szavazások — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-szoros')}
""" + page_tail(inp, 1)


def _vote_day(v: dict) -> str | None:
    """The ISO day of a vote row from either source: the index carries `date`, the record carries `ts` as
    '2026.06.08.15:12:50'."""
    if v.get("date"):
        return v["date"]
    return v["ts"][:10].replace(".", "-") if v.get("ts") else None


def bill_path_html(inp: dict, rec: dict, votes: list | None = None) -> str:
    """The motion's own road: submitted, every vote the record dates, promulgated — on one axis, then the full event
    log underneath.

    The markers are the record's dated structure, not a reading of Hungarian procedure: <tulajdonsagok> gives the
    submission and the promulgation, <szavazasok> gives every vote with its outcome. The log below is printed whole,
    unfiltered, so nothing the record says is hidden behind my choice of what counts as a milestone."""
    start = rec.get("submitted_on")
    prom = (rec.get("promulgation") or {}).get("date")
    # The roll calls come from the cycle's own vote index when the caller has them, and only fall back to the
    # record's <szavazasok> list otherwise. The record's list is a strict subset — 150 rows in all, every one of
    # them present in the index, undercounting on 36 of the 129 motions that were voted, and empty on 15 that were
    # voted between two and eight times and then promulgated. The fallback keeps the two-argument callers working.
    vs = votes if votes is not None else (rec.get("votes") or [])
    dates = [d for d in [start, prom] if d] + [e["date"] for e in rec.get("events") or [] if e.get("date")] \
        + [_vote_day(v) for v in vs if _vote_day(v)]
    # Fewer than two dated days means there is no axis to draw, not that there is nothing to say: the log, the
    # committees and the heading stand on their own. The guard therefore wraps the chart only — it used to return
    # the empty string for the whole panel and take 675 events on 100 records with it.
    chart = len(set(dates)) >= 2
    if not dates:
        return ""
    lo, hi = min(dates), max(dates)
    d0, d1 = _date.fromisoformat(lo), _date.fromisoformat(hi)
    span = max((d1 - d0).days, 1)
    W, L, R, Y = 1000.0, 14.0, 14.0, 30.0
    def x(iso: str) -> float:
        return L + (_date.fromisoformat(iso) - d0).days / span * (W - L - R)
    marks = [f'<line x1="{L:.1f}" y1="{Y:.1f}" x2="{W - R:.1f}" y2="{Y:.1f}" class="ax"/>']
    for day in sorted({e["date"] for e in rec.get("events") or [] if e.get("date")}):   # a hair per day the log touches
        marks.append(f'<line x1="{x(day):.1f}" y1="{Y + 2:.1f}" x2="{x(day):.1f}" y2="{Y + 7:.1f}" class="ev"/>')
    if start:
        marks.append(f'<g class="bm"><circle cx="{x(start):.1f}" cy="{Y:.1f}" r="5" class="start"/>'
                     f'<title>Benyújtva · {esc(hu_date(start))}</title></g>')
    for v in vs:
        day = _vote_day(v)
        if not day:
            continue
        # a row from the cycle's index already knows its own slug; a row from the record has to have one derived
        slug = v.get("slug") or f'{day}T{v["ts"][11:].replace(":", "-")}'   # '2026.06.08.15:12:50' -> '2026-06-08T15-12-50'
        tip = f'{hu_date(day)} · {v.get("outcome") or ""} · {v.get("igen")}–{v.get("nem")}–{v.get("tartozkodott")} · {v.get("result") or v.get("result_raw") or ""}'
        marks.append(f'<a href="../szavazas/{esc(slug)}.html" class="bm v"><rect x="{x(day) - 1.5:.1f}" y="{Y - 11:.1f}" width="3" height="22"/>'
                     f'<rect x="{x(day) - 7:.1f}" y="{Y - 16:.1f}" width="14" height="32" class="hit"/><title>{esc(tip)}</title></a>')
    if prom:
        law = (rec.get("promulgation") or {}).get("law_ref") or (rec.get("promulgation") or {}).get("number") or ""
        marks.append(f'<g class="bm"><rect x="{x(prom) - 5:.1f}" y="{Y - 5:.1f}" width="10" height="10" class="prom"/>'
                     f'<title>Kihirdetve · {esc(hu_date(prom))}{" · " + esc(law) if law else ""}</title></g>')
    marks.append(f'<text x="{L:.1f}" y="{Y + 24:.1f}" class="dl">{esc(hu_date(lo))}</text>'
                 f'<text x="{W - R:.1f}" y="{Y + 24:.1f}" class="dl end">{esc(hu_date(hi))}</text>')

    # A reference gets the speech's own page where one is written, and the sitting day's anchor where it is not —
    # which is the same fallback speech_href() uses. It used to link every reference to a per-speech page whether
    # or not that page existed: the set was built from all 4,361 speech rows, pages are written for the 1,957
    # substantive ones, and the other 990 links 404ed. Every reference now lands somewhere real.
    paged = paged_speech_ids(inp)
    log = []
    for e in sorted(rec.get("events") or [], key=lambda e: (e.get("date") or "", e.get("text") or "")):
        sid = (e.get("speech") or "").replace("/", "-")
        if sid in paged:
            ref = f'<a href="../felszolalas/{esc(sid)}.html">{esc(e["speech"])}</a>'
        elif sid:
            ref = f'<a href="../felszolalas/nap{esc(sid.split("-")[0])}.html#s{esc(sid)}">{esc(e["speech"])}</a>'
        else:
            ref = ""
        rel = f'<span class="sub">{esc(e["related"])}</span>' if e.get("related") else ""
        log.append(f'<tr><td class="ts mono">{esc(hu_date(e["date"]) if e.get("date") else "—")}</td>'
                   f'<td>{term(e["text"]) if (e.get("text") or "") in KIND_DEFS else esc(e.get("text") or "")}{rel}</td><td class="mono">{ref}</td></tr>')
    coms = "".join(f'<tr><td>{esc(c["name"] or "")}</td><td>{esc(c.get("role") or "")}</td><td class="mono">{esc(c.get("rule") or "")}</td></tr>'
                   for c in rec.get("committees") or [])
    days = rec.get("days_submission_to_promulgation")
    head = " · ".join(x for x in [
        f'benyújtva {hu_date(start)}' if start else "",
        f'kihirdetve {hu_date(prom)}' if prom else (esc(rec.get("status") or "")),
        f'{hu_num(days)} nap' if days is not None else "",
        esc((rec.get("promulgation") or {}).get("law_ref") or ""),
        esc(rec.get("procedure_mode") or "")] if x)
    # "A törvény útja" is only true of a bill; on the other 473 records it is the motion's course, and the two
    # headings must differ from the roll-call panel's own "Az iromány útja a szavazásokon".
    title_h = "A törvény útja" if rec.get("main_type") == "törvényjavaslat" else "Az iromány menete"
    svg = (f'<svg viewBox="0 0 {W:.0f} {Y + 30:.0f}" role="group" aria-label="{esc(title_h)} {esc(hu_date(lo))} és {esc(hu_date(hi))} között: '
           f'benyújtás, {hu_num(len(vs))} szavazás{", kihirdetés" if prom else ""}.">{"".join(marks)}</svg>'
           f'<div class="roadkey"><span><i class="k start"></i>benyújtva</span><span><i class="k v"></i>szavazás (a szavazás oldalára visz)</span>'
           + (f'<span><i class="k prom"></i>kihirdetve</span>' if prom else "") + '</div>') if chart else ""
    return (f'<section class="panel deep road">{CORNERS}'
            f'<h2><span data-kz-text>{esc(title_h)}</span><span class="tag">{head}</span></h2>'
            + svg
            + (f'<div class="tablewrap" tabindex="0" style="margin-top:12px"><table><thead><tr><th>Tárgyaló bizottság</th><th>Jogcím</th><th>Házszabály</th></tr></thead><tbody>{coms}</tbody></table></div>' if coms else "")
            + f'<details class="evlog"><summary>Az adatlap teljes eseménynaplója ({hu_num(len(log))} sor)</summary>'
              f'<div class="tablewrap" tabindex="0"><table data-page-size="60"><thead><tr><th>Dátum</th><th>Esemény</th><th>Felszólalás</th></tr></thead><tbody>{"".join(log)}</tbody></table></div></details>'
            + '</section>')


# -- the motion record's own panels ----------------------------------------------------------------

OVERSIGHT = ("kérdés", "azonnali kérdés", "interpelláció")

# accusative forms, code-owned: the "does not carry" line names fields, and Hungarian needs the case
_MISSING_NAME = {"procedure_mode": "tárgyalási módot", "committees": "tárgyaló bizottságot",
                 "promulgation": "kihirdetést", "addressee": "címzettet", "submitters": "benyújtót",
                 "status": "állapotot", "text_pdf_url": "irományszöveget", "submitted_on": "benyújtási dátumot"}


def _kind_fill(inp: dict) -> dict:
    """Per main_type, the share of records carrying each field — the gate for the "does not carry" line.

    Without it the line fires on all 537: a question has no committee and no promulgation *by kind*, not by
    omission, and saying so on each of the 399 would be the 12 %-filled panel this project already rejected once.
    Gated on what at least half of the same kind do carry, it fires on 72 and on no oversight page at all."""
    if "_kind_fill" not in inp:
        by: dict[str, list] = {}
        for r in (inp.get("bill_recs") or {}).values():
            by.setdefault(r.get("main_type") or "", []).append(r)
        inp["_kind_fill"] = {k: {f: sum(1 for r in rs if r.get(f)) / len(rs) for f in _MISSING_NAME} for k, rs in by.items()}
    return inp["_kind_fill"]


def _submitter_link(inp: dict, rec: dict, up: str) -> str:
    """The first submitter, linked to their own page where the record's href names one we know."""
    names = rec.get("submitters") or []
    if not names:
        return ""
    azon, first = rec.get("submitter_azon"), esc(names[0])
    if azon and azon in (inp.get("mps") or {}):
        first = f'<a href="{up}kepviselo/{esc(azon)}.html">{first}</a>'
    more = f' <span class="sub">+{len(names) - 1} további benyújtó</span>' if len(names) > 1 else ""
    rest = f'<div class="sub">{esc(", ".join(names[1:]))}</div>' if len(names) > 1 else ""
    return first + more + rest


def motion_card_html(inp: dict, rec: dict) -> str:
    """The record's own fields, one row per field the record carries — never a blank cell, never a dash.

    The heading changes with the kind because the fields do: on a question the interesting pair is who asked and
    who was asked, on a bill there is no addressee at all (0 of 138) and the card is just the record."""
    if not rec:
        return ""
    prom = (rec.get("promulgation") or {})
    rows = [
        ("Típus", esc(rec["type"]) if rec.get("type") and rec.get("type") != rec.get("main_type") else ""),
        ("Jelleg", esc(rec["nature"]) if rec.get("nature") == "módosító" else ""),
        ("Benyújtó", _submitter_link(inp, rec, "../")),
        ("Címzett", esc(rec.get("addressee") or "")),
        ("Benyújtva", esc(hu_date(rec["submitted_on"])) if rec.get("submitted_on") else ""),
        ("Állapot", def_term(rec.get("status") or "", IROMANY_DEFS)),
        ("Tárgyalási mód", def_term(rec.get("procedure_mode") or "", IROMANY_DEFS)),
        ("Kihirdetés", " · ".join(x for x in [esc(prom.get("law_ref") or prom.get("number") or ""),
                                              esc(hu_date(prom["date"])) if prom.get("date") else ""] if x)),
        ("Megjegyzés", esc(rec.get("note") or "")),
        ("Irományszöveg", f'<a href="{esc(rec["text_pdf_url"])}" target="_blank" rel="noopener">szöveges PDF ↗</a>'
                          if rec.get("text_pdf_url") else ""),
    ]
    body = "".join(f'<tr><th scope="row">{k}</th><td>{hu_num(v)}</td></tr>' for k, v in rows if v)

    fill = _kind_fill(inp).get(rec.get("main_type") or "", {})
    missing = [_MISSING_NAME[f] for f in ("procedure_mode", "committees", "promulgation", "addressee",
                                          "submitters", "status", "text_pdf_url", "submitted_on")
               if not rec.get(f) and fill.get(f, 0) >= 0.5]
    note = f'<div class="hero-meta prose" style="margin-top:8px">Az adatlap ezen az irományon nem közöl: {esc(", ".join(missing))}.</div>' if missing else ""
    if not (rec.get("events") or []):
        note += '<div class="hero-meta prose" style="margin-top:8px">Az adatlap ennyit közöl, eseményt nem.</div>'
    if not rec.get("submitted_on") and not rec.get("status") and not (rec.get("submitters") or []):
        note = ('<div class="hero-meta prose" style="margin-top:8px">Az adatlap csak a címet közli: benyújtás, '
                'állapot és benyújtó nincs rögzítve.</div>')
    head = "Ki kérdezett, kit kérdeztek" if rec.get("main_type") in OVERSIGHT else "Az adatlap"
    return (f'<section class="panel deep">{CORNERS}<h2><span data-kz-text>{head}</span></h2>'
            f'<div class="tablewrap" tabindex="0"><table class="kv2"><tbody>{body}</tbody></table></div>{note}</section>')


def _speech_rows_by_id(inp: dict) -> dict:
    if "_rows_by_sid" not in inp:
        out: dict[str, list] = {}
        for r in ((inp.get("speeches") or {}).get("speeches") or []):
            if r.get("ulnap") is not None and r.get("seq") is not None:
                out.setdefault(f'{r["ulnap"]}-{r["seq"]}', []).append(r)
        inp["_rows_by_sid"] = out
    return inp["_rows_by_sid"]


def _resolve_ref(inp: dict, sid: str, szam: str) -> dict | None:
    """One speech id can name several rows — the record's documented reprint mechanism prints a speech again under
    each motion of a joint debate. 124 of the 4,361 ids do. The rows agree on speaker and on id, so who spoke never
    depends on this choice; only the agenda label does. Prefer the row that names this motion, then a non-reprint."""
    rows = _speech_rows_by_id(inp).get(sid) or []
    if not rows:
        return None
    return (next((r for r in rows if r.get("iromany") == szam), None)
            or next((r for r in rows if not r.get("reprint")), None) or rows[0])


def exchange_html(inp: dict, rec: dict) -> str:
    """„Ahogy elhangzott” — the question and the answer, verbatim, on the oversight instruments only.

    A turn is any event whose felszólalás reference resolves to a text the site holds; the turn's label is the
    record's own event text. No whitelist of Hungarian phrases: the whitelist finds 728 turns and this rule finds
    738, and four of the seven it adds are the member refusing a substitute answerer — the thing in an exchange
    one would least like to drop.

    Order is the transcript's own (ülésnap, sorszám), never the event date: 235 of the 238 multi-turn exchanges
    happen inside a single sitting day, so the date is not an order at all, and sorting by (date, text) puts the
    follow-up before the question it follows on 89 records.

    Blocks, never table rows — an existing test counts `<td class="ts mono">` against the event log's length."""
    if rec.get("main_type") not in OVERSIGHT:
        return ""
    texts = (inp.get("texts") or {}).get("texts") or {}
    szam = rec.get("szam")
    turns = []
    for e in (rec.get("events") or []):
        ref = e.get("speech")
        if not ref:
            continue
        sid = ref.replace("/", "-")
        t = texts.get(sid)
        if not t:
            continue
        row = _resolve_ref(inp, sid, szam) or {}
        # the agenda guard: if no row for this id names this motion, the speech belongs to a neighbour
        if szam and any(r.get("iromany") for r in _speech_rows_by_id(inp).get(sid) or []) \
           and not any(r.get("iromany") == szam for r in _speech_rows_by_id(inp).get(sid) or []):
            continue
        turns.append((int(sid.split("-")[0]), int(sid.split("-")[1]), sid, e, t, row))
    turns.sort(key=lambda x: (x[0], x[1]))

    if not turns:
        return _exchange_empty(inp, rec)
    blocks = []
    for _, _, sid, e, t, row in turns:
        azon = t.get("azon") or row.get("azon")
        who = esc(t.get("speaker") or row.get("name") or "")
        if azon and azon in (inp.get("mps") or {}):
            who = f'<a href="../kepviselo/{esc(azon)}.html">{who}</a>'
        elif azon and azon in (((inp.get("kormany") or {}).get("people")) or {}):
            who = f'<a href="../../szemely/{esc(azon)}.html">{who}</a>'
        pos = f' <span class="sub">{esc(t.get("position") or "")}</span>' if t.get("position") else ""
        lbl = esc(e.get("text") or "")
        lbl = f'<span class="sub">{lbl}</span>' if (e.get("text") or "") == "ülésvezetés" else lbl
        rp = ' <span class="sub">ez a felszólalás több napirendi ponthoz tartozik</span>' if row.get("reprint") else ""
        paras = "".join(f"<p>{esc(x)}</p>" for x in (t.get("paragraphs") or []))
        blocks.append(f'<div class="turn"><div class="turn-h"><span class="ts mono">{esc(hu_date(t.get("date")) if t.get("date") else "")}</span> '
                      f'<a class="mono" href="../felszolalas/{esc(sid)}.html">{esc(sid.replace("-", "/"))}</a> · <b>{who}</b>{pos} · {lbl}{rp}</div>'
                      f'<div class="turn-t prose">{paras}</div></div>')
    n_ans = sum(1 for *_x, t, _r in turns if (t.get("position") or ""))
    tail = ('<div class="hero-meta prose" style="margin-top:10px">A szöveg a jegyzőkönyvé, a formázás nélkül. '
            'Nem összefoglaló. A sorrend a jegyzőkönyvé — ülésnap és sorszám szerint; a megnevezés az adatlap saját '
            'eseményszövege; a hivatkozás az adatlap <span class="mono">ülésnap/sorszám</span> mutatója.</div>')
    if rec.get("addressee") and n_ans:
        tail += ('<div class="hero-meta prose" style="margin-top:6px">A „Címzett” azt mondja, kihez szólt a kérdés; '
                 'a beosztás azt, ki válaszolt rá — az is a jegyzőkönyv szava.</div>')
    return (f'<section class="panel deep">{CORNERS}<h2><span data-kz-text>Ahogy elhangzott</span>'
            f'<span class="tag">{hu_num(len(turns))} felszólalás</span></h2>{"".join(blocks)}{tail}</section>')


def _exchange_empty(inp: dict, rec: dict) -> str:
    """Six branches, first match wins, exhaustive — and none of them in the present tense.

    "Válasz még nincs" would be a claim about now, made by a build that ran at some point in the past; the footer's
    "Frissítve" carries the tense for the whole site and this panel must not contradict it."""
    if not ((inp.get("texts") or {}).get("texts")):
        body = "A felszólalás-szövegek nincsenek betöltve."
    elif rec.get("status") == "visszavonva" or any("visszavont" in (e.get("text") or "") for e in rec.get("events") or []):
        body = "Nem hangzott el: az irományt visszavonták."
        if rec.get("note"):
            body += f' {esc(rec["note"])}'
    elif rec.get("type") == "írásbeli kérdés":
        body = "Írásbeli kérdés: a válasz írásban érkezik, nem az ülésteremben."
    elif any(e.get("speech") for e in rec.get("events") or []):
        n = sum(1 for e in rec.get("events") or [] if e.get("speech"))
        body = f"Az adatlap {hu_num(n)} felszólalásra hivatkozik; a szövegük nincs betöltve."
    elif rec.get("status"):
        body = f'Az adatlap állapota: „{esc(rec["status"])}”. Elhangzott felszólalást nem jelez.'
    else:
        body = "Az adatlap nem jelez elhangzott felszólalást ehhez az irományhoz."
    return (f'<section class="panel deep">{CORNERS}<h2><span data-kz-text>Ahogy elhangzott</span></h2>'
            f'<div class="hero-meta prose">{body}</div></section>')


def written_answer_html(inp: dict, rec: dict) -> str:
    """„Az írásbeli válasz” — keyed on the event, not on the status block, because the status says `elfogadva`
    on things that were never answered. The record marks that an answer arrived; it never links the answer."""
    if rec.get("type") != "írásbeli kérdés":
        return ""
    ev = next((e for e in rec.get("events") or [] if "írásban megválaszolva" in (e.get("text") or "")), None)
    if ev:
        who = f' · {esc(ev["related"])}' if ev.get("related") else ""
        body = (f'Írásban megválaszolva {esc(hu_date(ev["date"])) if ev.get("date") else ""}{who}. '
                'A válasz szövegére ez a végpont nem ad hivatkozást: az adatlap csak azt jelzi, hogy válasz érkezett.')
    else:
        body = f'Az adatlap állapota: „{esc(rec.get("status") or "")}”. Válasz nincs iktatva.'
    return (f'<section class="panel deep">{CORNERS}<h2><span data-kz-text>Az írásbeli válasz</span></h2>'
            f'<div class="hero-meta prose">{body}</div></section>')


def merge_motion_records(bs: dict, by_num: dict) -> dict:
    """Every motion the registry answers for gets an entry, not only the ones the House voted on by name.

    `an.bills()` builds its dict from the roll calls, so a motion has a page if and only if a recorded vote named
    it — which for the oversight instruments produced one rule: the site published an interpellation exactly when
    the member rejected the minister's answer. 129 of cycle 43's 537 records qualified; the other 408 sat on disk.

    Entries that already exist are left alone: their vote list is the authority and the record only decorates them.
    New entries carry an empty vote list, which is why every reader of a `b` has to tolerate one — the alternative,
    faking a vote row, would put a number on the page that no roll call supports.

    Identity when `by_num` is empty, which is every cycle but the current one: the registry cannot be addressed for
    a closed cycle at all, so cycles 34-42 come out of here unchanged, byte for byte."""
    out = dict(bs)
    for n, rec in by_num.items():
        if n in out:
            continue
        sub = rec.get("submitted_on")
        out[n] = {"number": n, "prefix": (rec.get("szam_parsed") or {}).get("kind"), "title": rec.get("title"),
                  "href": rec.get("href"), "votes": [], "amendment_votes": 0, "own_votes": 0,
                  "first": sub, "last": sub, "final_outcome": None, "final_result": None,
                  "label": rec.get("szam") or str(n)}
    return dict(sorted(out.items()))


def _src_chip(url: str, para: str, page) -> str:
    """The paragraph a claim comes from, linked to that page of the submitted PDF."""
    if not para:
        return ""
    href = f'{esc(url)}#page={int(page)}' if url and isinstance(page, int) else esc(url or "")
    title = f' title="a benyújtott szöveg {int(page)}. oldala"' if isinstance(page, int) else ""
    return f' <a class="src mono" href="{href}" target="_blank" rel="noopener"{title}>{esc(para)}</a>' if href else f' <span class="src mono">{esc(para)}</span>'


def summary_note(votes: list) -> str:
    """What happened to the bill after the text the summary was written from — from the roll calls, never guessed.

    The summary is of the SUBMITTED text. Once the House has adopted a summarising amendment, the law that was
    promulgated can differ from it, and the page has to say so where the reader is."""
    final = [v for v in votes if (v.get("outcome") or "").casefold().startswith("önálló indítvány")]
    fixed = any((v.get("outcome") or "").casefold().startswith("összegző módosító") and "elfogadva" in (v.get("outcome") or "")
                for v in votes)
    last = final[-1] if final else None
    if last and "elfogadva" in (last.get("outcome") or ""):
        verb = "elfogadta"
    elif last and "elutasítva" in (last.get("outcome") or ""):
        verb = "elutasította"
    else:
        return ("Az összefoglaló a benyújtott szövegből készült. A javaslatról a zárószavazás még nem történt meg; "
                "a tárgyalás során a szövege módosulhat.")
    counts = f'{hu_date(last["date"])}, {last["igen"]} igen, {last["nem"]} nem, {last["tartozkodott"]} tartózkodás'
    s = f'Az Országgyűlés {verb} a javaslatot (szavazás: {counts}).'
    if fixed and verb == "elfogadta":
        s += (" Előtte elfogadta az összegző módosító javaslatot is, ezért a kihirdetett szöveg eltérhet a "
              "benyújtottól, amelyből ez az összefoglaló készült.")
    else:
        s += " Az összefoglaló a benyújtott szövegből készült."
    return s


def summary_html(inp: dict, rec: dict, b: dict) -> str:
    """Miről szól — the bill in plain words, every claim with the paragraph and page it comes from.

    Written by scripts/summarize_bills.py from the submitted PDF and printed only when every check passed. The
    one sentence of reasoning is the submitter's own, quoted word for word and labelled as theirs."""
    entry = (inp.get("summaries") or {}).get((rec or {}).get("szam") or "")
    if not entry:
        return ""
    sm, url = entry["summary"], entry.get("source") or ""
    rows = []
    if sm.get("kiket_erint"):
        rows.append(f'<dt>Kiket érint</dt><dd>{esc(sm["kiket_erint"])}</dd>')
    items = "".join(f'<li>{esc(c["szoveg"])}{_src_chip(url, c.get("paragrafus"), c.get("oldal"))}</li>'
                    for c in sm.get("valtozik") or [])
    if items:
        rows.append(f'<dt>Mi változik</dt><dd><ul class="sum-list">{items}</ul></dd>')
    mk = sm.get("mikortol")
    if mk:
        rows.append(f'<dt>Mikortól</dt><dd>{esc(mk["szoveg"])}{_src_chip(url, mk.get("paragrafus"), mk.get("oldal"))}</dd>')
    quote = ""
    q = sm.get("idezet")
    if q and q.get("szoveg"):
        subs = rec.get("submitters") or []
        who = ("A benyújtó, a kormány indoklása szerint" if subs and subs[0].casefold().startswith("kormány") else
               "A benyújtók indoklása szerint" if len(subs) > 1 else "A benyújtó indoklása szerint")
        quote = (f'<figure class="sum-quote"><figcaption class="label">{who}</figcaption>'
                 f'<blockquote>„{esc(q["szoveg"])}”{_src_chip(url, (q.get("hely") or "indokolás").casefold(), q.get("oldal"))}</blockquote></figure>')
    return (f'<section class="panel deep sum" id="mirol-szol">{CORNERS}'
            f'<h2><span data-kz-text>Miről szól</span><span class="tag">gépi összefoglaló · a benyújtott szövegből</span></h2>'
            f'<p class="sum-lede">{esc(sm["lede"])}</p>'
            f'<dl class="verdict sum-dl">{"".join(rows)}</dl>{quote}'
            f'<p class="sum-note">{summary_note(b.get("votes") or [])}{partial_note(entry)}</p></section>')


def partial_note(entry: dict) -> str:
    """A bill read without its annexes (the budget's tables, a treaty's own text) says so, with the pages left out."""
    cut = (entry.get("partial") or {}).get("annex_pages")
    if not cut:
        return ""
    return (f" A mellékletek ({cut[0]}–{cut[1]}. oldal) terjedelmük miatt kimaradtak az összefoglalóból: az a "
            f"javaslat paragrafusaiból és indokolásából készült.")


def build_bill_page(inp: dict, b: dict) -> str:
    """iromany/<n>.html — one bill's roll calls in order: the bill's own stages and its amendments, each with rule,
    counts and result; the parlament.hu record link when the list carries it (current cycle only)."""
    rows = []
    for v in b["votes"]:
        badge = result_badge({"result_raw": v["result"], "kind": v["kind"]})
        rows.append(f'<tr{" class=own" if v.get("own") else ""}><td class="ts mono"><a href="../szavazas/{esc(v["slug"])}.html">{esc(v["date"])} {esc(v["time"] or "")}</a></td>'
                    f'<td class="mono">{esc(v["iromany"] or "")}</td><td>{esc(v["outcome"] or "")}</td>'
                    f'<td class="mono">{esc(rule_short(v["rule"]))}</td><td class="num mono">{v["igen"]} – {v["nem"]} – {v["tartozkodott"]}</td><td>{badge}</td></tr>')
    # The record is joined on the bare number, and its own motion number wins over the label the roll calls imply.
    # For 15 motions the roll calls only ever named an amendment ("122/3"), so the derived label was "122" and the
    # record — keyed "T/122" — was never found: those pages showed a bare integer and no road panel.
    rec = (inp.get("bill_recs_by_num") or {}).get(b["number"]) or {}
    label = rec.get("szam") or b["label"]
    title = b["title"] or rec.get("title") or "—"
    ext = f' · <a href="{esc(b["href"])}" target="_blank" rel="noopener">parlament.hu ↗</a>' if b.get("href") else ""
    # a motion with no roll call has no span; it has a submission date, or on three records not even that
    span = ("" if not b["first"] else
            f'{hu_date(b["first"])} – {hu_date(b["last"])}' if b["last"] and b["first"] != b["last"] else hu_date(b["first"]))
    # A voted motion is introduced by its votes; one the House never voted on is introduced by what it is and when
    # it arrived. Neither clause is printed when its field is empty, so nothing reads "0 szavazás" or a bare dash.
    # `span` is the first and last ROLL CALL, and it used to be printed after the word "benyújtva" — so 108
    # pages said a motion was submitted on the day it was voted on, and 19 of them gave a date range after a
    # word that takes one day. The page's own Az adatlap row, three panels below, printed the real date and
    # contradicted it. The record's date is used where the record has one; the vote span keeps its own label.
    submitted = (rec.get("submitted_on") or "") if rec else ""
    # the type name always leads: "T/122" tells a first-time reader nothing, "törvényjavaslat" does — from
    # the record where it has one, from the register's letter map where it does not
    tname = rec.get("main_type") or prefix_defs().get((label or "").split("/", 1)[0], "")
    kicker = " · ".join(x for x in [
        tname,
        f'{len(b["votes"])} szavazás' if b["votes"] else "",
        f'benyújtva {hu_date(submitted)}' if submitted else "",
        f'szavazások {span}' if span else ""] if x)
    # The description must not promise roll calls on a page that has none: 408 of the 537 motions were never voted
    # on by name, and most of them never could be — the House does not hold a recorded vote on a question.
    desc = (f'{label} {title}: a {inp["cycle"]}. ciklusban tartott név szerinti szavazásai sorban, az indítvány '
            f'szakaszaival és módosítóival.' if b["votes"] else
            f'{label} {title}: az iromány adatlapja — benyújtó, állapot, események, és ami az ülésteremben elhangzott.')
    # the roll-call table only where roll calls exist
    votes_panel = f"""<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Az iromány útja a szavazásokon</span><span class="tag">utolsó: {esc(b["final_outcome"] or "")}</span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="50"><thead><tr><th scope="col">Időpont</th><th scope="col">Szám</th><th scope="col">Szakasz</th><th scope="col">Szabály</th><th scope="col" class="num">igen – nem – tart.</th><th scope="col">Eredmény</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A „szakasz” az API kimenetel-szövege minden szavazásnál; a szám az iromány saját száma vagy egy módosítóé (szám/pont).</div>
</section>""" if b["votes"] else ""
    meta = " · ".join(x for x in [
        (f'a javaslatról magáról: {b["own_votes"]}' if b["own_votes"] else
         ("csak módosítókról szavaztak név szerint" if b["votes"] else "")),
        f'módosítókról: {b["amendment_votes"]}' if b["amendment_votes"] else ""] if x)
    return page_head(f'{label} — {cut(title, 80)}{" · " + str(inp["cycle"]) + ". ciklus" if inp["closed"] else ""} · karzat', desc, 1 + inp["base_depth"]) + \
        topbar(inp, [("irományok", "index.html"), (label, None)], 1) + f"""
<div class="hero-h"><h1>{esc(label)}</h1><small class="label" data-kz-text>{esc(kicker)}</small></div>
<div class="hero-title">{esc(title)}</div>
<p class="hero-meta">{meta}{ext}</p>
{motion_card_html(inp, rec)}
{summary_html(inp, rec, b)}
{exchange_html(inp, rec)}
{written_answer_html(inp, rec)}
{votes_panel}
{bill_path_html(inp, rec, b["votes"]) if rec else ""}
{cite_html(inp, f'{cycle_dir(inp["cycle"])}iromany/{b["number"]}.html', f'{label} — {cut(title, 80)}', f'{inp["cycle"]}-iromany-{b["number"]}')}
""" + page_tail(inp, 1)


def build_bill_index(inp: dict, bs: dict) -> str:
    byn = inp.get("bill_recs_by_num") or {}
    texts = (inp.get("texts") or {}).get("texts") or {}
    trs = []
    for n, b in sorted(bs.items(), key=lambda kv: -kv[0]):
        rec = byn.get(n) or {}
        if rec:
            # the registry's columns: who put it down, when, what the record calls its state, and how many times
            # the House voted on it by name — 0 on 408 of them, and on 303 because no such vote can exist
            spoken = (rec.get("main_type") in OVERSIGHT
                      and any((e.get("speech") or "").replace("/", "-") in texts for e in rec.get("events") or []))
            written = any("írásban megválaszolva" in (e.get("text") or "") for e in rec.get("events") or [])
            marks = ("" + ('<span class="badge">szöveg</span>' if spoken else "")
                     + ('<span class="badge">írásbeli válasz</span>' if written else ""))
            dt = rec.get("submitted_on")
            trs.append(f'<tr data-p="{esc(rec.get("szam_parsed", {}).get("kind") or "")}" data-num="{n}" data-nv="{len(b["votes"])}"'
                       f'{f" data-d={chr(34)}" + dt.replace("-", "") + chr(34) if dt else ""}'
                       f' data-f="{"szoveg" if spoken else ("iras" if written else ("szavazas" if b["votes"] else "adatlap"))}">'
                       f'<td class="mono"><a href="{n}.html">{esc(rec.get("szam") or b["label"])}</a>{marks}</td>'
                       f'<td>{esc(cut(rec.get("title") or b["title"] or "—", 96))}</td>'
                       f'<td>{_submitter_link(inp, rec, "../") or "—"}</td>'
                       f'<td class="ts mono">{esc(hu_date(dt)) if dt else "—"}</td>'
                       f'<td>{esc(rec.get("status") or "") or "—"}</td>'
                       f'<td class="num mono">{len(b["votes"])}</td></tr>')
        else:
            badge = result_badge({"result_raw": b["final_result"], "kind": b["votes"][-1]["kind"]}) if b["votes"] else ""
            trs.append(f'<tr data-p="{esc(b["prefix"] or "")}" data-num="{n}" data-nv="{len(b["votes"])}"><td class="mono"><a href="{n}.html">{esc(b["label"])}</a></td><td>{esc(cut(b["title"] or "—", 110))}</td>'
                       f'<td class="num mono">{len(b["votes"])}</td><td class="ts mono">{esc(b["first"] or "")}{(" – " + esc(b["last"])) if b["last"] and b["last"] != b["first"] else ""}</td>'
                       f'<td>{esc(cut(b["final_outcome"] or "", 60))}</td><td>{badge}</td></tr>')
    prefixes = sorted({(byn.get(n, {}).get("szam_parsed", {}) or {}).get("kind") or b["prefix"] for n, b in bs.items()
                       if ((byn.get(n, {}).get("szam_parsed", {}) or {}).get("kind") or b["prefix"])})
    pbuttons = '<button type="button" data-posf="all" class="on">mind</button>' + "".join(f'<button type="button" data-posf="{p}" title="{esc(prefix_defs().get(p) or "")}">{p}/</button>' for p in prefixes)
    # the letters in words, visible without hover or script — the register's own names
    pfx_line = " · ".join(f'{p}/ {prefix_defs()[p]}' for p in prefixes if p in prefix_defs())
    pfx_html = f'<div class="hero-meta" style="margin:4px 0 8px">{esc(pfx_line)}</div>' if pfx_line else ""
    # A partition, not a set of tags: every motion is in exactly one of the four, so the counts sum to the total.
    # It reuses the vote page's generic data-f axis, so it needs no new JavaScript — new JavaScript would change
    # site/assets/karzat.js and with it the byte comparison that guards the committed build.
    part = {"szoveg": 0, "iras": 0, "szavazas": 0, "adatlap": 0}
    for n, b in bs.items():
        rec = byn.get(n) or {}
        if not rec:
            continue
        sp = (rec.get("main_type") in OVERSIGHT
              and any((e.get("speech") or "").replace("/", "-") in texts for e in rec.get("events") or []))
        wr = any("írásban megválaszolva" in (e.get("text") or "") for e in rec.get("events") or [])
        part["szoveg" if sp else ("iras" if wr else ("szavazas" if b["votes"] else "adatlap"))] += 1
    fbuttons = ("" if not byn else
                '<button type="button" data-fac="all" class="on">mind</button>'
                + "".join(f'<button type="button" data-fac="{k}">{lbl} {hu_num(part[k])}</button>'
                          for k, lbl in (("szoveg", "szó szerinti szöveg"), ("iras", "írásbeli válasz"),
                                         ("szavazas", "csak szavazási sor"), ("adatlap", "csak adatlap"))))
    n_voted = sum(1 for b in bs.values() if b["votes"])
    n_no_vote = sum(1 for r in byn.values() if r.get("main_type") in ("kérdés", "azonnali kérdés", "tájékoztató"))
    partition_row = f'<div class="filters" role="group" aria-label="Szűrés aszerint, mi van róla">{fbuttons}</div>' if fbuttons else ""
    cols = ('<th scope="col" class="sortable" data-key="num">Szám</th><th scope="col">Cím</th>'
            '<th scope="col">Benyújtó</th><th scope="col" class="sortable" data-key="d">Benyújtva</th>'
            '<th scope="col">Állapot</th><th scope="col" class="sortable num" data-key="nv">Szavazás</th>') if byn else (
           '<th scope="col" class="sortable" data-key="num">Szám</th><th scope="col">Cím</th>'
           '<th scope="col" class="sortable num" data-key="nv">Szavazás</th><th scope="col">Időszak</th>'
           '<th scope="col">Utolsó szakasz</th><th scope="col">Eredmény</th>')
    if byn:
        # Three facts a reader would otherwise infer wrongly: that a 0 means missing data, that a status word means
        # the same thing on every kind of motion, and that a blank field is an omission rather than a category error.
        notes = (
            '<div class="hero-meta prose" style="margin-top:8px">A <b>Szavazás</b> oszlop a ciklus név szerinti '
            'szavazásaiból számol. Kérdésről, azonnali kérdésről és tájékoztatóról az Országgyűlés nem szavaz név '
            f'szerint: {hu_num(n_no_vote)} sorban azért 0, mert ilyen szavazás nem létezik \u2014 nem azért, mert '
            'hiányzik az adat.</div>'
            '<div class="hero-meta prose" style="margin-top:6px">Az <b>Állapot</b> az adatlap szava, és '
            'irománytípusonként mást jelent: interpellációnál az \u201eelfogadva\u201d a <i>válaszra</i> vonatkozik, '
            'törvényjavaslatnál a javaslatra. Az oldal nem fordítja le és nem színezi.</div>'
            '<div class="hero-meta prose" style="margin-top:6px">Kérdésnél, azonnali kérdésnél és interpellációnál az '
            'adatlap nem tart nyilván tárgyaló bizottságot és kihirdetést; törvényjavaslatnál és határozati '
            'javaslatnál nincs címzett. Ezek a mezők nem hiányoznak \u2014 az iromány fajtájánál nincsenek.</div>'
            '<div class="hero-meta prose" style="margin-top:6px">A korábbi ciklusok irománylistái a név szerinti '
            'szavazásokból állnak össze, ez a lista az irománynyilvántartásból: a két szám nem összehasonlítható.</div>')
    else:
        notes = ('<div class="hero-meta prose" style="margin-top:8px">Az előtag (T/ törvényjavaslat, H/ határozati '
                 'javaslat, I/ interpelláció, K/ kérdés\u2026) csak ott ismert, ahol a névsor az iromány saját számát '
                 'írta; a csak módosítókról ismert irományok szám nélküli előtaggal szerepelnek.</div>')
    if byn:
        desc = (f'A {inp["cycle"]}. ciklus irományai az irománynyilvántartásból: benyújtó, benyújtás, állapot, '
                f'név szerinti szavazások száma, és ahol van, a szó szerinti szöveg.')
        kick = (f'{inp["cycle"]}. ciklus · az irománylista {hu_num(539)} tételt sorol · az adatlap-szolgáltatás '
                f'{hu_num(len(byn))} számra ad választ · {hu_num(n_voted)}-ről volt név szerinti szavazás · '
                f'{hu_num(part["szoveg"])}-nél van szó szerinti szöveg')
        above = ('<div class="hero-meta prose">Az <span class="mono">A/254</span> szám alatt az irománylista három '
                 'indítványt sorol, három azonosítóval és három címmel; az adatlap-szolgáltatás csak irományszámot '
                 'fogad, és egyet ad vissza. Ezért 539 tétel, 537 adatlap.</div>')
    else:
        desc = f'A {inp["cycle"]}. ciklus irományai, amelyekről név szerint szavaztak: szavazásaik száma, első és utolsó szavazás, utolsó kimenetel.'
        kick = f'{inp["cycle"]}. ciklus · {hu_num(len(bs))} iromány, amelyről név szerint szavaztak'
        above = ('<div class="hero-meta prose"><b>Ez a lista nem a ciklus összes irománya.</b> Az iromány-adatlapokat '
                 'adó végpont csak a futó ciklust címzi: az irományazonosító ciklusonként újraindul, és az irománylista '
                 'a ciklusparamétert figyelmen kívül hagyja. Ezért itt csak az szerepel, amiről név szerint szavaztak — '
                 f'hogy a {inp["cycle"]}. ciklusban összesen hány iromány volt, ezen a végponton nem állapítható meg.</div>')
    return page_head(f'Irományok · {inp["cycle"]}. ciklus · karzat', desc, 1 + inp["base_depth"]) + \
        topbar(inp, [("irományok", None)], 1) + f"""
<div class="hero-h"><h1>Irományok</h1><small class="label" data-kz-text>{esc(kick)}</small></div>
{above}
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Irományok</span><span class="tag">a legfrissebb szám elöl · <a href="iromanyok.csv">CSV</a></span></h2>
  <div class="filters" role="group" aria-label="Szűrés előtag szerint">{pbuttons}<input type="search" data-filter-table="roll" placeholder="szám, cím" aria-label="Szűrés számra vagy címre" style="min-width:160px"><span class="n" id="rn" aria-live="polite"></span></div>
  {pfx_html}
  {partition_row}
  <div class="tablewrap" tabindex="0"><table id="roll" data-page-size="25" data-counter="rn"><thead><tr>{cols}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>
  {notes}
</section>
""" + page_tail(inp, 1)


def svg_series(labels: list[str], series: list[tuple[str, str, list]], kind: str = "bars", ymax: float | None = None, fmt=lambda v: f"{v}", w: int = 640, h: int = 140, name: str = "") -> str:
    """A small chart: bars (first series) or lines (all series), mono axis labels, hover titles per point. Values may be None."""
    n = max(1, len(labels))
    pad_l, pad_b, pad_t = 34, 22, 8
    iw, ih = w - pad_l - 6, h - pad_b - pad_t
    vals = [v for _, _, vs in series for v in vs if v is not None]
    top = ymax if ymax is not None else (max(vals) if vals else 1) or 1
    def x(i): return pad_l + iw * (i + 0.5) / n
    def y(v): return pad_t + ih * (1 - (v / top if top else 0))
    parts = [f'<line x1="{pad_l}" y1="{pad_t + ih:.1f}" x2="{w - 6}" y2="{pad_t + ih:.1f}" class="axis"/>',
             f'<text x="{pad_l - 6}" y="{pad_t + 4}" class="axl" text-anchor="end">{esc(fmt(top))}</text><text x="{pad_l - 6}" y="{pad_t + ih:.1f}" class="axl" text-anchor="end">0</text>']
    step = max(1, n // 8)
    for i, lab in enumerate(labels):
        if i % step == 0 or i == n - 1:
            parts.append(f'<text x="{x(i):.1f}" y="{h - 6}" class="axl" text-anchor="middle">{esc(lab)}</text>')
    if kind == "bars":
        # `sname`, not `name`: unpacking into `name` rebound the function's own parameter, so the accessible
        # name below was built from the last series instead of the chart. Every multi-series chart announced
        # itself as "DK: Fidesz, DK, MSZP…" — and worse, the caller's named() helper injects the chart title by
        # replacing the literal `aria-label=":`, which the shadowed value made impossible, so the title had
        # never once been injected. axe cannot catch this: it checks that an accessible name exists, not that
        # it says anything.
        sname, colour, vs = series[0]
        bw = max(2.0, iw / n * 0.6)
        for i, v in enumerate(vs):
            if v is None: continue
            parts.append(f'<rect x="{x(i) - bw / 2:.1f}" y="{y(v):.1f}" width="{bw:.1f}" height="{pad_t + ih - y(v):.1f}" fill="{colour}"><title>{esc(labels[i])}: {esc(fmt(v))}</title></rect>')
    else:
        for sname, colour, vs in series:
            pts = [(x(i), y(v)) for i, v in enumerate(vs) if v is not None]
            if len(pts) > 1:
                parts.append(f'<polyline data-s="{esc(sname)}" points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in pts)}" fill="none" stroke="{colour}" stroke-width="1.4"/>')
            for i, v in enumerate(vs):
                if v is None: continue
                parts.append(f'<circle data-s="{esc(sname)}" cx="{x(i):.1f}" cy="{y(v):.1f}" r="2.2" fill="{colour}"><title>{esc(sname)} · {esc(labels[i])}: {esc(fmt(v))}</title></circle>')
    # the accessible name says what the picture is and where the same numbers are in text (the table below)
    label = (f'{name + ": " if name else ""}{", ".join(n for n, _, _ in series)} — {labels[0]} … {labels[-1]}, '
             f'{n} hónap; a számok a táblázatban') if labels else name
    return f'<div class="tswrap" tabindex="0"><svg viewBox="0 0 {w} {h}" class="ts" role="img" aria-label="{esc(label)}">{"".join(parts)}</svg></div>'


def how_block(text: str) -> str:
    """A chart panel's "Miből számoltuk" — the numerator, the denominator and what is excluded, in words.

    Every sentence in these is a checkable claim about what the arithmetic in karzat/analytics.py does, which
    is why they are written here as constants against that code rather than generated: the one failure mode a
    generated explanation cannot have is saying more than the code it describes, and that is the only failure
    mode that matters in a block whose job is to let the reader audit the chart above it. A native <details>:
    closed it is one line, it needs no script, and a keyboard opens it with Enter like everything else."""
    return (f'<details class="how"><summary>Miből számoltuk</summary>'
            f'<div class="prose">{text}</div></details>')


# The Számok faction columns' three metrics, defined once: the header's hover, and the "Miből számoltuk"
# blocks' opening sentences, read from here — the two cannot drift because there is only one sentence.
METRIC_DEFS: dict[str, str] = {
    "részvétel": "Azt mutatja, hogy a frakció tagjai a szavazások mekkora részén adtak le szavazatot.",
    "ellene": "Azt mutatja, milyen gyakran szavazott valaki másképp, mint a saját frakciójának a többsége.",
    "index": "Azt méri, mennyire szavazott egyben a frakció.",
}


def term_as(text: str, definition: str) -> str:
    """A term span whose visible text differs from the definition's key — a header abbreviation, a plural."""
    return f'<span class="term" data-def="{esc(definition)}">{esc(text)}</span>'


def month_summary(d: dict) -> str:
    """One month in a sentence: the month strip's link name, and what the readout says in the browser.

    The first version said "N ülésnap" and meant the dates on which a vote was taken, which is a different and
    much smaller number — 106 against the record's 192 for cycle 42, and 1 against 5 for April 2023. It was in
    the accessible name of every month link, so the wrong figure was what a screen reader read out. Where the
    record lists sittings the sentence uses them; where it does not, it names what it is counting instead."""
    bits = [f'{hu_num(d["votes"])} szavazás']
    if d.get("sittings"):
        bits.append(f'{hu_num(d["sittings"])} ülésnap')
        if d.get("per_sitting"):
            bits.append(f'{hu_dec(d["per_sitting"], 1)} szavazás ülésnaponként')
    else:
        bits.append(f'{hu_num(d["vote_days"])} nap, amelyen szavaztak')
        if d.get("per_vote_day"):
            bits.append(f'{hu_dec(d["per_vote_day"], 1)} szavazás ezeken a napokon')
    # "a 124 döntésből 11 esetben kellett minősített többség" — a sentence, not a ledger line. "esetben"
    # carries the suffix so no numeral is ever inflected, which is the house rule for generated Hungarian.
    bits.append(f'{hu_the(d["decisions"])} {hu_num(d["decisions"])} döntésből {hu_num(d["qualified"])} esetben kellett minősített többség')
    return f'{d["month"]} — ' + ", ".join(bits)


def build_numbers_page(inp: dict, ms: list[dict]) -> str:
    """szamok/index.html — the cycle month by month: votes and the qualified share, participation, dissent and cohesion per faction."""
    labels = [d["month"][2:] for d in ms]                     # 26-05
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    facs = [f["id"] for f in inp["facs"] if any(f["id"] in d["factions"] for d in ms)]
    pct = lambda v: f"{100 * v:.0f}%"
    ser = lambda key: [(f, colour.get(f, "#8a8a8a"), [((d["factions"].get(f) or {}).get(key)) for d in ms]) for f in facs]
    charts = [
        ("Minősített többségű döntések aránya", svg_series(labels, [("minősített", "#a1a1aa", [(d["qualified"] / d["decisions"]) if d["decisions"] else None for d in ms])], "lines", 1.0, pct, name="Minősített többségű döntések aránya"), "a hónap döntéseiből mennyi kívánt kétharmadot, négyötödöt vagy abszolút többséget",
         'A Ház döntéseinek egy részéhez nem elég az egyszerű többség: kétharmad, négyötöd vagy az összes '
         'képviselő fele kell hozzá. Ez az ábra azt mutatja, hogy a hónap döntéseiből mennyi volt ilyen.<br><br>'
         'A jelenlét-megállapítások itt nincsenek benne, mert azok nem döntések. Hogy melyik szavazáshoz '
         'milyen többség kellett, azt a <a href="../../modszer/index.html">módszer</a> oldal sorolja fel.'),
    ]
    # Everything below this line is computed from roll calls, and two cycles have none: the API's `nev_szerint`
    # is empty before 1998. Cycle 34 was drawing three faction charts containing nothing at all — empty axes
    # labelled 100%, an empty legend, and a havonta.csv that is one header row — which reads as "these
    # factions were at zero" rather than "the record does not say". Cycle 35 is worse in its way: one roll call
    # in 8,144 votes draws seven isolated dots that look like a series. So the coverage is stated on every
    # cycle, and where there is nothing to draw the charts are replaced by the sentence rather than shipped
    # empty.
    n_votes = sum(d["votes"] for d in ms)
    n_roll = sum(d["roll_calls"] for d in ms)
    fac_charts = [
        ("Részvétel frakciónként", svg_series(labels, ser("participation"), "lines", 1.0, pct, name="Részvétel frakciónként"), "leadott szavazat / névsorban szereplés, a frakció tagjaira összesítve",
         METRIC_DEFS["részvétel"] + '<br><br>'
         'Leadott szavazatnak az igen, a nem és a tartózkodom számít. Aki a névsorban szerepel, de nem szavazott — '
         'mert hiányzott, vagy jelen volt és nem szavazott —, az csökkenti a részvételt. A '
         'jelenlét-megállapítások is beleszámítanak: ott is készül névsor, és a jelenlét jelzése ott leadott szavazatként rögzül.'),
        ("Frakció elleni szavazatok aránya", svg_series(labels, ser("dissent"), "lines", None, lambda v: f"{100 * v:.1f}%".replace(".", ","), name="Frakció elleni szavazatok aránya"), "a frakció többségétől eltérő leadott szavazatok aránya",
         METRIC_DEFS["ellene"] + ' '
         'Példa: a frakció többsége igennel szavaz, egy képviselő nemmel — ez egy frakció elleni szavazat.<br><br>'
         'Két eset nem számít bele. Ha a frakción belül döntetlen az állás, akkor nincs mivel szembemenni — '
         'ott senki nem szavaz a frakciója ellen. A jelenlét-megállapításon pedig nincs igazi állásfoglalás, '
         'ott sem lehet senki „ellene” — az ott leadott szavazatok viszont beleszámítanak az összesbe, '
         'ezért ez az arányt kicsit lefelé húzza. Aki hiányzott, az nem a frakciója ellen szavazott: az a '
         'részvételnél látszik.'),
        ("Egyetértési index frakciónként", svg_series(labels, ser("ai"), "lines", 1.0, lambda v: hu_dec(v), name="Egyetértési index frakciónként"), "leadott szavazatokkal súlyozott havi átlag",
         METRIC_DEFS["index"] + ' 1,00 = mindenki, aki szavazott, ugyanazt '
         'szavazta. 0 = a frakció három egyenlő részre szakadt: igen, nem, tartózkodás.<br><br>'
         'A havi érték átlag, amelyben a nagyobb szavazások többet nyomnak a latban. A jelenlét-megállapítások '
         'itt nem számítanak: attól, hogy valaki jelen van, még nem ért egyet senkivel.'),
    ] if n_roll else []
    charts += fac_charts
    # named() used to live here: it injected the chart's title by replacing the literal `aria-label=":`, a
    # string svg_series never emitted, so for as long as it existed it returned its input unchanged. The title
    # is passed to svg_series directly now, where the parameter for it always was.
    # Two ways of counting the same month, because the tall-bar reading is a trap: a month with many votes and
    # many sitting days is a normal month, and a month with the same total on half the days is a fortnight of
    # very long days. Both are built and both are in the page; a script hides one and offers the switch, so a
    # reader without one gets two charts stacked rather than a control that does nothing.
    # Which denominator the second view can honestly use depends on the cycle. The record publishes no ulesnap
    # list before 1998, so cycles 34 and 35 have only the days a vote happened on — a different quantity, and
    # naming it "ülésnap" is what the first version did: it printed 5x the true pace for April 2023 under a
    # caption promising to show when the agenda was busy. The label follows the arithmetic, per cycle.
    has_sittings = any(d.get("sittings") for d in ms)
    rate_label, rate_key, rate_note = (
        ("ülésnaponként", "per_sitting",
         "ugyanez a szám az ülésnapokra elosztva: így látszik, mikor volt sűrű a napirend. Ülésnap az is, "
         "amikor nem szavaznak.")
        if has_sittings else
        ("szavazási naponként", "per_vote_day",
         "ugyanez a szám azokra a napokra elosztva, amikor szavaztak. Ülésnapokra nem tudjuk elosztani: 1998 "
         "előttről nincs meg az ülésnapok listája."))
    views = [
        ("havonta", svg_series(labels, [("szavazás", "#a1a1aa", [d["votes"] for d in ms])], "bars",
                               name="Szavazások havonta"),
         "minden szavazás, jelenlét-megállapítással együtt"),
        (rate_label, svg_series(labels, [(f"szavazás {rate_label}", "#a1a1aa", [d[rate_key] for d in ms])],
                                "bars", None, lambda v: hu_dec(v, 1), name=f"Szavazások {rate_label}"),
         rate_note),
    ]
    blocks = (f'<section class="panel" id="szavazasszam">{CORNERS}'
              f'<h2><span data-kz-text>Szavazások</span><span class="viewsw"></span></h2>'
              + "".join(f'<div class="view" data-label="{esc(lab)}"><h3 class="vlab">{esc(lab)}</h3>'
                        f'<div class="chart">{svg}</div>'
                        f'<div class="hero-meta" style="margin-top:6px">{esc(note)}</div></div>'
                        for lab, svg, note in views)
              + how_block(
                  'Ide minden szavazás beleszámít. Az is, amikor a Ház csak azt rögzíti, hogy ki van jelen '
                  'a teremben — ez a jelenlét-megállapítás. Az ilyen nem döntés, csak jelenlét, ezért a '
                  'döntéseket számoló ábrákban nincs benne.<br><br>'
                  'Az „ülésnaponként” nézet azt mutatja, hány szavazás jutott egy ülésnapra. Ülésnap az, '
                  'amikor a Ház ülésezik — akkor is, ha aznap egyet sem szavaznak. Ha egy napra két ülés '
                  'esik, az kettőnek számít, mert a jegyzőkönyv is így számozza. 1998 előttről nincs meg az '
                  'ülésnapok listája, ott azokkal a napokkal osztunk, amikor szavaztak — az ábra felirata '
                  'ilyenkor ezt mondja.')
              + '</section>')
    blocks += "".join(f'<section class="panel">{CORNERS}<h2><span data-kz-text>{esc(t)}</span></h2><div class="chart">{svg}</div><div class="hero-meta" style="margin-top:6px">{esc(note)}</div>{how_block(how)}</section>' for t, svg, note, how in charts)
    # One sentence about what the faction figures rest on, on every cycle — the reader of a chart drawn from
    # one roll call in eight thousand deserves the same warning as the reader of a page that has none.
    if n_roll:
        blocks += (f'<section class="panel">{CORNERS}<h2><span data-kz-text>Mire épülnek a frakciószámok</span></h2>'
                   f'<p class="hero-meta prose">A fenti három frakciós ábrához tudni kell, ki hogyan szavazott. '
                   f'Ez csak a név szerinti szavazásokból derül ki. Ebben a ciklusban {hu_num(n_votes)} '
                   f'szavazásból {hu_num(n_roll)} ilyen ({hu_dec(100 * n_roll / n_votes, 1)}%) — a többinél '
                   f'csak a végeredményt ismerjük. Ahol az ábrán nincs pont, ott az adott frakciónak abban a hónapban nincs '
                   f'név szerinti szavazata — mert nem volt ilyen szavazás, vagy mert a frakció akkor már nem '
                   f'működött. Az nem nulla, hanem hiányzó adat.</p></section>')
    else:
        blocks += (f'<section class="panel">{CORNERS}<h2><span data-kz-text>Frakciónkénti számok nincsenek</span></h2>'
                   f'<p class="hero-meta prose">Ehhez a ciklushoz nem maradt fenn név szerinti szavazás: 1998 '
                   f'előttről a parlament adatbázisa nem őrzi, ki hogyan szavazott, csak a végeredményt. Ezért '
                   f'itt nem tudjuk kiszámolni a részvételt, a frakció elleni szavazatokat és az egyetértési '
                   f'indexet. Ami megvan, az fent látható: {hu_num(n_votes)} szavazás, mindegyik a maga '
                   f'eredményével. Hogy melyik korszakból mi maradt fenn, azt a '
                   f'<a href="../../lefedettseg/index.html">lefedettség</a> oldal mutatja.</p></section>')
    blocks += speaking_panel(inp)
    # One month strip for all five charts, rather than a link on every point of every one of them: that would
    # be some 235 tab stops for 47 months. Each entry is a real link to the cycle's vote list narrowed to that
    # month, so a chart stops being a dead end — you can see that December 2023 was busy and then go and read
    # what the House was voting on. Without a script the links still work and simply land on the whole list.
    strip = "".join(
        # One level up, inside the cycle — szamok/ is a sibling of the cycle index. Writing the prefix as
        # root-plus-cycle_dir gives ckl42/ckl42/, which is the third time today I have made exactly this
        # mistake in exactly this shape. tests/test_links.py catches it; the habit is what needs fixing.
        f'<a class="mo" href="../index.html?m={esc(d["month"])}#dir" '
        f'data-m="{esc(d["month"])}" data-votes="{d["votes"]}" '
        f'data-sittings="{d["sittings"] if d.get("sittings") else ""}" data-votedays="{d["vote_days"]}" '
        f'data-qual="{d["qualified"]}" data-dec="{d["decisions"]}" '
        # The whole summary on the link itself, not only in the readout below: a screen reader announces a
        # link's own name on focus and has no reason to go looking at a panel elsewhere on the page for it.
        f'title="{esc(month_summary(d))}" aria-label="{esc(month_summary(d))}">'
        f'{esc(d["month"][2:])}</a>' for d in ms)
    # The cycle's peaks, as one line of real links: April 1994 and December 2023 exist whether or not a
    # reader walks 47 months with a mouse, and a superlative is a computation, not a judgement — maxima only,
    # each linking into the same ?m= drill-down the strip uses. Ties are all named rather than one being
    # silently preferred.
    def peak(key):
        vals = [(d.get(key) or 0, d["month"]) for d in ms]
        mx = max((v for v, _ in vals), default=0)
        return (mx, [m for v, m in vals if v == mx]) if mx else None

    def moref(m):
        return f'<a href="../index.html?m={esc(m)}#dir">{esc(m)}</a>'

    peaks = []
    pv = peak("votes")
    if pv:
        peaks.append(f'legtöbb szavazás {" és ".join(moref(m) for m in pv[1])} ({hu_num(pv[0])})')
    pr = peak("per_sitting" if has_sittings else "per_vote_day")
    if pr:
        unit = "szavazás/ülésnap" if has_sittings else "szavazás/szavazási nap"
        peaks.append(f'legsűrűbb hónap {" és ".join(moref(m) for m in pr[1])} ({hu_dec(pr[0], 1)} {unit})')
    pq = peak("qualified")
    if pq:
        peaks.append(f'legtöbb minősített többségű döntés {" és ".join(moref(m) for m in pq[1])} ({hu_num(pq[0])})')
    peaks_line = (f'<div class="mopeaks hero-meta">A ciklus csúcsai: {" · ".join(peaks)}</div>' if peaks else "")
    months_panel = f"""<section class="panel" id="months">{CORNERS}
  <h2><span data-kz-text>Hónapról hónapra</span><span class="tag" id="motag">minden hónap a saját szavazásaihoz vezet</span></h2>
  <div class="mostrip">{strip}</div>
  {peaks_line}
  <div class="moread hero-meta prose" id="moread">Minden hónap neve megmondja, mit csinált a Ház akkor, és a
  hivatkozás a hónap szavazásaihoz visz.</div>
</section>
"""
    # A colour key in the markup, a filter once a script is running: the entries stay <span> so that a
    # reader without JavaScript gets the key and not a row of buttons that do nothing.
    legend = "".join(f'<span class="f" data-f="{esc(f)}"><i style="background:{colour.get(f, "#8a8a8a")}"></i>{esc(f)}</span>' for f in facs)
    # Every chart's numbers, literally. The six pictures promise "a számok a táblázatban" in their accessible
    # names, and until now the table held neither the sitting days the second chart divides by nor the
    # agreement index the sixth draws — a promise checked nowhere and false in two places. The day column
    # carries the same denominator the chart uses and is named accordingly per cycle; the index rides in the
    # faction cell's sub line, and the qualified count carries its share of the decisions, which is what the
    # third chart actually plots.
    day_head = "Ülésnap" if has_sittings else "Szavazási nap"
    sub3 = " · ".join(term_as(t, METRIC_DEFS[t]) for t in ("részvétel", "ellene", "index"))
    head = "".join(f'<th scope="col" class="num">{esc(f)}<span class="sub">{sub3}</span></th>' for f in facs)
    def cell(x):
        part = pct(x["participation"]) if x and x["participation"] is not None else "—"
        dis = f'{100 * x["dissent"]:.1f}%'.replace(".", ",") if x and x["dissent"] is not None else "—"
        ai = hu_dec(x["ai"]) if x and x.get("ai") is not None else "—"
        return f'<td class="num mono">{part}<span class="sub">{dis} · {ai}</span></td>'
    trs = []
    for d in ms:
        cells = "".join(cell(d["factions"].get(f)) for f in facs)
        nday = d.get("sittings") if has_sittings else d["vote_days"]
        rate = d.get("per_sitting") if has_sittings else d.get("per_vote_day")
        day_td = (f'<td class="num mono">{nday}<span class="sub">{hu_dec(rate, 1)}/nap</span></td>'
                  if nday else '<td class="num mono">—</td>')
        share = f'{100 * d["qualified"] / d["decisions"]:.0f}%' if d["decisions"] else "—"
        trs.append(f'<tr><td class="mono">{esc(d["month"])}</td><td class="num mono">{d["votes"]}</td>{day_td}'
                   f'<td class="num mono">{d["decisions"]}</td>'
                   f'<td class="num mono">{d["qualified"]}<span class="sub">{share}</span></td>{cells}</tr>')
    return page_head(f'Számok · {inp["cycle"]}. ciklus · karzat', f'A {inp["cycle"]}. ciklus hónapról hónapra: szavazások, minősített többség, részvétel, frakció elleni szavazatok, egyetértési index.', 1 + inp["base_depth"]) + \
        topbar(inp, [("számok", None)], 1) + f"""
<div class="hero-h"><h1>Számok</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · hónapról hónapra</small></div>
<div class="legend">{legend}</div>
{months_panel}{blocks}
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>A táblázat</span><span class="tag"><a href="havonta.csv">CSV</a></span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="50"><thead><tr><th scope="col">Hónap</th><th scope="col" class="num">Szavazás</th><th scope="col" class="num">{day_head}<span class="sub">szavazás/nap</span></th><th scope="col" class="num">Döntés</th><th scope="col" class="num">Minősített<span class="sub">a döntésekből</span></th>{head}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}szamok/index.html', f'Számok — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-szamok')}
""" + page_tail(inp, 1)


def hu_size(n: int) -> str:
    """A file size the way a Hungarian download page prints it: 312 kB, 1,2 MB, 30,7 MB."""
    if n < 1000 * 1000:
        return f"{max(1, round(n / 1000))} kB"
    return f"{n / 1e6:.1f} MB".replace(".", ",")


def build_data_page(inp: dict, out_dir: Path | None = None) -> str:
    """adatok/index.html — every export of the cycle (with sizes, when the files are already on disk) and the data dictionary."""
    files = [("szavazasok.csv", "szavazasok.json", "minden szavazás, egy sor egy szavazás"),
             (("nevsorok.csv.gz" if inp["archive"] else "nevsorok.csv"), None, "minden név szerinti szavazat, egy sor egy képviselő egy szavazáson" + (" — gzip (archív ciklus: kicsomagolva több száz MB)" if inp["archive"] else "")),
             ("kulonvelemenyek.csv", None, "minden különvélemény — a frakció többségével szemben leadott szavazatok; a különvélemény-csatornák teljes tartalma (a függetlenek soraival, akiket a csatornák nem visznek)"),
             ("felszolalasok.csv", None, "az ülésnapok felszólalás-listái soronként: napirendi pont, felszólaló, fajta, szerep, hossz, érdemi/eljárási"),
             ("heti.csv", None, "képviselőnként és ülésnapos hetenként: névsorban, leadott, frakciója ellen, érdemi felszólalás — a heti összefoglalók számai"),
             ] + ([("javadalmazas.csv", None, "képviselőnként és hónaponként a bruttó országgyűlési javadalmazás, ahogy az adatlap közli — kormányzati illetmény nincs benne")]
                  if not inp["closed"] and any(m.get("remuneration") for m in inp["mps"].values()) else []) + [
             ("kepviselok.csv", "kepviselok.json", "a ciklus névsoraiban szereplő személyek, összesítéssel"),
             ("../../adatok/szavazatok.parquet", None, "MINDEN ciklus együtt, egy fájlban: 17,4 millió leadott szavazat — Parquet, DuckDB-vel vagy pandasszal egy lekérdezés"),
             ("../../adatok/szavazasok.parquet", None, "minden ciklus szavazásai egy fájlban: dátum, tárgy, iromány, számok, szabály, eredmény"),
             ("../../adatok/kepviselok.parquet", None, "minden ciklus névsora egy fájlban: mandátum, frakció, választókerület"),
             ] + ([("inditvanyok.csv", "inditvanyok.json", "a jelenlegi ciklus irományai benyújtó szerint"),
                   ("../iromany/adatlapok.csv", None, "a ciklus irományai az adatlapokról: típus, benyújtó, címzett, állapot, kihirdetés, események, elhangzott felszólalások")] if not inp["closed"] else []) + [
             ("../iromany/iromanyok.csv", None, "minden iromány, amelyről név szerint szavaztak"),
             ("../kohezio/frakciok.csv", None, "frakciónként: Rice-index, egyetértési index, kisebbségi szavazatok"),
             ("../kohezio/szavazasonkent.csv", None, "szavazásonként és frakciónként a két index"),
             ("../kohezio/frakcio_parok.csv", None, "frakciópárok többségi álláspontjának egyezése"),
             ("../kohezio/kepviselo_parok.csv", None, "képviselőpárok egyezése frakción belül"),
             ("../szoros/dontesek.csv", None, "minden döntés a küszöbéhez mérve, a hiányzó-feltevéssel"),
             ("../szamok/havonta.csv", None, "a ciklus hónapról hónapra"),
             ] + ([("../beszedido/vitak.csv", None, "évenként minden vita és minden iromány nélküli sáv: mennyi ideig tartott, hány felszólalással"),
                   ("../beszedido/szonokok.csv", None, "felszólalónként és jogcímenként a mért érdemi beszédidő másodpercben — egy sor egy felszólaló egy jogcíme"),
                   ("../beszedido/bontas.csv", None, "ugyanaz az idő háromfelé bontva: frakció, a felszólalás fajtája, a vita szakasza"),
                   ("../beszedido/frakciok.csv", None, "évenként és frakciónként a beszédidő és a Ház időarányos összetétele — az arány két fele")]
                  if has_floor(inp) else [])
    def size(rel):
        if out_dir is None:
            return ""
        f = (out_dir / "adatok" / rel).resolve()
        return f' <span class="sub" style="display:inline">({hu_size(f.stat().st_size)})</span>' if f.exists() else ""
    rows = "".join(f'<tr><td class="mono"><a href="{c}">{c.split("/")[-1] if c.startswith("../") else c}</a>{size(c)}{(" · <a href=" + chr(34) + j + chr(34) + ">" + j + "</a>" + size(j)) if j else ""}</td><td>{esc(d)}{(" · " + c.split("/")[1] + "/") if c.startswith("../") else ""}</td></tr>' for c, j, d in files)
    dic = "".join(f'<h3 class="mono">{esc(title)}</h3><div class="tablewrap" tabindex="0" style="border:0"><table><tbody>' + "".join(f'<tr><td class="mono" style="white-space:nowrap">{esc(col)}</td><td>{esc(mean)}</td></tr>' for col, mean in cols) + '</tbody></table></div>'
                  for title, cols in ex.adatszotar() if has_floor(inp) or not title.startswith("beszedido/"))
    return page_head(f'Adatok · {inp["cycle"]}. ciklus · karzat', f'Letölthető táblák és adatszótár a {inp["cycle"]}. ciklus szavazásaihoz.', 1 + inp["base_depth"]) + \
        topbar(inp, [("adatok", None)], 1) + f"""
<div class="hero-h"><h1>Adatok</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · letölthető táblák és adatszótár</small></div>
<p class="lede">Ugyanazok a táblák, amiket az oldalak mutatnak, CSV-ben (UTF-8, vesszővel) és JSON-ban. Egy szavazás és egy képviselő oldala mellett a saját <span class="mono">.csv</span> és <span class="mono">.json</span> párja is ott van.</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Letöltés</span><span class="tag">{inp["cycle"]}. ciklus</span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Fájl</th><th scope="col">Tartalom</th></tr></thead><tbody>{rows}</tbody></table></div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Adatszótár</span></h2>
  {dic}
</section>
""" + page_tail(inp, 1)


# -- committees ---------------------------------------------------------------------------------

def cslug(name: str) -> str:
    """Committee file name: the slug capped at 100 characters — some inquiry committees are named by a whole sentence
    (cycle 39 has one of 380 characters, longer than a file name may be) — with a short hash of the full slug when cut,
    so two long names that share their first hundred characters still get two files."""
    s = fd.slug(name or "")
    if len(s) <= 100:
        return s
    return s[:100].rstrip("-") + "-" + hashlib.sha1(s.encode("utf-8")).hexdigest()[:8]


def committee_roster(inp: dict) -> dict[str, dict]:
    """slug → {name, members: [{azon, name, faction, role, from, to, subcommittee}], api: record | None} — from the MP
    records' membership histories filtered to the cycle (every cycle), joined with the API's committee record where the
    cycle is the current one (present-tense: type, chair, vice-chairs, members as of now, next sitting)."""
    if "_committees" in inp:
        return inp["_committees"]
    out: dict[str, dict] = {}
    for azon, mp in inp["mps"].items():
        for c in committees_in_cycle(mp, inp["cycle"]):
            key = cslug(c["committee"])
            e = out.setdefault(key, {"name": c["committee"], "members": [], "api": None, "id": None})
            e["members"].append({"azon": azon, "name": mp["name"], "faction": mp.get("faction"), "role": c.get("role"), "from": c.get("from"), "to": c.get("to"), "subcommittee": c.get("subcommittee")})
    api = inp.get("committees") or {}
    for bid, rec in (api.get("records") or {}).items():
        if not rec.get("name"):
            continue
        if rec.get("parent") and rec["parent"].get("name"):          # a subcommittee lives on its parent's page (names repeat across parents)
            pk = cslug(rec["parent"]["name"])
            pe = out.setdefault(pk, {"name": rec["parent"]["name"], "members": [], "api": None, "id": None})
            pe.setdefault("subs", []).append(dict(rec, id=bid))
            continue
        key = cslug(rec["name"])
        e = out.setdefault(key, {"name": rec["name"], "members": [], "api": None, "id": None})
        e["api"] = rec
        e["id"] = bid
    order = {f["id"]: i for i, f in enumerate(inp["facs"])}
    for e in out.values():
        e["members"].sort(key=lambda m: (m["to"] is not None, {"elnök": 0, "alelnök": 1}.get((m["role"] or "").lower(), 2), order.get(m["faction"] or "", 999), name_key(m["name"])))
        e["current"] = [m for m in e["members"] if m["to"] is None and not m.get("subcommittee")]
    inp["_committees"] = dict(sorted(out.items(), key=lambda kv: name_key(kv[1]["name"])))
    return inp["_committees"]


def _person_link(inp: dict, azon, name) -> str:
    return f'<a href="../kepviselo/{esc(azon)}.html">{esc(name or "")}</a>' if azon in inp["mps"] else esc(name or "")


def build_committee_index(inp: dict) -> str:
    cm = committee_roster(inp)
    rows = []
    for key, e in cm.items():
        api = e.get("api") or {}
        ch = api.get("chair")
        if ch and ch.get("name"):
            chair = _person_link(inp, ch.get("azon"), ch["name"])
        else:
            heads = [m for m in e["members"] if (m["role"] or "").lower() == "elnök" and m["to"] is None]
            chair = ", ".join(_person_link(inp, m["azon"], m["name"]) for m in heads) or "—"
        n_now = (len(api.get("members") or []) + len(api.get("vice_chairs") or []) + (1 if api.get("chair") else 0)) if api else len(e["current"])
        typ = f' <span class="sub">{esc(api["type"])}</span>' if api.get("type") else ""
        rows.append(f'<tr><td><a href="{esc(key)}.html">{esc(e["name"])}</a>{typ}</td><td>{chair}</td><td class="num mono">{n_now}</td>'
                    f'<td class="ts mono">{esc(api.get("next_meeting") or "—") if api else "—"}</td></tr>')
    n_meet = sum(1 for e in cm.values() if (e.get("api") or {}).get("next_meeting"))
    has_api = bool(inp["committees"])
    src = ("Az API bizottsági listája és adatlapjai (jelen idejűek: mai összetétel, típus, a következő ülés meghívója) és a képviselői adatlapok tagságtörténete."
           if has_api else "A képviselői adatlapok tagságtörténetéből (az API bizottsági adatlapjai csak a jelenlegi ciklusra vannak).")
    chan = ' Ülésmeghívó csatornaként: <a href="../feed/bizottsagok.xml">bizottsagok.xml</a> (az értesítések oldalán is).' if has_api else ""
    label = f'{inp["cycle"]}. ciklus · {hu_num(len(cm))} bizottság' + (f' · {hu_num(n_meet)} kitűzött ülés' if has_api else "")
    return page_head(f'Bizottságok · {inp["cycle"]}. ciklus · karzat', f'Az Országgyűlés bizottságai a {inp["cycle"]}. ciklusban: összetétel, elnök, tagok, a következő ülés meghívója.', 1 + inp["base_depth"],
                     feeds=[("../feed/bizottsagok.xml", f'karzat · bizottsági ülések meghívói · {inp["cycle"]}. ciklus')] if has_api else []) + \
        topbar(inp, [("bizottságok", None)], 1) + f"""
<div class="hero-h"><h1>Bizottságok</h1><small class="label" data-kz-text>{esc(label)}</small></div>
<p class="lede">{src}{chan}</p>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Bizottságok</span><span class="tag">név szerint</span></h2>
  <div class="filters"><input type="search" data-filter-table="biz" placeholder="név" aria-label="Szűrés névre" style="min-width:200px"><span class="n" id="bn" aria-live="polite"></span></div>
  <div class="tablewrap" tabindex="0"><table id="biz" data-page-size="50" data-counter="bn"><thead><tr><th scope="col">Bizottság</th><th scope="col">Elnök</th><th scope="col" class="num">Tag</th><th scope="col">Következő ülés</th></tr></thead><tbody>{"".join(rows) or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
</section>
""" + page_tail(inp, 1)


def build_committee_page(inp: dict, key: str, e: dict) -> str:
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    api = e.get("api") or {}
    def prow(p, role):
        c = colour.get(p.get("faction") or "", "#8a8a8a")
        return f'<tr><td>{_person_link(inp, p.get("azon"), p.get("name"))}</td><td><span class="pos"><i class="d" style="--c:{c}"></i>{esc(p.get("faction") or "—")}</span></td><td>{esc(role)}</td></tr>'
    now_panel = ""
    if api:
        now_rows = ((prow(api["chair"], "elnök") if api.get("chair") else "") + "".join(prow(p, "alelnök") for p in api.get("vice_chairs") or []) + "".join(prow(p, "tag") for p in api.get("members") or []))
        n_now = len(api.get("members") or []) + len(api.get("vice_chairs") or []) + (1 if api.get("chair") else 0)
        now_panel = (f'<section class="panel">{CORNERS}<h2><span data-kz-text>Mai összetétel</span><span class="tag">az API bizottsági adatlapja szerint · {n_now} fő</span></h2>'
                     f'<div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Név</th><th scope="col">Frakció</th><th scope="col">Tisztség</th></tr></thead><tbody>{now_rows or "<tr><td colspan=3>—</td></tr>"}</tbody></table></div></section>')
    hist = "".join(f'<tr><td>{_person_link(inp, m["azon"], m["name"])}{(" <span class=" + chr(34) + "sub" + chr(34) + ">" + esc(m["subcommittee"]) + "</span>") if m.get("subcommittee") else ""}</td>'
                   f'<td><span class="pos"><i class="d" style="--c:{colour.get(m["faction"] or "", "#8a8a8a")}"></i>{esc(m["faction"] or "—")}</span></td><td>{esc(m["role"] or "")}</td><td class="ts mono">{esc(m["from"] or "")}{" – " + esc(m["to"]) if m["to"] else " –"}</td></tr>' for m in e["members"])
    meta = " · ".join(x for x in [esc(api.get("type") or ""), ("alakult " + esc(api["created"])) if api.get("created") else "", esc(api["email"]) if api.get("email") else ""] if x)
    if api.get("next_meeting"):
        link = f' · <a href="{esc(ext_url(api["next_meeting_url"]))}" target="_blank" rel="noopener">meghívó ↗</a>' if api.get("next_meeting_url") and ext_url(api["next_meeting_url"]) else ""
        meet = f'<div class="hero-meta">Következő ülés: {esc(api["next_meeting"])}{link}</div>'
    elif api:
        meet = '<div class="hero-meta">Kitűzött ülés az API szerint most nincs.</div>'
    else:
        meet = ""
    parent = f'<div class="hero-meta">Albizottság — főbizottsága: {esc(api["parent"]["name"])}</div>' if api.get("parent") else ""
    subs_html = ""
    for sub in e.get("subs") or []:
        srows = ((prow(sub["chair"], "elnök") if sub.get("chair") else "") + "".join(prow(p, "alelnök") for p in sub.get("vice_chairs") or []) + "".join(prow(p, "tag") for p in sub.get("members") or []))
        subs_html += (f'<section class="panel">{CORNERS}<h2><span data-kz-text>Albizottság</span><span class="tag">{esc(sub["name"])}</span></h2>'
                      f'<div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Név</th><th scope="col">Frakció</th><th scope="col">Tisztség</th></tr></thead><tbody>{srows or "<tr><td colspan=3>—</td></tr>"}</tbody></table></div></section>')
    return page_head(f'{e["name"]} · {inp["cycle"]}. ciklus · karzat', f'{e["name"]}: összetétel, elnök és tagok, tagságtörténet a {inp["cycle"]}. ciklusban.', 1 + inp["base_depth"]) + \
        topbar(inp, [("bizottságok", "index.html"), (cut(e["name"], 40), None)], 1) + f"""
<div class="hero-h"><h1>{esc(e["name"])}</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus{(" · " + meta) if meta else ""}</small></div>
{parent}{meet}
{now_panel}
{subs_html}
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Tagságok a ciklusban</span><span class="tag">a képviselői adatlapok szerint · {len(e["members"])} tagsági sor</span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="50"><thead><tr><th scope="col">Név</th><th scope="col">Frakció</th><th scope="col">Tisztség</th><th scope="col">Időszak</th></tr></thead><tbody>{hist or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}bizottsag/{key}.html', f'{e["name"]} — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-bizottsag-{key}')}
""" + page_tail(inp, 1)


def committees_feed(inp: dict, updated: str, root: str) -> str:
    """feed/bizottsagok.xml — one entry per committee with a sitting announced (invitation date + URL), as the API shows it."""
    cdir = cycle_dir(inp["cycle"])
    ents = []
    for key, e in committee_roster(inp).items():
        api = e.get("api") or {}
        if not api.get("next_meeting"):
            continue
        link = f' · <a href="{fd.a(ext_url(api["next_meeting_url"]))}">meghívó</a>' if api.get("next_meeting_url") and ext_url(api["next_meeting_url"]) else ""
        html = f'<p><a href="{fd.a(root + cdir)}bizottsag/{fd.a(key)}.html">{fd._x(e["name"])}</a> · ülés: {fd._x(api["next_meeting"])}{link}</p>'
        ents.append(fd.entry(f'urn:karzat:{inp["cycle"]}:bizottsag:{key}:{api["next_meeting"]}', f'{e["name"]} — ülés {api["next_meeting"]}', f'{root}{cdir}bizottsag/{key}.html',
                             fd.rfc3339(f'{api["next_meeting"].replace("-", ".")}.00:00:00'), html))
    return fd.atom(f'urn:karzat:{inp["cycle"]}:bizottsagok', f'karzat · bizottsági ülések meghívói · {inp["cycle"]}. ciklus',
                   "Amelyik bizottságnak az API adatlapja kitűzött ülést mutat: a dátum és a meghívó. Az anyagok és a jegyzőkönyvek nincsenek az API-ban.",
                   f'{root}{cdir}feed/bizottsagok.xml', f'{root}{cdir}bizottsag/index.html', updated, ents)


# -- feeds ------------------------------------------------------------------------------------

def feed_vote(inp: dict, ts: str) -> dict:
    """The few fields a feed entry prints about a vote — the same view the pages use."""
    v = inp["by_ts"][ts]
    mo = v["motions"][0] if v.get("motions") else {}
    m = v.get("majority") or {}
    return {"ts": ts, "slug": v["slug"], "on_date": v["on_date"], "time": v.get("time"), "iromany": mo.get("iromany"), "title": mo.get("title"),
            "igen": v.get("igen"), "nem": v.get("nem"), "tartozkodott": v.get("tartozkodott"), "result": v.get("result_raw"),
            "rule_label": rule_short(m.get("rule")) if m.get("rule") else None, "needed": m.get("needed"), "base": m.get("base"), "margin": m.get("margin"),
            "kind": v.get("kind")}


def dissent_events(inp: dict) -> list[dict]:
    """Every roll call with at least one dissent, newest first: {vote, dissents}, dissenters ordered by faction then
    name — from the same alignment record the MP pages, the cohesion page and the CSVs print (tie = no plurality,
    quorum checks excluded)."""
    if "_dissent_events" in inp:
        return inp["_dissent_events"]
    st = inp["store"]
    order = {f["id"]: i for i, f in enumerate(inp["facs"])}
    by_ts: dict[str, list[dict]] = {}
    for key, rec in inp["alignment"]["per_mp"].items():
        azon = key if key in st["members"] else None
        name = st["members"][key]["name"] if azon else key
        for v in rec["votes"]:
            if v["align"] == "against":
                by_ts.setdefault(v["ts"], []).append({"azon": azon, "name": name, "faction": v["faction"], "position": v["position"], "plurality": v["faction_plurality"]})
    events = []
    for ts in reversed(inp["order"]):
        if ts in by_ts:
            events.append({"vote": feed_vote(inp, ts), "dissents": sorted(by_ts[ts], key=lambda d: (order.get(d["faction"], 999), name_key(d["name"])))})
    inp["_dissent_events"] = events
    return events


def channel_events(events: list[dict]) -> list[dict]:
    """The events as the channels carry them: without the independents — "független" is not a faction, so a vote
    against the other independents' plurality is not a dissent from a faction (the MP pages keep that number, labelled)."""
    out = []
    for e in events:
        ds = [d for d in e["dissents"] if d["faction"] != fd.INDEPENDENT]
        if ds:
            out.append({"vote": e["vote"], "dissents": ds})
    return out


def feed_updated(inp: dict) -> str:
    """The feed's <updated>: the sync stamp; failing that, the newest vote's time. Never the wall clock."""
    newest = max(inp["order"]) if inp["order"] else "2026.01.01.00:00:00"
    return fd.rfc3339_iso(inp["idx"].get("last_sync_at"), fd.rfc3339(newest))


def build_feed_page(inp: dict, events: list[dict], fac_counts: dict[str, int], n_independent: int = 0) -> str:
    """feed/index.html — Értesítések: what the channels are, how to use one, and every channel of the cycle."""
    cyc = inp["cycle"]
    closed = inp["closed"]
    n_votes = len(events); n_diss = sum(len(e["dissents"]) for e in events)
    fac_rows = "".join(f'<tr><td><span class="pos"><i class="d" style="--c:{colour}"></i>{esc(f)}</span></td><td class="num mono">{hu_num(n)}</td>'
                       f'<td class="mono"><a href="frakcio-{fd.slug(f)}.xml">frakcio-{fd.slug(f)}.xml</a></td></tr>'
                       for f, n, colour in ((f, fac_counts[f], next((x["colour"] for x in inp["facs"] if x["id"] == f), "#8a8a8a")) for f in fac_counts))
    latest = "".join(f'<tr><td class="ts mono"><a href="../szavazas/{esc(e["vote"]["slug"])}.html">{esc(e["vote"]["on_date"])} {esc(e["vote"]["time"] or "")}</a></td>'
                     f'<td>{esc(cut(" ".join(x for x in [e["vote"].get("iromany") or "", e["vote"].get("title") or ""] if x) or "Szavazás", 90))}</td>'
                     f'<td class="num mono">{len(e["dissents"])}</td><td>{esc(", ".join(sorted({d["faction"] for d in e["dissents"]})))}</td></tr>'
                     for e in events[:25])
    label = f'{cyc}. ciklus · Atom-csatornák · ' + ("lezárt ciklus, új tétel nem érkezik" if closed else "a szinkronnal frissülnek")
    lede = ("Ugyanazok a számok, mint az oldalakon, csatornaként: egy hírolvasó (RSS/Atom) a címre iratkozik fel, és minden frissítés után megkapja az újat. Nincs szerver, nincs fiók — a fájlok az oldal részei."
            if not closed else
            "Ugyanazok a számok, mint az oldalakon, csatornaként. Lezárt ciklus: a csatornák nem változnak — a ciklus utolsó napjainak tételeit adják, a teljes lista a CSV; böngészni valók, nem értesítésre.")
    how = ('<div class="hero-meta prose" style="margin-top:8px">Használat: a csatorna címét (a jobb gombbal másolva) a hírolvasóba kell beilleszteni — Feedly, NetNewsWire, Thunderbird, Miniflux mind ismeri az Atomot. '
           f'Egy csatornában az utolsó {fd.MIN_ENTRIES} tétel van, de legalább az utolsó {fd.RECENT_DAYS} szavazási nap mindegyike; a teljes lista a CSV. '
           'A tételek ideje a szavazásé, a csatorna frissítési ideje a szinkroné.' + (" A címlap csatornái mindig a folyó ciklust adják; a lezárt ciklusoké a ciklus saját könyvtárában marad." if not closed else "") + '</div>')
    indep = (f'<div class="hero-meta prose" style="margin-top:8px">A független képviselők nincsenek a csatornákban: nem frakció, így frakciótöbbség sincs, amitől eltérnének — a képviselőoldalak a többi függetlenhez mért számukat mutatják, feliratozva; a CSV-ben ott vannak ({hu_num(n_independent)} sor, „független” frakcióval).</div>'
             if n_independent else "")
    return page_head(f'Értesítések · {cyc}. ciklus · karzat', f'Atom-csatornák a {cyc}. ciklusról: különvélemények ciklusra, frakcióra és képviselőre, minden szavazás, és a heti összefoglalók képviselőnként és a ciklusra' + (" — a szinkronnal frissülnek." if not closed else " — lezárt ciklus, teljes lista."), 1 + inp["base_depth"],
                     feeds=[("kulonvelemeny.xml", f"karzat · különvélemények · {cyc}. ciklus"), ("szavazasok.xml", f"karzat · szavazások · {cyc}. ciklus"), ("heti.xml", f"karzat · a hét számokban · {cyc}. ciklus"), ("felszolalasok.xml", f"karzat · felszólalások szövege · {cyc}. ciklus")]) + \
        topbar(inp, [("értesítések", None)], 1) + f"""
<div class="hero-h"><h1>Értesítések</h1><small class="label" data-kz-text>{esc(label)}</small></div>
<p class="lede">{lede}</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Különvélemények</span><span class="tag">{hu_num(n_votes)} szavazás · {hu_num(n_diss)} különvélemény · <a href="../adatok/kulonvelemenyek.csv">CSV, mind</a></span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Kör</th><th scope="col">Mi van benne</th><th scope="col">Fájl</th></tr></thead><tbody>
    <tr><td>a ciklus</td><td>minden szavazás, ahol legalább egy képviselő a frakciója többségével szemben szavazott — szavazásonként egy tétel, a különvéleményekkel</td><td class="mono"><a href="kulonvelemeny.xml">kulonvelemeny.xml</a></td></tr>
    <tr><td>egy frakció</td><td>ugyanez, csak az adott frakció tagjainak különvéleményeivel</td><td class="mono">frakcio-…xml (lent)</td></tr>
    <tr><td>egy képviselő</td><td>a képviselő saját különvéleményei — a címe a képviselő oldalán is ott van</td><td class="mono"><a href="../kepviselo/index.html">kepviselo/&lt;azonosító&gt;.xml</a></td></tr>
  </tbody></table></div>
  <h2 style="margin-top:14px"><span data-kz-text>Heti összefoglalók</span><span class="tag">ülésnapos hetenként · <a href="../adatok/heti.csv">CSV, mind</a></span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Kör</th><th scope="col">Mi van benne</th><th scope="col">Fájl</th></tr></thead><tbody>
    <tr><td>egy képviselő</td><td>hetente: névsorban / leadott / frakciója ellen / érdemi felszólalásai (napirendi pont, fajta, hossz) — a címe a képviselő oldalán</td><td class="mono"><a href="../kepviselom/index.html">kepviselo/&lt;azonosító&gt;-heti.xml</a></td></tr>
    <tr><td>a ciklus</td><td>a hét számokban: szavazások, döntések, név szerinti szavazások, különvélemények, érdemi felszólalások, felszólalók</td><td class="mono"><a href="heti.xml">heti.xml</a></td></tr>
  </tbody></table></div>
  <h2 style="margin-top:14px"><span data-kz-text>Felszólalások szövege</span><span class="tag">kulcsszóra figyelni · <a href="../felszolalas/kereses.html">keresés a szövegekben</a></span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Kör</th><th scope="col">Mi van benne</th><th scope="col">Fájl</th></tr></thead><tbody>
    <tr><td>a ciklus</td><td>az érdemi felszólalások teljes jegyzőkönyvi szövege, a legfrissebb elöl (az utolsó napok tételei)</td><td class="mono"><a href="felszolalasok.xml">felszolalasok.xml</a></td></tr>
  </tbody></table></div>
  <h2 style="margin-top:14px"><span data-kz-text>Bizottsági ülések</span><span class="tag">meghívók az API bizottsági adatlapjairól · <a href="../bizottsag/index.html">bizottságok</a></span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Kör</th><th scope="col">Mi van benne</th><th scope="col">Fájl</th></tr></thead><tbody>
    <tr><td>a ciklus</td><td>amelyik bizottság adatlapja kitűzött ülést mutat: dátum és meghívó — anyagok, jegyzőkönyvek nincsenek az API-ban</td><td class="mono">{'<a href="bizottsagok.xml">bizottsagok.xml</a>' if inp["committees"] else "— (csak a jelenlegi ciklusra)"}</td></tr>
  </tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Ebben a csatornában az utolsó 200 érdemi felszólalás van, teljes szöveggel; a tétel ideje a nap és a napi sorrend (az API nem ad órát); szöveges CSV nincs, a lapok és a JSON-ok igen. Kulcsszóra így lehet figyelni: a hírolvasó szűrője vagy szabálya a tétel <em>tartalmára</em> — a címben csak nap, felszólaló és fajta áll (Miniflux: keep rule a tartalomra, Inoreader Pro: szabály, Thunderbird: üzenetszűrő a törzsre) — a szöveg teljes, ezért a szűrő mindent lát. Az oldal nem sorol témába és nem foglal össze: a találat a jegyzőkönyv szava.</div>
  <div class="hero-meta prose" style="margin-top:8px">{esc(fd.CAVEATS)}</div>{indep}{how}
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Frakciónként</span><span class="tag">különvélemények száma a ciklusban</span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Frakció</th><th scope="col" class="num">Különvélemény</th><th scope="col">Fájl</th></tr></thead><tbody>{fac_rows or '<tr><td colspan="3">—</td></tr>'}</tbody></table></div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Minden szavazás</span><span class="tag">a legfrissebb elöl · <a href="../adatok/szavazasok.csv">CSV, mind</a></span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Kör</th><th scope="col">Mi van benne</th><th scope="col">Fájl</th></tr></thead><tbody>
    <tr><td>a ciklus</td><td>a ciklus minden szavazása: tárgy, arányok, szükséges többség, eredmény; a titkos szavazás és a jelenlét megállapítása jelölve</td><td class="mono"><a href="szavazasok.xml">szavazasok.xml</a></td></tr>
  </tbody></table></div>
</section>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>A legutóbbi különvélemények</span><span class="tag">a csatorna első {min(25, n_votes)} tétele</span></h2>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Időpont</th><th scope="col">Tárgy</th><th scope="col" class="num">Különvélemény</th><th scope="col">Frakciók</th></tr></thead><tbody>{latest or '<tr><td colspan="4">Ebben a ciklusban nem volt.</td></tr>'}</tbody></table></div>
</section>
""" + page_tail(inp, 1)


# -- the MP digest: speeches, committees, sitting weeks -------------------------------------------

def hu_mmss(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    h, rem = divmod(int(seconds), 3600)
    m, s_ = divmod(rem, 60)
    return f"{h}:{m:02d}:{s_:02d}" if h else f"{m}:{s_:02d}"


def cycle_window(cycle: int) -> tuple[str, str | None]:
    """[first day, last day] of a cycle by CYCLE_STARTS; the current cycle is open-ended."""
    from karzat.normalise import CYCLE_STARTS
    start = CYCLE_STARTS[cycle]
    nxt = CYCLE_STARTS.get(cycle + 1)
    end = (_date.fromisoformat(nxt) - __import__("datetime").timedelta(days=1)).isoformat() if nxt else None
    return start, end


def committees_in_cycle(mp: dict, cycle: int) -> list[dict]:
    """The record's committee memberships that overlap the cycle, current ones first, then by start."""
    start, end = cycle_window(cycle)
    out = []
    for c in mp.get("committees") or []:
        fr, to = c.get("from") or "", c.get("to")
        if end and fr > end:
            continue
        if to and to < start:
            continue
        out.append(c)
    return sorted(out, key=lambda c: (c.get("to") is not None, c.get("to") or "", c.get("from") or ""), reverse=False)


def hu_hours(seconds: int | None) -> str:
    """A length a reader can hold: '3 óra 12 perc', '47 perc', '38 másodperc'."""
    if not seconds:
        return "—"
    h, rem = divmod(int(seconds), 3600)
    m = rem // 60
    if h:
        return f"{hu_num(h)} óra {m} perc" if m else f"{hu_num(h)} óra"
    return f"{m} perc" if m else f"{int(seconds)} másodperc"


def speaking_time(inp: dict) -> dict:
    """Time at the microphone — per member, per faction, and for the cycle — counting each speech once.

    The one rule that matters here is `reprint`. A speech held in a joint debate is listed again under every motion
    the debate covered, with the same recorded length, so adding the rows as they come counts the same minutes
    several times: measured across the cycles it overstates by 1.29× (cycle 43) to 6.68× (cycle 37), and unevenly
    by faction — in cycle 43 the largest group's share of the floor falls from 62% to 55% once the copies are
    dropped. Nothing on the site had summed these seconds before, which is exactly why the rule is enforced here,
    once, and pinned by a test rather than left to whoever writes the next page.

    `substantive` excludes what `normalise.SUBSTANTIVE_KINDS` calls procedural — chairing, announcements, the
    chair's result lines. Roughly half the rows and a tenth of the seconds, cycle by cycle: the chair speaks
    often and briefly. The exact shares are counted here (`technical_rows`, total − substantive) and the page
    prints those — a typed figure stood in this docstring and on eight pages for a month, and it was wrong."""
    if "_speaking" in inp:
        return inp["_speaking"]
    per_mp: dict[str, dict] = {}
    per_fac: dict[str, dict] = {}
    total = subtotal = counted = reprints = tech_rows = 0
    for r in (inp["speeches"] or {}).get("speeches") or []:
        if r.get("reprint"):
            reprints += 1
            continue
        secs = int(r.get("duration_s") or 0)
        if not secs:
            continue
        sub = not r.get("technical")
        total += secs
        subtotal += secs if sub else 0
        counted += 1
        if not sub:
            tech_rows += 1
        if r.get("azon"):
            e = per_mp.setdefault(r["azon"], {"seconds": 0, "substantive": 0, "speeches": 0,
                                              "sub_speeches": 0, "kinds": {}, "name": None, "faction": None})
            e["seconds"] += secs
            e["substantive"] += secs if sub else 0
            e["speeches"] += 1
            # the per-speaker view the Szónokok table draws: substantive time by the record's own kind label
            # (vezérszónoki felszólalás, kétperces…), because "who spoke how much" is only comparable within a
            # role and the kind is where the record names the role
            if sub:
                e["sub_speeches"] += 1
                if r.get("kind"):
                    e["kinds"][r["kind"]] = e["kinds"].get(r["kind"], 0) + secs
            e["name"] = e["name"] or r.get("name")
            if r.get("faction"):
                e["faction"] = r["faction"]
        if r.get("faction"):
            f = per_fac.setdefault(r["faction"], {"seconds": 0, "substantive": 0, "speeches": 0})
            f["seconds"] += secs
            f["substantive"] += secs if sub else 0
            f["speeches"] += 1
    inp["_speaking"] = {"per_mp": per_mp, "per_faction": per_fac, "total": total, "substantive": subtotal,
                        "rows_counted": counted, "reprints_skipped": reprints, "technical_rows": tech_rows}
    return inp["_speaking"]


def speaking_panel(inp: dict) -> str:
    """The cycle's floor time, faction by faction — the share of the microphone, next to the share of the seats."""
    sp = speaking_time(inp)
    if not sp["total"]:
        return ""
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    seats = dict(Counter(m.get("faction") for m in inp["mps"].values() if m.get("faction")))
    n_seats = sum(seats.values()) or 1
    rows = sorted(sp["per_faction"].items(), key=lambda kv: -kv[1]["seconds"])
    # whoever spoke without a faction — the President opening a sitting, a minister without a mandate — so the
    # column adds up to the whole floor instead of leaving a silent remainder
    rest = sp["total"] - sum(e["seconds"] for _, e in rows)
    if rest > 0:
        rows.append(("frakció nélkül", {"seconds": rest, "substantive": 0,
                                        "speeches": sp["rows_counted"] - sum(e["speeches"] for _, e in rows)}))
    trs, bar = [], []
    for fac, e in rows:
        share = e["seconds"] / sp["total"]
        seat_share = seats.get(fac, 0) / n_seats
        bar.append(f'<i style="--w:{100 * share:.2f}%;background:{colour.get(fac, "#8a8a8a")}" title="{esc(fac)}: {esc(hu_hours(e["seconds"]))}"></i>')
        trs.append(f'<tr><td><span class="pos"><i class="d" style="--c:{colour.get(fac, "#8a8a8a")}"></i>{esc(fac)}</span></td>'
                   f'<td class="num mono">{esc(hu_hours(e["seconds"]))}</td><td class="num mono">{100 * share:.0f}%</td>'
                   f'<td class="num mono">{(f"{100 * seat_share:.0f}%" if seats.get(fac) else "—")}</td>'
                   f'<td class="num mono">{hu_num(e["speeches"])}</td></tr>')
    return (f'<section class="panel">{CORNERS}'
            f'<h2><span data-kz-text>Mennyit beszéltek</span><span class="tag">{esc(hu_hours(sp["total"]))} · ebből érdemi {esc(hu_hours(sp["substantive"]))}</span></h2>'
            f'{transcript_note(inp)}'
            f'<div class="paybar">{"".join(bar)}</div>'
            f'<div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Frakció</th><th class="num">Idő</th>'
            f'<th class="num">A mikrofonból</th><th class="num">A helyekből</th><th class="num">Felszólalás</th></tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table></div>'
            f'<div class="hero-meta">Az idő a jegyzőkönyvből jön: ott rögzítik, meddig tartott egy felszólalás. '
            f'Minden felszólalást egyszer számolunk. Ez azért fontos, mert amikor több iromány vitáját közösen tartják meg, '
            f'a felszólalások listája ugyanazt a felszólalást minden érintett irományhoz újra kiírja, ugyanazzal az idővel. '
            f'Ebben a ciklusban {hu_num(sp["reprints_skipped"])} ilyen másolat van — ezeket nem adjuk hozzá még egyszer. '
            f'„Érdemi”: ebbe nem számít bele az ülésvezetés, a bejelentés, és az sem, amikor az elnök kihirdeti a szavazás '
            f'eredményét. Sok ilyen sor van — a soroknak {hu_dec(100 * sp["technical_rows"] / (sp["rows_counted"] or 1), 0)} százaléka —, '
            f'de az időnek csak {hu_dec(100 * (sp["total"] - sp["substantive"]) / (sp["total"] or 1), 0)} százalékát adja: az elnök sokszor '
            f'szólal meg, de röviden.</div></section>')


def speeches_by_mp(inp: dict) -> dict[str, list[dict]]:
    """azon → the MP's speech rows, newest first (memoised)."""
    if "_sp_by_mp" in inp:
        return inp["_sp_by_mp"]
    out: dict[str, list[dict]] = {}
    for r in (inp["speeches"] or {}).get("speeches") or []:
        if r.get("azon"):
            out.setdefault(r["azon"], []).append(r)
    for rows in out.values():
        rows.sort(key=lambda r: (r["date"] or "", r["order"]), reverse=True)
    inp["_sp_by_mp"] = out
    return out


def sitting_weeks(inp: dict) -> list[dict]:
    """The cycle's sitting days grouped into calendar weeks (Monday–Sunday), newest first:
    {key: '2026-W33', from, to (the first and last sitting day of the week), days: [...], label}."""
    if "_weeks" in inp:
        return inp["_weeks"]
    # Only sittings that have happened. The API's list also carries the days the House has announced, and a
    # week made of an announced day was published as "the most recent sitting week" on every MP's page, with
    # "0 / 0" under it — a sitting that had not taken place, reported as one everybody had missed. The cut is
    # the derive's own date, the same "now" the freshness sentence uses to call those days announced.
    today = datetime.fromisoformat(inp["idx"]["derived_at"]).astimezone(BUDAPEST).date().isoformat() \
        if inp["idx"].get("derived_at") else None
    numbered = [d for d in inp["idx"].get("sitting_days") or []
                if d.get("date") and (today is None or d["date"] <= today)]
    days = sorted({d["date"] for d in numbered})
    if not days:                                                                # no ulesnap for the cycle: weeks from the votes' dates
        days = sorted({inp["by_ts"][t]["on_date"] for t in inp["order"]})
    weeks: dict[str, list[str]] = {}
    for d in days:
        y, w, _ = _date.fromisoformat(d).isocalendar()
        weeks.setdefault(f"{y}-W{w:02d}", []).append(d)
    # "ülésnap" is the API's numbered sitting: two sittings can share a date (a rendes and a rendkívüli), so the count
    # per week is by number, not by distinct date
    per_week_n: dict[str, int] = {}
    for d in numbered:
        y, w, _ = _date.fromisoformat(d["date"]).isocalendar()
        per_week_n[f"{y}-W{w:02d}"] = per_week_n.get(f"{y}-W{w:02d}", 0) + 1
    out = []
    for key in sorted(weeks, reverse=True):
        ds = weeks[key]
        out.append({"key": key, "from": ds[0], "to": ds[-1], "days": ds, "ulnaps": per_week_n.get(key, len(ds)), "label": hu_span(ds[0], ds[-1])})
    inp["_weeks"] = out
    return out


def hu_span(a: str, b: str) -> str:
    """'2026. augusztus 10–11.' / '2026. július 27. – augusztus 2.' / one day '2026. augusztus 11.'"""
    if a == b:
        return hu_date(a)
    ya, ma, da = a.split("-"); yb, mb, db = b.split("-")
    if ya == yb and ma == mb:
        return f"{ya}. {HU_MONTHS[int(ma)-1]} {int(da)}–{int(db)}."
    if ya == yb:
        return f"{ya}. {HU_MONTHS[int(ma)-1]} {int(da)}. – {HU_MONTHS[int(mb)-1]} {int(db)}."
    return f"{hu_date(a)} – {hu_date(b)}"


def week_of(inp: dict, on_date: str) -> str | None:
    y, w, _ = _date.fromisoformat(on_date).isocalendar()
    return f"{y}-W{w:02d}"


def week_digests(inp: dict) -> dict[str, dict]:
    """Per sitting week: the cycle's numbers and every MP's — one pass over the alignment record and the speeches.
    week key → {"cycle": {roll_calls, votes, decisions, dissents, speeches, speakers}, "mps": {azon: {in_roll, cast, against, speeches: [rows]}}}"""
    if "_digests" in inp:
        return inp["_digests"]
    weeks = sitting_weeks(inp)
    by_key = {w["key"]: {"week": w, "cycle": {"roll_calls": 0, "votes": 0, "decisions": 0, "dissents": 0, "speeches": 0, "speakers": set()}, "mps": {}} for w in weeks}
    st = inp["store"]
    for ts in inp["order"]:
        v = inp["by_ts"][ts]
        k = week_of(inp, v["on_date"])
        if k not in by_key:
            by_key[k] = {"week": {"key": k, "from": v["on_date"], "to": v["on_date"], "days": [v["on_date"]], "ulnaps": 1, "label": hu_span(v["on_date"], v["on_date"])},
                         "cycle": {"roll_calls": 0, "votes": 0, "decisions": 0, "dissents": 0, "speeches": 0, "speakers": set()}, "mps": {}}
        c = by_key[k]["cycle"]
        c["votes"] += 1
        c["decisions"] += 1 if v.get("kind") == "dontes" else 0
        c["roll_calls"] += 1 if st["positions"].get(ts) else 0
    for azon, rec in inp["alignment"]["per_mp"].items():
        for vv in rec["votes"]:
            k = week_of(inp, inp["by_ts"][vv["ts"]]["on_date"])
            m = by_key[k]["mps"].setdefault(azon, {"in_roll": 0, "cast": 0, "against": 0, "independent": False, "speeches": []})
            m["in_roll"] += 1
            if vv["position"] in CAST:
                m["cast"] += 1
            if vv["faction"] == fd.INDEPENDENT:
                m["independent"] = True                        # no faction that week: "frakciója ellen" is not a number for them
            elif vv["align"] == "against":
                m["against"] += 1
                by_key[k]["cycle"]["dissents"] += 1
    for r in (inp["speeches"] or {}).get("speeches") or []:
        if r["technical"] or not r.get("date"):
            continue
        k = week_of(inp, r["date"])
        if k not in by_key:
            continue
        by_key[k]["cycle"]["speeches"] += 1                    # every substantive speech of the week, non-MPs included
        by_key[k]["cycle"]["speakers"].add(r.get("azon") or r.get("speaker_label"))
        if r.get("azon"):
            m = by_key[k]["mps"].setdefault(r["azon"], {"in_roll": 0, "cast": 0, "against": 0, "independent": False, "speeches": []})
            m["speeches"].append(r)
    for d in by_key.values():
        d["cycle"]["speakers"] = len(d["cycle"]["speakers"])
    inp["_digests"] = by_key
    return by_key


def speeches_cover(inp: dict, week: dict) -> bool:
    """Do the loaded speech lists reach this week's last sitting day? (The lists may lag the votes; then the week's
    speech count is unknown, not zero.)"""
    sp = inp["speeches"]
    return bool(sp and sp.get("as_of") and sp["as_of"] >= week["to"])


def digest_line(m: dict | None, roll_calls: int, speeches_known: bool = True) -> str:
    """One MP's week in label form (no suffixes on numerals): névsorban 12 / 14 · leadott 11 · frakciója ellen 1 · felszólalás 2.
    An independent has no faction plurality: 'frakciója ellen —'. When the speech lists do not cover the week: 'felszólalás —'."""
    sp = (str(len(m["speeches"])) if m else "0") if speeches_known else "—"
    if not m:
        return f"névsorban 0 / {roll_calls} · felszólalás {sp}"
    against = "—" if m.get("independent") else str(m["against"])
    return f"névsorban {m['in_roll']} / {roll_calls} · leadott {m['cast']} · frakciója ellen {against} · felszólalás {sp}"


def digest_html(inp: dict, m: dict | None, roll_calls: int, root: str = "../", speeches_known: bool = True) -> str:
    """The week's numbers, then the speeches as a list (agenda item · kind · length)."""
    html = f"<p>{esc(digest_line(m, roll_calls, speeches_known))}</p>"
    if not speeches_known:
        html += "<p>A felszólalás-listák erre a hétre nincsenek betöltve.</p>"
    if m and m["speeches"]:
        items = "".join(f'<li>{esc(r["date"])} · {esc(cut(r["event"] or "—", 120))} — {esc(r["kind"] or "")}{" · " + hu_mmss(r["duration_s"]) if r.get("duration_s") else ""}</li>'
                        for r in sorted(m["speeches"], key=lambda r: (r["date"], r["order"])))
        html += f"<ul>{items}</ul>"
    return html


def week_end_stamp(inp: dict, w: dict, updated: str) -> str:
    """An entry's <updated>: the week's last sitting day (end of day) — for the newest week the sync stamp, since it may
    still be growing."""
    if w is sitting_weeks(inp)[0] and not inp["closed"]:
        return updated
    return fd.rfc3339(w["to"].replace("-", ".") + ".23:59:59")


def mp_weekly_feed(inp: dict, azon: str, updated: str, root: str) -> str:
    """kepviselo/<azon>-heti.xml — one entry per sitting week: the MP's numbers and speeches, newest first."""
    mp = inp["mps"][azon]
    dg = week_digests(inp)
    cdir = cycle_dir(inp["cycle"])
    m_from, m_to = mp.get("mandate_from") or "", mp.get("mandate_to")
    weeks = [w for w in sitting_weeks(inp) if not (w["to"] < m_from or (m_to and w["from"] > m_to))]     # the mandate's weeks only
    ents = []
    for w in fd.recent(weeks, lambda w: w["to"]):
        d = dg.get(w["key"]) or {}
        m = (d.get("mps") or {}).get(azon)
        rc = (d.get("cycle") or {}).get("roll_calls", 0)
        known = speeches_cover(inp, w)
        if m and not m["in_roll"] and mp.get("faction") == fd.INDEPENDENT:
            m = dict(m, independent=True)
        title = f'{mp["name"]} · {w["label"]} — {digest_line(m, rc, known)}'
        ents.append(fd.entry(f'urn:karzat:{inp["cycle"]}:heti:{azon}:{w["key"]}', title, f'{root}{cdir}kepviselo/{azon}.html', week_end_stamp(inp, w, updated),
                             digest_html(inp, m, rc, root, known)))
    return fd.atom(f'urn:karzat:{inp["cycle"]}:heti:{azon}', f'karzat · {mp["name"]} — heti összefoglaló · {inp["cycle"]}. ciklus',
                   "Hetente, ülésnapos hetekre: hány név szerinti szavazás névsorában szerepelt, hányat adott le, hányat a frakciója többségével szemben, "
                   "és az érdemi felszólalásai (napirendi pont, fajta, hossz). Számok a napi listákból; az oldal nem ítél.",
                   f'{root}{cdir}kepviselo/{azon}-heti.xml', f'{root}{cdir}kepviselo/{azon}.html', updated, ents)


def cycle_weekly_feed(inp: dict, updated: str, root: str) -> str:
    """feed/heti.xml — the cycle week by week: votes, decisions, roll calls, dissents, speeches, speakers."""
    dg = week_digests(inp)
    cdir = cycle_dir(inp["cycle"])
    ents = []
    for w in fd.recent(sitting_weeks(inp), lambda w: w["to"]):
        c = (dg.get(w["key"]) or {}).get("cycle") or {}
        sp_txt = (f'{c.get("speeches", 0)} érdemi felszólalás {c.get("speakers", 0)} felszólalótól' if speeches_cover(inp, w) else "felszólalás-lista nincs betöltve")
        line = (f'{w["ulnaps"]} ülésnap · {c.get("votes", 0)} szavazás ({c.get("decisions", 0)} döntés, {c.get("roll_calls", 0)} név szerinti) · '
                f'{c.get("dissents", 0)} különvélemény · {sp_txt}')
        html = f'<p><a href="{root}{cdir}index.html">{esc(w["label"])}</a> · {esc(line)}</p>'
        ents.append(fd.entry(f'urn:karzat:{inp["cycle"]}:heti:{w["key"]}', f'{w["label"]} — {line}', f'{root}{cdir}index.html', week_end_stamp(inp, w, updated), html))
    return fd.atom(f'urn:karzat:{inp["cycle"]}:heti', f'karzat · a hét számokban · {inp["cycle"]}. ciklus',
                   "Ülésnapos hetenként: szavazások, döntések, név szerinti szavazások, különvélemények (frakciótagoké; a függetleneké nem számít), érdemi felszólalások és felszólalók (nem képviselőkkel együtt). Számok, az oldal nem ítél.",
                   f'{root}{cdir}feed/heti.xml', f'{root}{cdir}index.html', updated, ents)


# -- speech texts: pages, day lists, the prefix index, the channel ---------------------------------

def speech_id(r: dict) -> str:
    return f'{r["ulnap"]}-{r["seq"]}'


def fold_tokens(text: str) -> list[str]:
    """Search tokens: accents folded, lower-case, [a-z0-9]{3,} — the same rule the page's script applies to the query."""
    import unicodedata
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).lower()
    return re.findall(r"[a-z0-9]{3,}", folded)


def speech_has_page(inp: dict, r: dict, texts: dict | None = None) -> bool:
    """A page of its own for every substantive speech in the live cycles; in an archive cycle only where the record's
    text is loaded — the lists alone would be tens of thousands of near-empty pages per cycle."""
    if not inp["archive"]:
        return True
    texts = texts if texts is not None else ((inp["texts"] or {}).get("texts") or {})
    return speech_id(r) in texts


def speech_href(inp: dict, r: dict, up: str = "", texts: dict | None = None) -> str:
    """Link target of a speech row from a page `up` levels away from felszolalas/ (own page or the day-page anchor)."""
    sid = speech_id(r)
    return f"{up}{sid}.html" if speech_has_page(inp, r, texts) else f"{up}nap{r['ulnap']}.html#s{sid}"


def paged_speech_ids(inp: dict) -> set[str]:
    """The speech ids that this build actually writes a page for.

    Not the same as "every speech in the cycle", and the difference was a live defect: a motion record's event log
    linked every reference it carried, but the cycle holds 4,361 addressable speech rows and only the substantive
    ones get a page — 1,957 here — so 990 links on the motion pages pointed at files that were never written.

    `speech_has_page` cannot be the gate. It answers "should this row get a page", and for a live cycle it answers
    yes unconditionally (:3441), which is the same wrong answer. The gate has to be the set the writer iterates,
    which is what this returns. Memoised on the inputs because the caller is inside a per-motion loop."""
    if "_paged_sids" not in inp:
        tm = (inp["texts"] or {}).get("texts") or {}
        inp["_paged_sids"] = {speech_id(r) for r in substantive_rows(inp) if speech_has_page(inp, r, tm)}
    return inp["_paged_sids"]


def substantive_rows(inp: dict) -> list[dict]:
    """The cycle's substantive, non-reprint speech rows in the days' order (the ones that get a page and a search entry)."""
    if "_sub_rows" in inp:
        return inp["_sub_rows"]
    rows = [r for r in ((inp["speeches"] or {}).get("speeches") or []) if not r["technical"] and r.get("seq") is not None]
    rows.sort(key=lambda r: (r["date"] or "", r["ulnap"] or 0, r["order"]))
    inp["_sub_rows"] = rows
    return rows


def speech_search_index(inp: dict) -> tuple[list[list], dict[str, dict[str, list[int]]]]:
    """meta (one compact row per substantive speech, chronological — its position is the id the shards use) and the
    shards: first two letters of the token → {token: [ids]}. Only speeches with a fetched text carry tokens; the others
    are in the meta (they list, they do not match)."""
    texts = (inp["texts"] or {}).get("texts") or {}
    meta: list[list] = []
    shards: dict[str, dict[str, list[int]]] = {}     # token -> [doc, tf, doc, tf, …]
    for i, r in enumerate(substantive_rows(inp)):
        sid = speech_id(r)
        t = texts.get(sid)
        azon = (t or {}).get("azon") or r.get("azon")               # the payload's own id first, the list's resolution otherwise
        toks = fold_tokens(" ".join(t["paragraphs"])) if t else []
        meta.append([sid, r["date"], r.get("name") or r.get("speaker_label") or "—", azon if azon in inp["mps"] else None, r.get("kind"), cut(r.get("event") or "", 90),
                     hu_mmss(r["duration_s"]) if r.get("duration_s") else None, len(toks)])
        if not t:
            continue
        # How often, not merely whether. The postings used to be a set of document ids, which is all a boolean
        # AND needs and all the page could do with them: match every term, then order by date. Measured against
        # 492 queries the record supplies its own answers to, that search finds 7.7% of the right speeches in
        # its first ten. The same terms scored by BM25 find 40.6% — the count is what the ranking is made of.
        # (Both are cycle 42's, from scripts/bench_search.py. An earlier draft of these comments said
        # 43.8%, which came from a six-character stemmer that never shipped, and the page copied it.)
        from collections import Counter as _C
        for tok, tf in _C(toks).items():
            shards.setdefault(tok[:2], {}).setdefault(tok, []).extend((i, min(tf, 255)))
    # a two-letter shard past the size limit is split into three-letter shards; a stub tells the script where to look
    out: dict[str, dict] = {}
    for key, toks in shards.items():
        size = sum(len(k) + 4 + 4 * len(v) for k, v in toks.items())        # a rough JSON byte estimate
        if size > SHARD_LIMIT:
            out[key] = {"__split": 1}
            for k, v in toks.items():
                out.setdefault(k[:3], {})[k] = v
        else:
            out[key] = toks
    return meta, out


# Bumped whenever the shape of a posting list or a meta row changes, because both are cached for a
# day and the script that reads them for five minutes. The version is in the path, not in the file:
# a marker inside would still be fetched from the stale cache that holds the old shape.
SEARCH_INDEX_DIR = "idx2"
SEARCH_META = "meta2.json"

SHARD_LIMIT = 250_000      # bytes of JSON, roughly; above it a first-two-letters shard is split by the third letter


def build_speech_page(inp: dict, r: dict, text: dict | None, prev_r: dict | None, next_r: dict | None, bs: dict | None) -> str:
    """felszolalas/<ülésnap>-<sorszám>.html — one speech: who, when, on what, the record's text."""
    sid = speech_id(r)
    who = r.get("name") or r.get("speaker_label") or "—"
    azon = (text or {}).get("azon") or r.get("azon")               # the payload's own id first
    who_html = f'<a href="../kepviselo/{esc(azon)}.html">{esc(who)}</a>' if azon and azon in inp["mps"] else esc(who)
    fac = f' ({esc(r["faction"])})' if r.get("faction") else ""
    role = (text or {}).get("position") or r.get("role")
    label = " · ".join(x for x in [esc(r["date"] or ""), f'{r["ulnap"]}. ülésnap', esc(r.get("kind") or ""), hu_mmss(r["duration_s"]) if r.get("duration_s") else "", esc(role or "")] if x)
    # the agenda item, with links to the bills it names when the cycle has their pages
    ev = r.get("event") or "—"
    ev_html = esc(ev)
    if bs:
        for num in (r.get("iromany") or "").split(" · "):
            n_, _ = an.bill_key(num) if num else (None, None)
            if n_ is not None and n_ in bs:
                ev_html = ev_html.replace(esc(num), f'<a href="../iromany/{n_}.html">{esc(num)}</a>', 1)
    if text and text.get("paragraphs"):
        body = '<div class="speech">' + "".join(f"<p>{esc(x)}</p>" for x in text["paragraphs"]) + "</div>"
        tag = f'{hu_num(text["chars"])} karakter · {len(text["paragraphs"])} bekezdés · <a href="{esc(sid)}.json">JSON</a>'
    else:
        body = '<div class="hero-meta">A szöveg nincs betöltve.</div>'
        tag = f'<a href="{esc(sid)}.json">JSON</a>'
    nav = ('<div class="pager">' + (f'<a href="{esc(speech_id(prev_r))}.html">← {esc(prev_r.get("name") or prev_r.get("speaker_label") or "")} · {esc(cut(prev_r.get("event") or "", 50))}</a>' if prev_r else "<span></span>")
           + (f'<a href="{esc(speech_id(next_r))}.html">{esc(next_r.get("name") or next_r.get("speaker_label") or "")} · {esc(cut(next_r.get("event") or "", 50))} →</a>' if next_r else "<span></span>") + "</div>")
    # 23,919 speech pages shared a title with at least one other, nineteen of them on one string: the same
    # member, the same day, the same kind of speech. In a search result or a row of browser tabs those pages
    # are indistinguishable, and the thing that tells them apart — what was being debated — was already in
    # the description one line below. The bill number where the item names one, the agenda item otherwise,
    # and the sequence number as the last resort, because two speeches can share even that.
    # The bill number is what the speech was about; the sequence number is which speech it was. Both are
    # needed: a long committee debate can have the same member speaking thirteen times on the same bill on
    # the same day, and "Jámbor András Imre · 2022-10-26 · T/1620 · felszólalás" was thirteen pages with one
    # name between them. The sequence is the record's own numbering of the day and is already in the address.
    subject = (r.get("iromany") or "").split(" · ")[0].strip() or cut(r.get("event") or "", 40)
    mark = (f' · {subject}' if subject else "") + (f' · {r["seq"]}.' if r.get("seq") is not None else "")
    return page_head(f'{who} · {r["date"]}{mark} · {cut(r.get("kind") or "felszólalás", 40)}{" · " + str(inp["cycle"]) + ". ciklus" if inp["closed"] else ""} · karzat',
                     f'{who}{fac} felszólalása {r["date"]}: {r.get("kind") or ""} — {cut(ev, 120)}. Az Országgyűlés jegyzőkönyvi szövege.', 1 + inp["base_depth"]) + \
        topbar(inp, [("felszólalások", "index.html"), (f'{r["ulnap"]}. ülésnap', f'nap{r["ulnap"]}.html'), (f'{r["seq"]}.', None)], 1) + f"""
<div class="hero-h"><h1>{who_html}{fac}</h1><small class="label">{label}</small></div>
<p class="hero-meta">napirendi pont: {ev_html}</p>
{f'<p class="hero-meta">{esc(r.get("kind") or "")}: {esc(KIND_DEFS[r["kind"]])}</p>' if r.get("kind") in KIND_DEFS else ""}
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Szöveg</span><span class="tag">{tag}</span></h2>
  {body}
  <div class="hero-meta prose" style="margin-top:10px">A jegyzőkönyv szövege, ahogy az Országgyűlés Web API-ja adja (felszolalas), a formázás nélkül. Nem összefoglaló.</div>
</section>
{nav}
{cite_html(inp, f'{cycle_dir(inp["cycle"])}felszolalas/{sid}.html', f'{who} — {r["date"]}, {r.get("kind") or "felszólalás"}', f'{inp["cycle"]}-felszolalas-{sid}', json_href=f"{sid}.json")}
""" + page_tail(inp, 1)


def build_day_page(inp: dict, ulnap: int, day_rows: list[dict], texts: dict) -> str:
    """felszolalas/nap<N>.html — one sitting day's list, in order, grouped by agenda item; procedural rows dimmed."""
    date = next((r["date"] for r in day_rows if r.get("date")), None)
    groups: list[tuple[str, list[dict]]] = []
    for r in sorted(day_rows, key=lambda r: r["order"]):
        ev = r.get("event") or "—"
        if not groups or groups[-1][0] != ev:
            groups.append((ev, []))
        groups[-1][1].append(r)
    trs = []
    # One speech listed under several agenda items is printed under each of them, and each printing carried
    # the same row id — `s1-38` twenty-one times on one day. A duplicate id makes `#s1-38` land wherever the
    # browser feels like, which is the anchor every link to a speech on this page uses. The first printing is
    # the canonical one and keeps the id; the rest are the same speech seen again and are marked `reprint`.
    seen_ids: set[str] = set()
    for ev, rows in groups:
        trs.append(f'<tr class="grp"><td colspan="5"><b>{esc(ev)}</b></td></tr>')
        for r in rows:
            sid = speech_id(r)
            anchor = f' id="s{esc(sid)}"' if sid not in seen_ids else ' data-reprint="1"'
            seen_ids.add(sid)
            sub = not r["technical"] and r.get("seq") is not None
            who = r.get("name") or r.get("speaker_label") or "—"
            az = ((texts.get(sid) or {}).get("azon") if sub else None) or r.get("azon")
            who_html = f'<a href="../kepviselo/{esc(az)}.html">{esc(who)}</a>' if az and az in inp["mps"] else esc(who)
            link = (f'<a href="{esc(sid)}.html">{"szöveg" if sid in texts else "lap"}</a>' if speech_has_page(inp, r, texts) else "") if sub else ""
            trs.append(f'<tr{anchor} data-sub="{1 if sub else 0}"{" class=dim" if not sub else ""}><td class="num mono">{r["seq"] if r.get("seq") is not None else ""}</td><td>{who_html}{(" <span class=" + chr(34) + "sub" + chr(34) + ">" + esc(r["faction"]) + "</span>") if r.get("faction") else ""}</td>'
                       f'<td>{def_term(r.get("kind") or "", DAY_KIND_DEFS)}{(" <span class=" + chr(34) + "sub" + chr(34) + ">" + esc(r["role"]) + "</span>") if r.get("role") else ""}</td><td class="num mono">{hu_mmss(r["duration_s"]) if r.get("duration_s") else ""}</td><td class="mono">{link}</td></tr>')
    n_sub = sum(1 for r in day_rows if not r["technical"])
    return page_head(f'{r["ulnap"]}. ülésnap · {date} · felszólalások{" · " + str(inp["cycle"]) + ". ciklus" if inp["closed"] else ""} · karzat', f'Az Országgyűlés {date} ({ulnap}. ülésnap) felszólalásai napirendi pontonként, sorban.', 1 + inp["base_depth"]) + \
        topbar(inp, [("felszólalások", "index.html"), (f'{ulnap}. ülésnap', None)], 1) + f"""
<div class="hero-h"><h1>{ulnap}. ülésnap</h1><small class="label" data-kz-text>{esc(hu_date(date)) if date else "—"} · {hu_num(len(day_rows))} sor · {hu_num(n_sub)} érdemi felszólalás</small></div>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>A nap sorban</span><span class="tag">napirendi pontonként · az eljárási sorok halványan</span></h2>
  <div class="filters" role="group" aria-label="Szűrés"><button type="button" data-rowf="all" data-table="day" class="on">minden sor</button><button type="button" data-rowf="data-sub:1" data-table="day">csak érdemi</button><input type="search" data-filter-table="day" placeholder="név, tárgy, fajta" aria-label="Szűrés" style="min-width:160px"></div>
  <div class="tablewrap" tabindex="0"><table id="day"><thead><tr><th scope="col" class="num">Sorszám</th><th scope="col">Felszólaló</th><th scope="col">Fajta</th><th scope="col" class="num">Hossz</th><th scope="col">Lap</th></tr></thead><tbody>{"".join(trs)}</tbody></table></div>
  {def_glossary(sorted((k, DAY_KIND_DEFS.get(k)) for k in {r.get("kind") for r in day_rows if r.get("kind")}), "Mit jelentenek a jogcímek és a bejelentések?")}
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}felszolalas/nap{ulnap}.html', f'{ulnap}. ülésnap — {hu_date(date) if date else ""}', f'{inp["cycle"]}-nap{ulnap}')}
""" + page_tail(inp, 1)


def search_bench_sentence(inp: dict) -> str:
    """What the bench measured, in a sentence, from the file it wrote.

    These two figures were typed into the page from a run I did by hand with a different tokeniser, and they
    had drifted three points before anybody read them — in a project that gates its README on exactly this
    mistake. A page does not get told what it scores; it looks it up."""
    cyc = inp["cycle"]
    all_b = (inp.get("search_bench") or {}).get("cycles") or {}
    b = all_b.get(str(cyc)) or {}
    if not b:                                    # a cycle with too few bills to ask about borrows the largest
        cyc = max((int(k) for k in all_b), key=lambda k: all_b[str(k)]["questions"], default=0)
        b = all_b.get(str(cyc)) or {}
    if not b:
        return ("a változás mérése a <span class=\"mono\">scripts/bench_search.py</span> paranccsal "
                "reprodukálható.")
    return (f'a {cyc}. ciklus {hu_num(b["questions"])} kérdésén mérve — egy iromány tárgya a kérdés, a '
            f'hozzá benyújtott felszólalások a jó válaszok — az a keresés az első tíz találat közé a jó '
            f'felszólalást az esetek {hu_dec(100 * b["was"]["recall10"], 1)}%-ában tette be, ez pedig '
            f'{hu_dec(100 * b["now"]["recall10"], 1)}%-ában '
            f'(<span class="mono">scripts/bench_search.py</span>).')


def build_speech_search_page(inp: dict, n_meta: int, n_texts: int) -> str:
    """felszolalas/kereses.html — a box over the fetched speech texts of the cycle."""
    bench_txt = search_bench_sentence(inp)
    return page_head(f'Keresés a felszólalásokban · {inp["cycle"]}. ciklus · karzat', f'Szókeresés a {inp["cycle"]}. ciklus felszólalásainak jegyzőkönyvi szövegében: előtag szerint, ékezet nélkül is; a találatok szövegrészlettel.', 1 + inp["base_depth"]) + \
        topbar(inp, [("felszólalások", "index.html"), ("keresés", None)], 1) + f"""
<div class="hero-h"><h1>Keresés a felszólalásokban</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {hu_num(n_meta)} érdemi felszólalás · {hu_num(n_texts)} szöveg betöltve</small></div>
{transcript_note(inp)}
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Keresés</span><span class="tag">szó eleje szerint · ékezet nélkül is · relevancia szerint rendezve</span></h2>
  <div class="filters"><input id="spq" type="search" placeholder="pl. oktatás · MÁV · vasút · adó" aria-label="Keresés a szövegekben" autofocus style="min-width:min(100%,420px)"><span class="n" id="spn" aria-live="polite"></span>
  <label class="sub" style="margin-left:10px"><input type="checkbox" id="spdate"> időrendben</label></div>
  <div class="tablewrap" tabindex="0"><table data-page-size="20"><thead><tr><th scope="col">Nap</th><th scope="col">Felszólaló</th><th scope="col">Napirendi pont · részlet</th></tr></thead><tbody id="spres"><tr><td colspan="3" class="hero-meta">A kereső JavaScriptet használ, és a böngésződben nem fut. Nélküle: a napok listája az <a href="index.html">előző oldalon</a>, és minden felszólalás szövege a saját lapján — a teljes lista <span class="mono">../adatok/felszolalasok.csv</span>.</td></tr></tbody></table></div>
  <noscript><div class="hero-meta prose" style="margin-top:8px">A kereső JavaScriptet használ. Nélküle: a napok listája az <a href="index.html">előző oldalon</a>, a szövegek a napok lapjairól.</div></noscript>
  <div class="hero-meta prose" style="margin-top:8px">A keresés a szó elejére illeszt („oktat” megtalálja az oktatást, oktatásit, oktatásügyet), legalább három betűtől, ékezetek nélkül is; több szó esetén nem kell mindegyiknek szerepelnie: a találatok relevancia
  szerint állnak sorban (BM25), tehát az számít, hány kifejezés illeszkedik, mennyire ritkák, és milyen hosszú a
  felszólalás, ami tartalmazza őket. Korábban minden szót megkövetelt a kereső, és a találatokat dátum szerint
  adta vissza; {bench_txt} Időrendet a fenti kapcsolóval kérhetsz. Szótövezés nincs. Csak a betöltött szövegekben keres; a szövegrészlet a jegyzőkönyvből való, a találat oldalán a teljes szöveg. A napok listái és a szövegek: <span class="mono">felszolalas/</span>; kulcsszóra figyelni csatornán: <a href="../feed/index.html">értesítések</a>.</div>
</section>
""" + page_tail(inp, 1)


def speeches_feed(inp: dict, updated: str, root: str) -> str:
    """feed/felszolalasok.xml — the recent substantive speeches with their full text: the keyword channel (a reader's
    filter does the watching)."""
    cdir = cycle_dir(inp["cycle"])
    texts = (inp["texts"] or {}).get("texts") or {}
    rows = [r for r in reversed(substantive_rows(inp)) if speech_id(r) in texts]
    ents = []
    for r in fd.recent(rows, lambda r: r["date"])[:200]:
        sid = speech_id(r); t = texts[sid]
        who = r.get("name") or r.get("speaker_label") or "—"
        title = f'{r["date"]} · {who}{" (" + r["faction"] + ")" if r.get("faction") else ""} — {r.get("kind") or "felszólalás"} · {cut(r.get("event") or "", 90)}'
        html = (f'<p><a href="{fd.a(root + cdir)}felszolalas/{fd.a(sid)}.html">{fd._x(r["date"])} · {fd._x(r.get("kind") or "")}{" · " + hu_mmss(r["duration_s"]) if r.get("duration_s") else ""}</a> · {fd._x(r.get("event") or "")}</p>'
                + "".join(f"<p>{fd._x(x)}</p>" for x in t["paragraphs"]))
        seq = int(r["seq"] or 0)
        stamp = fd.rfc3339(f'{r["date"].replace("-", ".")}.{min(23, seq // 3600):02d}:{(seq // 60) % 60:02d}:{seq % 60:02d}')   # the day, then the speech's order (the API gives no clock time)
        ents.append(fd.entry(f'urn:karzat:{inp["cycle"]}:felszolalas:{sid}', title, f'{root}{cdir}felszolalas/{sid}.html', stamp,
                             html, categories=[c for c in [r.get("faction"), r.get("kind")] if c]))
    return fd.atom(f'urn:karzat:{inp["cycle"]}:felszolalasok', f'karzat · felszólalások szövege · {inp["cycle"]}. ciklus',
                   "Az érdemi felszólalások teljes jegyzőkönyvi szövege, a legfrissebb elöl — kulcsszóra a hírolvasó szűrője figyel. Az utolsó napok tételei; a többi a felszólalások lapjain.",
                   f'{root}{cdir}feed/felszolalasok.xml', f'{root}{cdir}felszolalas/index.html', updated, ents)


def build_speeches_page(inp: dict) -> str:
    """felszolalas/index.html — the cycle's speech lists day by day, the kinds, the classification and its check."""
    sp = inp["speeches"] or {}
    days = sp.get("days") or []
    # A sitting day with no speech list yet gets a row but no link and no counts. The day pages are written
    # from the speech rows, so a day the transcript has not reached has no page — and this table was linking
    # one anyway, which is how ckl43/felszolalas/index.html came to point at nap42.html and the link check
    # turned the gate red. Nor are its counts zero: nobody said nothing, we have not been told yet, and this
    # site writes "—" for what it does not know.
    def _dayrow(d: dict) -> str:
        day = esc(d["date"] or "")
        cell = f'<a href="nap{d["ulnap"]}.html">{day}</a>' if d.get("speeches") else day
        n = (hu_num(d["speeches"]), hu_num(d["substantive"])) if d.get("speeches") else ("—", "—")
        return (f'<tr><td class="ts mono">{cell}</td><td class="num mono">{d["ulnap"]}</td>'
                f'<td class="num mono">{n[0]}</td><td class="num mono">{n[1]}</td></tr>')
    trs = "".join(_dayrow(d) for d in reversed(days))
    tx = inp["texts"] or {}
    n_tx = len(tx.get("texts") or {})
    from karzat.normalise import SUBSTANTIVE_KINDS
    kinds = sp.get("kinds") or {}
    krows = "".join(f'<tr><td>{term(k) if (k or "").casefold() in SUBSTANTIVE_KINDS else esc(k or "—")}</td><td class="num mono">{hu_num(n)}</td><td>{"érdemi" if (k or "").casefold() in SUBSTANTIVE_KINDS else "eljárási"}</td></tr>' for k, n in kinds.items())
    chk = sp.get("record_check") or {}
    return page_head(f'Felszólalások · {inp["cycle"]}. ciklus · karzat', f'A {inp["cycle"]}. ciklus felszólalásai ülésnaponként és fajtánként, a képviselői adatlapokkal egyeztetve.', 1 + inp["base_depth"]) + \
        topbar(inp, [("felszólalások", None)], 1) + f"""
<div class="hero-h"><h1>Felszólalások</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {hu_num(sp.get("count", 0))} sor · {hu_num(sp.get("substantive", 0))} érdemi felszólalás · {hu_num(len(days))} ülésnap · {hu_num(n_tx)} szöveg</small></div>
{transcript_note(inp)}
<p class="lede">Az ülésnapok felszólalás-listái az Országgyűlés Web API-jából (<span class="mono">felszolalasok</span>): ki, melyik napirendi pontnál, milyen fajta felszólalással, mennyi ideig — naponként egy lap, {"érdemi felszólalásonként egy lap a jegyzőkönyvi szöveggel" if not inp["archive"] else "érdemi felszólalásonként egy lap ott, ahol a jegyzőkönyvi szöveg be van töltve (archív ciklus: a sorok a napi lapokon)"}. Érdemi az, ahol valaki a tárgyhoz szól; eljárási az ülésvezetés, a bejelentés, az eredmény kihirdetése — a besorolás a fajta neve szerint, lent. <a href="kereses.html">Keresés a szövegekben</a>.{' <a href="../beszedido/index.html">Mire ment el a Ház ideje</a>.' if has_floor(inp) else ""}</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Ülésnaponként</span><span class="tag">a legfrissebb elöl · <a href="../adatok/felszolalasok.csv">CSV, mind</a></span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="25" data-counter="dn"><thead><tr><th scope="col">Nap</th><th scope="col" class="num">Ülésnap</th><th scope="col" class="num">Sor</th><th scope="col" class="num">Érdemi</th></tr></thead><tbody>{trs or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
  <div class="filters"><span class="n" id="dn" aria-live="polite"></span></div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Fajtánként</span><span class="tag">{len(kinds)} fajta</span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Fajta (az API szövege)</th><th scope="col" class="num">Sor</th><th scope="col">Besorolás</th></tr></thead><tbody>{krows}</tbody></table></div>
  {kind_glossary(sorted(k for k in kinds if (k or "").casefold() in SUBSTANTIVE_KINDS))}
  <div class="hero-meta prose" style="margin-top:8px">Ellenőrzés: a képviselői adatlap saját „felszólalás” száma erre a ciklusra {hu_num(chk.get("agree", 0))} / {hu_num(chk.get("mps", 0))} képviselőnél megegyezik az itteni érdemi számmal (akinek valamelyik forrás szerint volt felszólalása); ahol nem, a képviselő oldala mindkettőt írja. Aki nem képviselő (miniszter, köztársasági elnök), névvel és tisztséggel szerepel, oldal nélkül.</div>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}felszolalas/index.html', f'Felszólalások — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-felszolalas')}
""" + page_tail(inp, 1)


def transcript_edge(inp: dict) -> tuple[str, list[str]]:
    """(last sitting day whose transcript is loaded, sitting days after it that have none).

    The two halves of this record do not arrive together. A vote is published the day it is cast; the
    verbatim record follows days later, and until it does the House's own service answers an empty list for
    that day. Every page built from speech data is therefore behind every page built from votes, and the
    sync stamp in the top bar — which is true, and is about the sync — invites the reader to assume
    otherwise. So the pages say where their own edge is."""
    if "_tedge" in inp:
        return inp["_tedge"]
    sp = (inp.get("speeches") or {}).get("speeches") or []
    have = sorted({r.get("datum") or r.get("date") or "" for r in sp if (r.get("datum") or r.get("date"))})
    days = sorted({d.get("date") for d in (inp["idx"].get("sitting_days") or []) if d.get("date")})
    last = have[-1] if have else ""
    inp["_tedge"] = (last, [d for d in days if last and d > last])
    return inp["_tedge"]


def transcript_note(inp: dict, year: str = "") -> str:
    """One sentence, one owner: the sentence every speech-driven page prints about its own edge.

    `year` narrows it to one calendar year. The year pages are built from the same speech data but answer
    only for their own year, and a cycle running into a second year would otherwise print next year's dates
    on this year's page — where they are not missing, they are simply not this page's business."""
    last, missing = transcript_edge(inp)
    if year:
        missing = [d for d in missing if d[:4] == str(year)]
    if not last or not missing:
        return ""
    # A closed cycle is never waiting for anything. Every archive cycle is level today, so this changes no
    # page — but if a sync ever leaves a gap in one, the sentence below would promise a transcript that is
    # not coming. What the old record does not have is the coverage page's subject, and it is a different
    # sentence: that one is about what can never be known, this one about what is not here yet.
    if inp.get("closed"):
        return ""
    n = len(missing)
    # Three rules shape the wording. No suffix glued to a numeral, and no "-ig" glued to a date that already
    # ends in a full stop, so the edge is named rather than inflected. The count is a word below ten and a
    # figure above it, which is where Hungarian puts the line — HU_NUMWORD is the site's one list of those
    # words, and this used to keep a truncated copy that ran out at five. And past five days the parenthetical
    # becomes a span instead of a wall of dates: the sentence still says how many, so only the list is lost.
    szo = HU_NUMWORD.get(n, hu_num(n))
    # "2026. augusztus 27. és 28." — a date that repeats the year and the month its neighbour just said reads
    # like a form, not like a sentence. The weekly tables already elide it; so does this.
    def naptar(days: list[str]) -> list[str]:
        out, prev = [], ""
        for d in days:
            out.append(hu_date(d).split()[-1] if prev[:7] == d[:7] else hu_date(d))
            prev = d
        return out
    lista = naptar(missing)
    napok = (lista[0] if n == 1 else
             " és ".join(lista) if n == 2 else
             ", ".join(lista[:-1]) + " és " + lista[-1] if n <= 5 else
             f"{lista[0]} és {naptar([missing[0], missing[-1]])[-1]} között")
    # Singular is the commonest case, not the exception — one day published ahead of its transcript is what a
    # normal sitting week looks like. And the votes are contrasted by stating where they are, not by an "igen"
    # resuming the previous predicate: that resumption said the opposite of what it meant.
    birt = "Ennek a napnak a felszólalásai" if n == 1 else "Ezeknek a napoknak a felszólalásai"
    szav = "A szavazásai" if n == 1 else "A szavazásaik"
    return (f'<p class="hero-meta prose"><b>A jegyzőkönyv eddig tart: {hu_date(last)}</b> '
            f'Azóta {szo} ülésnap volt ({napok}), de a Ház a szó szerinti jegyzőkönyvet napokkal az ülés '
            f'után teszi közzé. {birt} tehát nincsenek benne az itteni számokban. {szav} viszont már fent '
            f'vannak az oldalon, mert azokat a Ház még aznap közzéteszi.</p>')


def has_floor(inp: dict) -> bool:
    """Is there a single substantive speech with both a length and a date? Beszédidő exists only then.

    The cycle index links the page and build_cycle writes it, and the two must agree or the nav points at a
    404 — so both ask this one question rather than each testing something that looks equivalent."""
    return any(not r.get("technical") and r.get("duration_s") and r.get("date")
               for r in (inp.get("speeches") or {}).get("speeches") or [])


def long_days(inp: dict) -> list[tuple[str, int]]:
    """Sitting days whose own durations add up to more than the calendar day holds, longest first.

    Three of the record's 1,855 sitting days do this: 2011-12-01 at 28.0 hours, 2019-11-20 at 25.9 and
    2022-10-26 at 25.0. I looked for the usual causes and none of them is present — no repeated sorszám, no
    speech listed twice, no single length out of the ordinary (the December 2011 day is 428 two-minute
    speeches averaging 1.7 minutes, which is what an obstruction looks like), and the following calendar day
    has sittings of its own, so it is not simply a sitting that ran past midnight and was filed under its
    start date. The record does not say why, so neither does the page: it prints which days and by how much
    and leaves the explanation open, which is the honest position and also the one that stays true if the
    reason turns out to be something I would not have guessed."""
    per: dict[str, int] = {}
    for r in (inp.get("speeches") or {}).get("speeches") or []:
        if not r.get("technical") and r.get("duration_s") and r.get("date"):
            per[r["date"]] = per.get(r["date"], 0) + r["duration_s"]
    return sorted(((d, s) for d, s in per.items() if s > 24 * 3600), key=lambda kv: -kv[1])


def long_day_note(inp: dict) -> str:
    """The sentence the year table carries when one of its days is longer than a day."""
    bad = long_days(inp)
    if not bad:
        return ""
    which = ", ".join(f"{hu_date(d)} ({hu_dec(s / 3600, 1)} óra)" for d, s in bad[:3])
    return (f' <b>Egy figyelmeztetés a számokhoz:</b> {hu_num(len(bad))} olyan ülésnap van ebben a ciklusban, '
            f'ahol a jegyzőkönyv saját időadatai együtt többet adnak ki, mint amennyi egy naptári napba fér — '
            f'{which}. '
            + ('Az eddig ismert három napra kézzel ellenőrizve: nem az okozza, hogy egy felszólalás kétszer '
               'szerepelne, nem is egyetlen kirívóan hosszú időadat, és nem éjfélen átnyúló ülés — a következő '
               'naptári napon külön ülésnap van. ' if len(bad) <= 3 else
               'A korábbi három ilyen nap kézi ellenőrzésen átesett; az újabbakat még nem néztük át. ')
            + 'A forrás nem mondja meg, miért, és az oldal nem találgat: az érintett idő itt marad, megjelölve.')


def floor_bill_links(inp: dict, bills: list[str], have: set[int], depth: int) -> str:
    """A debate's bill numbers, each a link where that bill has a page of its own.

    In the closed cycles about two debates in five link, and they carry more than four fifths of the debated
    time: a bill only gets a page once a roll call has named it, and the bills the House argues over for
    hours are the ones that end in a division. The current cycle links nearly all of them, because
    `merge_motion_records` gives every motion in the registry a page whether it has been voted on yet or
    not. The rest are printed plain rather than linked to a page that does not exist."""
    out = []
    for b in bills:
        n, _ = an.bill_key(b)
        out.append(f'<a href="{"../" * depth}{cycle_dir(inp["cycle"])}iromany/{n}.html">{esc(b)}</a>'
                   if n in have else f'<span>{esc(b)}</span>')
    return " · ".join(out)


def floor_split(inp: dict, split: dict[str, int], total: int, label: str, colour: dict | None = None) -> str:
    """One labelled stacked bar per entry of a breakdown — the same component the vote pages use for tallies."""
    if not split or not total:
        return ""
    rows = []
    for k, secs in split.items():
        c = (colour or {}).get(k) or "var(--dim3)"
        # the label is written out in full and clipped by the stylesheet, not cut to a character count here:
        # a Python slice at 22 turns "vezérszónoki felszólalás" into "vezérszónoki felszólal", which reads as
        # a different word rather than a shortened one, and no width of column would have fixed it
        rows.append(f'<div class="row"><span class="k" title="{esc(k)}">{esc(k)}</span>'
                    f'<span class="stack" aria-hidden="true"><i style="width:{100 * secs / total:.1f}%;background:{c}" '
                    f'title="{esc(k)}: {esc(hu_hours(secs))}"></i></span>'
                    f'<span class="mono v" style="text-align:right">{esc(hu_hours(secs))}'
                    f'<span class="sub">{hu_dec(100 * secs / total, 1)}%</span></span></div>')
    return (f'<div class="fbars"><div class="row hdr"><span>{esc(label)}</span><span></span>'
            f'<span class="mono" style="text-align:right">idő<span class="sub">a vitán belül</span></span></div>'
            + "".join(rows) + "</div>")


def floor_ratio_panel(inp: dict, factions: dict[str, int], expected: dict[str, float],
                      seats: dict[str, float], unattributed: float, scope: str) -> str:
    """Floor time against how big the House was while it was being spoken.

    A governing majority that holds two thirds of the chamber and takes two fifths of the speaking time is
    not a thing a list of subjects can show, and it is not an opinion either: both numbers are counted.
    `expected` is the faction's share of the chamber weighted by when the speaking happened, so a faction
    that left in March is measured against the House it actually sat in, not against a year it did not
    finish. The API publishes no mandate count and the page never calls this one.

    `unattributed` is the share of the scope's floor time spoken by people in no faction — ministers who are
    not members, the nationality spokespersons, the chair. The table cannot hold them, so it says how much
    of the year it is leaving out, as a number: a caveat without its magnitude is a caveat that does not
    work, and a reader who takes a column summing to 100% for a share of the whole year is off by up to a
    sixth in the older cycles."""
    total = sum(factions.values())
    etotal = sum(expected.get(f, 0.0) for f in factions)
    if not total or not etotal:
        return ""
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    rows = []
    for f, secs in factions.items():
        e = expected.get(f)
        if not e:
            continue                                   # spoke but sat in no roll call: no size to divide by
        share, size = secs / total, e / etotal
        rows.append((share / size, f, share, size, seats.get(f) or 0.0, secs))
    if not rows:
        return ""
    rows.sort(key=lambda r: -r[2])
    # The caveat that makes the column readable rather than accusatory, and it is measured, not assumed.
    # Across 199 faction-years since 1998 the ratio falls with size: factions under a twentieth of the House
    # average 1.86×, those over half average 0.56×. Most of that is the allocation rule — a vezérszónoki slot
    # belongs to a faction, not to its members, so a large faction's per-member figure is pushed down
    # arithmetically. Comparing the largest faction of each era at its own size, before 2010 it ran 0.80× at
    # 43.6% of the House and from 2010 on 0.56× at 57.3%, where a purely per-faction rule alone would predict
    # 0.61×: a residual survives, but nothing like the whole gap. Printing "1,00× is what its weight
    # deserves" over that would invite every reader to read a mechanical number as a silencing.
    biggest = max(rows, key=lambda r: r[4])
    smallest = min(rows, key=lambda r: r[4])
    # the bar is scaled to the largest ratio actually present, not to a round number chosen in advance: with a
    # fixed ceiling of 4 the two factions above it drew identical full-width bars, which is the picture saying
    # they are equal about the one pair the table exists to tell apart
    span = max(r[0] for r in rows) or 1.0
    trs = "".join(
        f'<tr><td>{esc(f)}</td><td class="num mono">{hu_dec(100 * share, 1)}%</td>'
        f'<td class="num mono">{hu_dec(100 * size, 1)}%</td><td class="num mono">{hu_dec(n, 1)}</td>'
        f'<td class="num mono"><b style="color:{"var(--white)" if ratio >= 1 else "var(--dim2)"}">{hu_dec(ratio, 2)}×</b></td>'
        f'<td><span class="stack" aria-hidden="true" style="display:flex;height:6px;background:var(--line2);min-width:90px" '
        f'title="{esc(f)}: {hu_dec(ratio, 2)}× — a legnagyobb ebben a táblában {hu_dec(span, 2)}×">'
        f'<i style="display:block;height:100%;width:{100 * ratio / span:.1f}%;background:{colour.get(f, "var(--dim3)")}"></i>'
        f'<em style="display:block;width:1px;height:100%;background:var(--dim);margin-left:-1px" '
        f'title="1,00× — ekkora lenne a súlya szerint"></em></span></td></tr>'
        for ratio, f, share, size, n, secs in rows)
    return f"""<section class="panel">{CORNERS}
  <h2><span data-kz-text>Ki mennyit beszélt</span><span class="tag">{esc(scope)} · a beszédidő és a Ház összetétele egymás mellett</span></h2>
  <p class="lede" data-floor="ratio-caveat">Az „Arány” oszlop a két százalékos oszlopot osztja el egymással:
  a frakció részét a frakciók beszédidejéből és a részét a Házból. Az 1,00× azt jelenti, hogy a kettő egyforma.
  De egy frakció mérete és a beszédideje nem ugyanaz a dolog: a <b>vezérszónoki</b> idő — amikor a frakció
  kijelölt szónoka mondja el a frakció álláspontját — <b>frakciónként</b> jár, nem képviselőnként, és a
  napirend előtti felszólalás is. Ilyen időt a kis frakció is kap, ezért a nagy frakciók aránya már a szabály
  miatt is lejjebb kerül — <b>az 1,00× nem az a küszöb, ami alatt valakit elhallgattatnak</b>. Ebben a
  táblában a legnagyobb frakció ({esc(biggest[1])}, {hu_dec(biggest[4], 1)} fő) {hu_dec(biggest[0], 2)}×, a
  legkisebb ({esc(smallest[1])}, {hu_dec(smallest[4], 1)} fő) {hu_dec(smallest[0], 2)}×. A szám akkor mond
  valamit, ha <b>hasonló méretű frakciókat</b> hasonlítasz össze, vagy <b>ugyanazt a frakciót</b> évről évre.</p>
  <div class="tablewrap" tabindex="0"><table><caption class="vh">Frakciónként a frakciók beszédidejéből való részesedés, a Ház összetétele és a kettő hányadosa</caption>
    <thead><tr><th scope="col">Frakció</th><th scope="col" class="num">A frakciók idejéből</th>
    <th scope="col" class="num">A Házból</th><th scope="col" class="num">Fő</th><th scope="col" class="num">Arány</th>
    <th scope="col"><span class="vh">Ábra: az arány, az 1,00× jelölve</span></th></tr></thead><tbody>{trs}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Két dolgot érdemes tudni a számokról. Az első: a tábla
  csak a frakciókat mutatja. A beszédidőből {hu_dec(100 * unattributed, 1)}% olyan felszólalóké, akik mellé a
  jegyzőkönyv nem ír frakciót — nem képviselő miniszter, nemzetiségi szószóló, a levezető elnök —, ők ebből a
  táblából kimaradnak. Az első oszlop tehát <b>a frakciók egymás közti aránya</b>, nem az egész időé. A
  második: a „Házból” oszlop <b>nem évi átlag</b>. Minden felszólalásnál az aznap érvényes névsor számít — a
  névsor a név szerinti szavazás listája, amelyben a Ház minden tagja szerepel, a távollévők is —, és minden
  felszólalás a saját hosszával számít bele. Így az a frakció, amelyik évközben megszűnt, nem egy egész év
  létszámával van elosztva. A névsor a Ház teljes összetételét mutatja, de nem hivatalos mandátumszám: azt a
  W-API nem közli, és ez a lap nem is nevezi annak.</div>
</section>"""


# What each kind of speech IS, in a sentence a first-time reader can use. The labels are the record's own
# and stay untranslated above these; the explanations are this page's, in plain words, and the glossary says
# so — explaining a standing order's term is documentation, not labelling. A kind that appears in a cycle
# and is missing here fails a test, so the vocabulary cannot quietly outgrow its glossary.
KIND_DEFS: dict[str, str] = {
    "felszólalás": "Rendes hozzászólás a tárgyalt ügyhöz — ez az alapeset.",
    "vezérszónoki felszólalás": "A vita elején minden frakció kijelölt szónoka elmondhatja a frakció "
        "álláspontját. Ez az idő a frakciónak jár, nem a képviselőnek.",
    "kétperces felszólalás": "Rövid, legfeljebb kétperces reagálás arra, ami a vitában éppen elhangzott.",
    "napirend előtti felszólalás": "Az ülésnap érdemi munkája előtt elmondott felszólalás országos "
        "jelentőségű ügyben.",
    "napirend előttihez hozzászólás": "Válasz a napirend előtti felszólalásra, általában a kormány részéről.",
    "elhangzik az interpelláció/kérdés/azonnali kérdés": "A képviselő elmondja a kormányhoz intézett "
        "kérdését. Az interpelláció a szigorúbb műfaj: a válaszról a kérdező nyilatkozik, és ha elutasítja, "
        "a Ház szavaz.",
    "Előadói válasz": "A javaslat előadójának válasza a vita végén az elhangzottakra.",
    "Expozé": "A benyújtó nyitóbeszéde a vita elején — a régebbi jegyzőkönyvek szava rá.",
    "kérdés megválaszolva": "A kormány tagjának válasza egy képviselői kérdésre.",
    "Ismerteti a bizottság véleményét": "A javaslatot megtárgyaló bizottság véleményének ismertetése a Ház "
        "előtt.",
    "napirend utáni felszólalás": "Az ülésnap érdemi munkája után elmondott felszólalás.",
    "előterjesztő nyitóbeszéde": "A javaslat benyújtójának nyitóbeszéde a vita elején.",
    "interpelláció szóban megválaszolva": "A kormány tagjának szóbeli válasza egy interpellációra.",
    "Bizottság kisebbségi véleményének ismertetése": "A bizottságban kisebbségben maradt álláspont "
        "ismertetése a Ház előtt.",
    "azonnali kérdésre adott képviselői viszonválasz": "Az azonnali kérdések órájában a kérdező rövid "
        "viszonválasza a kapott válaszra.",
    "azonnali kérdésre adott miniszteri viszonválasz": "Az azonnali kérdések órájában a kormánytag rövid "
        "viszonválasza a képviselő viszonválaszára.",
    "képviselő elutasította a választ": "Az interpelláló kimondja, hogy nem fogadja el a kapott választ — "
        "ilyenkor a Ház szavaz a válaszról.",
    "napirend utánihoz hozzászólás": "Hozzászólás a napirend utáni felszólaláshoz.",
    "Önálló indítvány indokolása": "A képviselő megindokolja a saját benyújtott indítványát.",
    "ügyrendi kérdés": "Nem az ügyről szól, hanem a tárgyalás módjáról: észrevétel az ülés rendjével "
        "kapcsolatban.",
    "képviselő elfogadta a választ": "Az interpelláló kimondja, hogy elfogadja a kapott választ.",
    "bejelentés helyettes válaszadó elutasításáról": "A kérdező nem fogadja el, hogy a megkérdezett helyett "
        "más válaszoljon; a válasz későbbre tolódik.",
    "Sürgősség indoklása": "A benyújtó megindokolja, miért kéri, hogy a Ház soron kívül tárgyalja a "
        "javaslatot.",
    "ügyrendi javaslat": "Javaslat az ülés rendjével kapcsolatban — nem az ügy érdeméről szól.",
    "Kivételes eljárás indoklása": "A benyújtó megindokolja, miért kéri a gyorsított, kivételes tárgyalást.",
}


_PREFIX_DEFS: dict[str, str] = {}


def prefix_defs() -> dict[str, str]:
    """The iromány-number letters, expanded with the register's own type names — nothing typed.

    Built from iromany_records.json: every record's key starts with its letter and carries main_type verbatim
    ("T" → "törvényjavaslat", "S" → "az Országgyűlés személyi döntését kezdeményező indítvány"). A letter the
    register does not name gets no definition rather than a guess — K/ covers oral and written questions
    alike, which is why an earlier draft's "írásbeli kérdés" was an overclaim and the register's own word is
    the only safe one."""
    if not _PREFIX_DEFS:
        f = DERIVED / "iromany_records.json"
        if f.exists():
            for k, r in (load_json(f).get("records") or {}).items():
                letter = k.split("/", 1)[0]
                if r.get("main_type") and letter not in _PREFIX_DEFS:
                    _PREFIX_DEFS[letter] = r["main_type"]
    return _PREFIX_DEFS


def prefix_term(letter: str) -> str:
    """A prefix button/label with its expansion, where the register names one."""
    d = prefix_defs().get(letter)
    return (f'<span class="term" data-def="{esc(letter)}/ = {esc(d)} — a nyilvántartás saját típusneve">{esc(letter)}/</span>'
            if d else f'{esc(letter)}/')


# --- the definition families the jargon survey ordered, drafted and adversarially verified against the ---
# --- code (majority.py, normalise.py, the register) and the standing orders; each family has one owner ---
POSITION_DEFS: dict[str, str] = {
    "igen": "A képviselő igennel szavazott. Ez leadott szavazat: beleszámít a jelenlévők szerinti küszöbök alapjába.",
    "nem": "A képviselő nemmel szavazott. Ez leadott szavazat: beleszámít a jelenlévők szerinti küszöbök alapjába.",
    "tartózkodott": "Leadott szavazat, amely sem igen, sem nem. Benne van a jelenlévők szerinti küszöbök alapjában, ezért ezeknél a szabályoknál a javaslat elfogadása ellen hat.",
    "jelen, nem szavazott": "A képviselő jelen volt a szavazásnál, de szavazatot nem adott le. A jelenlévők szerinti küszöbök alapjában ezért nincs benne: oda csak a leadott szavazatok számítanak.",
    "nem szavazott": "A képviselő nem adott le szavazatot, és a jelenléte sincs rögzítve. Ebben különbözik a „jelen, nem szavazott”-tól: ott a jelenlét rögzítve van.",
    "előre bejelentett hiányzó": "A képviselő távolmaradását előre bejelentették; szavazatot nem adott le.",
    "igazoltan távol": "A képviselő igazoltan volt távol; szavazatot nem adott le. Hogy mi számít igazolt távollétnek, azt a névsor nem mondja meg.",
}

RULE_DEFS: dict[str, str] = {
    "Egyszerű többség": "Az elfogadáshoz a jelenlévők több mint felének igen szavazata kell. Jelenlévőnek az "
        "számít, aki igennel, nemmel vagy tartózkodással szavazott, ezért a tartózkodás a javaslat ellen számít.",
    "Abszolút többség": "Az elfogadáshoz az összes képviselő több mint felének igen szavazata kell, akárhányan "
        "vannak jelen. Az összes képviselő az aznap érvényes mandátumok száma — üresedéskor kevesebb a teljes "
        "létszámnál.",
    "Jelenlévők kétharmada": "Az elfogadáshoz a jelenlévők legalább kétharmadának igen szavazata kell, felfelé "
        "kerekítve. Jelenlévőnek az számít, aki igennel, nemmel vagy tartózkodással szavazott, ezért a "
        "tartózkodás itt is a javaslat ellen számít.",
    "Összes képviselő kétharmada": "Az elfogadáshoz az összes képviselő legalább kétharmadának igen szavazata "
        "kell, akárhányan vannak jelen. Az alap az aznap érvényes mandátumok száma — üresedéskor kevesebb a "
        "teljes létszámnál, és ciklusonként más a Ház mérete.",
    "Jelenlévők négyötöde": "Az elfogadáshoz a jelenlévők legalább négyötödének igen szavazata kell, felfelé "
        "kerekítve. Ilyen többséget kíván a Házszabály a határozati házszabályi rendelkezésektől való "
        "eltéréshez.",
    "Összes képviselő négyötöde": "Az elfogadáshoz az összes képviselő legalább négyötödének igen szavazata "
        "kell, akárhányan vannak jelen. A címke az API saját szókincséből való; a lap a szabályt a forrás "
        "mezőjéből olvassa.",
    "Relatív többség": "Nincs igen–nem küszöb: több jelölt közül az nyer, aki a legtöbb érvényes szavazatot "
        "kapja, a részt vevők számától függetlenül. Az oldal itt nem számol küszöböt, mert igen–nem arányból ez "
        "nem dönthető el.",
}

RESULT_DEFS: dict[str, str] = {
    "Elfogadva": "A forrás szerint megvolt a szükséges többség. Az oldal a küszöböt újra is számolja, és "
        "jelzi, ha a számítása eltér a forrás szerinti eredménytől.",
    "Elutasítva": "A forrás szerint nem volt meg a szükséges többség. Ez akkor is előfordul, ha az igenek "
        "többen vannak a nemeknél, de a küszöböt nem érik el.",
    "Határozatképes": "A jelenlét-megállapítás azt rögzítette, hogy a Ház határozatképes: a képviselők több "
        "mint fele jelen van. Ez nem döntés egy javaslatról.",
    "Határozatképtelen": "A Ház nem volt határozatképes: nem volt jelen a képviselők több mint fele. Az oldal "
        "az ilyen szavazást sem elfogadottnak, sem elutasítottnak nem számítja.",
    "Érvénytelen": "A forrás a szavazást érvénytelennek jelölte. Az oldal az ilyet sem elfogadottnak, sem "
        "elutasítottnak nem számítja.",
}

MODE_DEFS: dict[str, str] = {
    "Listás": "A rekord leggyakoribb szavazási módja; ahol a címke küszöböt nem nevez meg, azt az oldal "
        "egyszerű többségként olvassa. A címke nem ígér névsort: ki hogyan szavazott, csak ott látszik, ahol a "
        "forrás névsort közöl — 1998 előtt egyetlen szavazásnál.",
    "Listás a jelenlevők 2/3-ával": "Listás szavazás, amelynél a címke a küszöböt is megnevezi: az elfogadáshoz "
        "a jelenlévők kétharmada kell. Az oldal a szabályt ebből a mezőből olvassa.",
    "Listás az összes képviselő 2/3-ával": "Listás szavazás, amelynél a címke a küszöböt is megnevezi: az "
        "elfogadáshoz az összes képviselő kétharmada kell.",
    "Listás az összes képviselő felével": "Listás szavazás, amelynél a címke a küszöböt is megnevezi; az oldal "
        "ezt abszolút többségként olvassa: az elfogadáshoz az összes képviselő több mint fele kell.",
    "Listás a jelenlevők 4/5-ével": "Listás szavazás, amelynél a címke a küszöböt is megnevezi: az elfogadáshoz "
        "a jelenlévők négyötöde kell.",
    "Listás az összes képviselő 4/5-ével": "Listás szavazás, amelynél a címke a küszöböt is megnevezi: az "
        "elfogadáshoz az összes képviselő négyötöde kell. Ez a címke a rekordban mindössze hat szavazáson "
        "fordul elő.",
    "Titkos": "Titkos szavazás: a rekord nem közli, ki hogyan szavazott — névsor és frakciónkénti bontás "
        "nincs, csak az összesített eredmény.",
    "Titkos az összes képviselő 2/3-ával": "Titkos szavazás, amelynél a rekord nem közli, ki hogyan szavazott. "
        "A címke a küszöböt is megnevezi: az elfogadáshoz az összes képviselő kétharmada kell.",
    "Név szerinti": "Név szerint tartott, nem titkos szavazás; ki hogyan szavazott, ott látszik, ahol a forrás "
        "névsort közöl. A rekordban 1994 és 2014 között fordul elő.",
    "Név szerinti a jelenlevők 2/3-ával": "Név szerinti szavazás, amelynél a címke a küszöböt is megnevezi: az "
        "elfogadáshoz a jelenlévők kétharmada kell.",
    "Név szerinti az összes képviselő 2/3-ával": "Név szerinti szavazás, amelynél a címke a küszöböt is "
        "megnevezi: az elfogadáshoz az összes képviselő kétharmada kell.",
    "Név szerinti az összes képviselő felével": "Név szerinti szavazás, amelynél a címke a küszöböt is "
        "megnevezi; az oldal ezt abszolút többségként olvassa: az elfogadáshoz az összes képviselő több mint "
        "fele kell.",
    "Név nélküli": "Szavazás nevek rögzítése nélkül: az eredmény csak összesítve van meg, névsor nincs.",
    "Név nélküli jelenlét megállapítás": "Jelenlét-megállapítás nevek rögzítése nélkül: a Ház csak a "
        "jelenlévők számát rögzítette, nem döntött semmiről.",
    "Jelenlét megállapítás": "A Ház itt csak a jelenlétet rögzítette — nem döntött semmiről. Az oldal ezért "
        "itt nem számol küszöböt.",
}

ANNOUNCE_DEFS: dict[str, str] = {
    "jegyzői ismertetés": "A Ház egyik jegyzője ismertet, azaz felolvas egy hivatalos szöveget az "
        "ülésen. A jegyző az Országgyűlés tisztségviselője, maga is képviselő — nem közjegyző és nem "
        "önkormányzati jegyző.",
    "személyes érintettség miatti felszólalás": "Az a képviselő kap szót, aki a vitában személyében "
        "érintett lett. A felszólalás erre válaszol, nem az ügy érdeméhez szól hozzá.",
    "önálló indítvány elfogadva": "A Ház elfogadta az önálló indítványt — a maga jogán tárgyalható "
        "irományt, amilyen a törvényjavaslat vagy a határozati javaslat.",
    "önálló indítvány minősített többséget igénylő része elfogadva": "A Ház elfogadta az indítvány "
        "minősített többséget igénylő részét. A minősített többség a szavazási mód szerint a jelen "
        "lévő vagy az összes képviselő kétharmada; az ilyen részekről a Ház a többitől külön határoz.",
    "önálló indítvány egyszerű többséget igénylő része elfogadva": "A Ház elfogadta az indítvány "
        "egyszerű többséget igénylő részét. Az egyszerű többség itt a jelen lévő képviselők több "
        "mint felét jelenti; az ilyen részekről a Ház a többitől külön határoz.",
    "határozati házszabályi rendelkezésektől való eltéréshez hozzájárulás elfogadva": "A Ház "
        "hozzájárult, hogy egy ügyben eltérjen a határozati házszabályi rendelkezésektől, vagyis a "
        "tárgyalás rendjének szabályaitól. Ehhez a házszabály a jelen lévő képviselők legalább "
        "négyötödének igen szavazatát kívánja meg.",
    "összegző módosító javaslat elfogadva": "A Ház elfogadta az összegző módosító javaslatot. Ezt a "
        "Törvényalkotási bizottság vagy az annak szerepkörében eljáró bizottság nyújtja be: egy "
        "javaslatba gyűjti össze a módosításokat, amelyeket támogat.",
    "összegző módosító javaslat minősített többséget igénylő része elfogadva": "A Ház elfogadta az "
        "összegző módosító javaslat minősített többséget igénylő részét. A minősített többség a "
        "szavazási mód szerint a jelen lévő vagy az összes képviselő kétharmada; az ilyen részekről a "
        "Ház a többitől külön határoz.",
    "összegző módosító javaslat egyszerű többséget igénylő része elfogadva": "A Ház elfogadta az "
        "összegző módosító javaslat egyszerű többséget igénylő részét. Az egyszerű többség itt a "
        "jelen lévő képviselők több mint felét jelenti; az ilyen részekről a Ház a többitől külön "
        "határoz.",
}

MANDATE_DEFS: dict[str, str] = {
    "egyéni választókerület": "A képviselőt egy választókerület választói választják meg. A választókerületet a megye vagy a főváros neve és egy sorszám azonosítja.",
    "országos lista": "Az egész országra állított listáról szerzett mandátum. A listás képviselőnek nincs saját választókerülete.",
    "területi lista": "Egy megyére vagy a fővárosra állított listáról szerzett mandátum. A mostani ciklusokban ilyen mandátum már nem fordul elő.",
    "országos nemzetiségi lista": "Nemzetiségi listáról szerzett képviselői mandátum; az így megválasztott képviselő szavaz. Ha a lista nem szerez mandátumot, szószólót küld — a szószóló felszólalhat és bizottságban dolgozik, de nem szavaz.",
}

GATEWAY_DEFS: dict[str, str] = {
    "név szerinti lista": "A név szerinti szavazás névsora: nevenként rögzíti, ki mit szavazott — a jelenlét "
        "megállapításánál azt, ki van jelen. Ilyen lista 1998 előttről egyetlen szavazásról maradt fenn — "
        "minden másról csak összesítés van.",
    "a jelenlét megállapítása": "A szavazások közt szerepel, de a Ház itt nem dönt semmiről: csak azt "
        "rögzíti, ki van jelen a teremben.",
    "érdemi felszólalás": "Felszólalás, amelyben valaki a tárgyhoz szól — az ülésvezetés, a bejelentés és "
        "az eredmény kihirdetése eljárási sor. A besorolás a fajta neve szerint történik.",
    "iromány": "Mindaz, amit a Házhoz benyújtanak — például törvényjavaslat, határozati javaslat, kérdés, "
        "interpelláció.",
    "Atom-csatorna": "Fájl, amelyre hírolvasóval (RSS/Atom) fel lehet iratkozni: minden frissítés után "
        "megjön az új tétel. Nincs szerver és nincs fiók — a fájl az oldal része.",
    "alakuló ülés": "Az új Országgyűlés első ülése — a ciklus ezzel a nappal kezdődik. A mandátumok erre a "
        "napra számolt száma kevesebb lehet, mint a ciklus képviselőinek száma: abba az is beleszámít, aki "
        "csak később kapott mandátumot.",
    "csonka nap": "Ülésnap, amelyen több mint 400 szavazás volt, ezért a nap korábbi szavazásai véglegesen "
        "hiányoznak. A szavazások listája egyszerre legfeljebb 400 szavazást ad ki, és mindig a "
        "legkésőbbieket tartja meg.",
    "OEVK": "Országgyűlési egyéni választókerület. Az itt megválasztott képviselőt a megye vagy Budapest és "
        "a kerület száma azonosítja.",
}

IROMANY_DEFS: dict[str, str] = {
    "iromány": "Az Országgyűléshez benyújtott hivatalos irat gyűjtőneve: törvényjavaslat, határozati "
        "javaslat, interpelláció, kérdés és beszámoló egyaránt iromány. Mindegyik betűvel kezdődő "
        "irományszámot kap: a betű a fajtáját jelzi.",
    "önálló": "Saját jogán benyújtott indítvány, például törvényjavaslat, határozati javaslat, "
        "interpelláció vagy kérdés. Nem másik irományhoz kapcsolódik.",
    "nem önálló": "Másik irományhoz kapcsolódó indítvány, például egy törvényjavaslathoz benyújtott "
        "módosító javaslat.",
    "módosító": "Az adatlap jelleg-rovata: az iromány meglévő törvény vagy korábbi országgyűlési döntés "
        "módosítására irányul. Nem tévesztendő össze a másik irományhoz benyújtott módosító javaslattal.",
    "törvényjavaslat": "Törvény elfogadására vagy meglévő törvény módosítására irányuló javaslat: ha a "
        "Ház elfogadja és kihirdetik, törvény lesz belőle. Az adatlap az Alaptörvény módosítására "
        "irányuló javaslatot is ide sorolja.",
    "határozati javaslat": "Országgyűlési határozat elfogadására irányuló javaslat. Elfogadásával nem "
        "törvény, hanem országgyűlési határozat születik.",
    "interpelláció": "A kormányhoz intézett képviselői kérdés szigorúbb műfaja: a válaszról a kérdező "
        "nyilatkozik, és ha elutasítja, a Ház szavaz a válaszról.",
    "kérdés": "A képviselő szóbeli vagy írásbeli kérdése az adatlapon címzettként megnevezett "
        "miniszterhez, államtitkárhoz vagy más közjogi vezetőhöz. A válaszról — az interpellációval "
        "ellentétben — a Ház nem szavaz.",
    "azonnali kérdés": "Az azonnali kérdések órájában szóban feltett és szóban megválaszolt kérdés. "
        "A válaszra a kérdező, majd a válaszadó rövid viszonválaszt adhat.",
    "tárgysorozatban": "Az iromány rajta van a tárgysorozaton, az Országgyűlés tárgyalásra váró "
        "ügyeinek listáján. A kormány javaslata benyújtással kerül rá, a képviselőét előbb a kijelölt "
        "bizottság veszi tárgysorozatba.",
    "tárgysorozatba vételre vár": "Képviselő által benyújtott iromány, amelyről a kijelölt bizottság "
        "még nem döntött, hogy tárgysorozatba veszi-e. Ez a lépcső csak a képviselői benyújtású irományoké.",
    "Országgyűlés nem tárgyalja": "Az iromány nem került az Országgyűlés tárgysorozatába. Ide vezet "
        "például, ha a kijelölt bizottság a képviselő benyújtotta javaslat tárgysorozatba vételét elutasítja.",
    "normál": "Az adatlap szava az általános szabályok szerinti tárgyalásra: a Ház nem rendelt el sem "
        "sürgős, sem kivételes, sem a határozati házszabályi rendelkezésektől eltérő tárgyalást.",
    "sürgős tárgyalásban": "Az Országgyűlés elrendelte, hogy a javaslatot soron kívül tárgyalja. "
        "Az elrendeléshez a jelen lévő képviselők kétharmada kell.",
    "kivételes tárgyalásban": "Az Országgyűlés kivételes eljárást, gyorsított tárgyalást rendelt el a "
        "javaslatra. Az elrendeléshez az összes képviselő több mint fele kell.",
    "határozati házszabályi rendelkezésektől való eltéréssel": "Az Országgyűlés ennek az irománynak a "
        "tárgyalására a saját eljárási szabályaitól, a határozati házszabályi rendelkezésektől eltérő "
        "rendet fogadott el. Az eltéréshez a jelen lévő képviselők legalább négyötöde kell.",
    "kihirdetve": "Az elfogadott törvény, Alaptörvény-módosítás vagy országgyűlési határozat megjelent "
        "a Magyar Közlönyben. A kihirdetés a hivatalos megjelenés — nem azonos a hatálybalépéssel.",
    "Kihirdetés": "A sor a kihirdetés napját és — ahol az adatlap közli — a kihirdetett törvény vagy "
        "határozat számát adja. A kihirdetés a Magyar Közlönyben való hivatalos megjelenés — nem azonos "
        "a hatálybalépéssel.",
}


# the day page's Fajta column prints both speech kinds and the chair's announcements; the two families are
# disjoint by construction and this assert keeps them so
assert not (set(KIND_DEFS) & set(ANNOUNCE_DEFS)), "a kind and an announcement share a key"
DAY_KIND_DEFS: dict[str, str] = {**KIND_DEFS, **ANNOUNCE_DEFS}


def def_term(key: str, defs: dict[str, str]) -> str:
    """A term span from a named family — the generic sibling of term()/KIND_DEFS.

    Explicit family per call site, never a merged lookup: "nem szavazott" is a roll-call position in one
    table and the page's own summary word in another, and a merged dictionary would happily explain the
    wrong one. The verifier's wiring caveats live at the call sites."""
    d = defs.get(key)
    return f'<span class="term" data-def="{esc(d)}">{esc(key)}</span>' if d else esc(key)


def def_glossary(pairs, title: str) -> str:
    """The visible, no-pointer list for any definition family — same emit the jogcím glossary uses."""
    gl = [(k, d) for k, d in pairs if d]
    if not gl:
        return ""
    return ('<details class="how"><summary>' + esc(title) + '</summary><div class="prose">'
            '<p style="margin-top:0">A címke a jegyzőkönyvé, a magyarázat ezé a lapé. Az egeret a pontozott '
            'aláhúzású szóra húzva ugyanez jelenik meg.</p><dl class="gloss">'
            + "".join(f'<dt>{esc(k)}</dt><dd>{esc(d)}</dd>' for k, d in gl)
            + '</dl></div></details>')


SCHOOL_WORD = re.compile(r"egyetem|f[őo]iskol|universit|akad[ée]mi|tan[ií]t[óo]k[ée]pz|gimn[áa]zium|technikum|iskol|college|school|hochschule|konzervat[óo]ri", re.I)


def kind_glossary(kinds, title: str = "Mit jelentenek a jogcímek?") -> str:
    """The visible, no-pointer path for the term() popups: the same definitions as an open-able list.

    Emitted wherever term() is used, filtered to the kinds the page actually shows — a glossary of the whole
    vocabulary on a page that prints four kinds would be noise pretending to be help."""
    gl = [(k, KIND_DEFS[k]) for k in kinds if k in KIND_DEFS]
    if not gl:
        return ""
    return ('<details class="how"><summary>' + esc(title) + '</summary><div class="prose">'
            '<p style="margin-top:0">A címke a jegyzőkönyvé, a magyarázat ezé a lapé — a Ház eljárási '
            'szerepei köznyelven.<span class="hover-hint"> Az egeret a jogcímre húzva ugyanez jelenik meg.</span></p><dl class="gloss">'
            + "".join(f'<dt>{esc(k)}</dt><dd>{esc(d)}</dd>' for k, d in gl)
            + '</dl></div></details>')


def term(kind: str) -> str:
    """A kind's name, carrying its plain-word definition for the hover box where one exists.

    The span is not focusable and adds no tab stop: the same definitions stand in the glossary below the
    table, which is the keyboard, touch and no-script path — the popup is the fast lane, not the only lane."""
    d = KIND_DEFS.get(kind)
    return f'<span class="term" data-def="{esc(d)}">{esc(kind)}</span>' if d else esc(kind)


def speakers_panel(inp: dict) -> str:
    """Szónokok — the floor time person by person, which is the question a reader actually arrives with.

    The numbers come from speaking_time(), so the reprint rule is inherited rather than reimplemented: a
    speech held in a joint debate counts once, not once per motion it covered. The breakdown is by the
    record's own kind label, because "who spoke how much" is only comparable within a role — the vezérszónoki
    slot is the faction's, whoever delivers it — and the kind is where the record names the role. The table
    ranks by measured time because a sum is a count; what it refuses to do is call anyone talkative or quiet.
    """
    sp = speaking_time(inp)
    rows = sorted(((a, e) for a, e in sp["per_mp"].items() if e.get("substantive")),
                  key=lambda kv: -kv[1]["substantive"])
    if not rows:
        return ""
    trs = []
    for azon, e in rows:
        name = esc(e.get("name") or azon)
        cell = f'<a href="../kepviselo/{esc(azon)}.html">{name}</a>' if azon in inp["mps"] else name
        top = sorted(e["kinds"].items(), key=lambda kv: -kv[1])[:1]
        top_s = f'{term(top[0][0])}<span class="sub">{esc(hu_hours(top[0][1]))}</span>' if top else "—"
        trs.append(f'<tr data-f="{esc(e.get("faction") or "")}"><td>{cell}</td><td>{esc(e.get("faction") or "—")}</td>'
                   f'<td class="num mono">{esc(hu_hours(e["substantive"]))}</td>'
                   f'<td class="num mono">{hu_num(e["sub_speeches"])}</td><td>{top_s}</td></tr>')
    # the same filter machinery every other table uses: buttons and the box are invisible until html.js says a
    # script is running, so a reader without one meets a plain table, not dead controls
    fac_order = []
    for _a, e in rows:
        f = e.get("faction")
        if f and f not in fac_order:
            fac_order.append(f)
    fbtn = ('<button type="button" data-rowf="all" data-table="szonokok" class="on">minden frakció</button>'
            + "".join(f'<button type="button" data-rowf="data-f:{esc(f)}" data-table="szonokok">{esc(f)}</button>'
                      for f in fac_order))
    return f"""<section class="panel">{CORNERS}
  <h2><span data-kz-text>Szónokok</span><span class="tag">{hu_num(len(rows))} felszólaló · <a href="szonokok.csv">CSV, jogcímenként</a></span></h2>
  <div class="filters" role="group" aria-label="Szűrés frakcióra és névre">{fbtn}<input type="search" data-filter-table="szonokok" placeholder="név" aria-label="Szűrés névre" style="min-width:140px"></div>
  <div class="tablewrap" tabindex="0"><table id="szonokok" data-page-size="25"><caption class="vh">Felszólalónként a mért érdemi beszédidő, a felszólalások száma és a legnagyobb jogcím</caption>
    <thead><tr><th scope="col">Felszólaló</th><th scope="col">Frakció</th><th scope="col" class="num">Mért idő</th>
    <th scope="col" class="num">Érdemi felszólalás</th><th scope="col">Legtöbb idő ezen a jogcímen</th></tr></thead>
    <tbody>{"".join(trs)}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A sorrend a mért érdemi beszédidő — ez összeadás, nem
  értékelés. Két képviselő ideje csak azonos szerepben vethető össze: a vezérszónoki idő a frakcióé, minden
  frakció kap rá keretet, és többnyire a kijelölt szónoka mondja el. Aki nem képviselő, akkor szerepel itt, ha a
  jegyzőkönyv sorai azonosítóval kötik hozzá a felszólalását — akit csak névvel említ a lista, az ebből a
  táblából kimarad; náluk a frakció rovat üres. A teljes jogcímenkénti bontás a CSV-ben van. Ami a jegyzőkönyvben hossz nélkül
  szerepel, az itt nem számít.</div>
</section>
"""


def build_floor_page(inp: dict, ft: dict) -> str:
    """beszedido/index.html — the cycle's floor time: the years, who used it, and on what terms."""
    cycle, depth = inp["cycle"], 1 + inp["base_depth"]
    years = ft["years"]
    total = ft["seconds"] or 1
    yrows = "".join(
        f'<tr><td class="ts mono"><a href="{y["year"]}.html">{y["year"]}</a></td>'
        f'<td class="num mono">{esc(hu_hours(y["seconds"]))}</td><td class="num mono">{hu_num(y["days"])}</td>'
        f'<td class="num mono">{hu_num(y["speeches"])}</td><td class="num mono">{hu_num(len(y["debates"]))}</td>'
        f'<td class="num mono">{hu_dec(100 * y["attributed"] / (y["seconds"] or 1), 0)}%</td>'
        f'<td><span class="stack" aria-hidden="true" style="display:flex;height:6px;background:var(--line2);min-width:90px">'
        f'<i style="display:block;height:100%;width:{100 * y["seconds"] / max(x["seconds"] for x in years):.1f}%;'
        f'background:var(--dim3)"></i></span></td></tr>' for y in years)
    # The cycle-wide figures are the years' own, re-weighted by how much speaking each year held — not a
    # roster assembled out of per-faction annual maxima, which is what stood here and is a House that never
    # sat: cycle 36 came out at 417 members of a 386-seat chamber, and every ratio on the panel was inflated
    # by the same factor with a footnote underneath calling it the roll calls' own count.
    fac_all: dict[str, int] = {}
    exp_all: dict[str, float] = {}
    seat_all: dict[str, float] = {}
    wtotal = sum(y["weighted"] for y in years) or 1
    for y in years:
        for f, s in y["factions"].items():
            fac_all[f] = fac_all.get(f, 0) + s
        for f, e in y["expected"].items():
            exp_all[f] = exp_all.get(f, 0.0) + e * y["weighted"] / wtotal
        for f, n in y["seats"].items():
            seat_all[f] = seat_all.get(f, 0.0) + n * y["weighted"] / wtotal
    fac_all = dict(sorted(fac_all.items(), key=lambda kv: -kv[1]))
    unattr = 1 - sum(fac_all.values()) / total
    forms = ft["forms"]
    # The same table once per faction, drawn at build time from floor_time's own kind × faction split — the
    # arithmetic never runs in the browser, a script only chooses which finished table is visible. Without a
    # script the buttons stay hidden and the whole-cycle table stands alone; the per-faction numbers are in
    # bontas.csv either way. The share column inside a variant is the share of that faction's own attributed
    # time, and the line above the table says so before anyone reads a percentage.
    fbf = ft.get("forms_by_faction") or {}
    def form_table(kv: dict, cap: str) -> str:
        tot_f = sum(kv.values()) or 1
        mx = max(kv.values()) if kv else 1
        rws = "".join(
            f'<tr><td>{term(k)}</td><td class="num mono">{esc(hu_hours(v))}</td>'
            f'<td class="num mono">{hu_dec(100 * v / tot_f, 1)}%</td>'
            f'<td><span class="stack" aria-hidden="true" style="display:flex;height:6px;background:var(--line2);min-width:90px">'
            f'<i style="display:block;height:100%;width:{100 * v / mx:.1f}%;background:var(--dim3)"></i></span></td></tr>'
            for k, v in kv.items())
        return (f'<div class="tablewrap" tabindex="0"><table><caption class="vh">{esc(cap)}</caption>'
                f'<thead><tr><th scope="col">Fajta (az API szövege)</th><th scope="col" class="num">Idő</th>'
                f'<th scope="col" class="num">Hányad</th><th scope="col"><span class="vh">Ábra</span></th></tr></thead>'
                f'<tbody>{rws}</tbody></table></div>')
    glossary_html = kind_glossary(forms)
    fft_buttons = ('<button type="button" data-fft="" class="on">minden frakció</button>'
                   + "".join(f'<button type="button" data-fft="{esc(f)}">{esc(f)}</button>' for f in fbf))
    fft_variants = "".join(
        f'<div class="ffv" data-ffv="{esc(f)}" hidden>'
        f'<div class="hero-meta" style="margin:2px 0 6px">{esc(f)}: a hányad a frakció saját idejéből értendő, nem az egész Házéból.</div>'
        f'{form_table(kv, f"A felszólalás fajtái — {f}")}</div>'
        for f, kv in fbf.items())
    frows = "".join(
        f'<tr><td>{term(k)}</td><td class="num mono">{esc(hu_hours(s))}</td>'
        f'<td class="num mono">{hu_dec(100 * s / total, 1)}%</td>'
        f'<td><span class="stack" aria-hidden="true" style="display:flex;height:6px;background:var(--line2);min-width:90px">'
        f'<i style="display:block;height:100%;width:{100 * s / max(forms.values()):.1f}%;background:var(--dim3)"></i>'
        f'</span></td></tr>' for k, s in forms.items())
    stages = ft["stages"]
    srows = "".join(
        f'<tr><td>{esc(k)}</td><td class="num mono">{esc(hu_hours(s))}</td>'
        f'<td class="num mono">{hu_dec(100 * s / max(sum(stages.values()), 1), 1)}%</td></tr>'
        for k, s in list(stages.items())[:12])
    n_deb = sum(len(y["debates"]) for y in years)
    attributed = sum(y["attributed"] for y in years)
    slot_s = total - attributed
    return page_head(f'Beszédidő · {cycle}. ciklus · karzat',
                     f'A {cycle}. ciklus érdemi felszólalásainak ideje évenként, vitánként és formánként — a Ház saját napirendjéből számolva.',
                     depth) + topbar(inp, [("beszédidő", None)], 1) + f"""
<div class="hero-h"><h1>Beszédidő</h1><small class="label" data-kz-text>{cycle}. ciklus · {esc(hu_hours(ft["seconds"]))} · {hu_num(ft["speeches"])} mért idejű érdemi felszólalás · {hu_num(n_deb)} vita</small></div>
{transcript_note(inp)}
<p class="lede">Mire ment el a Ház ideje: {esc(hu_hours(ft["seconds"]))} érdemi felszólalás {hu_num(len(years))} naptári évben. Érdemi az, ahol valaki a tárgyhoz szól; az ülésvezetés, a bejelentés és a többi eljárási sor nincs benne.
Minden felszólalás egy napirendi ponthoz tartozik, és az idő {hu_dec(100 * attributed / total, 0)}%-a irományhoz
— a Házhoz benyújtott irathoz — is kötődik. A csoportosítás mindenütt a jegyzőkönyv saját címkéit követi;
<b>a lap nem címkéz, csak összead</b>. Egy tárgy egy vita akkor is, ha a Ház több lépésben tárgyalta; a szakaszok
külön is látszanak. Ami a jegyzőkönyvben hossz nélkül szerepel, az kimarad.</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Évről évre</span><span class="tag">{hu_num(len(years))} év · <a href="vitak.csv">CSV, minden vita</a></span></h2>
  <div class="tablewrap" tabindex="0"><table><caption class="vh">Évenként a beszédidő, az ülésnapok, a felszólalások és a viták száma</caption><thead><tr><th scope="col">Év</th><th scope="col" class="num">Idő</th>
    <th scope="col" class="num">Ülésnap</th><th scope="col" class="num">Felszólalás</th>
    <th scope="col" class="num">Vita</th><th scope="col" class="num">Irományhoz kötve</th>
    <th scope="col"><span class="vh">Ábra</span></th></tr></thead><tbody>{yrows}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Az „irományhoz kötve” oszlop azt mondja meg, hogy az
  év idejéből mennyiről lehet tudni, melyik ügyről szólt. A többi olyan napirendi pont alatt hangzott el,
  amelyik nem nevez meg irományt — ezek évenként külön sorban szerepelnek, összesen {esc(hu_hours(slot_s))}
  ({hu_dec(100 * slot_s / total, 1)}% a cikluson belül). Ezek nem témák, hanem időkeretek: a napirend időt ad
  rájuk, de ügyet nem nevez meg. A legnagyobb közülük a napirend előtti felszólalásoké.{long_day_note(inp)}</div>
</section>
{floor_ratio_panel(inp, fac_all, exp_all, seat_all, unattr, f"{cycle}. ciklus") if len(years) > 1 else ""}
{speakers_panel(inp)}<section class="panel" id="jogcim">{CORNERS}
  <h2><span data-kz-text>Milyen jogcímen</span><span class="tag">{hu_num(len(forms))} fajta</span></h2>
  <p class="lede">Nem arról, <i>miről</i> beszélt a Ház, hanem arról, <i>milyen jogon jutott valaki szóhoz</i>.
  A vezérszónoki idő frakciónként jár, nem képviselőnként — ezért lehet, hogy a legnagyobb frakció beszél a
  legkevesebbet a súlyához képest.</p>
  <div class="filters" role="group" aria-label="Szűrés frakcióra">{fft_buttons}</div>
  {glossary_html}
  <div class="ffv" data-ffv=""><div class="tablewrap" tabindex="0"><table><caption class="vh">A felszólalás fajtái és a rájuk fordított idő</caption><thead><tr><th scope="col">Fajta (az API szövege)</th><th scope="col" class="num">Idő</th>
    <th scope="col" class="num">Hányad</th><th scope="col"><span class="vh">Ábra</span></th></tr></thead>
    <tbody>{frows}</tbody></table></div></div>
  {fft_variants}
  <div class="hero-meta prose" style="margin-top:8px" data-floor="forms-warning"><b>Ez a lista ciklusok között nem
  hasonlítható össze.</b> A <b>2014 előtti</b> jegyzőkönyvek „expozét” és „sürgősség indoklását” írnak ott, ahol a
  későbbiek „előterjesztő nyitóbeszédét”: két ciklus fajtánkénti megoszlását egymás mellé téve nem a Házat
  mérnénk, hanem azt, ki és mikor gépelte a jegyzőkönyvet. Egy cikluson belül viszont ugyanaz a szókincs.</div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>A vita szakaszai</span><span class="tag">a tizenkét legnagyobb</span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><caption class="vh">A vita szakaszai és a rájuk fordított idő</caption><thead><tr><th scope="col">Szakasz (a napirendi pont szövegéből)</th>
    <th scope="col" class="num">Idő</th><th scope="col" class="num">Hányad</th></tr></thead><tbody>{srows}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Ha egy napirendi pont irományt nevez meg, a szövege
  kivétel nélkül így épül fel: „<span class="mono">&lt;szakasz&gt; &lt;irományszám&gt; &lt;cím&gt;</span>”.
  Ezért nem kell találgatni: a szöveget az irományszámnál vágom ketté — ami előtte áll, az a szakasz, ami
  utána, az a tárgy. A „Hányad” oszlop nem a ciklus teljes idejéhez képest értendő, hanem ahhoz az időhöz,
  amelyiknél a napirendi pont szakaszt is megnevez.</div>
</section>
{cite_html(inp, f'{cycle_dir(cycle)}beszedido/index.html', f'Beszédidő — {cycle}. ciklus', f'{cycle}-beszedido', csv_href='vitak.csv')}
""" + page_tail(inp, 1)


FLOOR_OPEN = 20            # how many of a year's debates are printed opened up, largest first


def build_floor_year_page(inp: dict, ft: dict, y: dict, have: set[int]) -> str:
    """beszedido/<year>.html — one year's debates, the longest twenty of them opened up.

    Only the longest twenty carry their faction and form breakdown, and the number is a stated rule on the
    page rather than a silent cap. A year holds up to 1,225 debates (2015); giving every one of them an
    expandable breakdown would put some seventy thousand elements in the document, which is the same mistake
    this project already made once by rendering 17,584 result rows into a page that then took seconds to
    paint. The twenty largest are between a fifth and three quarters of a year depending on how concentrated
    it was, the table below lists every one of them, and the CSV beside the page carries the breakdowns for
    all — so the page prints that share rather than promising a range."""
    cycle, depth = inp["cycle"], 1 + inp["base_depth"]
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    tot = y["seconds"] or 1
    opened = []
    for i, d in enumerate(y["debates"][:FLOOR_OPEN], 1):
        stages = "".join(f'<li><span>{esc(k)}</span> <span class="mono">{esc(hu_hours(v))}</span></li>'
                         for k, v in d["stages"].items())
        opened.append(
            f'<details class="floorrow"><summary><span class="mono num">{hu_dec(100 * d["seconds"] / tot, 1)}%</span>'
            f'<span class="mono">{esc(hu_hours(d["seconds"]))}</span>'
            f'<span class="t">{esc(d["title"] or "—")}</span>'
            f'<span class="mono dim">{esc(" · ".join(d["bills"]))}</span></summary>'
            f'<div class="floorbody">'
            f'<div class="hero-meta mono" style="margin-bottom:6px">{floor_bill_links(inp, d["bills"], have, depth)}'
            f' · {hu_num(d["speeches"])} felszólalás</div>'
            + (f'<ul class="stagelist">{stages}</ul>' if stages else "")
            + floor_split(inp, d["factions"], d["seconds"], "Frakció", colour)
            + floor_split(inp, d["forms"], d["seconds"], "Fajta")
            + '</div></details>')
    trs = "".join(
        f'<tr><td class="num mono">{esc(hu_hours(d["seconds"]))}</td>'
        f'<td class="num mono">{hu_dec(100 * d["seconds"] / tot, 2)}%</td>'
        f'<td class="mono">{floor_bill_links(inp, d["bills"], have, depth)}</td>'
        f'<td>{esc(d["title"] or "—")}</td><td class="num mono">{hu_num(d["speeches"])}</td></tr>'
        for d in y["debates"])
    slots = "".join(
        f'<tr><td class="num mono">{esc(hu_hours(d["seconds"]))}</td>'
        f'<td class="num mono">{hu_dec(100 * d["seconds"] / tot, 1)}%</td>'
        f'<td>{esc(d["event"])}</td><td class="num mono">{hu_num(d["speeches"])}</td></tr>'
        for d in y["slots"])
    slot_s = tot - y["attributed"]
    top = sum(d["seconds"] for d in y["debates"][:FLOOR_OPEN])
    return page_head(f'Beszédidő {y["year"]} · {cycle}. ciklus · karzat',
                     f'A Ház {y["year"]}. évi érdemi felszólalásainak ideje vitánként — a {cycle}. ciklus.',
                     depth) + topbar(inp, [("beszédidő", "index.html"), (y["year"], None)], 1) + f"""
<div class="hero-h"><h1>{y["year"]}</h1><small class="label" data-kz-text>{esc(hu_hours(y["seconds"]))} mért idejű érdemi felszólalás · {hu_num(y["days"])} ülésnap jegyzőkönyve · {hu_num(len(y["debates"]))} vita · {cycle}. ciklus</small></div>
{transcript_note(inp, y["year"])}
<p class="lede">Ennyi időt töltött a Ház tárgyalással ebben az évben, és ezekkel az ügyekkel. A sorrend az
időé. A <b>{hu_num(min(FLOOR_OPEN, len(y["debates"])))} leghosszabb vita felnyitható</b> — együtt az év
{hu_dec(100 * top / tot, 0)}%-a —, alattuk mind a {hu_num(len(y["debates"]))} egy táblában.</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>A leghosszabb viták</span><span class="tag">kattints a sorra a bontásért</span></h2>
  {"".join(opened) or '<div class="hero-meta prose">Ebben az évben nincs irományhoz kötött vita.</div>'}
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Iromány nélkül</span><span class="tag">{esc(hu_hours(slot_s))} · {hu_dec(100 * slot_s / tot, 1)}% az évből</span></h2>
  <div class="tablewrap" tabindex="0" style="border:0"><table><caption class="vh">Az irományt meg nem nevező napirendi pontok és a rájuk fordított idő</caption><thead><tr><th scope="col" class="num">Idő</th>
    <th scope="col" class="num">Hányad</th><th scope="col">Napirendi pont</th>
    <th scope="col" class="num">Felszólalás</th></tr></thead><tbody>{slots or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">Ezek nem témák, hanem időkeretek: a napirendi pont
  időt ad, de nem nevez meg ügyet. Külön sorban maradnak. Ha szétosztanám őket a viták között, az év egy
  jelentős része olyan ügyekhez kerülne, amelyekről valójában nem szólt.</div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Minden vita</span><span class="tag">{hu_num(len(y["debates"]))} sor · <a href="vitak.csv">CSV</a> · <a href="bontas.csv">a bontásokkal</a></span></h2>
  <div class="tablewrap" tabindex="0"><table data-page-size="25" data-counter="dv"><caption class="vh">Az év minden vitája időrendben, a leghosszabbal kezdve</caption><thead><tr><th scope="col" class="num">Idő</th>
    <th scope="col" class="num">Hányad</th><th scope="col">Iromány</th><th scope="col">Tárgy (az Országgyűlés címe)</th>
    <th scope="col" class="num">Felszólalás</th></tr></thead><tbody>{trs or '<tr><td colspan="5">—</td></tr>'}</tbody></table></div>
  <div class="filters"><span class="n" id="dv" aria-live="polite"></span></div>
  <div class="hero-meta prose" style="margin-top:8px">Egy sor egy vita, nem egy iromány, és <b>ugyanaz az
  iromány több sorban is szerepelhet</b>, ha a Ház különböző társaságban vette elő: Finnország NATO-csatlakozását
  az általános vitán Svédországéval együtt tárgyalták, a bizottsági jelentések vitáján viszont önmagában. Egy
  iromány teljes idejéhez tehát az őt megnevező sorokat kell összeadni; az év összegét viszont a sorok adják ki,
  mert egyetlen felszólalás sem szerepel kétszer.</div>
</section>
{floor_ratio_panel(inp, y["factions"], y["expected"], y["seats"], 1 - sum(y["factions"].values()) / tot, y["year"])}
{cite_html(inp, f'{cycle_dir(cycle)}beszedido/{y["year"]}.html', f'Beszédidő {y["year"]} — {cycle}. ciklus', f'{cycle}-beszedido-{y["year"]}', csv_href='vitak.csv')}
""" + page_tail(inp, 1)


OEVK_FILE = ROOT / "reference" / "valasztas" / "oevk_telepules.json"


LISTCAP_FILE = ROOT / "reference" / "parlament" / "listakorlat.json"


def list_cap() -> dict:
    """What the vote-listing service's 400-row cap costs us (reference/parlament/listakorlat.json).

    szavazasok.cgi answers at most 400 votes per request and keeps the latest ones; its parameters take dates only.
    Month-sized requests were therefore truncated — the day-level re-listing fixed every month, except the days that
    on their own held more than 400 votes. Those days keep their last 400 and the earlier ones are unreachable, so
    every page that would otherwise claim completeness says how many days are short instead."""
    if not LISTCAP_FILE.exists():
        return {}
    return json.loads(LISTCAP_FILE.read_text(encoding="utf-8"))


def truncated_days(cycle: int) -> list[str]:
    """The cycle's sitting days that the 400-row cap still cuts short, newest first."""
    cap = list_cap()
    from karzat.normalise import CYCLE_STARTS as starts               # cycle → the day its constituent sitting fell on
    out = []
    for day in cap.get("days_still_truncated") or []:
        iso = day.replace(".", "-")
        c = max((k for k, v in starts.items() if iso >= v), default=None)
        if c == cycle:
            out.append(iso)
    return sorted(out, reverse=True)


POSTCODE_FILE = ROOT / "reference" / "valasztas" / "iranyitoszam.json"


def postcodes() -> dict:
    """Postcode → the annex's settlement names (reference/valasztas/iranyitoszam.json; empty when absent)."""
    if not POSTCODE_FILE.exists():
        return {}
    return json.loads(POSTCODE_FILE.read_text(encoding="utf-8"))


def oevk_settlements() -> dict:
    """The electoral-district annex as parsed into reference/valasztas/oevk_telepules.json (empty when absent)."""
    if not OEVK_FILE.exists():
        return {}
    return json.loads(OEVK_FILE.read_text(encoding="utf-8"))


COUNTY_ALIAS = {"Csongrád": "Csongrád-Csanád"}     # the API's records keep the pre-2020 county name; the annex has the current one


def county_name(c: str | None) -> str | None:
    return COUNTY_ALIAS.get(c or "", c)


def vote_matrix(inp: dict) -> dict:
    """adatok/matrix.json — every roll call of the cycle as one string, a character per member.

    The comparison and the quiz both ask the same thing of the record: who cast what on which vote. The
    per-member files answer it one member at a time (230 kB each), which is two hundred requests for a
    question about two hundred people. This is the same store turned sideways: `positions[k][j]` is the
    code member j gave on vote k, in the store's own seven codes, and "-" where the member was not in the
    roll at all. Quorum checks are left out, as everywhere agreement is counted: presence is not a position."""
    st = inp["store"]
    members = sorted(st["members"], key=lambda a: name_key(st["members"][a]["name"]))
    col = {a: i for i, a in enumerate(members)}
    votes, rows = [], []
    for ts in inp["order"]:
        v = inp["by_ts"][ts]
        pos = st["positions"].get(ts) or []
        if v.get("kind") == "jelenlet" or not pos:
            continue
        line = ["-"] * len(members)
        for azon, _f, code in pos:
            if azon in col:
                line[col[azon]] = code
        mo = v["motions"][0] if v.get("motions") else {}
        votes.append([v["slug"], v["on_date"], mo.get("iromany") or "", mo.get("title") or "", v.get("result_raw") or ""])
        rows.append("".join(line))
    return {"cycle": inp["cycle"], "codes": dict(st["codes"], **{"-": "nem_volt_a_nevsorban"}),
            "members": [[a, st["members"][a]["name"], st["members"][a].get("faction") or ""] for a in members],
            "votes": votes, "positions": rows}


def build_compare_page(inp: dict) -> str:
    """osszevetes/index.html — two members, the votes both cast, and the ones they cast differently."""
    st = inp["store"]
    opts = "".join(f'<option value="{esc(a)}">{esc(st["members"][a]["name"])} ({esc(st["members"][a].get("faction") or "—")})</option>'
                   for a in sorted(st["members"], key=lambda a: name_key(st["members"][a]["name"])))
    n_votes = len(vote_matrix(inp)["votes"])
    return page_head(f'Összevetés · {inp["cycle"]}. ciklus · karzat',
                     f'Két képviselő a {inp["cycle"]}. ciklusban: hányszor szavaztak ugyanúgy, és mely szavazásokon tértek el egymástól.', 1 + inp["base_depth"]) + \
        topbar(inp, [("összevetés", None)], 1) + f"""
<div class="hero-h"><h1>Összevetés</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {hu_num(len(st["members"]))} képviselő · {hu_num(n_votes)} név szerinti szavazás</small></div>
<p class="lede">Válassz két képviselőt. Az oldal megszámolja, hány szavazáson adott le mindkettő szavazatot, hányszor
szavaztak ugyanúgy, és felsorolja azokat, ahol eltértek. Csak az igen, a nem és a tartózkodás számít szavazatnak:
aki hiányzott vagy nem nyomott gombot, annál nincs mit összevetni.</p>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Két képviselő</span><span class="tag">a számolás a te böngésződben fut</span></h2>
  <div class="filters"><label class="sub" for="cmpa">egyik</label> <select id="cmpa" aria-label="Az egyik képviselő"><option value="">— válassz —</option>{opts}</select>
  <label class="sub" for="cmpb">másik</label> <select id="cmpb" aria-label="A másik képviselő"><option value="">— válassz —</option>{opts}</select></div>
  <div id="cmpout" aria-live="polite"></div>
  <noscript><div class="hero-meta prose">Ez a lap a böngésződben számol, tehát JavaScript nélkül nem működik. Ugyanez
  az adat letölthető: minden képviselőpár egyezése a <a href="../kohezio/kepviselo_parok.csv">kohézió CSV-jében</a>,
  a teljes szavazatmátrix a <a href="../adatok/matrix.json">matrix.json</a> fájlban.</div></noscript>
  <div class="hero-meta prose" style="margin-top:8px">A frakció annál a képviselőnél a legutóbbi, amit a nyilvántartás
  rögzít; aki ciklus közben váltott, annál a korábbi szavazatok a korábbi frakcióban születtek. A határozatképesség
  ellenőrzése nem szavazás, az kimarad. Az adat: <a href="../adatok/matrix.json">matrix.json</a>.</div>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}osszevetes/index.html', f'Összevetés — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-osszevetes')}
""" + page_tail(inp, 1)


QUIZ_N = 10


def quiz_questions(inp: dict) -> list[dict]:
    """Up to ten final votes on bills where the factions did not all vote the same way, one per bill.

    The choice is made by rule and not by hand, so nobody picks the questions that flatter a side: a final
    vote ("önálló indítvány … elfogadva" or elutasítva) on a T/ bill, with a title, where at least two
    factions' pluralities differ. Among those, the ones that split the House in a way no earlier pick did
    come first, then the most recent — otherwise all ten would be the same government-against-opposition
    line and the answer would be known after the first."""
    plur = inp["alignment"]["plurality_by_vote"]
    seen_bill, cands = set(), []
    for ts in reversed(inp["order"]):
        v = inp["by_ts"][ts]
        mo = v["motions"][0] if v.get("motions") else {}
        num, title, outcome = mo.get("iromany") or "", mo.get("title") or "", mo.get("outcome") or ""
        p = {f: x[0] for f, x in (plur.get(ts) or {}).items() if x and x[0]}      # (position, how many, of how many)
        if (v.get("kind") != "dontes" or not num.startswith("T/") or not title or not outcome.startswith("önálló indítvány")
                or "része" in outcome or len(set(p.values())) < 2 or num in seen_bill):
            continue
        seen_bill.add(num)
        cands.append({"ts": ts, "slug": v["slug"], "date": v["on_date"], "iromany": num, "title": title,
                      "result": v.get("result_raw") or "", "plur": p})
    picked, patterns = [], set()
    for c in cands:                                              # first pass: one of each way the House split
        key = tuple(sorted(c["plur"].items()))
        if key not in patterns and len(picked) < QUIZ_N:
            patterns.add(key); picked.append(c)
    for c in cands:                                              # then the most recent of the rest
        if c not in picked and len(picked) < QUIZ_N:
            picked.append(c)
    return sorted(picked, key=lambda c: c["date"])


def build_quiz_page(inp: dict) -> str:
    """kviz/index.html — ten real final votes; the reader answers, and sees which members voted the same way."""
    qs = quiz_questions(inp)
    code = {"igen": "i", "nem": "n", "tartozkodott": "t"}
    items = ""
    for i, q in enumerate(qs, 1):
        pl = json.dumps({f: code.get(p, "") for f, p in q["plur"].items()}, ensure_ascii=False, separators=(",", ":"))
        radios = "".join(f'<label><input type="radio" name="q{i}" value="{val}"{" checked" if not val else ""}> {lab}</label>'
                         for val, lab in (("i", "igen"), ("n", "nem"), ("t", "tartózkodom"), ("", "kihagyom")))
        items += (f'<fieldset class="quizq" data-slug="{esc(q["slug"])}" data-plur="{esc(pl)}"><legend>{i}. {esc(q["title"])}</legend>'
                  f'<p class="sub">{esc(q["iromany"])} · zárószavazás · {esc(hu_date(q["date"]))} · '
                  + (f'<a href="../iromany/{an.bill_key(q["iromany"])[0]}.html">az iromány</a> · ' if an.bill_key(q["iromany"])[0] is not None else "") +
                  f'<a href="../szavazas/{esc(q["slug"])}.html">a szavazás</a></p><div class="quizr">{radios}</div></fieldset>')
    return page_head(f'Kivel szavaznál? · {inp["cycle"]}. ciklus · karzat',
                     f'{len(qs)} valódi zárószavazás a {inp["cycle"]}. ciklusból: te hogyan szavaztál volna, és melyik képviselő szavazott ugyanúgy.', 1 + inp["base_depth"]) + \
        topbar(inp, [("kivel szavaznál?", None)], 1) + f"""
<div class="hero-h"><h1>Kivel szavaznál?</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {len(qs)} valódi zárószavazás · semmit nem tárolunk</small></div>
<p class="lede">{len(qs)} törvényjavaslat, amelyről a Ház megosztottan szavazott. Jelöld be, te hogyan szavaztál volna,
és megmutatjuk, melyik frakció és melyik képviselő szavazott a leggyakrabban ugyanúgy. A válaszaid a böngésződben
maradnak: nem küldjük el és nem tároljuk őket.</p>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>A szavazások</span><span class="tag">a cím az iromány hivatalos címe</span></h2>
  <form id="quiz" class="quiz">{items}
  <div class="filters"><button type="button" id="quizgo">mutasd az eredményt</button></div></form>
  <div id="quizout" aria-live="polite"></div>
  <noscript><div class="hero-meta prose">Az eredményt a böngésződ számolja ki, tehát JavaScript nélkül nem jelenik
  meg. A szavazások lapjai így is megnyithatók, és mindegyiken ott van, ki hogyan szavazott.</div></noscript>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mit mutat és mit nem</span></h2>
  <p class="prose">Ez játék, nem mérés. {len(qs)} szavazás kevés ahhoz, hogy bárkiről ítéletet mondjon, és egy törvény
  címe nem mondja el, mi van benne: mielőtt válaszolsz, az iromány lapján megnézheted. A kérdéseket nem kézzel
  válogattuk. A szabály: a ciklus zárószavazásai közül azok, ahol legalább két frakció többsége eltérően szavazott,
  irományonként egy; előre kerülnek azok, amelyek másképp osztották meg a Házat, mint a többi. A képviselőknél csak
  az számít, amit ténylegesen leadtak: aki a megválaszolt szavazások háromnegyedénél kevesebben szavazott, kimarad a
  sorrendből.</p>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}kviz/index.html', f'Kivel szavaznál? — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-kviz')}
""" + page_tail(inp, 1)


DISSENT_DAYS_SHOWN = 12


def dissent_days(inp: dict) -> list[dict]:
    """The dissent record grouped by sitting day, newest first: per day, per member, the votes they broke on."""
    days: dict[str, dict] = {}
    for e in dissent_events(inp):
        v = e["vote"]
        d = days.setdefault(v["on_date"], {"date": v["on_date"], "votes": set(), "members": {}})
        d["votes"].add(v["ts"])
        for x in e["dissents"]:
            m = d["members"].setdefault(x["azon"] or x["name"], {"azon": x["azon"], "name": x["name"], "faction": x["faction"], "votes": []})
            m["votes"].append({"slug": v["slug"], "iromany": v.get("iromany"), "title": v.get("title"),
                               "position": x["position"], "plurality": x["plurality"]})
    out = []
    for date in sorted(days, reverse=True):
        d = days[date]
        d["n_votes"] = len(d["votes"])
        d["members"] = sorted(d["members"].values(), key=lambda m: (-len(m["votes"]), name_key(m["name"])))
        out.append(d)
    return out


def build_dissent_days_page(inp: dict) -> str:
    """kilogok/index.html — sitting day by sitting day, who voted against their own faction's majority."""
    every = dissent_days(inp)
    days = every[:DISSENT_DAYS_SHOWN]             # the page is for what just happened; the whole record is the CSV
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    n_all = sum(len(m["votes"]) for d in every for m in d["members"])
    secs = ""
    for d in days:
        rows = ""
        for m in d["members"]:
            who = f'<a href="../kepviselo/{esc(m["azon"])}.html">{esc(m["name"])}</a>' if m["azon"] else esc(m["name"])
            links = "<br>".join(
                f'<a href="../szavazas/{esc(v["slug"])}.html">{esc(v["iromany"] or "szavazás")}{" · " + esc(cut(v["title"], 70)) if v.get("title") else ""}</a>'
                f' — {esc(POSITION_LABEL.get(v["position"], v["position"]))}, a frakciója: {esc(POSITION_LABEL.get(v["plurality"], v["plurality"]))}'
                for v in m["votes"])
            rows += (f'<tr><td>{who}</td><td><span class="pos"><i class="d" style="--c:{colour.get(m["faction"] or "", "#8a8a8a")}"></i>{esc(m["faction"] or "—")}</span></td>'
                     f'<td class="num mono">{len(m["votes"])}</td><td>{links}</td></tr>')
        n_d = sum(len(m["votes"]) for m in d["members"])
        secs += (f'<section class="panel" id="d{esc(d["date"])}">{CORNERS}<h2><span data-kz-text>{esc(hu_date(d["date"]))}</span>'
                 f'<span class="tag">{hu_num(len(d["members"]))} képviselő · {hu_num(n_d)} különvélemény · {hu_num(d["n_votes"])} szavazáson</span></h2>'
                 f'<div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Képviselő</th><th scope="col">Frakció</th>'
                 f'<th scope="col" class="num">Hányszor</th><th scope="col">Melyik szavazáson (ő, és a frakciója többsége)</th></tr></thead><tbody>{rows}</tbody></table></div></section>')
    if not days:
        secs = f'<section class="panel">{CORNERS}<p class="prose">Ebben a ciklusban eddig senki nem szavazott a frakciója többsége ellen.</p></section>'
    return page_head(f'Kilógók napról napra · {inp["cycle"]}. ciklus · karzat',
                     f'A {inp["cycle"]}. ciklus ülésnapjai sorban: ki szavazott a saját frakciója többsége ellen, melyik szavazáson, és hogyan.', 1 + inp["base_depth"],
                     feeds=[("../feed/kulonvelemeny.xml", f'karzat · különvélemények · {inp["cycle"]}. ciklus')]) + \
        topbar(inp, [("kilógók", None)], 1) + f"""
<div class="hero-h"><h1>Kilógók napról napra</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {hu_num(len(every))} ülésnapon {hu_num(n_all)} különvélemény · itt a legutóbbi {hu_num(len(days))} nap</small></div>
<p class="lede">Ülésnaponként azok a képviselők, akik legalább egyszer másképp szavaztak, mint a saját frakciójuk
többsége. A legfrissebb nap van elöl, és a lap a legutóbbi {hu_num(len(days))} ilyen napot mutatja; a ciklus összes
különvéleménye a CSV-ben van. Ez tény, nem minősítés: egy különvélemény lehet lelkiismereti döntés,
megegyezés szerinti kivétel vagy tévedés is, és a jegyzőkönyv nem mondja meg, melyik.</p>
<div class="hero-meta prose">Különvélemény az, ha valaki igennel, nemmel vagy tartózkodással szavaz, a frakciója
többsége pedig e három közül mással. Ha a frakcióban döntetlen volt, nincs többség, tehát nincs különvélemény sem.
A hiányzás nem számít annak. Értesítés új különvéleményről: <a href="../feed/index.html">csatornák</a> ·
letöltés: <a href="../adatok/kulonvelemenyek.csv">CSV</a>.</div>
{secs}
{cite_html(inp, f'{cycle_dir(inp["cycle"])}kilogok/index.html', f'Kilógók napról napra — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-kilogok', csv_href="../adatok/kulonvelemenyek.csv")}
""" + page_tail(inp, 1)


def build_kepviselom_page(inp: dict) -> str:
    """kepviselom/index.html — Ki a képviselőm? By constituency (county → number → MP), the list MPs, a name box."""
    mps = inp["mps"]
    colour = {f["id"]: f["colour"] for f in inp["facs"]}
    keep = (lambda m: bool(m.get("current"))) if not inp["closed"] else (lambda m: True)      # today's sitters, or the whole cycle's roster
    egy = sorted((m for m in mps.values() if m.get("mandate_kind") == "egyeni" and keep(m)), key=lambda m: (name_key(county_name(m.get("county")) or ""), m.get("constituency_no") or 0))
    lis = sorted((m for m in mps.values() if m.get("mandate_kind") == "lista" and keep(m)), key=lambda m: name_key(m["name"]))
    other = sorted((m for m in mps.values() if m.get("mandate_kind") not in ("egyeni", "lista") and keep(m)), key=lambda m: name_key(m["name"]))
    def row(m, oevk):
        c = colour.get(m.get("faction") or "", "#8a8a8a")
        return (f'<tr data-name="{esc(name_key(m["name"]))}"><td>{esc(oevk)}</td><td class="withthumb">{portrait_html(m, "thumb")}<a href="../kepviselo/{esc(m["p_azon"])}.html">{esc(m["name"])}</a></td>'
                f'<td><span class="pos"><i class="d" style="--c:{c}"></i>{esc(m.get("faction") or "—")}</span></td>'
                f'<td class="mono"><a href="../kepviselo/{esc(m["p_azon"])}.xml" title="különvéleményei">Atom</a> · <a href="../kepviselo/{esc(m["p_azon"])}-heti.xml" title="heti összefoglaló">heti</a></td></tr>')
    erows = "".join(row(m, f'{county_name(m.get("county")) or "—"} {m.get("constituency_no") or ""}. OEVK') for m in egy)
    oevk_map = {f'{county_name(m.get("county"))}-{m.get("constituency_no")}': [m["p_azon"], m["name"], m.get("faction")] for m in egy if m.get("county") and m.get("constituency_no")}
    oevk_map_json = json.dumps(oevk_map, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    oevk_n_settlements = len(oevk_settlements().get("settlements") or {})
    n_zip = len(postcodes().get("map") or {})
    lrows = "".join(row(m, "országos lista") for m in lis) + "".join(row(m, "mandátum: —") for m in other)
    return page_head(f'Ki a képviselőm? · {inp["cycle"]}. ciklus · karzat', f'A {inp["cycle"]}. ciklus képviselői választókerület szerint (megye, OEVK) és az országos listáról; névre szűrhető; minden képviselőnél a heti összefoglaló és a különvélemény-csatorna.', 1 + inp["base_depth"]) + \
        topbar(inp, [("képviselőm", None)], 1) + f"""
<div class="hero-h"><h1>Ki a képviselőm?</h1><small class="label" data-kz-text>{inp["cycle"]}. ciklus · {hu_num(len(egy))} egyéni választókerület · {hu_num(len(lis) + len(other))} listás képviselő{" · a ciklus teljes névsora" if inp["closed"] else ""}</small></div>
<p class="lede">Az egyéni választókerületben megválasztott képviselőt a megye és a kerület száma azonosítja. A listás képviselő listáról szerzett mandátumot, nem választókerületben — neki nincs saját kerülete.{" Lezárt ciklus: mindenki, aki a ciklus névsoraiban szerepelt." if inp["closed"] else ""} Minden képviselő oldalán ott a heti összefoglalója és a különvélemény-csatornája — ez utóbbi azokat a szavazásait gyűjti, ahol a frakciója többségével szemben szavazott.</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Irányítószám vagy település</span><span class="tag">a választókerületi törvény melléklete · {hu_num(oevk_n_settlements)} település és kerület · {hu_num(n_zip)} irányítószám</span></h2>
  <div class="filters"><input id="town" type="search" placeholder="pl. 1114 · 9021 · Szombathely · Budapest XI. kerület" aria-label="Irányítószám vagy település" autocomplete="off" inputmode="text" style="min-width:min(100%,360px)"></div>
  <div id="townres" aria-live="polite"></div>
  <div class="filters"><input id="topic" type="search" placeholder="és miről szavazott? pl. költségvetés · pedagógus · T/566" aria-label="Téma: a képviselőd szavazatai ebben a tárgyban" autocomplete="off" style="min-width:min(100%,420px)"></div>
  <div id="topicres" aria-live="polite"></div>
  <script type="application/json" id="oevk-map">{oevk_map_json}</script>
  <div class="hero-meta prose" style="margin-top:8px">Négy számjegy irányítószámként keres, minden más településnévként. Az irányítószám a települést azonosítja — Budapesten a kerületet —, nem a választókerületet. Egy irányítószámhoz több település is tartozhat, mert több falut szolgálhat ki egy közös posta; ilyenkor mind látszik. Hogy melyik település melyik választókerülethez tartozik, azt a választókerületi törvény melléklete sorolja fel (2011. évi CCIII. törvény, 2. melléklet, a ma hatályos szöveg). Van olyan város és budapesti kerület, amelyik több választókerülethez tartozik: ott a melléklet utcánként húzza meg a határt. Ilyenkor minden szóba jövő választókerület látszik, és a lakcím dönt — a pontos választókerület a valasztas.hu keresőjében nézhető meg. Az irányítószámok a Wikidata adataiból jönnek (P281), névre illesztve a melléklet településneveihez; Budapesten a kódképzés szabálya adja a kerületet (1XYZ → XY. kerület). A listás képviselő nem kötődik településhez — őt az országos listás táblázat sorolja fel lejjebb.</div>
</section>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Egyéni választókerületek</span><span class="tag">megye · kerület · képviselő</span></h2>
  <div class="filters"><input type="search" data-filter-table="oevk" placeholder="megye, név" aria-label="Szűrés megyére vagy névre" style="min-width:200px"><span class="n" id="on" aria-live="polite"></span></div>
  <div class="tablewrap" tabindex="0"><table id="oevk" data-page-size="30" data-counter="on"><thead><tr><th scope="col">Választókerület <span class="sub">({def_term("OEVK", GATEWAY_DEFS)})</span></th><th scope="col">Képviselő</th><th scope="col">Frakció</th><th scope="col">Csatornák <span class="sub">({def_term("Atom-csatorna", GATEWAY_DEFS)})</span></th></tr></thead><tbody>{erows or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
</section>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Országos listáról</span><span class="tag">{hu_num(len(lis))} képviselő</span></h2>
  <div class="filters"><input type="search" data-filter-table="lista" placeholder="név, frakció" aria-label="Szűrés névre vagy frakcióra" style="min-width:200px"><span class="n" id="ln" aria-live="polite"></span></div>
  <div class="tablewrap" tabindex="0"><table id="lista" data-page-size="30" data-counter="ln"><thead><tr><th scope="col">Mandátum</th><th scope="col">Képviselő</th><th scope="col">Frakció</th><th scope="col">Csatornák</th></tr></thead><tbody>{lrows or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
</section>
""" + page_tail(inp, 1)


def prune(dir_: Path, keep: set[Path], suffixes: tuple[str, ...] = (".html", ".json", ".csv", ".xml")) -> int:
    """Remove generated files in dir_ that this build did not write (a vote or MP that left the inputs must not
    linger as a stale, wrongly attributed page). Only the listed extensions, only that directory."""
    n = 0
    if not dir_.is_dir():
        return 0
    for f in dir_.iterdir():
        if f.is_file() and f.suffix in suffixes and f.resolve() not in keep:
            f.unlink()
            n += 1
    return n


class _Writer:
    """Write text files and remember what was written, so the directory can be pruned afterwards."""
    def __init__(self):
        self.written: set[Path] = set()

    def __call__(self, path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        self.written.add(path.resolve())


def build_cycle(out_dir: Path, cycle: int, index_only: bool = False, light: bool = False) -> dict:
    """One cycle's tree: index.html, szavazas/<slug>.html (+ .json/.csv), kepviselo/<azon>.html (+ .json/.csv) + index,
    adatok/ (the dump and its dictionary) — under out_dir. Returns per-MP summaries for the career pages."""
    inp = load_inputs(cycle)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index.html").write_text(build_index(inp, pick_hero(inp)), encoding="utf-8")
    rest_rows = directory_rows(inp)[1]
    if rest_rows:
        (out_dir / LAZY_ROWS_FILE).write_text(lazy_rows_json(rest_rows), encoding="utf-8")
    elif (out_dir / LAZY_ROWS_FILE).exists():
        (out_dir / LAZY_ROWS_FILE).unlink()                    # a directory that shrank back under the line
    n = k = 0
    w = _Writer()
    # Computed for every cycle, not only the ones whose pages are being written: the cross-cycle search index
    # is assembled from all ten cycles' items, so a light pass that skipped this would silently ship a search
    # index holding one cycle. Cheap — the bills come from the already-loaded index.
    bs = an.bills(inp)
    bs = merge_motion_records(bs, inp.get("bill_recs_by_num") or {})

    if not index_only and not light:
        vd = out_dir / "szavazas"
        vd.mkdir(parents=True, exist_ok=True)
        for ts in inp["order"]:
            slug = inp["by_ts"][ts]["slug"]
            w(vd / f"{slug}.html", build_vote_page(inp, ts))
            if not inp["closed"] and embeddable(inp["by_ts"][ts] | vote_bundle(inp, ts)[0]):
                (out_dir / "beagyaz").mkdir(exist_ok=True)
                w(out_dir / "beagyaz" / f"{slug}.html", build_embed_page(inp, ts))
            if not inp["archive"]:
                j, c = vote_exports(inp, ts)
                w(vd / f"{slug}.json", j)
                if inp["store"]["positions"].get(ts):
                    w(vd / f"{slug}.csv", c)
            n += 1
        prune(vd, w.written)
        # feeds: the alert channel — dissents per cycle / faction / MP, and every vote; rewritten at each build
        all_events = dissent_events(inp)                       # every dissent, independents included (the CSV)
        events = channel_events(all_events)                    # what the channels carry (factions only)
        updated = feed_updated(inp)
        cdir = cycle_dir(cycle)
        # hrefs: the deployed origin when known, else relative to the feed file (feed/ and kepviselo/ sit one level
        # below the cycle root, so '../' climbs to the cycle root and one more '../' per cycle level to the site root)
        root = SITE_URL + "/" if SITE_URL else "../" * (inp["base_depth"] + 1)
        fdir = out_dir / "feed"; fdir.mkdir(parents=True, exist_ok=True)
        fw = _Writer()
        fw(fdir / "kulonvelemeny.xml", fd.dissent_feed(cycle, events, updated, root, cdir, "feed/kulonvelemeny.xml", "feed/index.html"))
        fac_counts: dict[str, int] = {}
        for e in events:
            for d in e["dissents"]:
                fac_counts[d["faction"]] = fac_counts.get(d["faction"], 0) + 1
        fac_order = {f["id"]: i for i, f in enumerate(inp["facs"])}
        fac_counts = dict(sorted(fac_counts.items(), key=lambda kv: (fac_order.get(kv[0], 999), kv[0])))
        for f in fac_counts:
            ev_f = [{"vote": e["vote"], "dissents": [d for d in e["dissents"] if d["faction"] == f]} for e in events if any(d["faction"] == f for d in e["dissents"])]
            fw(fdir / f"frakcio-{fd.slug(f)}.xml", fd.dissent_feed(cycle, ev_f, updated, root, cdir, f"feed/frakcio-{fd.slug(f)}.xml", "feed/index.html", faction=f))
        n_diss_by_ts = {e["vote"]["ts"]: len(e["dissents"]) for e in events}
        all_votes = [dict(feed_vote(inp, ts), n_dissent=n_diss_by_ts.get(ts, 0), secret=inp["by_ts"][ts].get("secret")) for ts in reversed(inp["order"])]
        fw(fdir / "szavazasok.xml", fd.votes_feed(cycle, all_votes, updated, root, cdir, "feed/szavazasok.xml"))
        fw(fdir / "index.html", build_feed_page(inp, events, fac_counts, n_independent=sum(1 for e in all_events for d in e["dissents"] if d["faction"] == fd.INDEPENDENT)))
        fw(fdir / "heti.xml", cycle_weekly_feed(inp, updated, root))
        fw(fdir / "felszolalasok.xml", speeches_feed(inp, updated, root))
        if inp["committees"]:
            fw(fdir / "bizottsagok.xml", committees_feed(inp, updated, root))
        prune(fdir, fw.written)
        spd = out_dir / "felszolalas"; spd.mkdir(parents=True, exist_ok=True)
        sw = _Writer()
        sw(spd / "index.html", build_speeches_page(inp))
        # one page + JSON per substantive speech, one page per sitting day, the search page with its shards and meta, the channel
        texts_map = (inp["texts"] or {}).get("texts") or {}
        subs = substantive_rows(inp)
        by_day: dict[int, list[dict]] = {}
        for r in (inp["speeches"] or {}).get("speeches") or []:
            by_day.setdefault(r["ulnap"], []).append(r)
        paged = [r for r in subs if speech_has_page(inp, r, texts_map)]
        for i, r in enumerate(paged):
            sid = speech_id(r)
            t = texts_map.get(sid)
            sw(spd / f"{sid}.html", build_speech_page(inp, r, t, paged[i - 1] if i > 0 else None, paged[i + 1] if i + 1 < len(paged) else None, bs))
            sw(spd / f"{sid}.json", json.dumps({"cycle": cycle, "id": sid, "date": r["date"], "ulnap": r["ulnap"], "seq": r["seq"], "speaker": r.get("speaker_label"), "p_azon": (t or {}).get("azon") or r.get("azon"),
                                                 "faction": r.get("faction"), "kind": r.get("kind"), "role": r.get("role"), "event": r.get("event"), "iromany": r.get("iromany"), "duration_s": r.get("duration_s"),
                                                 "position": (t or {}).get("position"), "chars": (t or {}).get("chars"), "paragraphs": (t or {}).get("paragraphs")}, ensure_ascii=False) + "\n")
        for uln, day_rows in by_day.items():
            sw(spd / f"nap{uln}.html", build_day_page(inp, uln, day_rows, texts_map))
        meta, shards = speech_search_index(inp)
        # The index lives at a versioned address, and the reason is a window this project measured rather than
        # imagined. A shard used to hold [doc, doc, …]; it now holds [doc, tf, doc, tf, …]. The JSON is cached
        # for a day and the script for five minutes, so after a deploy a returning reader has the new code and
        # the old index for up to twenty-four hours — and the new code reads a document id as a frequency:
        # two postings in five vanish and the rest score on numbers that mean nothing. Silently, plausibly.
        # A new path cannot be answered from a cache that has never seen it, which is the only fix that does
        # not depend on timing. The old `idx/` is left behind and the deploy now reports it as an orphan.
        idx_dir = spd / SEARCH_INDEX_DIR; idx_dir.mkdir(parents=True, exist_ok=True)
        iw = _Writer()
        for key, toks in shards.items():
            iw(idx_dir / f"{key}.json", json.dumps(toks, ensure_ascii=False, separators=(",", ":")))
        prune(idx_dir, iw.written, (".json",))
        # The previous version's directory is left where it is, locally and on the distribution. A reader
        # whose cached script is still the old one asks for `idx/` for as long as the script's five minutes
        # last, and deleting it would turn a working old client into a broken one for the sake of tidiness.
        # The deploy reports it as an orphan every run, so it is visible rather than forgotten; the next
        # deploy after the window has long passed can pass --prune.
        sw(spd / SEARCH_META, json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
        sw(spd / "kereses.html", build_speech_search_page(inp, len(meta), sum(1 for r in subs if speech_id(r) in texts_map)))
        prune(spd, sw.written)
        # Beszédidő: the same speech rows the pages above list, added up by what the House said they were about.
        # Only where the lists were synced at all — an archive cycle with no speech file has nothing to divide.
        ft = an.floor_time(inp) if has_floor(inp) else {"years": []}
        if ft["years"]:
            fld = out_dir / "beszedido"; fld.mkdir(parents=True, exist_ok=True)
            flw = _Writer()
            flw(fld / "index.html", build_floor_page(inp, ft))
            for fy in ft["years"]:
                flw(fld / f'{fy["year"]}.html', build_floor_year_page(inp, ft, fy, set(bs)))
            flw(fld / "vitak.csv", ex.floor_debates_csv(ft, cycle))
            flw(fld / "szonokok.csv", ex.floor_speakers_csv(speaking_time(inp), cycle))
            flw(fld / "bontas.csv", ex.floor_breakdown_csv(ft, cycle))
            flw(fld / "frakciok.csv", ex.floor_factions_csv(ft, cycle))
            prune(fld, flw.written)
        jvp = build_remuneration_page(inp) if not inp["closed"] else ""
        if jvp:
            jd = out_dir / "javadalmazas"; jd.mkdir(parents=True, exist_ok=True)
            (jd / "index.html").write_text(jvp, encoding="utf-8")
        if not inp["closed"] and (inp.get("store") or {}).get("positions"):
            # the open cycle only: these three are about what the House is doing now, and the matrix for a
            # closed cycle would be megabytes nobody asked for (the per-pair CSV on kohezio/ covers those)
            (out_dir / "adatok").mkdir(parents=True, exist_ok=True)
            (out_dir / "adatok" / "matrix.json").write_text(json.dumps(vote_matrix(inp), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            (out_dir / "het").mkdir(exist_ok=True)
            w(out_dir / "het" / "index.html", build_week_index(inp))
            for wk in sitting_weeks(inp):
                w(out_dir / "het" / week_file(wk), build_week_page(inp, wk))
            for leaf, page in (("osszevetes", build_compare_page), ("kviz", build_quiz_page), ("kilogok", build_dissent_days_page)):
                pd_ = out_dir / leaf; pd_.mkdir(parents=True, exist_ok=True)
                (pd_ / "index.html").write_text(page(inp), encoding="utf-8")
        kmd = out_dir / "kepviselom"; kmd.mkdir(parents=True, exist_ok=True)
        (kmd / "index.html").write_text(build_kepviselom_page(inp), encoding="utf-8")
        compact = {name: [[x["county"], x["no"], 1 if x["partial"] else 0] for x in lst] for name, lst in (oevk_settlements().get("settlements") or {}).items()}
        (kmd / "telepules.json").write_text(json.dumps(compact, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        zips = {c: names for c, names in (postcodes().get("map") or {}).items() if any(n in compact for n in names)}
        (kmd / "iranyitoszam.json").write_text(json.dumps(zips, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        bzd = out_dir / "bizottsag"; bzd.mkdir(parents=True, exist_ok=True)
        bw = _Writer()
        bw(bzd / "index.html", build_committee_index(inp))
        for key, e in committee_roster(inp).items():
            bw(bzd / f"{key}.html", build_committee_page(inp, key, e))
        prune(bzd, bw.written)
        by_mp_events: dict[str, list[dict]] = {}
        for e in events:
            for d in e["dissents"]:
                if d["azon"]:
                    by_mp_events.setdefault(d["azon"], []).append({"vote": e["vote"], "dissents": [d]})
        md = out_dir / "kepviselo"
        md.mkdir(parents=True, exist_ok=True)
        w(md / "index.html", build_mp_index(inp))
        for azon in inp["mps"]:
            w(md / f"{azon}.html", build_mp_page(inp, azon))
            if not inp["archive"]:
                j, c = mp_exports(inp, azon)
                w(md / f"{azon}.json", j)
                w(md / f"{azon}.csv", c)
            w(md / f"{azon}.xml", fd.dissent_feed(cycle, by_mp_events.get(azon, []), updated, root, cdir, f"kepviselo/{azon}.xml", f"kepviselo/{azon}.html",
                                                  mp={"azon": azon, "name": inp["mps"][azon]["name"]}))
            w(md / f"{azon}-heti.xml", mp_weekly_feed(inp, azon, updated, root))
            k += 1
        prune(md, w.written)
        ad = out_dir / "adatok"
        ad.mkdir(parents=True, exist_ok=True)
        (ad / "kulonvelemenyek.csv").write_text(ex.dissents_csv(all_events, cycle), encoding="utf-8")
        (ad / "felszolalasok.csv").write_text(ex.speeches_csv((inp["speeches"] or {}).get("speeches") or [], cycle), encoding="utf-8")
        (ad / "heti.csv").write_text(ex.weekly_csv(sitting_weeks(inp), week_digests(inp), inp["mps"], cycle), encoding="utf-8")
        if not inp["closed"] and any(m.get("remuneration") for m in inp["mps"].values()):
            (ad / "javadalmazas.csv").write_text(ex.remuneration_csv(inp["mps"], cycle), encoding="utf-8")
        j, c = ex.directory_export(inp["idx"]["votes"], cycle)
        (ad / "szavazasok.json").write_text(j, encoding="utf-8"); (ad / "szavazasok.csv").write_text(c, encoding="utf-8")
        align_by_vote = {}
        for azon, rec in inp["alignment"]["per_mp"].items():
            for v in rec["votes"]:
                align_by_vote.setdefault(v["ts"], {})[azon] = v.get("align")
        if inp["archive"]:                                # 150–190 MB plain for a 1998–2010 cycle: gzip it (mtime 0, byte-stable)
            with gzip.GzipFile(filename="", mode="wb", fileobj=(ad / "nevsorok.csv.gz").open("wb"), mtime=0) as gz:
                gz.write(ex.positions_csv(inp["store"], inp["order"], align_by_vote).encode("utf-8"))
        else:
            (ad / "nevsorok.csv").write_text(ex.positions_csv(inp["store"], inp["order"], align_by_vote), encoding="utf-8")
        j, c = ex.mps_export(inp["mps"], inp["alignment"]["per_mp"], cycle)
        (ad / "kepviselok.json").write_text(j, encoding="utf-8"); (ad / "kepviselok.csv").write_text(c, encoding="utf-8")
        if not inp["closed"]:
            j, c = ex.motions_export(inp["mps"], cycle)
            (ad / "inditvanyok.json").write_text(j, encoding="utf-8"); (ad / "inditvanyok.csv").write_text(c, encoding="utf-8")
        co = an.cohesion(inp)
        cl = an.close_votes(inp, co["plurality"])
        kd = out_dir / "kohezio"; kd.mkdir(parents=True, exist_ok=True)
        (kd / "index.html").write_text(build_cohesion_page(inp, co), encoding="utf-8")
        (kd / "frakciok.csv").write_text(ex.cohesion_factions_csv(co, cycle), encoding="utf-8")
        (kd / "frakcio_parok.csv").write_text(ex.faction_pairs_csv(co, cycle), encoding="utf-8")
        (kd / "kepviselo_parok.csv").write_text(ex.mp_pairs_csv(co, inp["mps"], cycle), encoding="utf-8")
        (kd / "szavazasonkent.csv").write_text(ex.cohesion_votes_csv(co, cycle), encoding="utf-8")
        if inp.get("echo", {}).get("items"):
            vd = out_dir / "visszhang"; vd.mkdir(parents=True, exist_ok=True)
            w(vd / "index.html", build_echo_page(inp))
        sd = out_dir / "szoros"; sd.mkdir(parents=True, exist_ok=True)
        (sd / "index.html").write_text(build_close_page(inp, cl), encoding="utf-8")
        (sd / "dontesek.csv").write_text(ex.decisions_csv(cl, cycle), encoding="utf-8")
        ms = an.monthly(inp, co)["months"]
        nd = out_dir / "szamok"; nd.mkdir(parents=True, exist_ok=True)
        (nd / "index.html").write_text(build_numbers_page(inp, ms), encoding="utf-8")
        (nd / "havonta.csv").write_text(ex.monthly_csv(ms, cycle), encoding="utf-8")
        bd = out_dir / "iromany"; bd.mkdir(parents=True, exist_ok=True)
        w(bd / "index.html", build_bill_index(inp, bs))
        for bnum, b in bs.items():
            w(bd / f"{bnum}.html", build_bill_page(inp, b))
        w(bd / "iromanyok.csv", ex.bills_csv(bs, cycle))
        if not inp["closed"] and inp.get("bill_recs_by_num"):
            # a separate file rather than new columns on iromanyok.csv: that one exists for every cycle and
            # its shape is part of the data dictionary, so eight archive exports would gain blank columns
            w(bd / "adatlapok.csv", ex.motion_records_csv(inp["bill_recs_by_num"], cycle,
                                                          (inp.get("texts") or {}).get("texts") or {}))
        prune(bd, w.written)
        (ad / "index.html").write_text(build_data_page(inp, out_dir), encoding="utf-8")   # last: it lists the others with sizes
    search_items = ([{"k": "iromany", "c": cycle, "t": b["label"], "s": (b["title"] or "")[:140], "u": f"{cycle_dir(cycle)}iromany/{b['number']}.html", "d": b["first"], "n": len(b["votes"])} for b in bs.values()]
                    + [{"k": "kepviselo", "c": cycle, "t": mp["name"], "s": f'{mp.get("faction") or "—"} · {mandate_text(mp)}', "u": f"{cycle_dir(cycle)}kepviselo/{azon}.html"} for azon, mp in inp["mps"].items()]) if not index_only else []
    per_mp = {azon: {"cycle": cycle, "name": mp["name"], "faction": mp.get("faction"), "faction_first": mp.get("faction_first"),
                     "mandate": mandate_text(mp), "mandate_from": mp.get("mandate_from"), "mandate_to": mp.get("mandate_to"),
                     "current": mp.get("current"), "wikidata_qid": mp.get("wikidata_qid"), "parlament_url": mp.get("parlament_url"), "photo_url": mp.get("photo_url"),
                     "factions": mp.get("factions") or [], "elections": mp.get("elections") or [], "motion_stats": mp.get("motion_stats") or [],
                     "offices": mp.get("offices") or [], "schools": mp.get("schools") or [], "languages": mp.get("languages") or [],
                     "committees": mp.get("committees") or [],      # the career page opens with the same paragraph as the cycle page
                    
                     "highest_degree": mp.get("highest_degree"), "declarations": mp.get("declarations") or [],
                     "remuneration": mp.get("remuneration") or [], "local_offices": mp.get("local_offices") or [],
                     "biography_url": mp.get("biography_url"),
                     "in_roll": (inp["alignment"]["per_mp"].get(azon) or {}).get("in_roll", 0), "cast": (inp["alignment"]["per_mp"].get(azon) or {}).get("cast", 0),
                     "with": (inp["alignment"]["per_mp"].get(azon) or {}).get("with", 0), "against": (inp["alignment"]["per_mp"].get(azon) or {}).get("against", 0),
                     "href": f"{cycle_dir(cycle)}kepviselo/{azon}.html"} for azon, mp in inp["mps"].items()}
    return {"cycle": cycle, "index": str(out_dir / "index.html"), "vote_pages": n, "mp_pages": k, "per_mp": per_mp,
            "search": search_items, "coverage": coverage_rows(inp)}


def coverage_rows(inp: dict) -> list[dict]:
    """Per month of this cycle: how many votes the listing holds, how many of them the record names, how many were
    secret. The named count is the roll-call store's own keys — not the mode the payload prints, because before 1998
    a vote can say 'Listás' and carry no list at all."""
    # the store keeps a key for every vote, empty list and all — before 1998 every one of them is empty, so the test
    # has to be "does this vote name anybody", not "is it in the store"
    have = {ts for ts, rows in ((inp.get("store") or {}).get("positions") or {}).items() if rows}
    out: dict[str, dict] = {}
    for v in inp["idx"]["votes"]:
        m = (v.get("on_date") or "")[:7]
        if not m:
            continue
        r = out.setdefault(m, {"month": m, "votes": 0, "named": 0, "secret": 0})
        r["votes"] += 1
        r["named"] += 1 if v["ts"] in have else 0
        r["secret"] += 1 if v.get("secret") else 0
    return [out[m] for m in sorted(out)]


def build_search_page(inp: dict, n_items: int) -> str:
    """kereses/index.html — one search box over every loaded cycle's bills, MPs and people; the index is a static
    JSON beside the page, loaded on the first keystroke; accent-insensitive."""
    cyc_buttons = '<button type="button" data-sc="all" class="on">minden ciklus</button>' + "".join(f'<button type="button" data-sc="{c}">{c}</button>' for c in inp["cycles"])
    return page_head("Keresés · karzat", "Keresés az összes betöltött ciklus irományai, képviselői és személyei között; ékezetek nélkül is.", 1) + \
        topbar(inp, [("keresés", None)], 1) + f"""
<div class="hero-h"><h1>Keresés</h1><small class="label" data-kz-text>{hu_num(n_items)} tétel · irományok, képviselők, pályaképek · minden betöltött ciklus</small></div>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Keresés</span><span class="tag">ékezet nélkül is · szám, cím, név</span></h2>
  <div class="filters"><input id="sq" type="search" placeholder="pl. T/51 · alaptörvény · Ágh" aria-label="Keresés" autofocus style="min-width:min(100%,420px)"><span class="n" id="sn" aria-live="polite"></span></div>
  <div class="filters" role="group" aria-label="Szűrés fajta szerint"><button type="button" data-sk="all" class="on">mind</button><button type="button" data-sk="iromany">irományok</button><button type="button" data-sk="kepviselo">képviselők</button><button type="button" data-sk="szemely">pályaképek</button><button type="button" data-sk="szoszolo">szószólók</button><button type="button" data-sk="kormany">kormánytagok</button></div>
  <div class="filters" role="group" aria-label="Szűrés ciklus szerint">{cyc_buttons}</div>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Találat</th><th scope="col">Mi</th><th scope="col">Ciklus</th></tr></thead><tbody id="sres"><tr><td colspan="3" class="hero-meta">A kereső JavaScriptet használ, és a böngésződben nem fut. Nélküle: a ciklusok <a href="../index.html">a főoldalról</a> nyílnak, a képviselők a ciklus <span class="mono">kepviselo/</span> lapjáról, az irományok az <span class="mono">iromany/</span> lapjáról — és a teljes rekord letölthető az <span class="mono">adatok/</span> tábláiból.</td></tr></tbody></table></div>
  <p class="prose" style="margin-top:12px">A kereső a szó darabjaira illeszt, minden beírt szónak szerepelnie kell. Két dolgot ért
  meg magától, mert a törvények címe nem úgy beszél, ahogy az ember kérdez: a <b>rövidítéseket</b>
  (<span class="mono">btk · ptk · szja · tao · gdpr · mnb · hhsz · áfa</span>) a törvény teljes nevére
  fordítja, és a <b>szótári alakot</b> megtalálja a ragozott címekben is — a „védelem” a „védelmi” és a
  „védelméről” szavakat is előhozza. A cím szava szerint keres, nem téma szerint: ami a jegyzőkönyvben nem
  szerepel a címben, azt itt nem lehet megtalálni. A felszólalások <i>szövegében</i> a
  <a href="../{cycle_dir(CURRENT_CYCLE)}felszolalas/kereses.html">szavak keresője</a> keres.</p>
  <noscript><div class="hero-meta prose" style="margin-top:8px">A kereső JavaScriptet használ. Nélküle a listák: <a href="../{cycle_dir(inp["cycle"])}iromany/index.html">irományok</a> · <a href="../{cycle_dir(inp["cycle"])}kepviselo/index.html">képviselők</a> · <a href="../szemely/index.html">személyek</a>.</div></noscript>
  <div class="hero-meta prose" style="margin-top:8px">A találatok listája a gépeléskor töltődik be (<span class="mono">kereses/index.json</span>); szavazások közvetlenül a ciklus címlapján kereshetők, tárgy szerint; a felszólalások szövegében a {inp["cycle"]}. ciklus <a href="../{cycle_dir(inp["cycle"])}felszolalas/kereses.html">felszólalás-keresője</a>.</div>
</section>
""" + page_tail(inp, 1)


def build_method_page(inp: dict) -> str:
    """modszer/index.html — how every number on the site is computed, generated from the code's own tables."""
    api_by_rule: dict[str, list[str]] = {}
    for label, rule in PAYLOAD_RULES.items():
        api_by_rule.setdefault(rule.value, []).append(label)
    rule_rows = "".join(
        f'<tr><td class="mono">{esc(r.value)}</td><td>{esc(info.label_hu)}</td><td class="mono">{esc(info.formula)}</td><td>{"jelenlévők" if info.base == "present" else "összes képviselő" if info.base == "seats" else "jelöltek" if info.base == "candidates" else esc(info.base)}</td>'
        f'<td class="mono">{esc(" · ".join(api_by_rule.get(r.value, [])))}</td><td>{esc("; ".join(info.basis))}</td></tr>' for r, info in RULES.items())
    tot = site_totals()
    return page_head("Módszer · karzat", "Hogyan számol az oldal: forrás, azonosítás, többségi szabályok, jelenlét, frakcióval és ellene, kohézió, szoros szavazások, ülésrend, frissesség, letöltések, adatbázis.", 1) + \
        topbar(inp, [("módszer", None)], 1) + f"""
<div class="hero-h"><h1>Módszer</h1><small class="label" data-kz-text>minden szám, ami az oldalon áll — honnan és hogyan</small></div>
<p class="lede">Ez az oldal a kódból készül: a szabályok táblája ugyanaz, amivel az oldal számol. Ahol valami feltevés, oda az van írva.</p>

<section class="panel" id="forras">{CORNERS}<h2><span data-kz-text>Forrás</span></h2>
<div class="hero-meta prose">Az Országgyűlés nyilvános Web API-ja (parlament.hu, XML): a szavazások listája ciklusonként és a szavazások név szerinti listája (<span class="mono">szavazasok</span>, <span class="mono">szavazas</span>), a képviselők adatlapjai (<span class="mono">kepviselo</span>: frakciótörténet, választások, ülőhely — az utóbbi csak a jelenlegi ciklusra), az ülésnapok (<span class="mono">ulesnap</span>, 1998-tól), a jelenlegi ciklus irományai (<span class="mono">iromanyok</span>). Az ülésterem alaprajza a parlament.hu saját képviselő-oldalainak ülésrend-lekérdezéséből, {hu_num(274)} hellyel. A képviselők névsora 1990 óta a parlament.hu képviselőlistájából. Ami itt van: {hu_num(tot["votes"])} szavazás, {hu_num(tot["roll_calls"])} név szerinti lista, {hu_num(tot["people"])} képviselő, {len(tot["cycles"])} ciklus.</div></section>

<section class="panel" id="azonositas">{CORNERS}<h2><span data-kz-text>Ki kicsoda</span></h2>
<div class="hero-meta prose">A névsor „Név (Frakció)” alakban ír, azonosító nélkül — a nevet az oldalnak kell személyhez kötnie; ezt hívjuk feloldásnak. A feloldás sorrendje: (1) a jelenlegi képviselőlista pontos „Név (Frakció)” címkéje; (2) a képviselői adatlapok saját névírása (a Dr., a második keresztnév, az ékezet ott úgy szerepel, ahogy a névsorban); (3) a puszta név minden forrásból (adatlapok, Wikidata címkék). Ha többen jönnek szóba, az marad, akinek az adatlapja szerinti frakciótörténete az adott ciklusban a névsor frakcióját mutatja; aki így sem egyértelmű, feloldatlan marad, névvel. Egy ellenőrzés minden ciklusra: minden feloldott személynek van az adatlapján sora arra a ciklusra, a névsor frakciójával. A Wikidata P4966 azonosítója az API <span class="mono">p_azon</span>-ja.</div></section>

<section class="panel" id="tengely">{CORNERS}<h2><span data-kz-text>A tengely</span></h2>
<div class="prose">A kohéziós lapok utolsó szakasza minden képviselőnek egy helyet ad egy vonalon, és minden
szavazásnak egy vágást azon a vonalon. A modell kétparaméteres logisztikus tételválasz-modell (2PL). Szavakban:
minden képviselő kap egy számot — a helyét a vonalon (x<sub>i</sub>) —, és minden szavazás kap kettőt
(a<sub>j</sub>, b<sub>j</sub>), amelyek együtt megmondják, hol vág a vonalon és milyen élesen. Annak a
valószínűsége, hogy az <i>i</i> képviselő igent nyom a <i>j</i> szavazáson: σ(a<sub>j</sub>·x<sub>i</sub> +
b<sub>j</sub>) — a σ egy S-alakú görbe, amely bármilyen számból 0 és 1 közé eső valószínűséget csinál. A
tengely jelentését senki nem adja meg előre — az jön ki, ami a szavazatokat a legjobban
megmagyarázza.
<h3>Amit nem mond</h3>
<b>Ciklusok között nem összehasonlítható.</b> Minden ciklus tengelye a saját szavazásaiból készül, közös tétel
és közös skála nélkül; a 42. ciklus +1,2-je és a 43. ciklus +1,2-je nem ugyanaz a hely. Az összekötéshez
(„bridging”) olyan képviselők vagy tételek kellenének, amik átérnek a ciklusok közt — ezt a becslés nem
kísérli meg.
<b>1998 előtt nincs.</b> A 34. ciklusban egyetlen név szerinti szavazás sincs, a 35-ösben egy — nincs miből
becsülni. Meddig ér el a névsoros rekord: <a href="../lefedettseg/index.html">lefedettség</a>.
<b>Az irány megállapodás.</b> A tengelynek nincs önmagában vett iránya; a rajz úgy van tájolva, hogy egy minden
becsülhető ciklusban jelen lévő frakció essen jobbra. Korábban a legnagyobb frakcióra tájoltuk, de az pártot
váltott a 42. és a 43. ciklus közt, és a kép átrendeződést mutatott volna, ami nem történt meg.
<h3>Mit jelent, ha rosszul illeszkedik</h3>
A becslés mellett két szám áll: hány szavazatot talál el a modell, és hányat talál el a puszta többségi szabály.
A kettő különbsége az egyetlen őszinte válasz arra, hogy ér-e valamit — 92% önmagában soknak hangzik, ha a
többségi szabály már 82%-ot hoz. Ahol ez a különbség kicsi és a maradékban még szerkezet van, ott a Ház nem egy
törésvonal mentén szavazott, és a lap ezt kiírja a kép fölé, nem alá.
<h3>A becslés részletei</h3>
Mi kerül a becslésbe? Csak a megosztott szavazások: ahol a kisebbik oldalra legalább két szavazat jutott, és ez
eléri az igenek és nemek együttes számának 2,5 százalékát. És csak az a képviselő kap helyet, aki ezeken a
szavazásokon legalább 20 igen vagy nem szavazatot adott le. A hiányzó szavazat hiány, nem nulla: aki nem szavazott, arról a modell ott nem tanul semmit.
A helyekre egy előzetes feltevés van téve (standard normális prior), amely a becslést a nulla közelébe húzza.
Nélküle egy olyan képviselő, aki soha nem szavazott a saját oldala ellen, tökéletesen elkülöníthető: a modell
annál jobbnak látja a helyét, minél kijjebb tolja — nincs legjobb véges hely —, és a becslés elszalad. Az első
futásban két képviselő a +9,5 pontra került egy olyan skálán, amelynek a szórása egy. A bizonytalansági sáv
bootstrap: a becslés sokszor újrafut úgy, hogy a szavazásokat véletlenszerűen újrahúzza, és a sáv azt mutatja,
mennyit mozog közben a hely. Kód: <span class="mono">scripts/derive_idealpoints.py</span>.</div>
</section>
<section class="panel" id="tobbseg">{CORNERS}<h2><span data-kz-text>Többségi szabály és jelenlét</span></h2>
<div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">kód</th><th scope="col">szabály</th><th scope="col">küszöb</th><th scope="col">alap</th><th scope="col">az API „Szavazási mód” szövege</th><th scope="col">jogszabályi hely</th></tr></thead><tbody>{rule_rows}</tbody></table></div>
<div class="hero-meta prose" style="margin-top:8px">A szabályt minden szavazásnál az Országgyűlés maga jelöli meg a „Szavazási mód” mezőben; az oldal ebből számolja a küszöböt és összeveti az „Elfogadás” mezővel („az oldal újraszámolta: egyezik / eltér a forrás szerinti eredménytől”). Ahol a szabálynak van igen/nem küszöbe, az mindig egy alapból számolódik: vagy a jelenlévőkből, vagy az összes képviselőből — a tábla „alap” oszlopa mondja meg, melyikből. Ki számít jelenlévőnek? Aki igennel, nemmel vagy tartózkodással szavazott. Ez a leadott szavazatok száma — az API „Összes szavazat” mezője. Aki „jelen, nem szavazott”, az nincs az alapban. Ezt nem az oldal döntötte el, hanem a jegyzőkönyv: ha a jelen lévő, de nem szavazó képviselőket is beleszámoljuk, a számítás a 38. ciklus 272 szavazásán mond ellent az Elfogadva/Elutasítva mezőnek; ha nem számoljuk bele, egyen sem. Mennyi az összes képviselő? Ahány mandátum aznap érvényes volt — üresedéskor kevesebb, mint a teljes létszám. Példa: 2014. december 1-jén egy, az összes képviselő kétharmadát kívánó titkos szavazás 132 igennel ment át, mert aznap 197 mandátum volt érvényes, és ennek a kétharmada — felfelé kerekítve — 132. Az érvényes mandátumokat az oldal a képviselői adatlapokból veszi; ahol az adatlapok nem mondják meg, a korszak teljes létszámával számol: 2014. május 6-a előtt 386, azóta 199. A szabályok jogszabályi helye az Alaptörvény és a Házszabály (10/2014. (II. 24.) OGY határozat) hatályos szövegével egyeztetve (njt.hu, 2026. augusztus 19.); az egyetlen, amire ott nincs alap, az API 2014-es „az összes képviselő 4/5-ével” címkéje.</div></section>

<section class="panel" id="frakcio">{CORNERS}<h2><span data-kz-text>Frakciójával és ellene</span></h2>
<div class="hero-meta prose">Egy szavazáson egy frakció többségi álláspontja az a leadott szavazat — igen, nem vagy tartózkodott —, amelyikből a legtöbb van. Ha az élen két álláspont ugyanannyi szavazatot kapott, nincs többségi álláspont, és azon a szavazáson senki sem „vele” és senki sem „ellene”. Egy képviselő a frakciójával szavazott, ha a leadott szavazata megegyezik ezzel az állásponttal; ellene, ha eltér tőle. Példa: a frakció többsége igennel szavaz, egy képviselő nemmel — ez egy frakció elleni szavazat. Aki nem adott le szavazatot (jelen, nem szavazott; nem szavazott; előre bejelentett hiányzó; igazoltan távol), az a részvételnél számít, nem az egyezésnél. A frakció az, amit a névsor az adott szavazásnál ír; a személy oldalán az utolsó név szerinti szavazásán feltüntetett frakció. A „független” nem frakció: a független képviselők együtt számolt száma nem összetartás.</div></section>

<section class="panel" id="kohezio">{CORNERS}<h2><span data-kz-text>Kohézió</span></h2>
<div class="hero-meta prose">Mindkét index azt méri, mennyire szavazott egyben a frakció. Rice-index: |igen − nem| / (igen + nem) — a nagyobbik és a kisebbik tábor különbsége, osztva a kettő összegével; a tartózkodás nem számít bele. 1,00 = aki igennel vagy nemmel szavazott, mind ugyanúgy szavazott; 0 = fele igen, fele nem. Egyetértési index (Hix–Noury–Roland): (legnagyobb − (összes − legnagyobb)/2) / összes — a „legnagyobb” a legtöbb szavazatot kapott opció, az „összes” a leadott igen, nem és tartózkodott együtt. 1,00 = mindenki ugyanúgy szavazott; 0 = a három opció egyenlően oszlik meg. Ciklusra súlyozott átlag: minden szavazás akkora súllyal számít, ahány szavazat ott az indexbe beleszámít — a Rice-indexnél az igenek és a nemek, az egyetértési indexnél mindhárom opció. Két frakció egyezése: azoknak a szavazásoknak a hányada, ahol mindkettőnek volt többségi álláspontja, és a kettő azonos volt. Két képviselő egyezése: a közös szavazásaik — ahol mindketten leadtak szavazatot — mekkora részén szavaztak ugyanúgy; a szám csak legalább 20 közös szavazásnál jelenik meg. A jelenlét-megállapítás — amikor a Ház csak azt rögzíti, ki van jelen a teremben — ezekbe a számokba nem számít bele.</div></section>

<section class="panel" id="szoros">{CORNERS}<h2><span data-kz-text>Szoros szavazások</span></h2>
<div class="hero-meta prose">Különbség = igen − szükséges: hány igennel volt a döntés a küszöb fölött, vagy hány igen hiányzott hozzá. „Több igen, mint nem — mégis elutasítva”: olyan döntés, amelyhez minősített többség kellett — az egyszerű többségnél szigorúbb küszöb —, és több volt az igen, mint a nem, de a küszöböt nem érte el. „Ahol a hiányzók döntöttek”: számított feltevés. A kérdés: ha a névsorban szereplő, de szavazatot le nem adó képviselők mind a frakciójuk többségével szavaztak volna, más lenne-e a kimenetel? Ahol a küszöb a jelenlévőkből számolódik, ott velük a jelenlét is nőne, és a küszöböt az oldal ebből a megnőtt jelenlétből számolja újra. Feltevés, nem tény, és így is van feliratozva.</div></section>

<section class="panel" id="oldalak">{CORNERS}<h2><span data-kz-text>Az oldalak</span></h2>
<div class="hero-meta prose">A ciklus címlapján a kiemelt szavazás a ciklus utolsó, összes képviselő kétharmadával elfogadott döntése (a 43. és 42. ciklusban kézzel választva: a tizenhatodik és a tizenötödik Alaptörvény-módosítás). Az ülésrend a 43. ciklusra a parlament.hu alaprajza; a korábbi ciklusokra nincs ülőhely-adat, ott a szavazás-ábra frakciónként rendezett. A szavazás oldalán az ülőhely-vizsgáló „utolsó 20” csíkja a képviselő addig tartott utolsó húsz név szerinti szavazása: frakciójával (szín), ellene (fehér), többség nélkül (szürke), nem adott le (üres). Egy iromány oldala a szavazásait gyűjti a szám szerint: az „n/k” alak az n-es irományhoz tartozik; hogy a javaslatról magáról vagy egy módosítóról szólt-e, a kimenetel szövege mondja meg („önálló indítvány…”, „módosító…”). A frissesség mondata a legutóbbi ülésnaphoz méri a betöltött szavazásokat, és a szinkron időpontját írja, nem eltelt időt.</div></section>

<section class="panel" id="adat">{CORNERS}<h2><span data-kz-text>Letöltések és adatbázis</span></h2>
<div class="hero-meta prose">Minden tábla CSV-ben (UTF-8, BOM, vessző) és JSON-ban a ciklus <span class="mono">adatok/</span> oldalán, az adatszótárral; egy szavazás és egy képviselő oldala mellett a saját párja. Az egész egy SQLite-adatbázisba is betölthető a tárból (<span class="mono">schema.sql</span>: mp, mp_faction, mp_mandate, sitting_day, vote, vote_position, vote_faction_tally, vote_faction_majority, bill, bill_event, vote_motion; nézetek: v_vote, v_mp_alignment) — <span class="mono">python3 -m karzat load --since 1990-01-01</span>, aztán például:</div>
<pre class="mono" style="font-size:11px;color:var(--dim);background:rgba(0,0,0,.35);border:1px solid var(--border);padding:8px 10px;white-space:pre-wrap">-- a legszorosabb elfogadott döntések
SELECT ts, igen, needed, margin FROM vote WHERE passed = 1 ORDER BY margin, ts LIMIT 20;

-- egy képviselő frakció elleni szavazatai
SELECT p.vote_ts, p.position, m.majority_position
FROM vote_position p JOIN vote_faction_majority m ON m.vote_ts = p.vote_ts AND m.faction_id = p.faction_id
WHERE p.mp_azon = 'a011' AND p.position IN ('igen','nem','tartozkodott') AND m.majority_position IS NOT NULL AND p.position &lt;&gt; m.majority_position;

-- frakciónkénti egyezés a saját többséggel, ciklusonként
SELECT v.ckl, p.faction_id, SUM(p.position = m.majority_position) * 1.0 / COUNT(*) AS egyezes
FROM vote_position p JOIN vote v ON v.ts = p.vote_ts JOIN vote_faction_majority m ON m.vote_ts = p.vote_ts AND m.faction_id = p.faction_id
WHERE p.position IN ('igen','nem','tartozkodott') AND m.majority_position IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 3;</pre></section>

<section class="panel" id="felszolalas">{CORNERS}<h2><span data-kz-text>Felszólalások és a heti összefoglaló</span></h2>
<div class="hero-meta prose">Az ülésnapok felszólalás-listái (<span class="mono">felszolalasok</span>, 1998-tól) soronként: napirendi pont, felszólaló („Név (Frakció)”, ugyanazzal a feloldással, mint a névsorok; aki nem képviselő, névvel és tisztséggel marad), fajta, szerep, hossz. Érdemi felszólalás: a tárgyhoz szólás (felszólalás, kétperces, vezérszónoki, napirend előtti és utáni és hozzászólásaik), kérdés, interpelláció, azonnali kérdés és a válaszok, viszonválaszok, elfogadás/elutasítás, előadói válasz, előterjesztői nyitóbeszéd, bizottsági vélemény és kisebbségi vélemény, ügyrendi javaslat és kérdés; minden más eljárási (ülésvezetés, jegyzői ismertetés, megnyitás, bezárás, napirend elfogadása, eskü, személyes érintettség, az elnök eredmény- és állapotsorai). Ellenőrzés: a képviselői adatlap saját ciklusonkénti „felszólalás” száma ugyanezzel a határral a 43. ciklus képviselőinek túlnyomó többségénél megegyezik az itteni érdemi számmal (a felszólalások oldala írja, hány képviselőnél; ahol nem, a képviselő oldala mindkét számot). A heti összefoglaló: naptári hét ülésnapokkal; névsorban / a hét név szerinti szavazásai, leadott szavazatok, a frakció többségével szemben leadottak (döntetlennél nincs többség, jelenlét-megállapítás nem számít), érdemi felszólalások. Csatornái: képviselőnként <span class="mono">kepviselo/&lt;azonosító&gt;-heti.xml</span>, a ciklusé <span class="mono">feed/heti.xml</span>; a számok <span class="mono">adatok/heti.csv</span>-ben.</div></section>

<section class="panel" id="szoveg">{CORNERS}<h2><span data-kz-text>A felszólalások szövege és a keresés</span></h2>
<div class="hero-meta prose">Az érdemi felszólalások szövege az API <span class="mono">felszolalas</span> szolgáltatásából, felszólalásonként egy hívással; a szöveg a jegyzőkönyvé, bekezdésekre bontva, formázás nélkül, összefoglalás nélkül — egy lap és egy JSON felszólalásonként (<span class="mono">felszolalas/&lt;ülésnap&gt;-&lt;sorszám&gt;</span>), egy lap naponként. A felszólaló azonosítója a szöveg-adat saját hivatkozásából jön, ahol van (a képviselő oldalára mutat); a napi lista névfeloldása ugyanazt adja (a két forrás egyetlen esetben sem tér el). A kereső előtag szerint illeszt (legalább három betű, ékezet nélkül is): az index a szavak első két betűje szerint darabolt (<span class="mono">felszolalas/idx/</span>), a találat a szöveg részlete a jegyzőkönyvből; szótövezés, szinonima, témabesorolás nincs. A kulcsszó-figyelés csatornája <span class="mono">feed/felszolalasok.xml</span>: a friss felszólalások teljes szövege, a szűrést a hírolvasó végzi.</div></section>

<section class="panel" id="csatornak">{CORNERS}<h2><span data-kz-text>Csatornák</span></h2>
<div class="hero-meta prose">Atom-csatornák minden ciklusban (<span class="mono">feed/</span>): a különvélemények ciklusra (<span class="mono">kulonvelemeny.xml</span>), frakciónként (<span class="mono">frakcio-&lt;név&gt;.xml</span>) és képviselőnként (<span class="mono">kepviselo/&lt;azonosító&gt;.xml</span>), és minden szavazás (<span class="mono">szavazasok.xml</span>). Egy tétel egy szavazás; a benne álló különvélemények ugyanabból a számításból jönnek, mint a képviselőoldalak „frakció ellen” oszlopa (döntetlen = nincs többség; jelenlét-megállapítás nem számít). A tétel ideje a szavazásé, a csatorna frissítése a szinkroné — soha nem az építés pillanata, így ugyanabból a tárból ugyanaz a fájl épül. Egy csatornában az utolsó {fd.MAX_ENTRIES} tétel; a teljes lista <span class="mono">adatok/kulonvelemenyek.csv</span>. Értesítés az, hogy az oldal újraépül és a hírolvasó újraolvassa: nincs szerver, nincs fiók.</div></section>

<section class="panel" id="kep">{CORNERS}<h2><span data-kz-text>Fényképek, bizottságok, választókerületek</span></h2>
<div class="hero-meta prose">A képviselők fényképe a parlament.hu-ról való (a képviselői adatlap <span class="mono">fenykep</span> hivatkozása). Az oldal kicsinyített, fekete-fehér változatot mutat belőle, a saját címéről, hogy a látogató böngészője ne forduljon harmadik félhez; a forrás, „parlament.hu”, a kép alatt áll. A fényképek továbbhasználatára a parlament.hu felhasználási feltételei vonatkoznak, lásd a <a href="../felhasznalasi-feltetelek/index.html#orszaggyules">felhasználási feltételeket</a>. Akit a parlament.hu nem fényképez (a mandátum nélküli kormánytagokat: a portré-végpont 404-et ad rájuk), annak a képe — ha van — Wikimedia Commons-fájl, a Wikidata P18 alapján, szerzővel és licenccel megnevezve a kép címkéjében és az adatlapján; a párosítás akkor fogadható el, ha a tétel ember, a neve a jegyzőkönyvi névvel egyezik, és vagy a saját p_azon-ját viseli (P4966), vagy a tisztsége (P39) az, amit a jegyzőkönyv ír. Minden fénykép fekete-fehéren, ugyanazzal a szűrővel jelenik meg. A bizottságok a jelenlegi ciklusra az API bizottsági listájából és adatlapjaiból (típus, mai összetétel, a következő ülés meghívója — jelen idejű adat), minden ciklusra a képviselői adatlapok tagságtörténetéből; ülésmeghívó-csatorna: <span class="mono">feed/bizottsagok.xml</span>. „Ki a képviselőm?” település szerint: a választókerületi törvény mellékletéből (2011. évi CCIII. tv., 2. melléklet, hatályos szöveg, njt.hu); ahol egy várost vagy kerületet a melléklet utcánként oszt meg, minden szóba jövő választókerület látszik és a lakcím dönt.</div></section>

<section class="panel" id="szoszolo">{CORNERS}<h2><span data-kz-text>Nemzetiségi szószólók</span></h2>
<div class="hero-meta prose">A nemzetiségi listáról szószóló kerülhet az Országgyűlésbe, ha a lista nem szerez mandátumot: a szószóló ül az ülésteremben, felszólalhat és bizottságban dolgozik, de nem szavaz — a név szerinti listák sosem tartalmazzák. Az oldal külön kezeli őket: a nyitólap patkóján gyűrűvel vannak jelölve, a kártyájuk a nemzetiséget, a bizottságaikat és a felszólalásaik számát mutatja, és semmilyen névsor-, részvételi vagy frakciófegyelem-szám nem tartalmazza őket. Forrás: <span class="mono">szoszolok.cgi</span> és a saját képviselői adatlapjuk (ülőhely, bizottságok, felszólalásszám). Jelenleg {hu_num(len(((inp.get("szoszolok") or {{}}).get("people") or {{}})))} szószóló ül a teremben.</div></section>

<section class="panel" id="nyugta">{CORNERS}<h2><span data-kz-text>Nyugta: melyik korpuszból, melyik kódból</span></h2>
<div class="hero-meta prose">Az oldal minden száma generált, nem beírt — ezt a README-kapu kényszeríti ki. De a „generált” csak azt mondja meg, <i>hogyan</i>, azt nem, hogy <i>miből</i>. Ehhez három dolgot kell egymáshoz rögzíteni, és ez a nyugta rögzíti őket.
<br><br><b>A korpusz.</b> {hu_num((inp.get("receipt") or {}).get("payloads") or 0)} letöltött payload — egy-egy elmentett nyers válasz a forrásból — tartalmi lenyomata egyetlen gyökérbe fésülve, névsorrendben. A lenyomat a tartalomból számolt rövid kód: ha a tartalom egyetlen bájtja változik, a kód is megváltozik. Bármelyik payload hozzáadása, törlése vagy módosítása elmozdítja a gyökeret — kipróbálva: egy nyolcbájtos megjegyzés egyetlen fájlban megváltoztatja. Tartalom szerint, nem módosítási idő szerint: egy újralekérés, ami ugyanazokat a bájtokat hozza, nem látszhat változásnak, egy másik bájtokat hozó viszont igen.
<br><br><b>A kód.</b> A commit, és hogy tiszta volt-e a munkakönyvtár a build idején. A piszkos állapot piszkosként van rögzítve, nem csendben a committhoz rendelve — épp az az eset, amikor egy reprodukálni próbáló olvasó elakadna, és nem tudná, miért.
<br><br><b>A származtatott fájlok.</b> Mindegyik saját lenyomata, hogy a nyugta újraszámolás nélkül is összevethető legyen a lemezzel (<span class="mono">python3 -m scripts.derive_receipt --verify</span>).
<br><br><b>Amit nem állít:</b> hogy egy adott szám egy adott payloadból jött. Ehhez minden levezetés minden olvasását műszerezni kellene; az őszinte, olcsóbb válasz ez — <i>ebből a korpuszállapotból, ezzel a kóddal</i>. Mindkettő ellenőrizhető.
<br><br>A jelenlegi nyugta: korpusz <span class="mono">{esc(((inp.get("receipt") or {}).get("corpus_root") or "—")[:16])}</span> · kód <span class="mono">{esc((((inp.get("receipt") or {}).get("code") or {}).get("described")) or "—")}</span> · készült {esc(((inp.get("receipt") or {}).get("built_at") or "—")[:10])}.</div></section>

<section class="panel" id="frakciovaltas">{CORNERS}<h2><span data-kz-text>Frakcióváltás: két nyilvántartás ugyanarról</span></h2>
<div class="hero-meta prose">Az Országgyűlés kétszer rögzíti ugyanazt a tényt, és a kettőt nem veti össze: a képviselő adatlapja dátumozott frakciósorokat tart, a név szerinti szavazások listái pedig minden szavazásnál külön megcímkézik a képviselőt. Az oldal összeveti őket.
<br><br><b>Váltásnak az számít, ha egy mandátumon belül változik a frakció</b> — vagyis a rekordban két azonos ciklusú sor különböző frakciót nevez meg. A ciklushatár nem váltás: aki nyolc választás után nyolcadszor ül be ugyanabba a frakcióba, annak hét határa van és nulla váltása. A határokat is beszámítva {hu_num(985)} jönne ki a {hu_num(298)} helyett.
<br><br>Az ellenőrzés a váltás előtti és utáni szavazásokat kérdezi meg, a <b>következő</b> váltásig — nyitott ablakkal az A→B→C pályájú képviselő A→B váltása hamis eltérésnek látszana, mert a lista később helyesen C-t ír. És minden váltást a <b>saját ciklusa</b> szavazásaival kell összevetni: a ciklus mezője szerint csoportosítva, de egy másik ciklus névsorával mérve egy 2013-as kilépés 2018-as szavazásokkal kerülne szembe, ami egyéves eltérésnek látszik és nem az. Mindhárom hibát elkövettem, mielőtt a mostani szám kijött.
<br><br><b>Amit a mérés talált.</b> A {hu_num(298)} váltásból {hu_num(135)} ellenőrizhető. A két forrás {hu_num(106)}-nál egyezik, {hu_num(14)}-nél a lista a váltás napján még a régi frakciót írja, {hu_num(9)}-nél hónapokkal tovább is, {hu_num(6)}-nál pedig olyan frakciót nevez meg, amit a rekord egyik sora sem említ. Ez a {hu_num(15)} nem hiba az oldalon: a két forrás mond mást, és név szerint ki van írva.</div></section>

<section class="panel" id="visszhang">{CORNERS}<h2><span data-kz-text>Visszhang: ugyanaz a szövegrész két szájból</span></h2>
<div class="hero-meta prose">A jegyzőkönyv szövegét szavakra bontva, {hu_num(ECHO_WORDS)} szavas átfedő ablakokban hasonlítja össze az oldal, és minden olyan részt kiír, amely szó szerint megismétlődik egy másik képviselő felszólalásában. Az összevetés kisbetűs, központozás nélküli; a jegyzőkönyvvezető zárójeles közbevetései nem számítanak bele. Egy képviselő önmagát ismételve nem visszhang, és az egymást átfedő ablakok közül csak a leghosszabb marad, hogy egy szövegrész egyszer szerepeljen.
<br><br>A {hu_num(ECHO_WORDS)} szavas alsó határ mérés eredménye, nem ízlésé: tíz szónál a találatok éle az udvariassági fordulat („köszönöm szépen a szót, tisztelt elnök asszony”) és az ülésvezetési közlés, harminc szónál ezek eltűnnek.
<br><br><b>Amit az oldal nem állít.</b> Hogy két azonos szövegrész mit jelent, azt a jegyzőkönyvből nem lehet eldönteni: lehet bizottsági sablon, amit az előadók váltásban olvasnak fel; lehet idézés, amikor az egyik képviselő a másikat olvassa fel; és lehet átvett mondat. A három ugyanúgy néz ki a keresés számára. Az oldal ezért a mérhetőt közli — hány szó, kik, milyen frakcióban, melyik napon, mennyi idővel később —, a minősítést nem.</div></section>

<section class="panel" id="iromany">{CORNERS}<h2><span data-kz-text>Irományok: mit tart nyilván az adatlap, és mit nem</span></h2>
<div class="hero-meta prose">Az iromány-adatlap (<span class="mono">iromany.cgi</span>) csak a futó ciklusban címezhető: az irományazonosító ciklusonként újraindul, az irománylista pedig a ciklusparamétert figyelmen kívül hagyja. A {hu_num(CURRENT_CYCLE)}. ciklusban a lista {hu_num(539)} tételt sorol, a szolgáltatás {hu_num(537)} számra ad választ — a különbség egyetlen szám, amely alatt három különböző indítvány fut, és a végpont egyet ad vissza belőlük. A korábbi ciklusoknál ezért csak az az iromány szerepel, amelyikről név szerint szavaztak.
<br><br>Az adatlap mezői irománytípusonként mást tartanak nyilván, és ez nem hiány: kérdésnél, azonnali kérdésnél és interpellációnál nincs tárgyaló bizottság és nincs kihirdetés; törvényjavaslatnál és határozati javaslatnál nincs címzett; azonnali kérdéshez szöveges PDF sem tartozik. Az oldal ezért csak azt a mezőt említi hiányzóként egy lapon, amit az azonos fajtájú irományok legalább fele hordoz.
<br><br>Az <b>állapot</b> az adatlap szava, és fajtánként mást jelent: interpellációnál az „elfogadva” a <i>válaszra</i> vonatkozik, nem az indítványra — a megválaszolt interpellációk mind ezt írják, azok is, amelyeknél az eseménynapló szerint a képviselő elutasította a választ. Az oldal ezért nem színezi és nem fordítja le. Az adatlap saját szavazáslistáját sem jeleníti meg: az a ciklus név szerinti szavazásainak szigorú részhalmaza, és épp azoknál üres, amelyeket többször megszavaztak és kihirdettek — a szavazások a ciklus saját listájából jönnek.
<br><br>Ahol az adatlap eseménye felszólalásra hivatkozik (<span class="mono">ülésnap/sorszám</span>), az oldal a jegyzőkönyv szövegét mutatja, ha megvan. Kérdésnél és interpellációnál a hivatkozott két–öt felszólalás maga az iromány, ezért ott a lap kiírja őket, ülésnap és sorszám szerinti sorrendben — a megnevezés az adatlap saját eseményszövege. Törvényjavaslatnál nem: ott a hivatkozás egy többnapos vita szelete, és a szövegek a felszólalások saját lapján állnak.</div></section>

<section class="panel" id="listakorlat">{CORNERS}<h2><span data-kz-text>A lista 400-as korlátja</span></h2>
<div class="hero-meta prose">A szavazások listája (<span class="mono">szavazasok.cgi</span>) egy kérésre legfeljebb {hu_num(400)} szavazást ad vissza, mégpedig a legkésőbbieket, és a paraméterei csak dátumot fogadnak el, időpontot nem. Emiatt a hónapos lekérdezések a régebbi ciklusokban csonkák voltak: {hu_num(len((list_cap().get("months_originally_truncated") or [])))} hónap pontosan 400 sorral tért vissza. Az oldal ezeket a hónapokat naponként listázta újra — így {hu_num(list_cap().get("votes_recovered_by_day_scan") or 0)} korábban hiányzó szavazás került elő. Ami így sem érhető el: az a {hu_num(len((list_cap().get("days_still_truncated") or [])))} ülésnap, amelyen önmagában több mint 400 szavazás volt — ezeken a nap utolsó 400 szavazása van meg, a korábbiak nem, és a szolgáltatáson nincs olyan paraméter, amivel elkérhetők lennének. A ciklusok oldala kiírja, hány ilyen napja van; a korpusz számai tehát alsó becslések ezekre a napokra.</div></section>

<section class="panel" id="kormanytag">{CORNERS}<h2><span data-kz-text>Miniszteri pad: kormánytagok mandátum nélkül</span></h2>
<div class="hero-meta prose">A kormány tagjának nem kell képviselőnek lennie: aki nem az, a miniszteri padban ül és felszólal, de nem szavaz. Ilyen névsort az API nem ad, ezért az oldal onnan ismeri fel őket, ahogy megszólalnak: a felszólalás jegyzőkönyvi payloadja azonosítóval nevezi meg a felszólalót (<span class="mono">felszolalas.cgi</span>), és ha ez az azonosító sem a képviselői, sem a szószólói listában nincs, de a saját adatlapján a miniszteri padban van ülőhelye, akkor ő a padban ülő kormánytag. A tisztség az, ahogy a jegyzőkönyv megnevezi (<span class="mono">beosztás</span>). Amit ez nem talál meg: aki a ciklusban még nem szólalt fel — ezért maradhat üres hely a padban. Egy adatlap régi ülőhelyet is őrizhet (egy volt képviselőé); az ilyen igényt az oldal eldobja, ha a helyet ma más foglalja el vagy nem a padban van. Jelenleg {hu_num(len(((inp.get("kormany") or {{}}).get("people") or {{}})))} kormánytag ül a padban mandátum nélkül.</div></section>

<section class="panel" id="nem">{CORNERS}<h2><span data-kz-text>Amit az oldal nem állít</span></h2>
<div class="hero-meta prose">Semmit a szavazások okáról. Nem skáláz, nem súlyoz, nem jósol; egyetlen feltevését (a hiányzók) annak nevezi. A színek az oldal jelölései.</div></section>
{cite_html(inp, 'modszer/index.html', 'Módszer', 'modszer')}
""" + page_tail(inp, 1)


CYCLE_BY_LABEL = {v: k for k, v in CYCLE_LABELS_.items()}       # '2018-2022' -> 41, as kepviselo.cgi prints the cycle
CAP_FILE = ROOT / "reference" / "parlament" / "listakorlat.json"


DEGREE_ORDER = ["egyetem", "főiskola", "középfok", "alapfok"]


def build_profile_page(inp: dict, rows: list[dict]) -> str:
    """arcel/index.html — the House as a body of people, across the ten cycles.

    One measure here is a time series and the rest deliberately is not, and the difference is the point. Mandates
    are recorded completely for every cycle since 1990, so how many members are serving a first term can be
    compared cycle to cycle and means what it says. Degrees, languages and local-government service come from each
    person's record as it stands today: they carry no date the House can be held to, and they are filled in
    unevenly — 273 of the 416 members of the 34th cycle have a schooling row against 383 of 386 in the 35th. A
    column chart of that would show the archive being tidied up, not the Parliament changing. So those appear once,
    over everyone who has sat, with the recording gap printed beside them."""
    people: dict[str, dict] = {}
    for r in rows:
        for azon, mp in (r["mps"] or {}).items():
            people.setdefault(azon, mp)
    turn = []
    for r in sorted(rows, key=lambda r: r["cycle"]):
        c = r["cycle"]
        first = 0
        known = 0
        for mp in (r["mps"] or {}).values():
            cy = [CYCLE_BY_LABEL.get(e.get("ciklus")) for e in (mp.get("elections") or [])]
            cy = [k for k in cy if k]
            if not cy:
                continue
            known += 1
            first += 1 if min(cy) == c else 0
        turn.append({"cycle": c, "n": known, "first": first, "back": known - first,
                     "share": (100 * first / known) if known else 0.0})
    if not turn:
        return ""
    cw, cg, ch = 78.0, 16.0, 150.0
    width = len(turn) * (cw + cg)
    bars = []
    for i, t in enumerate(turn):
        x = i * (cw + cg)
        hf = t["share"] / 100 * ch
        bars.append(f'<g class="tc"><rect x="{x:.1f}" y="{ch - hf:.1f}" width="{cw:.1f}" height="{hf:.1f}" class="first"/>'
                    f'<rect x="{x:.1f}" y="0" width="{cw:.1f}" height="{ch - hf:.1f}" class="back"/>'
                    f'<text x="{x + cw / 2:.1f}" y="{ch - hf - 6:.1f}" class="pc">{t["share"]:.0f}%</text>'
                    f'<text x="{x + cw / 2:.1f}" y="{ch + 14:.1f}" class="cl2">{t["cycle"]}.</text>'
                    f'<text x="{x + cw / 2:.1f}" y="{ch + 26:.1f}" class="cl3">{esc(CYCLE_SPAN.get(t["cycle"], "").split(" – ")[0][:4])}</text>'
                    f'<title>{t["cycle"]}. ciklus · {hu_num(t["first"])} első ciklusos a {hu_num(t["n"])} mandátumot viselőből</title></g>')
    peak = max(turn, key=lambda t: t["share"])
    low = min(turn, key=lambda t: t["share"])

    deg = Counter((p.get("highest_degree") or "").strip() for p in people.values())
    deg_known = sum(v for k, v in deg.items() if k)
    seg, drows = [], []
    for name in DEGREE_ORDER + sorted(k for k in deg if k and k not in DEGREE_ORDER):
        v = deg.get(name, 0)
        if not v:
            continue
        seg.append(f'<i style="--w:{100 * v / deg_known:.2f}%" title="{esc(name)}: {hu_num(v)}"></i>')
        drows.append(f'<tr><th scope="row">{esc(name)}</th><td class="num mono">{hu_num(v)}</td><td class="num mono">{100 * v / deg_known:.0f}%</td></tr>')
    lang = Counter()
    for p in people.values():
        for l in {(x.get("language") or "").strip() for x in p.get("languages") or []} - {""}:
            lang[l] += 1
    lang_people = sum(1 for p in people.values() if p.get("languages"))
    lmax = max(lang.values(), default=1)
    lrows = "".join(f'<tr><th scope="row">{esc(k)}</th><td class="num mono">{hu_num(v)}</td>'
                    f'<td class="lb"><i style="--w:{100 * v / lmax:.1f}%"></i></td></tr>' for k, v in lang.most_common(10))
    local = sum(1 for p in people.values() if p.get("local_offices"))
    kinds = Counter()
    for p in people.values():
        for t in p.get("local_offices") or []:
            if t.get("body_kind"):
                kinds[t["body_kind"]] += 1
    krows = "".join(f'<tr><th scope="row">{esc(k)}</th><td class="num mono">{hu_num(v)}</td></tr>' for k, v in kinds.most_common(6))
    fill = "".join(f'<tr><td class="mono">{r["cycle"]}.</td><td class="num mono">{hu_num(len(r["mps"] or {}))}</td>'
                   f'<td class="num mono">{100 * sum(1 for m in (r["mps"] or {}).values() if m.get("schools")) / max(len(r["mps"] or {}), 1):.0f}%</td>'
                   f'<td class="num mono">{100 * sum(1 for m in (r["mps"] or {}).values() if m.get("languages")) / max(len(r["mps"] or {}), 1):.0f}%</td>'
                   f'<td class="num mono">{100 * sum(1 for m in (r["mps"] or {}).values() if m.get("local_offices")) / max(len(r["mps"] or {}), 1):.0f}%</td></tr>'
                   for r in sorted(rows, key=lambda r: -r["cycle"]))
    return page_head("A Ház arcéle · karzat",
                     "Kik ülnek az Országgyűlésben: ciklusonként hányan vannak első ciklusban, és mit rögzít a nyilvántartás "
                     "az 1990 óta megválasztottak végzettségéről, nyelveiről és önkormányzati múltjáról.", 1) + \
        topbar(inp, [("arcél", None)], 1) + f"""
<div class="hero-h"><h1>A Ház arcéle</h1><small class="label" data-kz-text>{hu_num(len(people))} ember {hu_num(len(turn))} ciklusban · 1990 óta</small>
<p class="lede">Egyetlen mutatót lehet itt ciklusról ciklusra összevetni: azt, hogy hányan ülnek először a Házban. Ezt azért lehet, mert a mandátumokat 1990 óta hiánytalanul rögzítik. A végzettség, a nyelv és az önkormányzati múlt nem ilyen. Ott az látszik, ami ma áll a képviselő adatlapján — hogy mikor került oda, nem tudni, és a régebbi adatlapok sokszor hiányosak. Ezért ez a három itt egyszer szerepel, mindenkire együtt, nem ciklusonként.</p></div>
<section class="panel deep turn">{CORNERS}
  <h2><span data-kz-text>Újak és visszatérők</span><span class="tag">világos: első ciklusos · sötét: már ült a Házban</span></h2>
  <div class="turnwrap" tabindex="0"><svg viewBox="0 -14 {width:.0f} {ch + 42:.0f}" role="img"
    aria-label="Ciklusonként az első ciklusos képviselők aránya 1990-től: {", ".join(f'{t["cycle"]}. ciklus {t["share"]:.0f} százalék' for t in turn)}.">{"".join(bars)}</svg></div>
  <div class="hero-meta">A ciklus névsorában mindenki benne van, aki a ciklus alatt mandátumot viselt — az évközben belépők is. Ezért nagyobb a szám a 199 fős Házban is. „Első ciklusos” az, akinek az adatlapján szereplő választási sorok szerint ez az első ciklusa. A legnagyobb csere a {peak["cycle"]}. ciklusé ({peak["share"]:.0f}%), a legkisebb a {low["cycle"]}. ciklusé ({low["share"]:.0f}%).</div>
</section>
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Legmagasabb végzettség</span><span class="tag">{hu_num(deg_known)} emberről van adat</span></h2>
    <div class="paybar">{"".join(seg)}</div>
    <div class="tablewrap" tabindex="0" style="border:0"><table><tbody>{"".join(drows)}</tbody></table></div>
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Önkormányzati múlt</span><span class="tag">{hu_num(local)} embernél szerepel ilyen tisztség</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><tbody>{krows}</tbody></table></div>
    <div class="hero-meta">Az adatlap „egyéb választott testületi tagság” sora: önkormányzati képviselő, polgármester, megyei közgyűlési tag. Évszámmal, nap nélkül.</div>
  </section>
</section>
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Nyelvek</span><span class="tag">{hu_num(lang_people)} embernél van nyelvsor</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><tbody>{lrows}</tbody></table></div>
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Mit rögzít a nyilvántartás</span><span class="tag">a ciklus névsorának hány százalékánál van kitöltve</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Ciklus</th><th class="num">Fő</th><th class="num">Végzettség</th><th class="num">Nyelv</th><th class="num">Önkormányzat</th></tr></thead><tbody>{fill}</tbody></table></div>
    <div class="hero-meta">Ezért nem bontja az oldal ciklusra a fenti hármat: a különbség nagyrészt azt mutatja, mennyire van kitöltve a régi adatlap, nem azt, milyen volt akkor a Ház.</div>
  </section>
</section>
{cite_html(inp, 'arcel/index.html', 'A Ház arcéle', 'arcel')}
""" + page_tail(inp, 1)


def press_week(inp: dict, w: dict | None = None) -> dict:
    """The latest sitting week, as a newsroom would ask for it: what moved, and where to check it.

    Everything here is read from the machinery the rest of the site is built on — the alignment record for
    dissents, close_votes for the margins, floor_time for the speaking. Nothing is computed twice, so the
    press page cannot disagree with the page a journalist clicks through to.
    """
    weeks = sitting_weeks(inp)
    if not weeks:
        return {}
    # The newest week with a vote in it, not merely the newest sitting week: on a sitting morning before the
    # first vote the newest week is empty, and the press page showed a week of nothing (latest_voting_week).
    w = w or latest_voting_week(inp) or weeks[0]
    days = set(w["days"])
    # Counted the way the channels this page links to count it: a member with no faction cannot vote against
    # one, and the Atom feeds leave independents out for that reason (the CSV keeps them, and the feed page
    # says so). Cycle 43 has no independents today, so the two agree — but in cycle 42 they are 920 of 2,285,
    # and a press page reporting a number its own links contradict is the failure this whole site is against.
    dis = []
    for e in dissent_events(inp):
        if e["vote"]["on_date"] not in days:
            continue
        keep = [d for d in e["dissents"] if (d.get("faction") or "").lower() not in ("", "független")]
        if keep:
            dis.append({"vote": e["vote"], "dissents": keep})
    if "_close" not in inp:                             # once per build: the weekly pages ask 26 times
        inp["_close"] = an.close_votes(inp, an.cohesion(inp)["plurality"])
    cl = inp["_close"]
    closest = [d for d in cl["closest"] if d["date"] in days][:5]
    absence = [d for d in (cl.get("absence_decisive") or []) if d["date"] in days]
    votes = [inp["by_ts"][ts] for ts in inp["order"] if inp["by_ts"][ts]["on_date"] in days]
    # close_votes already decided what "qualified" means (a rule other than the simple and relative ones) and
    # which votes are decisions at all; asking it beats re-deriving the rule here, where a second definition
    # would drift from the one the vote pages print. The first draft of this line invented a `qualified` field
    # that does not exist and would have shipped a permanent zero onto a page written for newsrooms.
    qualified = [d for d in cl["decisions"] if d["date"] in days and d.get("qualified")]
    return {"week": w, "votes": votes, "dissents": dis, "closest": closest,
            "absence": absence, "qualified": qualified,
            "n_dissenters": sum(len(e["dissents"]) for e in dis)}


# -- the week, for a reader -------------------------------------------------------------------

FINAL_PREFIX = "önálló indítvány"                       # the House's own word for a vote on the proposal itself
WEEK_GROUPS = (("interpellációs válaszról", lambda o: "interpelláci" in o),
               ("módosító javaslatról", lambda o: "módosító" in o),
               ("mentelmi ügyben", lambda o: "mentelmi" in o),
               ("eljárási kérdésben", lambda o: True))


def week_brief(inp: dict, w: dict) -> dict:
    """One sitting week as a reader would ask about it: what passed, what failed, what was close, who broke ranks.

    Built on press_week, so the weekly page and the press page cannot disagree. What it adds is the sorting a
    newsroom does in its head: a vote on "önálló indítvány" is the vote on the proposal itself, and everything
    else is procedure around it. A proposal voted in two parts (the part needing a qualified majority and the
    part needing a simple one) is one proposal here, shown with the closer of its two counts."""
    pw = press_week(inp, w)
    passed: dict[int | str, dict] = {}
    failed: dict[int | str, dict] = {}
    rest: dict[str, int] = {}
    for v in pw["votes"]:
        mo = v["motions"][0] if v.get("motions") else {}
        out = (mo.get("outcome") or "").lower()
        if v["kind"] != "dontes" or not out:
            continue
        if out.startswith(FINAL_PREFIX):
            num = an.bill_key(mo.get("iromany"))[0] if mo.get("iromany") else None
            rec = (inp.get("bill_recs_by_num") or {}).get(num) or {}
            entry = (inp.get("summaries") or {}).get(rec.get("szam") or "")
            item = {"num": num, "szam": rec.get("szam") or mo.get("iromany") or "", "title": mo.get("title") or "",
                    "type": rec.get("main_type") or rec.get("type") or "", "vote": v,
                    "lede": first_sentence(entry["summary"]["lede"]) if entry else ""}
            box = passed if out.endswith("elfogadva") else failed
            key = num if num is not None else v["ts"]
            had = box.get(key)
            if had is None or (v["igen"] - v["nem"]) < (had["vote"]["igen"] - had["vote"]["nem"]):
                box[key] = item
        else:
            label = next(lbl for lbl, test in WEEK_GROUPS if test(out))
            rest[label] = rest.get(label, 0) + 1
    return {**pw, "passed": list(passed.values()), "failed": list(failed.values()), "rest": rest}


def week_sentence(b: dict) -> str:
    """The week in one plain paragraph. Counts only; the same numbers are in the panels below it."""
    w, n = b["week"], len(b["votes"])
    days = f'{w["ulnaps"]} ülésnapon' if w["ulnaps"] > 1 else "egy ülésnapon"
    if not n:
        return f"A héten {days} ülésezett az Országgyűlés, szavazás nem volt."
    s = f"A héten {days} {hu_num(n)} szavazás volt."
    np_, nf = len(b["passed"]), len(b["failed"])
    if np_ or nf:
        s += " A képviselők " + " és ".join(x for x in [f"{hu_num(np_)} javaslatot elfogadtak" if np_ else "",
                                                      f"{hu_num(nf)} javaslatot elutasítottak" if nf else ""] if x) + "."
    else:
        s += " Javaslat egészéről nem döntöttek, csak részletekről és eljárási kérdésekről."
    if b["n_dissenters"]:
        s += f' {hu_num(len(b["dissents"]))} szavazáson volt, aki a saját frakciója többsége ellen szavazott.'
    return s


def latest_voting_week(inp: dict) -> dict | None:
    """The newest sitting week that has a vote in it.

    sitting_weeks counts a sitting day from its morning, which is right for the calendar and wrong for a
    summary: on 14 December 2026 the House sat, no vote had come in yet, and the "latest week" every member
    page and the landing pointed to was a week of nothing. The weekly page for that week still exists and
    says so; what readers are sent to is the last week that has something to say."""
    days_with_votes = {inp["by_ts"][t]["on_date"] for t in inp["order"]}
    return next((w for w in sitting_weeks(inp) if days_with_votes & set(w["days"])), None)


def week_file(w: dict) -> str:
    return f'{w["key"]}.html'


def build_week_page(inp: dict, w: dict) -> str:
    """het/{key}.html — one sitting week in plain sentences, with every claim linked to the vote behind it.

    The numbers were already on the site: as an Atom channel nobody without a feed reader opens, and as two
    tables at the foot of the press page. This is the same week for a reader who wants to know what happened,
    at an address that can be shared and found again."""
    weeks = sitting_weeks(inp)
    i = next(k for k, x in enumerate(weeks) if x["key"] == w["key"])
    newer, older = (weeks[i - 1] if i > 0 else None), (weeks[i + 1] if i + 1 < len(weeks) else None)
    b = week_brief(inp, w)

    def item(it):
        v = it["vote"]
        head = (f'<a href="../iromany/{it["num"]}.html">{esc(cut(it["title"], 150))}</a>' if it["num"] is not None and it["title"]
                else esc(cut(it["title"] or it["szam"], 150)))
        count = f'{v["igen"]} igen, {v["nem"]} nem' + (f', {v["tartozkodott"]} tartózkodás' if v["tartozkodott"] else "")
        return (f'<li>{head} <span class="hero-meta">{esc(it["szam"])} · <a href="../szavazas/{esc(v["slug"])}.html">{esc(count)}</a></span>'
                + (f'<span class="sub">{esc(it["lede"])}</span>' if it["lede"] else "") + '</li>')

    passed = (f'<ul class="weeklist">{"".join(item(x) for x in b["passed"])}</ul>' if b["passed"]
              else '<p class="prose">Ezen a héten egyetlen javaslat egészéről sem szavaztak.</p>')
    failed = (f'<section class="panel">{CORNERS}<h2><span data-kz-text>Amit elutasítottak</span><span class="tag">{hu_num(len(b["failed"]))} javaslat</span></h2>'
              f'<ul class="weeklist">{"".join(item(x) for x in b["failed"])}</ul></section>') if b["failed"] else ""
    close = ""
    if b["closest"]:
        d = b["closest"][0]
        how = (f'{hu_num(d["margin"])} szavazattal több jött, mint amennyi kellett' if d["margin"] > 0 else
               "pontosan annyi igen jött, amennyi kellett" if d["margin"] == 0 else f'{hu_num(-d["margin"])} szavazat hiányzott')
        close = (f'<section class="panel">{CORNERS}<h2><span data-kz-text>A legszorosabb döntés</span><span class="tag"><a href="../szoros/index.html">szoros szavazások</a></span></h2>'
                 f'<p class="prose wk"><a href="../szavazas/{esc(d["slug"])}.html">{esc(cut(d.get("title") or d.get("iromany") or "Szavazás", 150))}</a>: '
                 f'{d["igen"]} igen, {d["nem"]} nem. {d["needed"]} igen kellett hozzá; {how}.</p></section>')
    if b["dissents"]:
        top = sorted(b["dissents"], key=lambda e: (-len(e["dissents"]), e["vote"]["ts"]))[:5]
        def who(e):
            ds = e["dissents"]
            names = ", ".join(f'<a href="../kepviselo/{esc(x["azon"])}.html">{esc(x["name"])}</a> ({esc(x["faction"])})' for x in ds[:4])
            return names + (f' és még {hu_num(len(ds) - 4)} képviselő' if len(ds) > 4 else "")
        dis = (f'<p class="prose">{hu_num(b["n_dissenters"])} alkalommal szavazott képviselő másképp, mint a frakciója többsége, '
               f'{hu_num(len(b["dissents"]))} szavazáson. Ez szám, nem minősítés: csak annyit jelent, hogy a szavazata eltért a társaiétól.</p>'
               f'<ul class="weeklist">' + "".join(
                   f'<li><a href="../szavazas/{esc(e["vote"]["slug"])}.html">{esc(cut(e["vote"].get("title") or e["vote"].get("iromany") or "Szavazás", 110))}</a>'
                   f' <span class="hero-meta">{esc(hu_date(e["vote"]["on_date"]))} {esc(e["vote"].get("time") or "")}</span>'
                   f'<span class="sub">{who(e)}</span></li>' for e in top) + '</ul>')
    else:
        dis = '<p class="prose">Ezen a héten minden képviselő a frakciója többségével szavazott.</p>'
    rest = ""
    if b["rest"]:
        parts = [f'{hu_num(n)} {lbl}' for lbl, n in sorted(b["rest"].items(), key=lambda kv: -kv[1])]
        rest = (f'<section class="panel">{CORNERS}<h2><span data-kz-text>A többi szavazás</span><span class="tag"><a href="../index.html#dir">mind</a></span></h2>'
                f'<p class="prose">A többi szavazás nem egy javaslat egészéről szólt: {esc(hu_list(parts))}.</p></section>')
    pager = (f'<nav class="pager" aria-label="Előző és következő hét">'
             + (f'<a href="{week_file(older)}">← {esc(older["label"])}</a>' if older else "<span></span>")
             + (f'<a href="{week_file(newer)}">{esc(newer["label"])} →</a>' if newer else "<span></span>") + '</nav>')
    title = f'A hét a Parlamentben — {w["label"]}'
    return page_head(f'{title} · karzat', week_sentence(b), 1 + inp["base_depth"]) + \
        topbar(inp, [("hetek", "index.html"), (w["label"], None)], 1) + f"""
<div class="hero-h"><h1>A hét a Parlamentben</h1><small class="label" data-kz-text>{esc(w["label"])}</small></div>
<p class="lede summary">{esc(week_sentence(b))}</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Amit elfogadtak</span><span class="tag">{hu_num(len(b["passed"]))} javaslat</span></h2>
  {passed}
</section>
{failed}
{close}
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Ki szavazott a frakciója ellen</span><span class="tag"><a href="../kilogok/index.html">napról napra</a></span></h2>
  {dis}
</section>
{rest}
<section class="panel">{CORNERS}
  <h2><span data-kz-text>És a te képviselőd?</span></h2>
  <p class="prose wk">A képviselők oldalán ott van, hogyan szavaztak a legutóbbi ülésnapos héten. <a href="../kepviselom/index.html">Keresd meg a sajátodat</a> a településed nevével, és mentsd el az oldalát.</p>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}het/{week_file(w)}', title, f'{inp["cycle"]}-het-{w["key"]}')}
{pager}
""" + page_tail(inp, 1)


def build_week_index(inp: dict) -> str:
    """het/index.html — every sitting week of the cycle, newest first, each with its one-paragraph summary."""
    weeks = sitting_weeks(inp)
    rows = "".join(f'<li><a href="{week_file(w)}">{esc(w["label"])}</a><span class="sub">{esc(week_sentence(week_brief(inp, w)))}</span></li>' for w in weeks)
    return page_head(f'Hétről hétre · {inp["cycle"]}. ciklus · karzat',
                     f'A {inp["cycle"]}. ciklus ülésnapos hetei közérthetően: mit fogadtak el, mi volt szoros, ki szavazott a frakciója ellen.', 1 + inp["base_depth"]) + \
        topbar(inp, [("hetek", None)], 1) + f"""
<div class="hero-h"><h1>Hétről hétre</h1><small class="label" data-kz-text>{hu_num(len(weeks))} ülésnapos hét · a legfrissebb elöl</small></div>
<p class="lede">Minden hét, amikor az Országgyűlés ülésezett: mit fogadtak el, mi volt szoros, és ki szavazott másképp, mint a frakciója. Minden mondat mögött ott a szavazás, amelyből készült.</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>A hetek</span><span class="tag"><a href="../adatok/heti.csv">CSV</a></span></h2>
  <ul class="weeklist">{rows}</ul>
</section>
{cite_html(inp, f'{cycle_dir(inp["cycle"])}het/index.html', f'Hétről hétre — {inp["cycle"]}. ciklus', f'{inp["cycle"]}-het', csv_href="../adatok/heti.csv")}
""" + page_tail(inp, 1)


def mp_week_block(inp: dict, azon: str) -> str:
    """On a member's page: the latest sitting week, in a sentence and a short list.

    The week-by-week panel that once opened this page was removed because a week without a roll call showed
    a row of zeros. This one is a single week and appears only when the member was in at least one roll call
    of it, so there is never a zero to show."""
    w = latest_voting_week(inp)
    if inp["closed"] or not w:
        return ""
    days = set(w["days"])
    mine = [v for v in inp["alignment"]["per_mp"].get(azon, {}).get("votes", []) if inp["by_ts"][v["ts"]]["on_date"] in days]
    if not mine:
        return ""
    cast = sum(1 for v in mine if v["position"] in CAST)
    against = [v for v in mine if v["align"] == "against"]
    s = f'{hu_num(len(mine))} szavazásból {hu_num(cast)} alkalommal szavazott' if cast else f'A hét {hu_num(len(mine))} szavazásából egyen sem szavazott'
    s += ("; mindig a frakciója többségével." if cast and not against and any(v["align"] for v in mine) else
          f'; {hu_num(len(against))} alkalommal a frakciója többsége ellen.' if against else ".")
    by_ts = {v["ts"]: v for v in mine}
    b = week_brief(inp, w)
    rows = "".join(
        f'<li><a href="../szavazas/{esc(it["vote"]["slug"])}.html">{esc(cut(it["title"] or it["szam"], 110))}</a>'
        f'<span class="sub">{esc(POSITION_LABEL.get(by_ts[it["vote"]["ts"]]["position"], by_ts[it["vote"]["ts"]]["position"]))}'
        f'{" · a frakciója többsége ellen" if by_ts[it["vote"]["ts"]]["align"] == "against" else ""}</span></li>'
        for it in b["passed"] + b["failed"] if it["vote"]["ts"] in by_ts)
    return (f'<section class="panel" id="het">{CORNERS}<h2><span data-kz-text>A legutóbbi ülésnapos héten</span>'
            f'<span class="tag">{esc(w["label"])} · <a href="../het/{week_file(w)}">a hét egésze</a></span></h2>'
            f'<p class="prose">{esc(s)}</p>' + (f'<ul class="weeklist">{rows}</ul>' if rows else "") + '</section>')



def build_press_page(inp: dict) -> str:
    """sajto/index.html — who stands behind the numbers, what may be reused, and the latest week in brief.

    A newsroom will not cite a site that does not say who made it. This page answers that first, then the
    two questions that follow: may we reuse this (yes, with a name), and what happened this week. The
    editorial boundary is stated here rather than implied — an outlet that needs a superlative about a
    person will not get one, and it is fairer to say so before they build a segment on it than after.
    """
    pw = press_week(inp)
    src = f'{cycle_dir(inp["cycle"])}'
    rows = ""
    if pw:
        w = pw["week"]
        span = hu_date(w["from"]) + (f' – {hu_date(w["to"])}' if w["to"] != w["from"] else "")
        top = sorted(pw["dissents"], key=lambda e: -len(e["dissents"]))[:5]
        dis_rows = "".join(
            f'<tr><td class="mono"><a href="../{src}szavazas/{esc(e["vote"]["slug"])}.html">{esc(hu_date(e["vote"]["on_date"]))}</a></td>'
            f'<td>{esc((e["vote"].get("iromany") or "") + " " + (e["vote"].get("title") or ""))[:96]}</td>'
            f'<td class="num mono">{hu_num(len(e["dissents"]))}</td>'
            f'<td>{esc(", ".join(sorted({d["faction"] for d in e["dissents"] if d.get("faction")})) or "—")}</td></tr>'
            for e in top) or '<tr><td colspan="4">Ezen a héten senki nem szavazott a frakciója többségével szemben.</td></tr>'
        close_rows = "".join(
            f'<tr><td class="mono"><a href="../{src}szavazas/{esc(d["slug"])}.html">{esc(hu_date(d["date"]))}</a></td>'
            f'<td>{esc((d.get("iromany") or "") + " " + (d.get("title") or ""))[:96]}</td>'
            f'<td class="num mono">{hu_num(d["igen"])}–{hu_num(d["nem"])}</td>'
            f'<td class="num mono">{"+" if d["margin"] >= 0 else ""}{hu_num(d["margin"])}</td></tr>'
            for d in pw["closest"]) or '<tr><td colspan="4">Ezen a héten nem volt szoros döntés.</td></tr>'
        rows = f"""
<section class="panel">{CORNERS}
  <h2><span data-kz-text>A legutóbbi ülésnapos hét</span><span class="tag">{esc(span)} · {hu_num(len(pw["votes"]))} szavazás · {hu_num(len(pw["qualified"]))} minősített többséget igénylő</span></h2>
  <p class="prose">Ez a hét számokban, ugyanabból a rekordból, amelyből az oldal minden más lapja épül. Minden sor
  a saját szavazásoldalára vezet, ahol a teljes névsor és a hivatkozási blokk is ott van.</p>
  <h3 class="mono">Ki szavazott a frakciója többségével szemben</h3>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Nap</th><th scope="col">Szavazás</th><th scope="col">Hányan</th><th scope="col">Mely frakciókból</th></tr></thead>
  <tbody>{dis_rows}</tbody></table></div>
  <p class="hero-meta">A héten összesen {hu_num(pw["n_dissenters"])} ilyen szavazat esett {hu_num(len(pw["dissents"]))} szavazáson.
  A különvélemény azt jelenti, hogy a képviselő leadott szavazata eltért a frakciója leadott szavazatainak többségétől — szám, nem minősítés.</p>
  <h3 class="mono">A legszorosabb döntések</h3>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Nap</th><th scope="col">Szavazás</th><th scope="col">Igen–nem</th><th scope="col">Különbség a küszöbhöz</th></tr></thead>
  <tbody>{close_rows}</tbody></table></div>
  {(f'<p class="hero-meta"><b>Ezen a héten {hu_num(len(pw["absence"]))} olyan döntés volt, ahol a hiányzók mozdíthatták volna az eredményt.</b> '
    f'Ez feltevés, nem tény: azt számolja, mi lett volna, ha a névsorban szereplő, de nem szavazó képviselők mind a frakciójuk többségével szavaznak. '
    f'A teljes lista a <a href="../{src}szoros/index.html">szoros szavazások</a> lapon.</p>') if pw["absence"] else ""}
</section>"""
    return page_head("Sajtó és impresszum · karzat",
                     "Ki készíti a karzatot, mit szabad belőle átvenni, hogyan kell hivatkozni — és a legutóbbi "
                     "ülésnapos hét számokban, szerkesztőségeknek.", 1) + \
        topbar(inp, [("sajtó", None)], 1) + f"""
<div class="hero-h"><h1>Sajtó és impresszum</h1><small class="label" data-kz-text>ki áll a számok mögött · mit szabad átvenni · a hét</small>
<p class="lede">Ez az oldal a szerkesztőségeknek szól. Megmondja, ki készíti a karzatot, honnan jön minden adat,
mit szabad belőle átvenni és hogyan kell hivatkozni — és mit nem ad az oldal, mert azt jobb előre tudni, mint
egy adás közben.</p></div>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Ki készíti</span></h2>
  <p class="prose">A karzatot <b>Bognár Attila</b> készíti, független, nem üzleti projektként. Nincs mögötte
  szerkesztőség, párt, alapítvány vagy hirdető. Nincs süti, nincs külső mérőkód, nincs harmadik féltől
  betöltött tartalom.</p>
  <p class="prose" id="latogatok"><b>Látogatottság:</b> az oldal maga számolja, hányan olvassák. Minden megnyitott
  oldalnál a böngésző lekér egy üres fájlt az oldal saját címéről, és ezt a tárhely naplója rögzíti, ahogy minden
  más lekérést is: az IP-címet, a böngésző típusát, a megnyitott oldalt, és ha másik oldalról érkezett, annak a
  nevét. A naplót 30 nap után a rendszer törli. Belőle csak összesített szám marad — hányan olvastak, mit, honnan
  jöttek —, személyhez köthető adat nem. Semmi nem kerül a böngésződbe, és semmi nem megy harmadik félhez.</p>
  <p class="prose" id="adatkezeles"><b>Adatkezelés:</b> az IP-cím személyes adat, ezért röviden a szabályok. Az
  adatkezelő Bognár Attila. A naplóra azért van szükség, hogy az oldal működjön, a hibák és a visszaélések
  kiderüljenek, és látsszon, hányan olvassák; ez jogos érdek (GDPR 6. cikk (1) bekezdés f) pont). A tárhelyet az
  Amazon Web Services adja adatfeldolgozóként, a napló az Európai Unióban, Frankfurtban van. Az oldal nem kér
  nevet, e-mail-címet vagy regisztrációt, nem készít profilt, és a naplót senkinek nem adja tovább. Kérheted,
  hogy megtudd, mit tárol rólad a napló, kérheted a törlését, és tiltakozhatsz a kezelése ellen: a fenti
  GitHub-oldalon jelezd, a címedet ne írd ki nyilvánosan. Panasszal a Nemzeti Adatvédelmi és
  Információszabadság Hatósághoz fordulhatsz (<a href="https://www.naih.hu" target="_blank" rel="noopener">naih.hu</a>).</p>
  <p class="prose"><b>Kapcsolat:</b> a projekt nyilvános a GitHubon —
  <a href="https://github.com/abognar-git/karzat">github.com/abognar-git/karzat</a> —, kérdés, hibajelzés és
  adatkérés ott nyitható. Ha egy szerkesztőségnek olyan bontás kell, ami az oldalon nincs meg, érdemes szólni:
  az adat megvan, csak a lap nincs megírva hozzá.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Honnan jön az adat</span></h2>
  <p class="prose">Egyetlen forrásból: az <b>Országgyűlés nyilvános adatszolgáltatásából</b> (Web API). Az oldal
  nem gyűjt máshonnan, nem egészít ki sajtóhírrel, és nem javítja a forrást. Ahol a forrás két helyen mást mond,
  az oldal ezt jelöli, nem eldönti. Ahol a rekord hiányos, arról külön lap szól:
  <a href="../lefedettseg/index.html">ameddig a jegyzőkönyv elér</a>.</p>
  <p class="prose">Minden szám újraszámolható: az oldal minden táblája letölthető CSV-ben és JSON-ban, a teljes
  korpusz pedig Parquet-ben, és a böngészőben SQL-lel is lekérdezhető (<a href="../riport/index.html">Riport</a>) —
  kiszolgáló nélkül, a te gépeden. Aki ellenőrizni akar egy állítást, nem az oldal szavát kell elhinnie.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mit szabad átvenni</span></h2>
  <p class="prose"><b>Az oldal számításai és táblái szabadon átvehetők</b> — a származtatott adat licence
  <b>CC BY 4.0</b>: annyi a feltétel, hogy a forrás legyen megnevezve. Adásban, cikkben, grafikán elég ennyi:</p>
  <p class="prose"><span class="mono">forrás: karzat (ogykarzat.hu), az Országgyűlés adataiból</span></p>
  <p class="prose">Maga a parlamenti rekord és a képviselői fényképek az Országgyűlésé; ezekhez az oldal nem ad jogot,
  rájuk a parlament.hu feltételei vonatkoznak (forrás: parlament.hu). A fényképeket az eredetiből, a
  parlament.hu-ról vedd át. A kód MIT-licencű. Részletek: <a href="../felhasznalasi-feltetelek/index.html">felhasználási feltételek</a>.</p>
  <p class="prose">Minden szavazásnak, képviselőnek és vitának <b>állandó címe</b> van, és minden lap alján ott
  a kész hivatkozási blokk (sima szöveg és BibTeX). Egy adásban idézett szám így visszakereshető marad akkor is,
  ha a Ház azóta újabb ezer alkalommal szavazott.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mit nem ad ez az oldal</span></h2>
  <p class="prose">Az oldal <b>számol, nem ítél</b>, és ez nem szerénység, hanem a használhatóság feltétele.
  Konkrétan:</p>
  <p class="prose">Nem mond olyat, hogy ki a „legszorgalmasabb" vagy „leglustább" képviselő. A beszédidőt és a
  szavazati mérleget kiadja, de nem rangsorol jellemvonás szerint, mert egy vezérszónoki felszólalás és egy
  hátsó padsoros hozzászólás nem ugyanaz a szerep. Nem tulajdonít szándékot: egy hiányzás oka nem szerepel a
  rekordban, tehát az oldalon sem. Nem összegez politikai tartalmat, és nem címkéz szavazásokat témává —
  ami a jegyzőkönyvben áll, azt adja, szó szerint.</p>
  <p class="prose">Amit viszont ad, azt teljesen: minden szavazás mind a hét rögzített állapotát, a szükséges
  többséget szavazásonként, és az újraszámolt eredményt a forrás szerinti mellett — ha a kettő eltér, az az
  oldalon jelölve van.</p>
</section>
{rows}
<section class="panel">{CORNERS}
  <h2><span data-kz-text>Értesítés új adatról</span></h2>
  <p class="prose">Az oldal minden ülésnap után frissül. Aki nem akar visszajárni, hírolvasóval követheti —
  a csatornák Atom-formátumúak, tehát bármelyik hírolvasó (Feedly, NetNewsWire, Thunderbird, Inoreader) viszi:</p>
  <p class="prose"><a href="../{src}feed/kulonvelemeny.xml">különvélemények</a> — minden szavazás, ahol valaki a
  frakciója többségével szemben szavazott · <a href="../{src}feed/heti.xml">a hét számokban</a> ·
  <a href="../{src}feed/felszolalasok.xml">felszólalások szövege</a> ·
  <a href="../{src}feed/index.html">az összes csatorna</a>, köztük frakciónként és képviselőnként külön is.</p>
  <p class="prose">A képviselőnkénti csatorna a leghasznosabb egy szerkesztőségnek: egyetlen politikus minden
  frakciója elleni szavazata, ahogy megtörténik.</p>
</section>
{cite_html(inp, 'sajto/index.html', 'Sajtó és impresszum', 'sajto')}
""" + page_tail(inp, 1)


TERMS_UPDATED = "2026-12-29"      # move this when the wording of the terms page changes, not on every build


def build_terms_page(inp: dict) -> str:
    """felhasznalasi-feltetelek/index.html — what may be done with the site, and what is not ours to allow.

    Written after reading parlament.hu's own terms (29 December 2026), which the method page had said did not
    exist. Three things are kept apart because they have three owners: our derived data and code (ours, CC BY
    4.0 and MIT), the parliamentary record and the member portraits (the Országgyűlés's, under its terms), and
    the reader's privacy (stated once, on the press page, and pointed at from here rather than restated)."""
    return page_head("Felhasználási feltételek · karzat",
                     "Mit szabad átvenni a karzatról és hogyan kell hivatkozni rá, mi az Országgyűlésé és nem "
                     "az oldalé, és mire nem vállal felelősséget az oldal.", 1) + \
        topbar(inp, [("felhasználási feltételek", None)], 1) + f"""
<div class="hero-h"><h1>Felhasználási feltételek</h1><small class="label" data-kz-text>utoljára módosítva: {esc(hu_date(TERMS_UPDATED))}</small>
<p class="lede">Röviden: az oldal számításait szabadon átveheted, ha megnevezed a forrást. A jegyzőkönyv
szövege, a szavazási rekord és a képviselői fényképek az Országgyűlésé, ezekre a parlament.hu feltételei
vonatkoznak.</p></div>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mi ez az oldal</span></h2>
  <p class="prose">A karzat független, nem üzleti projekt. <b>Nem az Országgyűlés hivatalos oldala</b>, és nem
  is beszél a nevében. A hivatalos forrás a <a href="https://www.parlament.hu" target="_blank" rel="noopener">parlament.hu</a>:
  ha az oldalon látott szám és a hivatalos rekord eltér, a hivatalos rekord a mérvadó.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mit vehetsz át szabadon</span></h2>
  <p class="prose">Az oldal saját számításait, tábláit és letölthető adatait (CSV, JSON, Parquet)
  <b>CC BY 4.0</b> licenccel adjuk közre: átveheted, átalakíthatod, üzleti célra is használhatod. Egy feltétel
  van, hogy megnevezd a forrást, például így:</p>
  <p class="prose"><span class="mono">forrás: karzat (ogykarzat.hu), az Országgyűlés adataiból</span></p>
  <p class="prose">Minden lap alján kész hivatkozási blokk van. Az oldal kódja
  <a href="https://github.com/abognar-git/karzat">MIT-licencű</a>.</p>
</section>

<section class="panel" id="orszaggyules">{CORNERS}
  <h2><span data-kz-text>Ami nem a miénk</span></h2>
  <p class="prose">A jegyzőkönyvek és a felszólalások szövege, a szavazási rekord és a <b>képviselői fényképek</b>
  az Országgyűlésé. Ezekhez a karzat nem ad jogot, rájuk a
  <a href="https://www.parlament.hu/web/guest/felhasznalasi-feltetelek" target="_blank" rel="noopener">parlament.hu felhasználási feltételei</a>
  vonatkoznak. A forrásmegjelölés ott is kötelező: <span class="mono">parlament.hu</span>.</p>
  <p class="prose">A fényképeket ne tőlünk vedd át. Az oldalon kicsinyített, fekete-fehér változatuk látszik,
  az eredeti a parlament.hu-n van, és ha tovább akarod használni, az ottani feltételek szerint teheted.
  Ezek tiltják például a fényképek továbbadását, archiválását és az értelmüket megváltoztató módosítást.</p>
  <p class="prose">Akit a parlament.hu nem fényképez (a mandátum nélküli kormánytagok egy részét), annak a képe
  a Wikimedia Commonsról való. A szerzőt és a licencet a kép alatt nevezzük meg, azok szerint vehető át.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Gépi letöltés</span></h2>
  <p class="prose">Ha sok adatra van szükséged, ne oldalanként töltsd le az oldalt: minden tábla letölthető, a
  teljes korpusz pedig egyben is (<a href="../riport/index.html">Riport</a>). Ez gyorsabb neked és kíméletesebb
  az oldallal. Ha mégis géppel olvasod a lapokat, lassan tedd, és ne terheld az oldalt.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Felelősség</span></h2>
  <p class="prose">Az oldal gondosan és automatikus ellenőrzésekkel készül, de hibázhat, és késhet is: annyira
  friss, amennyire a forrás. Cikk, adás vagy hivatalos ügy előtt nézd meg a forrást, minden lap linkel rá. Az
  oldal használatából eredő kárért nem vállalunk felelősséget.</p>
  <p class="prose">Ha hibát találsz, jelezd a
  <a href="https://github.com/abognar-git/karzat/issues">GitHubon</a>. Kijavítjuk, és a javítás nyoma
  nyilvánosan megmarad.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Adatkezelés</span></h2>
  <p class="prose">Az oldal nem használ sütit, nem kér regisztrációt, és nem tölt be harmadik féltől semmit. A
  tárhely naplójáról és a jogaidról az <a href="../sajto/index.html#adatkezeles">impresszum</a> szól.</p>
</section>

<section class="panel">{CORNERS}
  <h2><span data-kz-text>Változás</span></h2>
  <p class="prose">Ezek a feltételek változhatnak. A legutóbbi módosítás dátuma az oldal tetején áll, a korábbi
  változatok a <a href="https://github.com/abognar-git/karzat">GitHubon</a> visszanézhetők.</p>
</section>
{cite_html(inp, 'felhasznalasi-feltetelek/index.html', 'Felhasználási feltételek', 'feltetelek')}
""" + page_tail(inp, 1)


def build_coverage_page(inp: dict, by_cycle: dict[int, list[dict]]) -> str:
    """lefedettseg/index.html — what the record reaches, and where it stops.

    Every other page on the site answers a question with data. This one draws the data's own edge: month by month
    since 1990, how many votes the listing holds and how many of those the House recorded by name. Two facts do the
    work. Before 1998 no vote carries a name list — that is the institution, not a gap in the fetch. And 26 sitting
    days are permanently short, because the listing service returns at most 400 rows per response, keeps the latest,
    and accepts no time, offset or page to reach past them.

    Nothing here is an estimate: the counts are the same derived indexes every cycle page is built from, and the
    truncated days are the ones the day-level rescan could not close (reference/parlament/listakorlat.json)."""
    cap = load_json(CAP_FILE) if CAP_FILE.exists() else {}
    short_days = [d.replace(".", "-").strip("-") for d in cap.get("days_still_truncated") or []]
    short_months = Counter(d[:7] for d in short_days)
    months = sorted({r["month"] for rows in by_cycle.values() for r in rows})
    if not months:
        return ""
    # a cycle ends and the next begins inside one month (2026-05 belongs to both 42 and 43), so the months add up
    # across cycles rather than the later cycle's row replacing the earlier one
    by_month: dict[str, dict] = {}
    for rows in by_cycle.values():
        for r in rows:
            t = by_month.setdefault(r["month"], {"month": r["month"], "votes": 0, "named": 0, "secret": 0})
            for k in ("votes", "named", "secret"):
                t[k] += r[k]
    first_month = {c: min(r["month"] for r in rows) for c, rows in by_cycle.items() if rows}
    idx = {m: i for i, m in enumerate(months)}
    w, gap, band = 3.0, 0.5, 130.0
    width = len(months) * w
    peak = max(r["votes"] for r in by_month.values()) or 1
    top, lane_a, lane_b = 14.0, band + 20.0, band + 32.0
    height = lane_b + 26.0

    cols, marks, rules = [], [], []
    for m in months:
        r = by_month[m]
        x = idx[m] * w
        h = r["votes"] / peak * band
        y = top + band - h
        hn = (r["named"] / peak * band) if r["named"] else 0.0
        tip = f'{m} · {hu_num(r["votes"])} szavazás · név szerint {hu_num(r["named"])}'
        if r["secret"]:
            tip += f' · titkos {hu_num(r["secret"])}'
        if short_months.get(m):
            tip += f' · {short_months[m]} csonka nap'
        cols.append(f'<g class="mc"><rect x="{x:.2f}" y="{y:.2f}" width="{w - gap:.2f}" height="{h:.2f}" class="all"/>'
                    + (f'<rect x="{x:.2f}" y="{top + band - hn:.2f}" width="{w - gap:.2f}" height="{hn:.2f}" class="named"/>' if hn else "")
                    + f'<rect x="{x:.2f}" y="{top:.2f}" width="{w - gap:.2f}" height="{band:.2f}" class="hit"/><title>{esc(tip)}</title></g>')
        if short_months.get(m):
            marks.append(f'<rect x="{x:.2f}" y="{lane_a:.2f}" width="{w - gap:.2f}" height="7" class="short"/>')
        if r["secret"]:
            marks.append(f'<rect x="{x:.2f}" y="{lane_b:.2f}" width="{w - gap:.2f}" height="7" class="secret"/>')
    for c, m in sorted(first_month.items()):
        x = idx[m] * w
        rules.append(f'<line x1="{x:.2f}" y1="{top - 8:.1f}" x2="{x:.2f}" y2="{top + band:.1f}" class="cyc"/>'
                     f'<text x="{x + 3:.2f}" y="{top - 3:.1f}" class="cl">{c}</text>')
    years = []
    for m in months:
        if m.endswith("-01") and int(m[:4]) % 5 == 0:
            years.append(f'<text x="{idx[m] * w:.2f}" y="{height - 4:.1f}" class="yl">{m[:4]}</text>')

    tot_v = sum(r["votes"] for r in by_month.values())
    tot_n = sum(r["named"] for r in by_month.values())
    tot_s = sum(r["secret"] for r in by_month.values())
    trs = []
    for c in sorted(by_cycle, reverse=True):
        rows = by_cycle[c]
        v = sum(r["votes"] for r in rows); nm = sum(r["named"] for r in rows); sc = sum(r["secret"] for r in rows)
        sd = len([d for d in short_days if any(d.startswith(r["month"]) for r in rows)])
        share = f'{100 * nm / v:.0f}%' if v else "—"
        trs.append(f'<tr><td class="mono"><a href="../{esc(cycle_dir(c))}index.html">{c}. ciklus</a>'
                   f'<span class="sub">{esc(CYCLE_SPAN.get(c, ""))}</span></td>'
                   f'<td class="num mono">{hu_num(v)}</td><td class="num mono">{hu_num(nm)}<span class="sub">{share}</span></td>'
                   f'<td class="num mono">{hu_num(sc) if sc else "—"}</td><td class="num mono">{hu_num(sd) if sd else "—"}</td></tr>')
    cap_note = (f'Ez a határ egész hónapok listáját is levágta. Ezeket az oldal naponként újra lekérdezte, '
                f'és így {hu_num(cap.get("votes_recovered_by_day_scan") or 0)} szavazás került elő '
                f'{hu_num(len(cap.get("months_originally_truncated") or []))} hónapból.') if cap else ""
    return page_head("Ameddig a jegyzőkönyv elér · karzat",
                     "Mit tartalmaz az Országgyűlés nyilvános adata és mit nem: hónapról hónapra a szavazások száma és az, "
                     "hányat rögzítettek név szerint — 1990 óta.", 1) + \
        topbar(inp, [("lefedettség", None)], 1) + f"""
<div class="hero-h"><h1>Ameddig a jegyzőkönyv elér</h1><small class="label" data-kz-text>{hu_num(tot_v)} szavazás · név szerint {hu_num(tot_n)} · {hu_num(len(months))} hónap 1990 óta</small>
<p class="lede">Az oldal minden más lapja az adatból válaszol. Ez a lap az adat szélét rajzolja meg: hol van név szerinti lista, hol csak összesítés, és hol hiányzik olyan, amit már nem lehet pótolni.</p></div>
<section class="panel deep cov">{CORNERS}
  <h2><span data-kz-text>Hónapról hónapra</span><span class="tag">világos: név szerint rögzítve · sötét: csak összesítés · az oszlop magassága a szavazások száma</span></h2>
  <div class="covwrap" tabindex="0"><svg viewBox="0 0 {width:.0f} {height:.0f}" preserveAspectRatio="none" role="img"
    aria-label="Havi bontás 1990-től: az oszlop magassága az adott hónap szavazásainak száma, a világos rész a név szerint rögzítetteké. Alatta két jelölősáv: a lista 400-as korlátja miatt csonka napok, és a titkos szavazások hónapjai.">
    {"".join(rules)}{"".join(cols)}
    <line x1="0" y1="{top + band:.1f}" x2="{width:.0f}" y2="{top + band:.1f}" class="ax"/>
    {"".join(marks)}{"".join(years)}
  </svg></div>
  <div class="covkey"><span><i class="k named"></i>név szerinti lista</span><span><i class="k all"></i>csak összesítés</span>
    <span><i class="k short"></i>{def_term("csonka nap", GATEWAY_DEFS)} ({hu_num(len(short_days))})</span><span><i class="k secret"></i>titkos szavazás ({hu_num(tot_s)})</span></div>
</section>
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Ciklusonként</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Ciklus</th><th class="num">Szavazás</th><th class="num">Név szerint</th><th class="num">Titkos</th><th class="num">Csonka nap</th></tr></thead><tbody>{"".join(trs)}</tbody></table></div>
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Amit nem lehet pótolni</span></h2>
    <div class="prose hero-meta">
      <p><b>Név szerinti lista 1998 előttről egyetlen szavazásról maradt fenn.</b> A 34. és a 35. ciklus többi szavazásánál nincs meg, ki hogyan szavazott: a lekérdezés üres névsort kap. Ez nem a letöltés hibája: az Országgyűlés adatbázisa ebből az időszakból — azon az egy szavazáson kívül, amelyet a lenti táblázat mutat — nem őrzi, ki hogyan szavazott. Ami megvan: hány igen, hány nem, hány tartózkodás. Az oldal sem mutat többet.</p>
      <p><b>{hu_num(len(short_days))} ülésnap véglegesen csonka.</b> A szavazások listája egyszerre legfeljebb 400 szavazást ad ki, és mindig a legkésőbbieket tartja meg. Szűkíteni csak napra lehet, órára vagy percre nem. Ha egy napon több mint 400 szavazás volt, a nap korábbi szavazásai ezért kimaradnak — nincs olyan beállítás, amivel elkérhetők lennének. {cap_note}</p>
      <p><b>{hu_num(tot_s)} titkos szavazás.</b> Ezeknél nincs mit letölteni: a szavazás titkos volt, az eredmény nyilvános, a leadott szavazatok nem.</p>
      <p><b>Irományok csak a futó ciklusból.</b> Iromány: {GATEWAY_DEFS["iromány"]} A 43. ciklus irományairól le lehet kérni az adatlapot: ki nyújtotta be, hol tart, mi történt vele, mi hangzott el róla. A korábbi ciklusokéról nem lehet. Az adatlapot ugyanis egy olyan azonosítóval kell kérni, amely minden ciklusban elölről indul, az irománylista pedig akkor is a futó ciklust adja, ha egy korábbit kérnek tőle. A régebbi ciklusokból ezért csak az az iromány szerepel az oldalon, amelyikről név szerint szavaztak. Hogy egy korábbi ciklusban összesen hány iromány volt, az irománylistából nem deríthető ki.</p>
    </div>
  </section>
</section>
{cite_html(inp, 'lefedettseg/index.html', 'Ameddig a jegyzőkönyv elér', 'lefedettseg')}
""" + page_tail(inp, 1)


def site_today(inp: dict) -> str:
    """The newest vote's day — the site's own present tense. Deterministic: it comes from the committed index, not
    from the clock, so a rebuild of the same inputs draws the same open-ended bar."""
    newest = max((v["ts"] for v in inp["idx"]["votes"]), default=None)
    return f"{newest[:4]}-{newest[5:7]}-{newest[8:10]}" if newest else "2026-01-01"


def _yr(d: str | None) -> float | None:
    """A year as a number on the axis: '1998-06-18' -> 1998.42, '2010' -> 2010.0, '' -> None. The record dates
    mandates and offices to the day and local-government seats to the year, so both forms have to land."""
    if not d:
        return None
    s = str(d).strip()
    m = re.match(r"^(\d{4})-(\d{2})", s)
    if m:
        return int(m.group(1)) + (int(m.group(2)) - 1) / 12.0
    m = re.match(r"^(\d{4})$", s)
    return float(m.group(1)) if m else None


LIFE_W, LIFE_L, LIFE_R = 1000.0, 116.0, 12.0        # viewBox width, and the gutters the lane names and the last label need
LIFE_LANE, LIFE_BAR = 26.0, 12.0                    # one lane's height, and the bar drawn inside it


def _pack_spans(rows: list[tuple]) -> list[list[tuple]]:
    """Lay a lane's spans out so none is drawn on top of another.

    Two things collide in a record like this. The same post held term after term arrives as several rows that touch
    end to end — six mayoral terms at one town, each with the same label, which drawn as six bars is six copies of
    the same word fighting for the same pixels; those merge into the one span they describe. And genuinely
    overlapping spans (a committee office during a ministry) go on separate sub-rows rather than over each other."""
    merged: list[tuple] = []
    for sp in sorted(rows):
        if merged:
            p = merged[-1]
            if sp[4] == p[4] and sp[2] == p[2] and sp[3] == p[3] and sp[0] <= p[1] + 0.09:
                merged[-1] = (p[0], max(p[1], sp[1]), *p[2:])
                continue
        merged.append(sp)
    out: list[list[tuple]] = []
    for sp in merged:
        for row in out:
            if sp[0] >= row[-1][1] - 0.02:
                row.append(sp)
                break
        else:
            out.append([sp])
    return out


HU_NUMWORD = {1: "egy", 2: "két", 3: "három", 4: "négy", 5: "öt", 6: "hat", 7: "hét", 8: "nyolc", 9: "kilenc", 10: "tíz"}


def profile_html(latest: dict, stints: list[dict], lead: bool = True, extra: list[tuple[str, str]] | None = None) -> str:
    """The orientation a reader wants before the numbers: who this is, how long they have sat, what they held
    before, what they work on now.

    Written from the record's own fields, never about them. Two rules shape the wording. Nothing is inferred — a
    clause whose field is empty is simply absent, so the paragraph shortens rather than guessing; and no value out
    of the record is ever inflected, because "Vasvár Város Önkormányzata" declines one way and "Vas 3. OEVK"
    another, and a generated suffix is the one thing here that could be wrong. Every value therefore appears
    verbatim, introduced by a label the code owns.

    It covers everyone the site knows: mandates are recorded for all 1,602 people, committees for 95% and schooling
    for 89%. The record's own biography PDF, by contrast, exists for 184 — and carries private contact details."""
    cyc = sorted({CYCLE_BY_LABEL[e["ciklus"]] for e in (latest.get("elections") or []) if e.get("ciklus") in CYCLE_BY_LABEL})
    if not cyc:
        cyc = sorted({st["cycle"] for st in stints})
    bits: list[tuple[str, str]] = []                     # (label the code owns, the record's values)

    # the seat: the faction and the constituency of the most recent mandate the record dates
    els = sorted((e for e in (latest.get("elections") or []) if e.get("mandate_from")), key=lambda e: e["mandate_from"])
    where = (els[-1].get("constituency") if els else None) or None
    lead_text = " · ".join(x for x in [latest.get("faction") or "független", where] if x)

    if cyc:
        first_year = CYCLE_SPAN.get(cyc[0], "")[:4]
        n = len(cyc)
        word = HU_NUMWORD.get(n, hu_num(n))
        if latest.get("current"):
            bits.append(("Képviselő", f"{first_year} óta · {word} ciklusban" if n > 1 else f"{first_year} óta"))
        else:
            last_year = (CYCLE_SPAN.get(cyc[-1], "").split("–")[-1] or "").strip()[:4] or CYCLE_SPAN.get(cyc[-1], "")[:4]
            bits.append(("Képviselő volt", f"{first_year}–{last_year} · {word} ciklusban"))

    def span(a: str | None, b: str | None) -> str:
        return f' ({(a or "")[:4]}–{(b or "")[:4]})'.replace("–)", ")") if a else ""

    # the two most recent offices, skipping the ceremonial one-day posts (korjegyző opens a constituent sitting and
    # is recorded from and to the same day) — a rule about length, not about which office anyone thinks matters
    def held_days(o: dict) -> int:
        try:
            return (_date.fromisoformat(o["to"]) - _date.fromisoformat(o["from"])).days if o.get("to") else 10_000
        except ValueError:
            return 10_000
    offices = sorted((o for o in (latest.get("offices") or []) if o.get("office") and o.get("from") and held_days(o) >= 30),
                     key=lambda o: o["from"], reverse=True)[:2]
    if offices:
        bits.append(("Tisztsége" if len(offices) == 1 else "Tisztségei",
                     "<br>".join(f'{esc(o["office"])}{span(o.get("from"), o.get("to"))}' for o in offices)))

    # the most recent unbroken run of the same local post. Terms arrive one row each and a career can have a gap in
    # it (mayor 1990-94, a councillor's term, then mayor again 1998-2010); the outer range would paper over the gap
    # and the first row alone would end in the wrong decade, so the run is what is shown.
    runs: dict[tuple, list[tuple[int, int]]] = {}
    for t in (latest.get("local_offices") or []):
        if not t.get("body") or not (t.get("from") or "").isdigit():
            continue
        a = int(t["from"])
        b = int(t["to"]) if (t.get("to") or "").isdigit() else a + 4
        runs.setdefault((t["body"], t.get("office") or ""), []).append((a, b))
    best = None
    for (body, office), spans in runs.items():
        merged: list[list[int]] = []
        for a, b in sorted(spans):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        a, b = merged[-1]
        if best is None or b > best[0]:
            best = (b, a, body, office)
    if best:
        end, a, body, office = best
        bits.append(("Önkormányzatban", f'{esc(body)}{", " + esc(office) if office else ""} ({a}–{end})'))

    coms = [c["committee"] for c in (latest.get("committees") or [])
            if c.get("committee") and not c.get("subcommittee") and not c.get("to")][:2]
    if coms:
        bits.append(("Bizottsága" if len(coms) == 1 else "Bizottságai", "<br>".join(esc(c) for c in dict.fromkeys(coms))))

    sc = sorted((x for x in (latest.get("schools") or []) if x.get("year") and x.get("institution")),
                key=lambda x: -x["year"])
    if sc:
        # A line labelled "Végzettsége" has to point at a school, and the newest row is not always one: the
        # record files the bar exam (institution: a ministry), specialist exams and courses under schooling
        # too. The pick is a lexical filter, not a judgement — the newest row whose institution NAMES a school
        # in its own words (egyetem, főiskol-, universit-, akadémi-, iskol-…; stems, because the Hungarian
        # plural turns the final a into á and "főiskolák" must match). Bóka János's Brussels degree stays
        # because "Universiteit" matches; where no row carries a school word — a handful of intézet and Kft
        # course rows — the newest row is printed in full, degree and institution together, which is true.
        # Measured before shipping: 2 521 first rows keep, 127 pages improve, 20 fall through.
        pick = next((r for r in sc if SCHOOL_WORD.search(r["institution"])), sc[0])
        what = f'{esc(pick["degree"])} — {esc(pick["institution"])}' if pick.get("degree") else esc(pick["institution"])
        bits.append(("Végzettsége", f'{what} ({pick["year"]})'))
    rows = ([("Frakció, mandátum", esc(lead_text))] if lead and lead_text else []) + bits + list(extra or [])
    if not bits:
        return ""
    # A labelled list, not a paragraph: the values are the record's and the labels are ours, so the shape says
    # which is which — and a reader scans five rows faster than one long sentence of them.
    return ('<dl class="verdict who">' + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>")


def life_path_html(inp: dict, latest: dict, stints: list[dict]) -> str:
    """One person on one time axis: the cycles they sat, the offices the record dates, the local-government seats
    they held before or between, and the years their degrees carry.

    Drawn in HTML rather than SVG, and the reason is legibility. An SVG scaled to the panel's width scales its type
    with it, so the lane names arrived at whatever size the viewport decided and the only way to learn what a bar
    meant was to hover it — no use at all on a phone. Here the type is the page's own, the lane names are text, and
    every span carries its name beside it, so the chart says what it means without being touched.

    Every span is the record's own: <valasztasok> for mandates, <tisztsegek> for offices, <egyeb-tagsagok> for the
    local seats (years, so a year is drawn whole), <iskolak> for the degree years. A span the record leaves open
    runs to the newest vote on the site, not to the clock."""
    facs = inp["facs_all"]
    end_open = _yr(site_today(inp)) or 2026.0
    fac_by_cycle = {st["cycle"]: st.get("faction") for st in stints if st.get("faction")}
    for fr in latest.get("factions") or []:
        c = CYCLE_BY_LABEL.get(fr.get("ciklus"))
        if c and fr.get("faction"):
            fac_by_cycle.setdefault(c, fr["faction"])
    lanes: list[tuple[str, list[tuple[float, float, str, bool, str]]]] = []

    mandates = []
    for e in latest.get("elections") or []:
        a = _yr(e.get("mandate_from"))
        if a is None:
            continue
        c = CYCLE_BY_LABEL.get(e.get("ciklus"))
        fac = fac_by_cycle.get(c)
        col = facs.get(fac or "", "#8a8a8a")
        label = " · ".join(x for x in [f"{c}. ciklus" if c else (e.get("ciklus") or ""), fac or ""] if x)
        mandates.append((a, _yr(e.get("mandate_to")) or end_open, col, False, label, e.get("constituency") or ""))
    if mandates:
        lanes.append(("Országgyűlés", mandates))

    offices = []
    for o in latest.get("offices") or []:
        a = _yr(o.get("from"))
        if a is None:
            continue
        offices.append((a, _yr(o.get("to")) or end_open, "#d4d4d8", False, o.get("office") or "", ""))
    if offices:
        lanes.append(("Tisztség", offices))

    local = []
    for t in latest.get("local_offices") or []:
        a = _yr(t.get("from"))
        if a is None:
            continue
        b_ = _yr(t.get("to"))
        local.append((a, (b_ + 1.0) if b_ is not None else end_open, "#8a8a93", True,
                      " · ".join(x for x in [t.get("body") or "", t.get("office") or ""] if x), ""))
    if local:
        lanes.append(("Önkormányzat", local))

    by_year: dict[int, list[str]] = {}
    for sc in latest.get("schools") or []:
        if sc.get("year"):
            by_year.setdefault(sc["year"], []).append(" · ".join(x for x in [sc.get("institution") or "", sc.get("degree") or ""] if x))
    schools = sorted((y, " / ".join(v)) for y, v in by_year.items())
    if not lanes:
        return ""
    lo = min([sp[0] for _, rows in lanes for sp in rows] + [float(y) for y, _ in schools])
    hi = max([sp[1] for _, rows in lanes for sp in rows] + [float(y) for y, _ in schools])
    lo, hi = math.floor(lo) - 1, math.ceil(hi) + 1
    span = max(hi - lo, 1)
    def pc(v: float) -> float:
        return max(0.0, min(100.0, (v - lo) / span * 100))

    rows_html = []
    for name, rows in lanes:
        bars = []
        packed = _pack_spans(rows)
        for r, sub in enumerate(packed):
            for a, b_, col, hollow, label, extra in sub:
                x0, w = pc(a), max(pc(b_) - pc(a), 0.6)
                years = f"{int(a)}–" if b_ >= end_open else f"{int(a)}–{int(math.ceil(b_) - 1)}"
                bars.append(f'<i class="sp{" hollow" if hollow else ""}" style="--x:{x0:.2f}%;--w:{w:.2f}%;--c:{col};--r:{r}" '
                            f'title="{esc(" · ".join(x for x in [label, extra, years] if x))}"><b>{esc(label)}</b></i>')
        rows_html.append(f'<div class="lane"><span class="ln">{esc(name)}</span>'
                         f'<span class="track" style="--rows:{max(len(packed), 1)}">{"".join(bars)}</span></div>')
    if schools:
        dots = "".join(f'<i class="sch" style="--x:{pc(float(y)):.2f}%" title="{esc(str(y))} · {esc(what)}"><b>{y}</b></i>'
                       for y, what in schools)
        rows_html.append(f'<div class="lane"><span class="ln">Tanulmány</span><span class="track">{dots}</span></div>')
    step = 10 if span > 28 else 5
    ticks = "".join(f'<i style="--x:{pc(float(y)):.2f}%">{y}</i>'
                    for y in range(lo - lo % step, hi + 1, step) if lo <= y <= hi)
    legend = " · ".join(x for x in ["tömör sáv: mandátum, a frakció színével" if mandates else "",
                                    "világos sáv: tisztség" if offices else "",
                                    "üres sáv: önkormányzati tisztség" if local else "",
                                    "pont: a végzettség éve" if schools else ""] if x)
    return (f'<section class="panel life">{CORNERS}'
            f'<h2><span data-kz-text>Az életút</span><span class="tag">{esc(legend)}</span></h2>'
            f'<div class="lifewrap" role="img" aria-label="{esc(latest["name"])} pályája {lo + 1}–{hi - 1}: '
            f'{esc(", ".join(n.lower() for n, _ in lanes))}{", a végzettségek éve" if schools else ""}.">'
            f'{"".join(rows_html)}<div class="lane axis"><span class="ln"></span><span class="track">{ticks}</span></div></div>'
            f'<div class="hero-meta">A képviselői adatlap dátumozott sorai egy tengelyen. A nyitva hagyott sáv a legutóbbi '
            f'szavazás napjáig fut ({esc(hu_date(site_today(inp)))}), nem a mai napig.</div></section>')


def declarations_html(latest: dict) -> str:
    """The asset declarations the record lists: one square per document, grouped by the year it states, linking the
    published PDF. A square the record marks as due but carries no link for is left hollow — that is all the API
    says about it, and the page says no more."""
    ds = [d for d in latest.get("declarations") or [] if d.get("as_of") or d.get("title")]
    if not ds:
        return ""
    by_year: dict[str, list[dict]] = {}
    for d in sorted(ds, key=lambda d: (d.get("as_of") or "", d.get("title") or "")):
        yr = (d.get("as_of") or "")[:4] or "".join(ch for ch in (d.get("title") or "") if ch.isdigit())[:4] or "—"
        by_year.setdefault(yr, []).append(d)
    filed = sum(1 for d in ds if d.get("filed") and d.get("url"))
    groups = []
    for yr, items in sorted(by_year.items()):
        cells = []
        for d in items:
            tip = " · ".join(x for x in [d.get("title") or "", f'állapot {hu_date(d["as_of"])}' if d.get("as_of") else "",
                                         f'határidő {hu_date(d["due"])}' if d.get("due") else ""] if x)
            if d.get("url"):
                cells.append(f'<a href="{esc(d["url"])}" target="_blank" rel="noopener" title="{esc(tip)}"><span class="vs">{esc(tip)}</span></a>')
            else:
                cells.append(f'<span class="due" title="{esc(tip + " · nincs közzétett dokumentum")}"></span>')
        groups.append(f'<span class="yr"><span class="sq">{"".join(cells)}</span><b>{esc(yr)}</b></span>')
    due_only = len(ds) - filed
    tag = f'{hu_num(filed)} közzétett dokumentum' + (f' · {hu_num(due_only)} sornál nincs' if due_only else "")
    return (f'<section class="panel">{CORNERS}'
            f'<h2><span data-kz-text>Vagyonnyilatkozatok</span><span class="tag">{esc(tag)}</span></h2>'
            f'<div class="vny">{"".join(groups)}</div>'
            f'<div class="hero-meta">A négyzet a képviselői adatlapon szereplő nyilatkozat; a kitöltött a parlament.hu-n '
            f'közzétett PDF-re visz, az üresnél az adatlap nem ad hivatkozást. A dokumentumok tartalmát az oldal nem dolgozza fel.</div></section>')


def remuneration_html(inp: dict, latest: dict) -> str:
    """The latest month of remuneration the record carries, named, with the record's earlier months listed under
    it. The record holds the cycle's months newest first; nothing is averaged and no month is invented."""
    rows = [p for p in latest.get("remuneration") or [] if p.get("gross")]
    if not rows:
        return ""
    p = rows[0]
    parts = [("tiszteletdíj", p.get("gross") or 0), ("választókerületi pótlék", p.get("constituency_allowance") or 0),
             ("lakhatási támogatás", p.get("housing_allowance") or 0)]
    total = sum(v for _, v in parts) or 1
    # a bar with one component is a full-width rectangle that conveys nothing — the position strip carries
    # the picture instead, so the bar is drawn only when there are parts to compare
    bar = ("".join(f'<i style="--w:{100 * v / total:.2f}%;--o:{1 - 0.3 * i:.2f}" title="{esc(lbl)}: {hu_num(v)} Ft"></i>'
                   for i, (lbl, v) in enumerate(parts) if v)
           if sum(1 for _l, v in parts if v) > 1 else "")
    paybar_html = f'<div class="paybar">{bar}</div>' if bar else ""
    shown = [(lbl, v) for lbl, v in parts if v]
    lines = "".join(f'<tr><td>{esc(lbl)}</td><td class="num mono">{hu_money(v)} Ft</td></tr>' for lbl, v in shown)
    if len(shown) > 1:                                  # a total repeats the single line when there is only one
        lines += f'<tr><td><b>összesen</b></td><td class="num mono"><b>{hu_num(total)} Ft</b></td></tr>'
    # Where this sits in the House, same month only: the reader who asked "miért ennyi?" gets the comparison
    # the record supports instead of a lone figure. The median and the rank are computed over every current
    # member whose datasheet states an amount for the same period — a different month would be a different
    # question, so a mismatched period yields no line at all.
    peers = sorted((int(x["gross"]) for m in inp["mps"].values() for x in (m.get("remuneration") or [])
                    if x.get("gross") and x.get("period") == p.get("period")), reverse=True)
    house_ctx = ""
    if len(peers) >= 20 and p.get("gross"):
        med = peers[len(peers) // 2] if len(peers) % 2 else (peers[len(peers) // 2 - 1] + peers[len(peers) // 2]) // 2
        rank = 1 + sum(1 for x in peers if x > p["gross"])
        house_ctx = (f'<div class="hero-meta" style="margin-top:6px">Ugyanebben a hónapban {hu_num(len(peers))} '
                     f'képviselő adatlapja közöl összeget; a középső érték {hu_num(med)} Ft. Ez az összeg '
                     f'{hu_the(rank)} {hu_num(rank)}. helyen áll a Házban. Miből adódnak a különbségek, azt az adatlap nem '
                     f'közli: csak a bruttó összeg szerepel, tételes bontás nélkül.</div>')
    # The member's own multiplier, from the same anchor the House page finds — one implementation, so the
    # two surfaces cannot disagree. Printed only on a forint-exact match, with the statute's own band named:
    # the band, not the person's role, because several offices share a multiplier and the datasheet does not
    # say which one this is.
    band_note = ""
    abase, _cov, amults = remuneration_anchor(inp)
    if abase and p.get("gross"):
        hit = next(((r, m) for r, m, _c in OGYTV_SCHEDULE
                    if abs(p["gross"] - abase * float(m.replace(",", "."))) <= 1), None)
        if hit and hit[1] == "1,00":
            band_note = ('<div class="hero-meta" style="margin-top:6px">Ez maga az alapösszeg '
                         '(Ogytv. 104. § (1)) — tisztségi szorzó nélkül.</div>')
        elif hit:
            cite = next(c for r, m, c in OGYTV_SCHEDULE if m == hit[1])
            rag = {"1,80": "szorosa", "2,00": "szerese", "2,20": "szorosa",
                   "2,40": "szerese", "2,65": "szöröse", "2,91": "szerese"}.get(hit[1], "szorosa")
            band_note = (f'<div class="hero-meta" style="margin-top:6px">Az összeg az alap {hit[1]}-{rag}. '
                         f'A törvényben ez a sáv: {esc(hit[0])} ({esc(cite)}). Hogy e közül melyik illeti, '
                         f'azt az adatlap nem közli.</div>')
        else:
            band_note = ('<div class="hero-meta" style="margin-top:6px">Az összeg nem az alap törvényi '
                         'szorzója — tört hónap, levonás vagy más ok, amit az adatlap nem közöl.</div>')
    # a thin position strip: where this member sits between the month's smallest and largest, median ticked
    strip = ""
    if peers and p.get("gross"):
        lo, hi = peers[-1], peers[0]
        span = (hi - lo) or 1
        mepct = 100 * (p["gross"] - lo) / span
        medv = peers[len(peers) // 2] if len(peers) % 2 else (peers[len(peers) // 2 - 1] + peers[len(peers) // 2]) // 2
        mdpct = 100 * (medv - lo) / span
        strip = (f'<div class="ppos" aria-hidden="true"><i class="med" style="left:{mdpct:.1f}%"></i>'
                 f'<i class="me" style="left:{mepct:.1f}%"></i></div>')
    # The boundary the record draws, said out loud on the pages where a reader will wonder: a government
    # office's pay is not part of the MP datasheet, so a prime minister can stand here with the base figure.
    # What the law says about the government office's pay, verified against njt.hu (two researchers + an
    # adjudicator): the prime minister's illetmény is a statutory formula — the Speaker's honorarium — and
    # the MP base is due ALONGSIDE it (Ogytv. 106. § (2)); a minister's or state secretary's amount is no
    # statutory constant at all — the PM sets it yearly and the Kormányiroda publishes it. Both sentences
    # state the law's own content; neither prints a forint figure the statutes do not.
    gov = [o.get("office") for o in (latest.get("offices") or [])
           if not o.get("to") and any(w in (o.get("office") or "").lower() for w in ("miniszterelnök", "miniszter", "államtitkár"))]
    gov_note = ""
    if gov:
        if any((o or "").strip().lower() == "miniszterelnök" for o in gov):
            gov_note = ('<div class="hero-meta" style="margin-top:6px">Miniszterelnökként a törvény szerinti '
                        'illetménye az Országgyűlés elnökének tiszteletdíjával azonos összeg (Ksztv. 25/A–25/B. §), '
                        'és a képviselői alap-tiszteletdíj e mellett jár (Ogytv. 106. § (2)). Forintösszeget a '
                        'törvény nem rögzít; ezen a lapon csak az országgyűlési rész szerepel.</div>')
        else:
            gov_note = (f'<div class="hero-meta" style="margin-top:6px">Kormányzati tisztségének '
                        f'({esc(gov[0])}) illetményét a törvény nem rögzíti: évente a miniszterelnök állapítja '
                        f'meg (Ksztv. 52. §), és a Miniszterelnöki Kormányiroda teszi közzé (Kit. 186. § (2)). '
                        f'Ezen a lapon csak az országgyűlési javadalmazás szerepel.</div>')
    # a negative month is what the datasheet prints (a settlement after the mandate ended); it is shown as
    # printed, with the sign, and the page says it does not know why
    neg_note = ('<div class="hero-meta" style="margin-top:6px">Az adatlap erre a hónapra negatív összeget közöl. '
                'Az okát nem írja le; az oldal nem találgat.</div>') if p["gross"] < 0 else ""
    earlier = " · ".join(f'{esc(x.get("period") or "")}: {hu_money(x["gross"])} Ft' for x in rows[1:])
    tail = ("Az adatlap utolsó közölt hónapja, nem havi átlag."
            + (f" Korábbi hónapok az adatlapon: {earlier}." if earlier else " Más hónapot az adatlap nem közöl."))
    return (f'<section class="panel">{CORNERS}'
            f'<h2><span data-kz-text>Javadalmazás</span><span class="tag">{esc(p.get("period") or "")} · bruttó · <a href="../{cycle_dir(inp["cycle"])}javadalmazas/index.html">az egész Ház</a></span></h2>'
            f'{paybar_html}'
            f'<div class="tablewrap" tabindex="0" style="border:0"><table><tbody>{lines}</tbody></table></div>'
            + strip + house_ctx + neg_note + band_note + gov_note +
            f'<div class="hero-meta">{tail}</div></section>')


# HU_MONTH_NUM, not HU_MONTHS: the module already has an HU_MONTHS list that hu_date() indexes into, and the
# first version of this dict shadowed it — every date on the site would have crashed the build. The same
# shadowing class as svg_series's `name`, caught the same way: by the build failing loudly.
HU_MONTH_NUM = {"január": "01", "február": "02", "március": "03", "április": "04", "május": "05",
                "június": "06", "július": "07", "augusztus": "08", "szeptember": "09", "október": "10",
                "november": "11", "december": "12"}


def remuneration_anchor(inp: dict):
    """The anchor is FOUND, not assumed: the distinct gross value whose statutory multiples (OGYTV_SCHEDULE)
    land on the most rows to the forint. "Smallest full-month amount" was tried first and failed on its first
    contact with the data — one member draws 322 800 on a full-month mandate, the statutory base of nothing.
    One implementation, cached on inp, because the MP widget and the House page must never disagree."""
    if "_rem_anchor" in inp:
        return inp["_rem_anchor"]
    gs = [x["gross"] for m in inp["mps"].values() for x in m.get("remuneration") or [] if x.get("gross")]
    mults = [float(m.replace(",", ".")) for _r, m, _c in OGYTV_SCHEDULE]
    def cover(b):
        return sum(1 for g in gs if any(abs(g - b * mu) <= 1 for mu in mults))
    base = max(sorted(set(gs)), key=cover, default=0)
    covered = cover(base) if base else 0
    # a sample too small to distinguish an anchor from itself gets no anchor: one row covers itself at 1,00x
    # and the QA round watched a closed cycle declare a member's 2,20x amount "the base" that way
    if len(gs) < 20 or covered < len(gs) * 0.6:
        base = 0
    inp["_rem_anchor"] = (base, covered, mults)
    return inp["_rem_anchor"]


def build_remuneration_page(inp: dict) -> str:
    """javadalmazas/index.html — the whole House's stated month, in one sortable place.

    Everything on it is the datasheet's own gross figure or arithmetic over the set of them: median, rank,
    a bar per row. What it will not do is explain any one member's amount — the source publishes no
    breakdown — so the page shows the adjacent facts instead (current offices, a part-month mark where the
    mandate's own dates fall inside the month) and prints the statute's schedule separately, cited, as what
    the law says rather than as a per-person reconciliation."""
    cycle = inp["cycle"]
    # ONE month for the whole table: the month most datasheets state last. A member whose record stops at
    # an earlier month (the mandate ended, or the month is not yet published for them) is left out and
    # counted below — the first version listed their older amount under this month's heading.
    latest_of = {azon: next((x for x in m.get("remuneration") or [] if x.get("gross")), None)
                 for azon, m in inp["mps"].items()}
    periods = Counter(r.get("period") or "" for r in latest_of.values() if r)
    if not periods:
        return ""
    period = periods.most_common(1)[0][0]
    rows = [(azon, inp["mps"][azon], r) for azon, r in latest_of.items() if r and (r.get("period") or "") == period]
    n_other = sum(periods.values()) - len(rows)
    other_note = (f' {hu_num(n_other)} képviselő adatlapja erre a hónapra nem közöl összeget (megszűnt a '
                  f'mandátuma, vagy a hónapja még nem jelent meg): ők ebben a táblázatban nem szerepelnek, '
                  f'utolsó közölt hónapjuk a saját oldalukon áll.') if n_other else ""
    rows.sort(key=lambda t: -t[2]["gross"])
    gs = [t[2]["gross"] for t in rows]
    med = gs[len(gs) // 2] if len(gs) % 2 else (gs[len(gs) // 2 - 1] + gs[len(gs) // 2]) // 2
    mx = gs[0]
    # the period month as ISO, for the part-month mark: "2026. július" -> "2026-07"
    pm = ""
    parts = period.replace(".", "").split()
    if len(parts) == 2 and parts[1] in HU_MONTH_NUM:
        pm = f"{parts[0]}-{HU_MONTH_NUM[parts[1]]}"
    base, covered, mults = remuneration_anchor(inp)
    fac_order = []
    trs = []
    for azon, m, r in rows:
        fac = m.get("faction") or ""
        if fac and fac not in fac_order:
            fac_order.append(fac)
        offices = ", ".join(o.get("office") for o in (m.get("offices") or []) if not o.get("to") and o.get("office"))
        marks = []
        partial = False
        # no suffix on a date (the house rule for numerals covers "15.-ig" too): the sentence is
        # restructured so the date stands bare
        if pm and (m.get("mandate_to") or "").startswith(pm):
            marks.append(f'tört hónap — a mandátum vége: {esc(hu_date(m["mandate_to"]))}'); partial = True
        if pm and (m.get("mandate_from") or "").startswith(pm):
            marks.append(f'tört hónap lehet — a mandátum kezdete: {esc(hu_date(m["mandate_from"]))}'); partial = True
        sub = f'<span class="sub">{" · ".join(marks)}</span>' if marks else ""
        hit = next((mu for mu in mults if base and abs(r["gross"] - base * mu) <= 1), None)
        ratio = f'{hu_dec(hit, 2)}×' if hit and not partial else "—"
        trs.append(
            f'<tr data-f="{esc(fac)}"><td><a href="../kepviselo/{esc(azon)}.html">{esc(m["name"])}</a>{sub}</td>'
            f'<td>{esc(fac or "—")}</td><td>{esc(offices or "—")}</td>'
            f'<td class="num mono">{hu_num(r["gross"])} Ft</td>'
            f'<td class="num mono">{ratio}</td>'
            f'<td><span class="stack" aria-hidden="true" style="display:flex;height:6px;background:var(--line2);min-width:90px">'
            f'<i style="display:block;height:100%;width:{100 * r["gross"] / mx:.1f}%;background:var(--dim3)"></i></span></td></tr>')
    fbtn = ('<button type="button" data-rowf="all" data-table="jav" class="on">minden frakció</button>'
            + "".join(f'<button type="button" data-rowf="data-f:{esc(f)}" data-table="jav">{esc(f)}</button>'
                      for f in fac_order))
    schedule = ogytv_schedule_html()
    return page_head(f'Javadalmazás · {cycle}. ciklus · karzat',
                     f'A {cycle}. ciklus képviselőinek bruttó országgyűlési javadalmazása ({period}), az adatlapok szerint: medián, tisztségek, letölthető CSV.',
                     1 + inp["base_depth"]) + topbar(inp, [("javadalmazás", None)], 1) + f"""
<div class="hero-h"><h1>Javadalmazás</h1><small class="label" data-kz-text>{cycle}. ciklus · {esc(period)} · bruttó · {hu_num(len(rows))} képviselő</small></div>
<p class="lede">Mennyit fizet az Országgyűlés a képviselőknek: az adatlapok bruttó összege egyetlen hónapra,
a legutóbb közöltre ({esc(period)}).{other_note} A kormányzati tisztségek (miniszterelnök, miniszter,
államtitkár) illetménye nem innen jön, ezen a lapon nem szerepel. A középső érték {hu_num(med)} Ft; a
legkisebb és a legnagyobb közti különbség okait az adatlap nem közli — bontás nincs, csak a végösszeg.</p>
<section class="panel">{CORNERS}
  <h2><span data-kz-text>A Ház, sorban</span><span class="tag">{esc(period)} · <a href="../adatok/javadalmazas.csv">CSV</a></span></h2>
  <div class="filters" role="group" aria-label="Szűrés frakcióra és névre">{fbtn}<input type="search" data-filter-table="jav" placeholder="név" aria-label="Szűrés névre" style="min-width:140px"></div>
  <div class="tablewrap" tabindex="0"><table id="jav" data-page-size="50"><caption class="vh">Képviselőnként a hónap bruttó javadalmazása, a jelenlegi tisztségekkel</caption>
  <thead><tr><th scope="col">Képviselő</th><th scope="col">Frakció</th><th scope="col">Tisztség</th><th scope="col" class="num">Bruttó</th><th scope="col" class="num">Az alap szorzataként</th><th scope="col"><span class="vh">Ábra</span></th></tr></thead>
  <tbody>{"".join(trs)}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A tisztség rovat tájékoztat, nem magyaráz: az adatlap nem
  köti össze az összeget a tisztségekkel, és a lap sem teszi. Ahol a mandátum a hónap közben kezdődött vagy
  szűnt meg, a sor jelzi — ilyenkor az összeg tört hónapé lehet.{f' Ami viszont számolható: {hu_the(len(rows))} {hu_num(len(rows))} sorból {hu_num(covered)} forintra pontosan a lenti törvényi szorzók egyike szerint áll {hu_num(base)} Ft-hoz képest.' if base else ''}</div>
</section>
{schedule}
{cite_html(inp, f'{cycle_dir(cycle)}javadalmazas/index.html', f'Javadalmazás — {cycle}. ciklus', f'{cycle}-javadalmazas', csv_href='../adatok/javadalmazas.csv')}
""" + page_tail(inp, 1)


# The statutory schedule, verified by two independent researchers and an adjudicator against njt.hu's
# consolidated text (fetched 2026-08-25; the current wording set by 2026. évi XVII. tv., first applicable to
# July 2026 honoraria — the very month the datasheets state). Multipliers are EXCLUSIVE (105. § (7): the
# highest applies), with one statutory exception: a government member draws the MP honorarium alongside the
# government salary (106. § (2)).
OGYTV_SCHEDULE = [
    ("képviselő (alap)", "1,00", "Ogytv. 104. § (1)"),
    ("bizottsági tag", "1,80", "Ogytv. 104. § (2) a)"),
    ("törvényalkotási bizottság tagja vagy két állandó bizottság tagja", "2,00", "Ogytv. 104. § (2) b)"),
    ("jegyző · bizottsági alelnök · az IPU magyar csoportjának elnöke", "2,20", "Ogytv. 105. § (3)–(4)"),
    ("alelnök · háznagy · bizottsági elnök · frakcióvezető-helyettes", "2,40", "Ogytv. 105. § (1)–(2), 4. § (6), 104. § (5)"),
    ("frakcióvezető", "2,65", "Ogytv. 104. § (4)"),
    ("házelnök", "2,91", "Ogytv. 120. §"),
]


def ogytv_schedule_html() -> str:
    """What the statute says, as a cited table — the law's own multipliers, never a per-person reconciliation."""
    rows = "".join(f'<tr><td>{esc(r)}</td><td class="num mono">{m}×</td><td class="mono">{esc(c)}</td></tr>'
                   for r, m, c in OGYTV_SCHEDULE)
    return f"""<section class="panel">{CORNERS}
  <h2><span data-kz-text>Mit mond a törvény</span><span class="tag">Ogytv., a 2026. július óta hatályos szöveg</span></h2>
  <p class="lede">Az alap a KSH előző évi nemzetgazdasági bruttó átlagkeresetének 1,8-szorosa, március 1-jétől
  a következő év februárjáig rögzítve (Ogytv. 104. § (1)). A tisztségek szorzói nem összeadódnak: több
  megbízatásnál a magasabb jár (105. § (7)). Egy kivétel van: a kormánytag képviselő a kormányzati illetménye
  mellett a képviselői tiszteletdíjat is megkapja — ezért állhat egy miniszterelnök ezen a lapon az
  alapösszeggel (106. § (2)).</p>
  <div class="tablewrap" tabindex="0"><table><caption class="vh">A tisztségek törvényi szorzói</caption>
  <thead><tr><th scope="col">Megbízatás</th><th scope="col" class="num">Szorzó</th><th scope="col">Hivatkozás</th></tr></thead>
  <tbody>{rows}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A fenti táblázat „az alap szorzataként” oszlopa nem
  becslés: a lap megkereste azt az összeget, amelynek törvényi szorzói a legtöbb sort forintra pontosan
  kiadják, és a szorzó csak ott jelenik meg, ahol az egyezés forintra pontos. Ahol kötőjel áll, ott az összeg
  nem törvényi szorzó — tört hónap, levonás vagy más ok, amit az adatlap nem közöl, és a lap nem találgat.</div>
</section>"""


def schooling_html(latest: dict) -> str:
    """Degrees and languages, as the record states them — the two sections that describe the person rather than the
    mandate. Nothing is inferred: an empty level or faculty is simply left out."""
    sc = latest.get("schools") or []
    lg = latest.get("languages") or []
    if not sc and not lg:
        # the reader who wonders why there is no schooling deserves the record's own answer: nothing. Saying
        # so beats a silent gap — the iromány pages already state what the datasheet omits — and it keeps the
        # two-panel grid whole instead of leaving the pay panel standing alone.
        return ('<section class="panel">' + CORNERS + '<h2><span data-kz-text>Iskolák, nyelvek</span></h2>'
                '<p class="hero-meta prose">A képviselői adatlap ennél a képviselőnél nem közöl iskolai '
                'végzettséget és nyelvismeretet. Az oldal csak azt mutatja, amit a forrás állít.</p></section>')
    srows = []
    for s in sorted(sc, key=lambda s: -(s.get("year") or 0)):
        fac = f'<span class="sub">{esc(s["faculty"])}</span>' if s.get("faculty") else ""
        srows.append(f'<tr><td class="mono">{esc(s.get("year") or "")}</td><td>{esc(s.get("institution") or "—")}{fac}</td>'
                     f'<td>{esc(s.get("degree") or "—")}</td></tr>')
    srows = "".join(srows)
    langs = " · ".join(f'{esc(l["language"])} <span class="sub">{esc(l["level"] or "")}</span>' for l in lg if l.get("language"))
    hi = latest.get("highest_degree")
    hi_tag = f'<span class="tag">legmagasabb: {esc(hi)}</span>' if hi else ""
    return (f'<section class="panel">{CORNERS}'
            f'<h2><span data-kz-text>Végzettség és nyelvek</span>{hi_tag}</h2>'
            + (f'<div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Év</th><th>Intézmény</th><th>Végzettség</th></tr></thead>'
               f'<tbody>{srows}</tbody></table></div>' if srows else "")
            + (f'<div class="hero-meta" style="margin-top:8px">Nyelvismeret: {langs}.</div>' if langs else "")
            + '</section>')


def build_person_page(inp: dict, azon: str, stints: list[dict]) -> str:
    """szemely/<azon>.html — one person across every loaded cycle: the cycle rows side by side, then the record."""
    stints = sorted(stints, key=lambda r: -r["cycle"])
    latest = stints[0]
    name = latest["name"]
    facs = inp["facs_all"]
    def col(f): return facs.get(f or "", "#8a8a8a")
    rows = []
    for st in stints:
        part = f'{100 * st["cast"] / st["in_roll"]:.0f}%' if st["in_roll"] else "—"
        agree = f'{100 * st["with"] / (st["with"] + st["against"]):.0f}%' if (st["with"] + st["against"]) else "—"
        switched = f' <span class="sub">korábban {esc(st["faction_first"])}</span>' if st.get("faction_first") and st["faction_first"] != st["faction"] else ""
        rows.append(f'<tr><td class="mono"><a href="../{esc(st["href"])}">{st["cycle"]}. ciklus</a><span class="sub">{esc(CYCLE_SPAN.get(st["cycle"], ""))}</span></td>'
                    f'<td><span class="pos"><i class="d" style="--c:{col(st["faction"])}"></i>{esc(st["faction"] or "—")}</span>{switched}</td>'
                    f'<td>{esc(st["mandate"])}<span class="sub">{esc(st.get("mandate_from") or "")} – {esc(st.get("mandate_to") or "")}</span></td>'
                    f'<td class="num mono">{st["in_roll"]}</td><td class="num mono">{st["cast"]}<span class="sub">{part}</span></td>'
                    f'<td class="num mono">{st["with"]}</td><td class="num mono">{st["against"]}<span class="sub">{agree} egyezés</span></td></tr>')
    total_roll = sum(st["in_roll"] for st in stints); total_cast = sum(st["cast"] for st in stints)
    total_with = sum(st["with"] for st in stints); total_against = sum(st["against"] for st in stints)
    fac_hist = "".join(f'<tr><td class="mono">{esc(f["ciklus"])}</td><td>{esc(f["faction"])}</td><td class="mono">{esc(f["from"] or "")} – {esc(f["to"] or "")}</td></tr>' for f in latest["factions"])
    elections = "".join(f'<tr><td class="mono">{esc(e["ciklus"])}</td><td>{esc(e["constituency"] or "—")}</td><td class="mono">{esc(e["elected_on"] or "")}</td><td class="mono">{esc(e["mandate_from"] or "")} – {esc(e["mandate_to"] or "")}</td></tr>' for e in latest["elections"])
    # The counts are the parlament.hu adatlap's own, per cycle; the items behind them the API gives only for the
    # current cycle, and those are listed on the cycle's MP page. A reader saw "2" and could not click it.
    now_mp = next((f'../{esc(st["href"])}#inditvanyok' for st in stints if st["cycle"] == CURRENT_CYCLE and st.get("href")), None)
    def motion_cell(m: dict, k: str) -> str:
        n = esc(m[k])
        return f'<a href="{now_mp}">{n}</a>' if now_mp and m.get("ciklus") == CYCLE_LABELS_.get(CURRENT_CYCLE) and str(m[k]) not in ("0", "") else n
    motions = "".join(f'<tr><td class="mono">{esc(m["ciklus"])}</td><td class="num mono">{motion_cell(m, "onallo")}</td><td class="num mono">{motion_cell(m, "nem_onallo")}</td></tr>' for m in latest["motion_stats"])
    motions_note = ('<div class="hero-meta prose" style="margin-top:8px">A számok a parlament.hu adatlapjáról valók. A tételeket az API csak a jelenlegi ciklusra adja: '
                    + (f'<a href="{now_mp}">a {CURRENT_CYCLE}. ciklus indítványai</a>.' if now_mp else 'a korábbi ciklusok listája itt nem érhető el.') + '</div>') if latest["motion_stats"] else ""
    # The way from the career to a cycle's own page: a dropdown in the header, because the table's links sit a
    # screen lower and a reader on the career page asked for the cycle page first. Without scripts a select
    # cannot navigate, so there the same cycles are plain links. The parlament.hu and Wikidata links were taken
    # off this page by the owner (10 November 2026); the cycle pages still carry the datasheet link.
    with_page = [st for st in stints if st.get("href")]
    def years(c):
        a, _, z = CYCLE_SPAN.get(c, "").partition(" – ")
        return f"{a[:4]}–{z[:4]}" if a else ""
    # A <details>, not a <select>: the system's own menu ignores the page's type and colours, and a list of
    # links needs no script to work — so there is no <noscript> twin either.
    jump = (('<details class="jump"><summary>képviselői oldala</summary><div class="jump-menu">'
             + "".join(f'<a href="../{esc(st["href"])}"><span>{st["cycle"]}. ciklus</span><span class="yrs">{years(st["cycle"])}</span></a>' for st in with_page)
             + '</div></details>') if with_page else "")
    links = '<span class="jumprow">' + "".join(x for x in [jump,
        f'<a href="{esc(latest["biography_url"])}" target="_blank" rel="noopener">önéletrajz ↗</a>' if latest.get("biography_url") else ""] if x) + '</span>'
    fac_panel = f'''<section class="panel">{CORNERS}
    <h2><span data-kz-text>Frakciótagság</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Ciklus</th><th>Frakció</th><th>Időszak</th></tr></thead><tbody>{fac_hist or '<tr><td colspan="3">—</td></tr>'}</tbody></table></div>
  </section>'''
    mand_panel = f'''<section class="panel">{CORNERS}
    <h2><span data-kz-text>Mandátumok</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Ciklus</th><th>Választókerület / lista</th><th>Választás</th><th>Mandátum</th></tr></thead><tbody>{elections or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
  </section>'''
    motions_panel = f'''<section class="panel">{CORNERS}
    <h2><span data-kz-text>Benyújtott indítványok</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Ciklus</th><th class="num">önálló</th><th class="num">nem önálló</th></tr></thead><tbody>{motions or '<tr><td colspan="3">—</td></tr>'}</tbody></table></div>
    {motions_note}
  </section>'''
    # The order the owner set on 10 November 2026: who this is first (schooling beside pay, then the
    # declarations), then how they sat (factions beside mandates), the life path, and last the numbers —
    # the cycle table and the motions. A half with nothing in it is left out and its neighbour runs full width.
    def row(*hs):
        hs = [h for h in hs if h]
        return f'<section class="grid{"" if len(hs) == 2 else " one"}">{"".join(hs)}</section>\n' if hs else ""
    loaded = ", ".join(f"{st['cycle']}." for st in stints)
    # The record in four figures under the name, where the header's left half used to stand empty beside the
    # longer list on the right. They replace the list's two rows of the same numbers, so nothing is said twice.
    figs = (f'<dl class="figs"><div><dt>Ciklus</dt><dd>{len(stints)}</dd></div><div><dt>Leadott szavazat</dt><dd>{hu_num(total_cast)}</dd></div>'
            f'<div><dt>Részvétel</dt><dd>{100 * total_cast / total_roll:.0f}%</dd></div><div><dt>Frakciója ellen</dt><dd>{hu_num(total_against)}</dd></div></dl>') if total_roll else ""
    # Three different people have been called Tóth István in this House, and three pages called
    # "Tóth István — pályakép" are three pages nobody can tell apart in a search result. The name is not a
    # distinction the record can invent one for, but the cycles they sat in are a fact about each of them.
    cs = sorted({r["cycle"] for r in stints})
    span = f'{cs[0]}.' if len(cs) == 1 else f'{cs[0]}–{cs[-1]}.'
    # Two men called Dr. Szabó János sat in the 34th cycle, one for the EKgP and one for the MDF, and the
    # cycle alone does not tell their pages apart. The faction does, and it is the first thing anyone looking
    # for one of them would know.
    fac = next((r.get("faction") for r in stints if r.get("faction")), "")
    who = f'{name} ({fac})' if fac else name
    return page_head(f'{who} — pályakép, {span} ciklus · karzat', f'{name} az Országgyűlésben: ciklusonként a részvétele és a frakciójával való egyezése, a képviselői adatlap frakció- és mandátumtörténete.', 1) + \
        topbar(inp, [("személyek", "index.html"), (name, None)], 1) + f"""
<div class="who-top"><div class="who-left"><div class="hero-h withpic">{portrait_figure({"p_azon": azon, "photo_url": latest.get("photo_url"), "name": name})}<div><h1>{esc(name)}</h1><small class="label" data-kz-text>pályakép · {len(stints)} betöltött ciklus{" · ma is képviselő" if latest.get("current") else ""}</small>
<div class="hero-meta">{links}</div></div></div>{figs}</div>
{profile_html(latest, stints)}</div>
{row(schooling_html(latest), remuneration_html(inp, latest))}{declarations_html(latest)}
{row(fac_panel, mand_panel)}{life_path_html(inp, latest, stints)}
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Ciklusonként</span><span class="tag">{hu_num(total_roll)} névsorban · leadott {hu_num(total_cast)} · frakciójával {hu_num(total_with)} · ellene {hu_num(total_against)}</span></h2>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Ciklus</th><th scope="col">Frakció</th><th scope="col">Mandátum</th><th scope="col" class="num">Névsor</th><th scope="col" class="num">Leadott</th><th scope="col" class="num">Frakciójával</th><th scope="col" class="num">Ellene</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A betöltött ciklusok ({loaded}) számai; a ciklus oldalán minden szavazása külön. „Frakciójával”: a frakciója leadott szavazatainak többségével egyezően.</div>
</section>
{row(motions_panel)}{cite_html(inp, f'szemely/{azon}.html', f'{name} — pályakép', f'szemely-{azon}')}
""" + page_tail(inp, 1)


def build_spokesperson_page(inp: dict, azon: str, r: dict) -> str:
    """szemely/<azon>.html for a nationality spokesperson: the same address as a career page, a different content —
    there is no vote to count. Cycle by cycle: the committees the record dates to that cycle and the record's own
    speech count; then the whole committee history and the seat. What is missing is named: szoszolok.cgi is
    present-tense, so an earlier term is only here if the record's dated rows show it."""
    cycles = r.get("cycles") or []
    rows = []
    for st in cycles:
        coms = st["committees"]
        names = " · ".join(dict.fromkeys(f'{c["committee"]}{" / " + c["subcommittee"] if c.get("subcommittee") else ""}{" (" + c["role"] + ")" if c.get("role") else ""}' for c in coms))
        sp = st.get("speeches")
        rows.append(f'<tr><td class="mono">{st["cycle"]}. ciklus<span class="sub">{esc(CYCLE_SPAN.get(st["cycle"], ""))}</span></td>'
                    f'<td>{esc(cut(names, 140)) or "—"}<span class="sub">{hu_num(len(coms))} tagsági sor</span></td>'
                    f'<td class="num mono">{hu_num(sp) if sp is not None else "—"}</td></tr>')
    com_rows = "".join(f'<tr><td>{esc(c["committee"] or "")}{(" <span class=" + chr(34) + "sub" + chr(34) + ">" + esc(c["subcommittee"]) + "</span>") if c.get("subcommittee") else ""}</td>'
                       f'<td>{esc(c.get("role") or "")}</td><td class="ts mono">{esc(c.get("from") or "")}{" – " + esc(c["to"]) if c.get("to") else " –"}</td></tr>'
                       for st in cycles for c in st["committees"])
    seat = r.get("seat") or {}
    seat_txt = f'{seat["sector"]}. szektor, {seat["row"]}. sor, {seat["seat"]}. szék' if seat.get("sector") is not None else "—"
    n_sp = sum(st["speeches"] or 0 for st in cycles)
    links = " · ".join(x for x in [
        f'<a href="{esc(ext_url(r.get("parlament_url")))}" target="_blank" rel="noopener">parlament.hu adatlap ↗</a>' if ext_url(r.get("parlament_url")) else "",
        f'<a href="{esc(ext_url(r.get("website")))}" target="_blank" rel="noopener">honlap ↗</a>' if ext_url(r.get("website")) else "",
        ] if x)
    name = r["name"]
    return page_head(f'{name} — nemzetiségi szószóló · karzat',
                     f'{name}, a {r["nationality"]} nemzetiség szószólója az Országgyűlésben: ülőhely, bizottságok, felszólalások ciklusonként. A szószóló nem szavaz.', 1) + \
        topbar(inp, [("személyek", "index.html"), (name, None)], 1) + f"""
<div class="hero-h withpic">{portrait_figure({"p_azon": azon, "photo_url": r.get("photo_url"), "name": name})}<div><h1>{esc(name)}</h1><small class="label" data-kz-text>nemzetiségi szószóló · {esc(r["nationality"] or "")} · {hu_num(len(cycles))} ciklus</small>
<p class="hero-meta">{links}</p></div></div>
<div class="fresh">{CORNERS}<span class="hu">A nemzetiségi szószóló ül az ülésteremben, felszólalhat és bizottságban dolgozik, de nem szavaz: a név szerinti listák sosem tartalmazzák, így itt nincs részvételi vagy frakciófegyelem-szám.</span></div>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Ciklusonként</span><span class="tag">a saját adatlapja dátumozott sorai szerint · összesen {hu_num(n_sp)} felszólalás</span></h2>
  <div class="tablewrap" tabindex="0"><table><thead><tr><th scope="col">Ciklus</th><th scope="col">Bizottságok</th><th scope="col" class="num">Felszólalás</th></tr></thead><tbody>{"".join(rows) or '<tr><td colspan="3">—</td></tr>'}</tbody></table></div>
  <div class="hero-meta prose" style="margin-top:8px">A szószólók listája (<span class="mono">szoszolok.cgi</span>) jelen idejű: a mai szószólókat adja. A korábbi ciklusok innen csak akkor látszanak, ha a képviselői adatlap dátumozott sorai (bizottsági tagság, felszólalás-statisztika) mutatják őket — ezért lehet, hogy egy régebbi megbízatás hiányzik.</div>
</section>
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Bizottsági tagságok</span><span class="tag">{hu_num(sum(len(st["committees"]) for st in cycles))} sor</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th>Bizottság</th><th>Tisztség</th><th>Időszak</th></tr></thead><tbody>{com_rows or '<tr><td colspan="3">—</td></tr>'}</tbody></table></div>
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Ülőhely</span></h2>
    <div class="hero-meta">A jelenlegi ciklusban: {esc(seat_txt)} — a <a href="../index.html">nyitólap patkóján</a> gyűrűvel jelölve.</div>
    <div class="hero-meta prose" style="margin-top:8px">Nemzetiség: {esc(r["nationality"] or "—")}. A szószólót a nemzetiségi lista küldi, ha a lista nem szerez mandátumot.</div>
  </section>
</section>
{cite_html(inp, f'szemely/{azon}.html', f'{name} — nemzetiségi szószóló', f'szemely-{azon}')}
""" + page_tail(inp, 1)


def build_kormany_page(inp: dict, azon: str, r: dict) -> str:
    """szemely/<azon>.html for someone who sits in the House without a mandate — a minister who is not an MP. What
    exists of them here: the office the record of their speeches prints, their seat on the ministerial bench, and
    every speech of theirs in the current cycle. No vote, no faction, no participation: they hold no mandate."""
    texts = (inp["texts"] or {}).get("texts") or {}
    mine = sorted(((sid, t) for sid, t in texts.items() if t.get("azon") == azon), key=lambda kv: (kv[1].get("date") or "", kv[1].get("seq") or 0), reverse=True)
    cdir = cycle_dir(CURRENT_CYCLE)
    sp_rows = "".join(f'<tr><td class="ts mono"><a href="../{cdir}felszolalas/{esc(sid)}.html">{esc(t.get("date") or "")}</a></td>'
                      f'<td>{esc(cut(t.get("position") or "", 60))}</td><td>{esc(t.get("kind") or "")}</td>'
                      f'<td class="num mono">{hu_num(t.get("chars") or 0)}</td></tr>' for sid, t in mine)
    seat = r.get("seat") or {}
    seat_txt = f'miniszteri pad, {seat["seat"]}. szék' if seat.get("sector") == 0 else "—"
    offices = " · ".join(r.get("offices") or ([r["office"]] if r.get("office") else [])) or "—"
    links = " · ".join(x for x in [
        f'<a href="{esc(ext_url(r.get("parlament_url")))}" target="_blank" rel="noopener">parlament.hu adatlap ↗</a>' if ext_url(r.get("parlament_url")) else "",
        f'<a href="../{cdir}felszolalas/index.html">a ciklus felszólalásai ↗</a>'] if x)
    name = r["name"]
    # parlament.hu photographs the members it lists and answers 404 for everyone else, so the picture — when there is
    # one — is a Commons file, and it is credited here as its licence asks
    if r.get("photo_url"):
        lic = (f'<a href="{esc(ext_url(r["photo_licence_url"]))}" target="_blank" rel="noopener">{esc(r.get("photo_licence") or "licenc")}</a>'
               if r.get("photo_licence_url") else esc(r.get("photo_licence") or ""))
        wd = f' · <a href="https://www.wikidata.org/wiki/{esc(r["photo_qid"])}" target="_blank" rel="noopener">Wikidata {esc(r["photo_qid"])} ↗</a>' if r.get("photo_qid") else ""
        credit = (r.get("photo_credit") or "")
        if r.get("photo_licence") and lic and credit.endswith(r["photo_licence"]):
            credit = credit[:-len(r["photo_licence"])].rstrip(" ·")             # the licence follows as a link
        photo_note = f'{esc(credit)}{" · " + lic if lic else ""}{wd}'
    else:
        photo_note = "Nincs: a parlament.hu csak a képviselőket fényképezi, és szabad licencű képet sem találtunk hozzá."
    return page_head(f'{name} — kormánytag, nem képviselő · karzat',
                     f'{name} ({offices}) az Országgyűlésben: a miniszteri padban ül és felszólal, de nem képviselő — nem szavaz.', 1) + \
        topbar(inp, [("személyek", "index.html"), (name, None)], 1) + f"""
<div class="hero-h withpic">{portrait_figure({"p_azon": azon, "photo_url": r.get("photo_url"), "photo_credit": r.get("photo_credit"), "name": name})}<div><h1>{esc(name)}</h1><small class="label" data-kz-text>kormánytag, nem képviselő · {esc(cut(offices, 90))}</small>
<p class="hero-meta">{links}</p></div></div>
<div class="fresh">{CORNERS}<span class="hu">A kormány tagjának nem kell képviselőnek lennie. Aki nem az, az ülésteremben a miniszteri padban ül és felszólal, de nem szavaz: a név szerinti listák sosem tartalmazzák, mandátuma, frakciója, választókerülete nincs.</span></div>
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Tisztség és hely</span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><tbody>
      <tr><td>Tisztség</td><td>{esc(offices)}</td></tr>
      <tr><td>Ülőhely</td><td>{esc(seat_txt)} — a <a href="../index.html">nyitólap patkóján</a> halvány koronggal</td></tr>
      <tr><td>Felszólalás a {CURRENT_CYCLE}. ciklusban</td><td class="mono">{hu_num(r.get("speeches") or 0)}{" · legutóbb " + esc(hu_date(r["last_spoke"])) if r.get("last_spoke") else ""}</td></tr>
      <tr><td>Fénykép</td><td>{photo_note}</td></tr>
    </tbody></table></div>
    <div class="hero-meta prose" style="margin-top:8px">A tisztség onnan van, ahogy a jegyzőkönyv a felszólalásainál megnevezi (<span class="mono">beosztás</span>); az oldal nem tart nyilván kormánynévsort. Aki a ciklusban nem szólalt fel, az így nem is látszik — ezért lehet, hogy a miniszteri padban marad üres hely.</div>
  </section>
  <section class="panel deep">{CORNERS}
    <h2><span data-kz-text>Felszólalásai</span><span class="tag">{hu_num(len(mine))} tétel · jegyzőkönyvi szöveggel</span></h2>
    {transcript_note(inp)}
    <div class="tablewrap" tabindex="0"><table data-page-size="25"><thead><tr><th scope="col">Nap</th><th scope="col">Tisztség</th><th scope="col">Fajta</th><th scope="col" class="num">Karakter</th></tr></thead><tbody>{sp_rows or '<tr><td colspan="4">—</td></tr>'}</tbody></table></div>
  </section>
</section>
{cite_html(inp, f'szemely/{azon}.html', f'{name} — kormánytag, nem képviselő', f'szemely-{azon}')}
""" + page_tail(inp, 1)


def build_person_index(inp: dict, people: dict[str, list[dict]], szoszolok: dict | None = None, kormany: dict | None = None) -> str:
    facs = inp["facs_all"]
    trs = []
    for azon, stints in sorted(people.items(), key=lambda kv: name_key(kv[1][0]["name"])):
        stints = sorted(stints, key=lambda r: -r["cycle"])
        latest = stints[0]
        cycles_txt = " · ".join(str(st["cycle"]) for st in reversed(stints))
        roll = sum(st["in_roll"] for st in stints); cast = sum(st["cast"] for st in stints); ag = sum(st["against"] for st in stints)
        trs.append(f'<tr data-f="{esc(latest["faction"] or "")}" data-name="{esc(name_key(latest["name"]))}" data-n="{len(stints)}" data-against="{ag}"><td><a href="{esc(azon)}.html">{esc(latest["name"])}</a></td>'
                   f'<td><span class="pos"><i class="d" style="--c:{facs.get(latest["faction"] or "", "#8a8a8a")}"></i>{esc(latest["faction"] or "—")}</span></td>'
                   f'<td class="mono">{cycles_txt}</td><td class="num mono">{len(stints)}</td><td class="num mono">{cast} / {roll}</td><td class="num mono">{ag}</td></tr>')
    # the nationality spokespersons sit in the same rows, with a dash where a vote count would be: they cast none
    sz_rows = []
    for azon, r in sorted((szoszolok or {}).items(), key=lambda kv: name_key(kv[1]["name"])):
        cyc = [st["cycle"] for st in r.get("cycles") or []]
        sz_rows.append(f'<tr data-f="szószóló" data-name="{esc(name_key(r["name"]))}" data-n="{len(cyc)}" data-against="0"><td><a href="{esc(azon)}.html">{esc(r["name"])}</a></td>'
                       f'<td><span class="pos"><i class="d" style="--c:{SZOSZOLO_COLOUR};background:transparent;box-shadow:inset 0 0 0 2px {SZOSZOLO_COLOUR}"></i>{esc(r["nationality"] or "")} szószóló</span></td>'
                       f'<td class="mono">{" · ".join(str(c) for c in sorted(cyc))}</td><td class="num mono">{len(cyc)}</td><td class="num mono">—</td><td class="num mono">—</td></tr>')
    km_rows = []
    for azon, r in sorted((kormany or {}).items(), key=lambda kv: name_key(kv[1]["name"])):
        km_rows.append(f'<tr data-f="kormánytag" data-name="{esc(name_key(r["name"]))}" data-n="1" data-against="0"><td><a href="{esc(azon)}.html">{esc(r["name"])}</a></td>'
                       f'<td><span class="pos"><i class="d" style="--c:{KORMANY_COLOUR}"></i>{esc(cut(r.get("office") or "kormánytag", 40))}</span></td>'
                       f'<td class="mono">{CURRENT_CYCLE}</td><td class="num mono">1</td><td class="num mono">—</td><td class="num mono">—</td></tr>')
    trs = sorted(trs + sz_rows + km_rows, key=lambda t: name_key(re.search(r'data-name="([^"]*)"', t).group(1)))
    n_sz = len(szoszolok or {})
    n_km = len(kormany or {})
    return page_head("Személyek · karzat", "Mindenki, aki a betöltött ciklusok névsoraiban szerepel, és a nemzetiségi szószólók — egy pályakép-oldal személyenként, ciklusokon át.", 1) + \
        topbar(inp, [("személyek", None)], 1) + f"""
<div class="hero-h"><h1>Személyek</h1><small class="label" data-kz-text>{len(people)} képviselő a betöltött ciklusok névsoraiból{f" · {n_sz} nemzetiségi szószóló" if n_sz else ""}{f" · {n_km} mandátum nélküli kormánytag" if n_km else ""} · egy oldal személyenként, ciklusokon át</small></div>
<section class="panel deep">{CORNERS}
  <h2><span data-kz-text>Pályaképek</span><span class="tag">a fejlécre kattintva rendezhető</span></h2>
  <div class="filters"><input type="search" data-filter-table="roll" placeholder="név" aria-label="Szűrés névre" style="min-width:160px"><span class="n" id="rn" aria-live="polite"></span></div>
  <div class="tablewrap" tabindex="0"><table id="roll" data-page-size="25" data-counter="rn"><thead><tr><th scope="col" class="sortable" data-key="name">Név</th><th scope="col" class="sortable" data-key="f">Utolsó frakció</th><th scope="col">Ciklusok</th><th scope="col" class="sortable num" data-key="n">Ciklus</th><th scope="col" class="num">Leadott / névsorban</th><th scope="col" class="sortable num" data-key="against">Frakció ellen</th></tr></thead><tbody>{"".join(trs)}</tbody></table></div>
</section>
""" + page_tail(inp, 1)


# -- the landing page -----------------------------------------------------------------------------
# The site root: the view from the gallery — the chamber as it sits today, the ten cycles since 1990 as the way in,
# the last sitting day, the doors (my MP, search, the words, the channels, the data, the method). Every number on it
# is computed from the same derived inputs as the cycle pages; nothing here is typed.

CYCLE_START = {c: span.split(" – ")[0] for c, span in CYCLE_SPAN.items()}    # the constituent sitting = every mandate's first day


def composition_on(mps: dict, day: str, facs: list[dict]) -> list[tuple[str, int, str]]:
    """[(faction, mandates, colour)] in force on `day` from the records' dated mandate and faction rows — a mandate in
    force without a faction row that day counts as független. Ordered as the cycle's faction config orders the
    chamber (opposition left, government right); factions the config does not know come last, grey."""
    order = {f["id"]: f["sort_order"] for f in facs}
    colour = {f["id"]: f["colour"] for f in facs}
    n: Counter = Counter()
    for m in mps.values():
        mf, mt = m.get("mandate_from"), m.get("mandate_to")
        if not mf or mf > day or (mt and mt < day):
            continue
        fac = next((fr["faction"] for fr in m.get("factions") or [] if fr.get("from") and fr["from"] <= day and (not fr.get("to") or fr["to"] >= day)), None)
        n[fac or "független"] += 1
    return [(f, k, colour.get(f, "#8a8a8a")) for f, k in sorted(n.items(), key=lambda kv: (order.get(kv[0], 999), -kv[1], kv[0]))]


def landing_inputs() -> dict:
    """The current cycle in full (plan, votes, roster) and, for every cycle, the roster and the faction config."""
    cur = load_inputs(CURRENT_CYCLE)
    rows = []
    for c in available_cycles():
        sfx = "" if c == CURRENT_CYCLE else f"_ckl{c}"
        mp_path = DERIVED / f"mps{sfx}.json"
        mps = cur["mps"] if c == CURRENT_CYCLE else (load_json(mp_path)["mps"] if mp_path.exists() else {})
        rows.append({"cycle": c, "mps": mps, "facs": factions(c)})
    return {"cur": cur, "rows": rows, "totals": site_totals()}


SZOSZOLO_COLOUR = "#b9a06a"      # the spokespersons' own tone: a faction colour would say they belong to one
KORMANY_COLOUR = "#9aa7b8"       # the ministerial bench's non-MP members: a steel tone, again not a faction's


def kormany_seats(cur: dict) -> dict[tuple[int, int, int], dict]:
    """(sector, row, seat) → the government member sitting there who holds no mandate, from kormany.json."""
    out = {}
    for r in ((cur.get("kormany") or {}).get("people") or {}).values():
        s = r.get("seat") or {}
        if s.get("sector") is not None:
            out[(s["sector"], s["row"], s["seat"])] = r
    return out


def szoszolo_seats(cur: dict) -> dict[tuple[int, int, int], dict]:
    """(sector, row, seat) → the nationality spokesperson sitting there, from szoszolok.json."""
    out = {}
    for azon, r in ((cur.get("szoszolok") or {}).get("people") or {}).items():
        s = r.get("seat") or {}
        if s.get("sector") is not None:
            out[(s["sector"], s["row"], s["seat"])] = r
    return out


def chamber_today_svg(cur: dict) -> tuple[str, list[tuple[str, int, str]]]:
    """The chamber as the records place today's House: parlament.hu's seat outlines as the floor, each MP's seat
    filled with their faction colour, each nationality spokesperson's seat drawn as a ring — they sit and speak but
    cast no vote — and the seats nobody holds left as outlines. Returns (svg, [(faction, seated, colour)])."""
    plan = cur["plan"]
    if not plan or not plan.get("seat_outlines"):
        return "", []
    geo = plan["geometry"]
    colour = {f["id"]: f["colour"] for f in cur["facs"]}
    order = {f["id"]: f["sort_order"] for f in cur["facs"]}
    k = geo.get("node_radius", 5.2) / 5.2
    occupied = {(c["sector"], c["row"], c["seat"]) for c in plan["coords"].values()}
    sz_by_seat = szoszolo_seats(cur)
    km_by_seat = kormany_seats(cur)
    def place(o):
        return "miniszteri pad" if o["sector"] == geo.get("front_bench_sector") else f'{o["sector"]}. szektor, {o["row"]}. sor'
    def outline_title(o):
        key = (o["sector"], o["row"], o["seat"])
        if key in occupied:
            return ""
        r = sz_by_seat.get(key)
        if r:
            return f'<title>{esc(r["name"] or "")} — {esc(r["nationality"] or "")} nemzetiségi szószóló · {esc(place(o))}, {o["seat"]}. szék</title>'
        g = km_by_seat.get(key)
        if g:
            return f'<title>{esc(g["name"] or "")} — {esc(g.get("office") or "kormánytag")}, nem képviselő · {esc(place(o))}, {o["seat"]}. szék</title>'
        return f'<title>üres hely · {esc(place(o))}, {o["seat"]}. szék</title>'
    parts = [f'<polygon points="{o["points"]}" class="seatshape{" occ" if (o["sector"], o["row"], o["seat"]) in occupied or (o["sector"], o["row"], o["seat"]) in sz_by_seat or (o["sector"], o["row"], o["seat"]) in km_by_seat else ""}">'
             + outline_title(o) + "</polygon>" for o in plan["seat_outlines"]]
    by_seat = {(o["sector"], o["row"], o["seat"]): o for o in plan["seat_outlines"]}
    seated: Counter = Counter()
    hit_r = geo.get("seat_pitch", 5.2 * k * 2) * 0.55            # the whole seat cell answers to the pointer, as on a vote page
    fb = [o for o in plan["seat_outlines"] if o["sector"] == geo.get("front_bench_sector")]
    aisle = max(26.0, (max(o["x"] for o in fb) - min(o["x"] for o in fb)) * 0.62) if fb else 44.0
    for azon, xy in sorted(plan["coords"].items(), key=lambda kv: (kv[1]["sector"], kv[1]["row"], kv[1]["seat"])):
        mp = cur["mps"].get(azon) or {}
        fac = mp.get("faction") or "független"
        seated[fac] += 1
        place = "miniszteri pad" if xy.get("front_bench") else f'{xy["sector"]}. szektor, {xy["row"]}. sor'
        # A link, not a `role="button"` with a script behind it. Every one of the 199 seats was announced to a
        # screen reader as a button and not one of them could be reached by a keyboard — no href, no tabindex —
        # so the front page's centrepiece led nowhere without a mouse, and nowhere at all without JavaScript.
        # Each seat now goes to that person's career page, which exists for all 199 and does not move at the
        # next election the way their per-cycle page does. The inspector still opens on click; it just is no
        # longer the only way through.
        parts.append(f'<a class="seat" href="szemely/{esc(azon)}.html" data-az="{esc(azon)}" data-f="{esc(fac)}" '
                     f'aria-label="{esc(mp.get("name") or azon)} ({esc(fac)}) — pályakép">'
                     f'<title>{esc(mp.get("name") or azon)} ({esc(fac)}) · {esc(place)}, {xy["seat"]}. szék</title>'
                     f'<circle cx="{xy["x"]}" cy="{xy["y"]}" r="{5.2 * k:.2f}" fill="{colour.get(fac, "#8a8a8a")}" class="today"/>'
                     f'<circle cx="{xy["x"]}" cy="{xy["y"]}" r="{hit_r:.2f}" class="hit"/></a>')
    n_sz = 0
    for key, r in sorted(sz_by_seat.items()):
        o = by_seat.get(key)
        if not o:
            continue
        n_sz += 1
        parts.append(f'<a class="seat sz" href="szemely/{esc(r["p_azon"])}.html" data-az="{esc(r["p_azon"])}" data-f="szószóló" aria-label="{esc(r["name"] or "")} ({esc(r["nationality"] or "")} nemzetiségi szószóló)">'
                     f'<title>{esc(r["name"] or "")} — {esc(r["nationality"] or "")} nemzetiségi szószóló · {key[0]}. szektor, {key[1]}. sor, {key[2]}. szék</title>'
                     f'<circle cx="{o["x"]}" cy="{o["y"]}" r="{4.6 * k:.2f}" fill="none" stroke="{SZOSZOLO_COLOUR}" stroke-width="{1.6 * k:.2f}" class="today"/>'
                     f'<circle cx="{o["x"]}" cy="{o["y"]}" r="{hit_r:.2f}" class="hit"/></a>')
    n_km = 0
    for key, r in sorted(km_by_seat.items()):
        o = by_seat.get(key)
        if not o:
            continue
        n_km += 1
        parts.append(f'<a class="seat km" href="szemely/{esc(r["p_azon"])}.html" data-az="{esc(r["p_azon"])}" data-f="kormánytag" aria-label="{esc(r["name"] or "")} ({esc(r.get("office") or "kormánytag")}, nem képviselő)">'
                     f'<title>{esc(r["name"] or "")} — {esc(r.get("office") or "kormánytag")}, nem képviselő · miniszteri pad, {key[2]}. szék</title>'
                     f'<circle cx="{o["x"]}" cy="{o["y"]}" r="{5.2 * k:.2f}" fill="{KORMANY_COLOUR}" fill-opacity="0.5" stroke="{KORMANY_COLOUR}" stroke-width="{1.2 * k:.2f}" class="today"/>'
                     f'<circle cx="{o["x"]}" cy="{o["y"]}" r="{hit_r:.2f}" class="hit"/></a>')
    W = max(abs(geo["x_min"]), abs(geo["x_max"])) + 22
    R = -geo["y_min"] + 10
    labels = "".join(f'<text x="{ax}" y="{ay}" class="seclabel" text-anchor="middle" dominant-baseline="middle">{sec}</text>'
                     for sec, (ax, ay) in geo["sector_label_anchors"].items() if int(sec) != geo.get("front_bench_sector"))
    fx, fy = geo["sector_label_anchors"].get(str(geo.get("front_bench_sector")), (0, -40))
    legend = [(f, n, colour.get(f, "#8a8a8a")) for f, n in sorted(seated.items(), key=lambda kv: (order.get(kv[0], 999), kv[0]))]
    if n_sz:
        legend.append(("szószóló", n_sz, SZOSZOLO_COLOUR))
    if n_km:
        legend.append(("kormánytag", n_km, KORMANY_COLOUR))
    svg = (f'<svg viewBox="{-W:.0f} -{R + 8:.0f} {2 * W:.0f} {R + 26:.0f}" role="group" aria-label="Az ülésterem ma: {len(plan["coords"])} képviselő, {n_sz} nemzetiségi szószóló és {n_km} mandátum nélküli kormánytag a helyén; {len(plan["seat_outlines"])} hely az Országház alaprajzán. Egy hely: a neve és a mérlege; kattintásra rögzül, nyilakkal is járható">'
           + f'<text x="{fx}" y="{fy}" class="seclabel s" text-anchor="middle">miniszteri pad</text>' + podium_svg(presidium(cur["mps"]), cur["facs"], k, aisle)
           + '<text x="0" y="9" class="seclabel s" text-anchor="middle">elnöki emelvény</text>' + labels + "".join(parts) + "</svg>")
    return svg, legend


def cycle_strip_html(rows: list[dict], totals: dict) -> str:
    """The ten cycles, newest first: the composition at the constituent sitting as a stacked bar, the span, the numbers."""
    out = []
    for r in rows:
        c = r["cycle"]
        pc = totals["per_cycle"].get(c) or {}
        start = CYCLE_START.get(c)
        comp = composition_on(r["mps"], start, r["facs"]) if start else []
        total = sum(n for _, n, _ in comp)
        segs = "".join(f'<i style="width:{100 * n / total:.2f}%;background:{col}" title="{esc(f)} {n}"></i>' for f, n, col in comp) if total else ""
        legend = " · ".join(f'<span><i style="background:{col}"></i>{esc(f)} <b>{n}</b></span>' for f, n, col in comp)
        span = CYCLE_SPAN.get(c, "")
        nums = [f'{hu_num(pc.get("votes", 0))} szavazás']
        if pc.get("roll_calls"):
            nums.append(f'{hu_num(pc["roll_calls"])} név szerinti')
        if pc.get("sitting_days"):
            nums.append(f'{hu_num(pc["sitting_days"])} ülésnap')
        nums.append(f'{hu_num(pc.get("people", 0))} képviselő')
        cur = c == CURRENT_CYCLE
        out.append(f'''<a class="cyc{" now" if cur else ""}" href="{cycle_dir(c)}index.html" aria-label="{c}. ciklus, {esc(span)}">
  <span class="num mono">{c}.</span>
  <span class="body"><span class="top"><span class="span mono">{esc(span)}{" · folyamatban" if cur else ""}</span><span class="stat mono">{" · ".join(nums)}</span></span>
    <span class="compbar" role="img" aria-label="{esc(", ".join(f"{f} {n}" for f, n, _ in comp))} — mandátumok az alakuló ülés napján">{segs}</span>
    <span class="leg mono">{legend}{(" · <b>" + hu_num(total) + "</b> mandátum") if total else ""}</span></span></a>''')
    return "".join(out)


def latest_votes_html(cur: dict, n_max: int = 8) -> tuple[str, str, int]:
    """The current cycle's last sitting day with votes: (rows html, date, count)."""
    votes = cur["idx"]["votes"]
    if not votes:
        return "", "", 0
    last = max(v["on_date"] for v in votes)
    day = [v for v in votes if v["on_date"] == last]
    rows = []
    for v in sorted(day, key=lambda v: v["ts"], reverse=True)[:n_max]:
        mo = v["motions"][0] if v.get("motions") else None
        subj = (f'{esc(mo.get("iromany") or "")} {esc(cut(mo.get("title") or "", 80))}'.strip() if mo
                else ("<em>Jelenlét megállapítás</em>" if v["kind"] == "jelenlet" else esc(cut(v.get("remark") or "—", 80))))
        rows.append(f'<tr><td class="ts mono"><a href="{cycle_dir(CURRENT_CYCLE)}szavazas/{esc(v["slug"])}.html">{esc(v["time"])}</a></td><td>{subj}</td><td>{result_badge(v)}</td></tr>')
    return "".join(rows), last, len(day)


def hall_data(cur: dict) -> dict[str, list]:
    """What the landing chamber's card shows for each seated member, from the same alignment the MP pages print:
    name, faction, mandate, seat, cast / in roll call, with / against the faction's plurality, substantive speeches."""
    per_mp = cur["alignment"]["per_mp"]
    speeches = speeches_by_mp(cur)
    out = {}
    for azon in (cur["plan"] or {}).get("coords", {}):
        mp = cur["mps"].get(azon)
        if not mp:
            continue
        rec = per_mp.get(azon) or {"cast": 0, "in_roll": 0, "with": 0, "against": 0}
        office = next((HOUSE_OFFICES[o["office"]] for o in mp.get("offices") or [] if o.get("office") in HOUSE_OFFICES and not o.get("to")), "")
        out[azon] = [mp["name"], mp.get("faction") or "független", mandate_text(mp), seat_text(mp),
                     rec["cast"], rec["in_roll"], rec["with"], rec["against"],
                     sum(1 for r in speeches.get(azon, []) if not r["technical"]), 0, "", "",
                     ("az Országgyűlés " + office + "e") if office else ""]
    # the ministerial bench's non-MP members: a minister need not hold a mandate; the card names the office and says
    # plainly that no vote of theirs exists. d[9] carries the office instead of a committee count.
    for azon, r in ((cur.get("kormany") or {}).get("people") or {}).items():
        s = r.get("seat") or {}
        out[azon] = [r["name"], "kormánytag", r.get("office") or "kormánytag",
                     (f'miniszteri pad, {s["seat"]}. szék' if s.get("sector") == 0 else ""),
                     0, 0, 0, 0, r.get("speeches") or 0, 0,
                     portrait_src({**r, "p_azon": azon}), r.get("photo_credit") or ""]   # parlament.hu has no photo of them
    # the spokespersons: no roll call ever names them, so the card says what they do instead — nationality,
    # committees, the record's speech count. The 0s in the vote slots are what the card reads as "no vote".
    for azon, r in ((cur.get("szoszolok") or {}).get("people") or {}).items():
        s = r.get("seat") or {}
        out[azon] = [r["name"], "szószóló", f'{r["nationality"]} nemzetiségi lista' if r.get("nationality") else "nemzetiségi lista",
                     (f'{s["sector"]}. szektor, {s["row"]}. sor, {s["seat"]}. szék' if s.get("sector") is not None else ""),
                     0, 0, 0, 0, r.get("speeches") or sum(1 for x in speeches.get(azon, []) if not x["technical"]),
                     len(r.get("committees") or []), portrait_src({**r, "p_azon": azon}), r.get("photo_credit") or ""]
    return out


def build_404() -> str:
    """404.html — the page a wrong address lands on. Static hosts serve it for anything missing, so it must stand on
    its own: no cycle context, no numbers that could go stale, just the way back."""
    cur = load_inputs(CURRENT_CYCLE)
    cur["base_depth"] = 0
    tot = site_totals()
    # CloudFront serves this document at WHATEVER path missed — /ckl43/anything/ included — so relative asset
    # paths resolve wrong everywhere except the root, and the page rendered unstyled exactly where a lost
    # reader met it. Every asset and link on this one page must be root-absolute.
    head = page_head("Nincs ilyen oldal · karzat", "A keresett oldal nincs meg — vissza a karzat nyitólapjára.", 0)
    head = head.replace('href="assets/', 'href="/assets/').replace('src="assets/', 'src="/assets/')
    foot = terminal_html(cur, [f"{len(tot['cycles'])} ciklus · {hu_date(tot['from'])} – {hu_date(tot['to'])} · {hu_num(tot['votes'])} szavazás",
                               "404 — a cím nem található"])
    # the footer's fact line links wherever the day's fact points; on this page every link must survive
    # being served at any depth, so anything still relative gets the root prefix
    foot = re.sub(r'(href|src)="(?!https?://|/|#|mailto:)', r'\1="/', foot)
    return head + f"""
<header class="kz-topbar"><div class="l"><a class="brand" href="/index.html"><i></i>karzat</a></div>
<div class="r"><span class="kv"><span class="hide-xs">404</span></span></div></header>
<main class="kz-main"><div class="wrap">
<div class="hero-h"><h1>Nincs ilyen oldal</h1><small class="label" data-kz-text>404</small></div>
<p class="lede">Ez a cím nem vezet sehová. Lehet, hogy elgépelés, lehet, hogy egy régi hivatkozás — a karzat oldalai
a ciklusok könyvtáraiban élnek (<span class="mono">/ckl43/…</span>), és minden szavazásnak, képviselőnek és
felszólalásnak saját, állandó címe van.</p>
<section class="doors">
  <a class="panel door" href="/index.html">{CORNERS}<h2><span data-kz-text>Nyitólap</span></h2><p>Az ülésterem ma, a {len(tot["cycles"])} ciklus {hu_date(tot["from"])[:4]} óta, a legutóbbi ülésnap.</p><span class="go mono">/ →</span></a>
  <a class="panel door" href="/kereses/index.html">{CORNERS}<h2><span data-kz-text>Keresés</span></h2><p>Képviselők, pályaképek és irományok minden ciklusból.</p><span class="go mono">kereses/ →</span></a>
  <a class="panel door" href="/lefedettseg/index.html">{CORNERS}<h2><span data-kz-text>Lefedettség</span></h2><p>Meddig ér a jegyzőkönyv, és hol nem ér el.</p><span class="go mono">lefedettseg/ →</span></a>
  <a class="panel door" href="/modszer/index.html">{CORNERS}<h2><span data-kz-text>Módszer</span></h2><p>Mit honnan vesz az oldal, és mit nem állít.</p><span class="go mono">modszer/ →</span></a>
</section>
</div></main>
{foot}<script src="/assets/karzat.js"></script>
</body>
</html>
"""


# -- mi jön: what is still ahead of the House ------------------------------------------------------
#
# The House publishes no machine-readable agenda the build can read, so this page never says what will be voted
# on which day. What it can say from the record: which bills were submitted and have had no closing vote, how far
# each got (the speech lists name the stage it was debated at, which the register's own status often trails by
# weeks), and what each recent sitting day was spent on. Where a day's data has not arrived it says so.

UPCOMING_DONE = {"kihirdetve", "visszavonva", "elutasítva", "elfogadva", "Országgyűlés nem tárgyalja",
                 "Országgyűlés elnökének aláírására vár", "kihirdetés előtt"}
UPCOMING_STATUS = {"tárgysorozatban": "tárgyalják", "tárgysorozatba vételre vár": "bizottság dönt, tárgyalják-e",
                   "Törvényalkotási Bizottság eljárására vár": "Törvényalkotási Bizottságnál",
                   "részletesvita-szakaszban": "részletes vita", "összevont vitára vár": "összevont vitára vár"}
HU_MON_SHORT = ["jan.", "febr.", "márc.", "ápr.", "máj.", "jún.", "júl.", "aug.", "szept.", "okt.", "nov.", "dec."]
WEEKDAY_ADJ = {"hétfő": "hétfői", "kedd": "keddi", "szerda": "szerdai", "csütörtök": "csütörtöki", "péntek": "pénteki",
               "szombat": "szombati", "vasárnap": "vasárnapi"}
WEEKDAY_HU = ["hétfő", "kedd", "szerda", "csütörtök", "péntek", "szombat", "vasárnap"]
_BILL_PREFIX = re.compile(r"^[THB]/\d+$")


def hu_short(iso: str) -> str:
    """'2026-11-04' → 'nov. 4.'"""
    _, m, d = iso.split("-")
    return f"{HU_MON_SHORT[int(m) - 1]} {int(d)}."


def speech_stage(event: str, irom: str) -> str:
    """The stage a speech list prints before the iromány number: 'Általános vita lefolytatása T/930 A vagyonadóról'
    → 'általános vita'. Only the stage noun is kept; 'megkezdése / folytatása / lezárása' is one debate."""
    head = (event or "").split(irom.split(" · ")[0])[0].strip()
    low = head.casefold()
    if low.startswith("általános vita"):
        return "általános vita"
    if low.startswith("bizottsági jelentések") or "összegző" in low or low.startswith("részletes vita"):
        return "részletes vita"
    if low.startswith("összevont vita"):
        return "összevont vita"
    return head[:1].lower() + head[1:] if head else ""


def today_of(inp: dict) -> str:
    """The build's own date, in Budapest: the day the data was derived. Not the wall clock, so a rebuild of the
    same data says the same thing."""
    return datetime.fromisoformat(inp["idx"]["derived_at"]).astimezone(BUDAPEST).date().isoformat()


def upcoming_bills(inp: dict) -> list[dict]:
    """Bills of the current cycle with no closing vote yet, newest first, each with how far it got."""
    recs = inp.get("bill_recs") or {}
    start = inp["fl"]["window"]["from"]
    voted: set[int] = set()
    for v in inp["idx"]["votes"]:
        for mo in v.get("motions") or []:
            if (mo.get("outcome") or "").casefold().startswith("önálló indítvány"):
                n, _ = an.bill_key(mo.get("iromany"))
                if n is not None:
                    voted.add(n)
    stage: dict[int, tuple[str, str]] = {}                   # the last debate the speech lists put it in
    for r in ((inp.get("speeches") or {}).get("speeches") or []):
        if r.get("technical") or not r.get("iromany"):
            continue
        for code in r["iromany"].split(" · "):
            n, p = an.bill_key(code)
            if n is not None and p == "T":
                st = speech_stage(r.get("event") or "", r["iromany"])
                if st:
                    stage[n] = (r["date"], st)
    out = []
    for rec in recs.values():
        num = (rec.get("szam_parsed") or {}).get("number")
        if rec.get("main_type") != "törvényjavaslat" or not isinstance(num, int):
            continue
        # the record API answers an iromány number for any cycle, so a number reused from an earlier cycle
        # comes back with that cycle's bill: submitted before this one began, it is not this House's business
        if (rec.get("submitted_on") or "") < start or rec.get("status") in UPCOMING_DONE or num in voted:
            continue
        kind = {"kormany": "kormany", "kepviselo": "kepviselo"}.get(rec.get("submitter_kind"), "mas")
        where = (f'{stage[num][1]}: {hu_short(stage[num][0])}' if num in stage
                 else UPCOMING_STATUS.get(rec.get("status"), rec.get("status") or "—"))
        out.append({"num": num, "szam": rec["szam"], "title": rec.get("title") or "", "subs": rec.get("submitters") or [],
                    "kind": kind, "on": rec.get("submitted_on") or "", "where": where, "debated": num in stage})
    out.sort(key=lambda b: (b["on"], b["num"]), reverse=True)
    return out


def _bill_link(rec_title: str, code: str, rel: str, limit: int = 60) -> str:
    n, _ = an.bill_key(code)
    t = rec_title if len(rec_title) <= limit else rec_title[:limit].rsplit(" ", 1)[0] + "…"
    return f'<a href="{rel}iromany/{n}.html" title="{esc(rec_title)}">{esc(code)}</a> {esc(t)}'


def day_summaries(inp: dict, rel: str, n_days: int = 5) -> str:
    """The last few sitting days, newest first, each said in a sentence or two from the speech lists and votes.
    `rel` reaches the cycle directory from the page."""
    today = today_of(inp)
    days = [d for d in inp["idx"]["sitting_days"] if d.get("date")]
    sp_rows = [r for r in ((inp.get("speeches") or {}).get("speeches") or []) if not r.get("technical")]
    by_day: dict[str, list[dict]] = {}
    for r in sp_rows:
        by_day.setdefault(r["date"], []).append(r)
    votes_by_day: Counter = Counter(v["on_date"] for v in inp["idx"]["votes"])
    newest_vote = max(votes_by_day, default="")
    newest_speech = max(by_day, default="")
    by_num = inp.get("bill_recs_by_num") or {}

    def kinds(rows: list[dict]) -> dict[str, int]:
        ev = lambda r: (r.get("event") or "")
        return {"elo": sum(1 for r in rows if ev(r).startswith("Napirend előtti")),
                "interp": len({r["iromany"] for r in rows if ev(r).startswith("Interpelláció") and r.get("iromany")}),
                "kerdes": len({r["iromany"] for r in rows if "kérdés" in ev(r).casefold() and r.get("iromany")
                               and not ev(r).startswith("Interpelláció")})}

    def pattern(weekday: str) -> str:
        same = [d["date"] for d in days if d.get("weekday") == weekday and d["date"] in by_day]
        if len(same) < 3:
            return ""
        k = [kinds(by_day[d]) for d in same]
        voted = [d for d in same if d <= newest_vote]
        parts = [(sum(1 for x in k if x["elo"]), "napirend előtti felszólalás"), (sum(1 for x in k if x["kerdes"]), "kérdés"),
                 (sum(1 for x in k if x["interp"]), "interpelláció")]
        if voted:
            parts.append((sum(1 for d in voted if votes_by_day[d]), "szavazás"))
        txt = ", ".join(f"{label} {hu_num(n)}" for n, label in parts if n)
        return f'Az eddigi {hu_num(len(same))} {WEEKDAY_ADJ.get(weekday, weekday)} ülésnapból ennyin volt: {txt}.'

    def debates(rows: list[dict]) -> str:
        groups: dict[str, list[str]] = {}
        seen: set[str] = set()
        for r in rows:
            irom = r.get("iromany") or ""
            codes = [c for c in irom.split(" · ") if _BILL_PREFIX.match(c)]
            if not codes or irom in seen:
                continue
            seen.add(irom)
            st = speech_stage(r.get("event") or "", irom) or "vita"
            for c in codes:
                n, _ = an.bill_key(c)
                title = (by_num.get(n) or {}).get("title") or ""
                groups.setdefault(st, []).append(_bill_link(title, c, rel, 38) if title else esc(c))
        out = []
        for st, items in groups.items():
            more = f' és még {hu_num(len(items) - 3)}' if len(items) > 3 else ""
            out.append(f'{esc(st[:1].upper() + st[1:])}: {"; ".join(items[:3])}{more}.')
        return " ".join(out)

    rows_html = []
    for d in sorted(days, key=lambda x: x["date"], reverse=True)[:n_days]:
        day, wd = d["date"], d.get("weekday") or WEEKDAY_HU[_date.fromisoformat(d["date"]).weekday()]
        label = (("ma · " if day == today else "") + f'{esc(wd)}<br>{esc(hu_short(day))}')
        bits = []
        if day > today or (day == today and day not in by_day):
            bits.append("Bejelentett ülésnap." if day > today else "Ma ülésnap van.")
            p = pattern(wd)
            if p:
                bits.append(p)
        else:
            if day <= newest_vote:
                bits.append(f'<b>{hu_num(votes_by_day[day])} szavazás</b>.' if votes_by_day[day] else "Szavazás nem volt.")
            rows = by_day.get(day) or []
            if rows:
                k = kinds(rows)
                said = [f"{hu_num(k['elo'])} napirend előtti felszólalás" if k["elo"] else "",
                        f"{hu_num(k['interp'])} interpelláció" if k["interp"] else "",
                        f"{hu_num(k['kerdes'])} kérdés" if k["kerdes"] else ""]
                said = [s for s in said if s]
                if said:
                    bits.append(", ".join(said) + ".")
                db = debates(rows)
                if db:
                    bits.append(db)
            missing = [w for w, gone in (("a felszólalások", day > newest_speech), ("a szavazások", day > newest_vote)) if gone]
            if missing:
                bits.append(f'<span class="sub">{" és ".join(missing).capitalize()} még nincsenek az adatban.</span>')
        rows_html.append(f'<dt>{label}</dt><dd>{" ".join(bits)}</dd>')
    return f'<dl class="verdict days">{"".join(rows_html)}</dl>'


def last_week(inp: dict, rel: str) -> dict:
    """The calendar week before the build's own: its votes, the closest one, the bills it passed, and who voted
    differently from their own faction's majority."""
    t = _date.fromisoformat(today_of(inp))
    mon = t.fromordinal(t.toordinal() - t.weekday() - 7)
    sun = mon.fromordinal(mon.toordinal() + 6)
    lo, hi = mon.isoformat(), sun.isoformat()
    votes = [v for v in inp["idx"]["votes"] if lo <= v["on_date"] <= hi]
    newest_vote = max((v["on_date"] for v in inp["idx"]["votes"]), default="")
    missing = [d["date"] for d in inp["idx"]["sitting_days"] if lo <= (d.get("date") or "") <= hi and d["date"] > newest_vote]
    close = None
    for v in votes:
        m = v.get("majority") or {}
        if v.get("kind") == "dontes" and m.get("margin") is not None and v.get("passed") is not None:
            if close is None or abs(m["margin"]) < abs(close["majority"]["margin"]):
                close = v
    passed = []
    for v in votes:
        for mo in v.get("motions") or []:
            if ((mo.get("outcome") or "").casefold().startswith("önálló indítvány") and v.get("passed") and mo.get("iromany")
                    and (((inp.get("bill_recs_by_num") or {}).get(an.bill_key(mo["iromany"])[0]) or {}).get("main_type") == "törvényjavaslat")):
                if not any(p["iromany"] == mo["iromany"] for p in passed):
                    passed.append(mo)
    st = inp["store"]
    code = st["codes"]
    members = st["members"]
    dissent: Counter = Counter()
    for v in votes:
        maj = {}
        for ft in v.get("faction_tallies") or []:
            best = max(("igen", "nem", "tartozkodott"), key=lambda k: ft.get(k) or 0)
            if (ft.get(best) or 0) > 0:
                maj[ft["faction"]] = best
        for azon, _, c in (st["positions"].get(v["ts"]) or []):
            pos = code.get(c)
            f = (members.get(azon) or {}).get("faction")
            if pos in ("igen", "nem", "tartozkodott") and f in maj and pos != maj[f]:
                dissent[azon] += 1
    return {"from": lo, "to": hi, "votes": votes, "missing": missing, "close": close, "passed": passed,
            "dissent": [(members[a]["name"], members[a].get("faction") or "", n) for a, n in dissent.most_common()]}


def build_upcoming_page(inp: dict) -> str:
    """mijon/index.html — what is still ahead: the bills awaiting a closing vote, the recent sitting days in a
    sentence each, and the week before. One address for every cycle: it always speaks of the current one."""
    cdir = cycle_dir(CURRENT_CYCLE)
    rel = "../" + cdir                                     # from mijon/ into the cycle's tree
    bills = upcoming_bills(inp)
    n_k = sum(1 for b in bills if b["kind"] == "kormany")
    n_m = sum(1 for b in bills if b["kind"] == "kepviselo")
    n_o = len(bills) - n_k - n_m
    budget = next((b for b in bills if b["kind"] == "kormany" and "központi költségvetés" in b["title"]), None)
    lede = (f'{hu_num(len(bills))} törvényjavaslat vár szavazásra: benyújtották, de zárószavazás még nem volt róla. '
            f'{hu_num(n_k)} a kormányé' + (f', köztük a költségvetés: <a href="{rel}iromany/{budget["num"]}.html">{esc(budget["szam"])}</a> {esc(budget["title"])}' if budget else "") + '.')
    rows = []
    for b in bills:
        t = b["title"]
        title = esc(t[:110]) + (f'<span class="more" title="{esc(t)}">…</span>' if len(t) > 110 else "")
        subs = b["subs"][0] + (f' és {hu_num(len(b["subs"]) - 1)} társa' if len(b["subs"]) > 1 else "") if b["subs"] else "—"
        rows.append(f'<tr data-p="{b["kind"]}" data-num="{b["num"]}" data-d="{b["on"].replace("-", "")}">'
                    f'<td class="mono"><a href="{rel}iromany/{b["num"]}.html">{esc(b["szam"])}</a></td><td>{title}</td>'
                    f'<td>{esc(subs)}</td><td class="ts mono">{esc(hu_short(b["on"])) if b["on"] else "—"}</td>'
                    f'<td><span class="badge{" ok" if b["debated"] else ""}">{esc(b["where"])}</span></td></tr>')
    wk = last_week(inp, rel)
    vs = wk["votes"]
    n_yes = sum(1 for v in vs if v.get("passed") is True)
    n_no = sum(1 for v in vs if v.get("passed") is False)
    gap = (f' · {", ".join(hu_short(d) for d in wk["missing"])} szavazásai még hiányoznak' if wk["missing"] else "")
    facts = []
    c = wk["close"]
    if c:
        m = c["majority"]
        mo = (c.get("motions") or [{}])[0]
        what = mo.get("title") or c.get("remark") or "szavazás"
        facts.append(f'<dt>Legszorosabb</dt><dd><a href="{rel}szavazas/{c["slug"]}.html">{esc(what[:90])}{"…" if len(what) > 90 else ""}</a>'
                     f' <span class="hero-meta mono">{hu_num(c["igen"])} igen · szükséges {m["needed"]} / {m["base"]} · különbség {"+" if m["margin"] >= 0 else ""}{m["margin"]}</span></dd>')
    if wk["passed"]:
        by_num = inp.get("bill_recs_by_num") or {}
        # a closing vote is often printed on the amendment-shaped number ("797/8"); the bill's own is "T/797"
        own = lambda code: (by_num.get(an.bill_key(code)[0]) or {}).get("szam") or code
        items = [_bill_link(p.get("title") or "", own(p["iromany"]), rel, 40) for p in wk["passed"][:3]]
        more = f' és még {hu_num(len(wk["passed"]) - 3)}' if len(wk["passed"]) > 3 else ""
        facts.append(f'<dt>Elfogadott törvények</dt><dd>{hu_num(len(wk["passed"]))} · {"; ".join(items)}{more}</dd>')
    if vs:
        ds = wk["dissent"]
        if ds:
            names = ", ".join(f'{esc(n)} ({esc(f)})' for n, f, _ in ds[:3]) + (f' és még {hu_num(len(ds) - 3)}' if len(ds) > 3 else "")
            facts.append(f'<dt>Frakciójától eltérően</dt><dd>{hu_num(len(ds))} képviselő, legalább egyszer: {names}</dd>')
        else:
            facts.append('<dt>Frakciójától eltérően</dt><dd>Senki nem szavazott másként, mint a frakciója többsége.</dd>')
    week_panel = (f'<div class="tally"><div><b class="mono">{hu_num(len(vs))}</b><span>szavazás</span></div>'
                  f'<div><b class="mono">{hu_num(n_yes)}</b><span>elfogadva</span></div><div><b class="mono">{hu_num(n_no)}</b><span>elutasítva</span></div></div>'
                  f'<dl class="verdict">{"".join(facts)}</dl>') if vs else '<div class="hero-meta prose">Ezen a héten nem volt szavazás, vagy még nincs az adatban.</div>'
    return page_head("Mi jön a parlamentben · karzat",
                     f'{hu_num(len(bills))} törvényjavaslat vár szavazásra az Országgyűlésben, és mi történt az utóbbi ülésnapokon — az Országgyűlés adataiból, naponta frissítve.', 1) + \
        topbar(inp, [("mi jön", None)], 1) + f"""
<div class="cyc-head"><div class="cyc-title"><span class="kicker" data-kz-text>{CURRENT_CYCLE}. ciklus · előre</span><h1>Mi jön a parlamentben</h1>
<p class="lede">{lede}</p></div></div>
<div class="fresh">{CORNERS}<span class="hu">Hogy melyik nap miről szavaznak, azt az oldal nem írja ki: a parlament napi napirendjét nem tölti be. Ami itt áll, az a benyújtott javaslatokból, a felszólalások listájából és a szavazásokból jön.</span></div>
<section class="grid">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Ülésnapok</span><span class="tag">az Országgyűlés adatai szerint</span></h2>
    {day_summaries(inp, rel)}
    <div class="hero-meta prose" style="margin-top:10px">A napok tartalma a felszólalások listájából jön: melyik napirendi pontnál szóltak fel. A következő ülésnapot az adatforrás csak néhány nappal előtte, vagy aznap mutatja meg.</div>
    {transcript_note(inp)}
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Az előző hét</span><span class="tag">{esc(hu_short(wk["from"]))} – {esc(hu_short(wk["to"]))}{esc(gap)}</span></h2>
    {week_panel}
  </section>
</section>
<section class="panel deep" id="var">{CORNERS}
  <h2><span data-kz-text>Szavazásra vár</span><span class="tag">{hu_num(len(bills))} törvényjavaslat · a legfrissebb elöl</span></h2>
  <div class="filters" role="group" aria-label="Szűrés benyújtó szerint"><button type="button" data-posf="all" class="on">mind {hu_num(len(bills))}</button><button type="button" data-posf="kormany">kormány {hu_num(n_k)}</button><button type="button" data-posf="kepviselo">képviselő {hu_num(n_m)}</button>{f'<button type="button" data-posf="mas">más {hu_num(n_o)}</button>' if n_o else ""}<span class="n" id="rn" aria-live="polite"></span></div>
  <div class="hero-meta prose" style="margin:4px 0 10px">A javaslatok a parlament irománylistájából jönnek. Ott az állapot gyakran hetekkel később frissül, ezért amiről már volt zárószavazás, azt az oldal a szavazásokból kiveszi, és ahol a felszólalások listája már vitát mutat, azt írja ki. A képviselői javaslatokról először egy bizottság dönt, hogy tárgyalja-e a Ház; sok közülük nem jut el szavazásig.</div>
  <div class="tablewrap" tabindex="0"><table id="roll" data-page-size="50" data-counter="rn"><thead><tr><th scope="col" class="sortable" data-key="num">Szám</th><th scope="col">Cím</th><th scope="col">Benyújtó</th><th scope="col" class="sortable" data-key="d">Benyújtva</th><th scope="col">Hol tart</th></tr></thead><tbody>{"".join(rows) or '<tr><td colspan="5">Most nincs szavazásra váró törvényjavaslat.</td></tr>'}</tbody></table></div>
</section>
""" + page_tail(inp, 1, page="mijon/index.html")


def build_landing() -> str:
    li = landing_inputs()
    cur, tot = li["cur"], li["totals"]
    inp = cur                                                     # the footer and the top bar speak from the current cycle
    inp["base_depth"] = 0                                         # this page is the root itself
    cdir = cycle_dir(CURRENT_CYCLE)
    chamber, legend = chamber_today_svg(cur)
    # the legend is information first (names, counts, colours) and a filter only when a script runs: it
    # ships as inert spans and karzat.js upgrades each into the toggle button — a static <button> would be
    # visible, focusable and dead exactly for the readers who have no script
    legend_html = "".join(f'<span class="f" data-hf="{esc(f)}" data-f="{esc(f)}">'
                          f'<i style="{"border:2px solid " + col + ";background:transparent" if f == "szószóló" else "background:" + col}"></i>{esc("nemzetiségi szószóló" if f == "szószóló" else f)} <span class="mono">{n}</span></span>' for f, n, col in legend)
    n_sz = next((n for f, n, _ in legend if f == "szószóló"), 0)
    n_km = next((n for f, n, _ in legend if f == "kormánytag"), 0)
    seated = sum(n for f, n, _ in legend if f not in ("szószóló", "kormánytag"))
    plan = cur["plan"] or {}
    n_seats = len(plan.get("seat_outlines") or [])
    rows_html, last_day, n_day = latest_votes_html(cur)
    fl = cur["fl"]
    roster_n = fl["mps"]["total"]
    roster_now = sum(1 for m in cur["mps"].values() if m.get("current"))
    unplaced = roster_now - seated
    hero_note = ((f'Mind a {hu_num(seated)} mandátummal rendelkező képviselő a helyén, ahogy az adatlapja megadja'
                  + (f' · {hu_num(unplaced)} képviselőnek nincs ülőhely az adatlapján' if unplaced else "")
                  + (f' · velük a {hu_num(n_sz)} nemzetiségi szószóló (gyűrűvel) és {hu_num(n_km)} mandátum nélküli kormánytag a miniszteri padban (halvány koronggal) — ülnek és felszólalnak, de nem szavaznak' if n_sz or n_km else "")
                  + f' · a terem {hu_num(n_seats)} széke közül {hu_num(n_seats - seated - n_sz - n_km)} üres: a Ház 2014 óta 199 mandátumos, a terem 386-ra épült'
                  + ' · a színek az oldal jelölései')
                 if chamber else "Az ülésrend csak a jelenlegi ciklusból ismert.")
    n_cyc = len(tot["cycles"])
    # the pay table holds ONE month — the one most datasheets state last — so the door counts that month's rows
    _last_pay = Counter(next((x.get("period") for x in (m.get("remuneration") or []) if x.get("gross")), None)
                        for m in cur["mps"].values())
    _last_pay.pop(None, None)
    n_paid = _last_pay.most_common(1)[0][1] if _last_pay else 0
    # the same </ guard the sibling JSON embeds carry: the payload holds free-text strings,
    # and an unguarded </script> inside one would end the block mid-JSON
    hall_json = (json.dumps(hall_data(cur), ensure_ascii=False, separators=(",", ":"))
                 .replace("</", "<\\/"))
    lines = [
        f"{n_cyc} ciklus · {hu_date(tot['from'])} – {hu_date(tot['to'])} · {hu_num(tot['votes'])} szavazás · {hu_num(tot['roll_calls'])} név szerinti lista · {hu_num(tot['people'])} képviselő",
        ("a számított eredmény minden szavazásnál egyezik a jegyzőkönyvivel" if tot["disagreements"] == 0
         else f"a számított eredmény {hu_num(tot['disagreements'])} szavazásnál eltér a jegyzőkönyvitől — jelölve"),
        (f"ülésrend: az Országház alaprajza, {hu_num(n_seats)} hely — csak a jelenlegi ciklusból ismert" if n_seats else "ülésrend: csak a jelenlegi ciklusból ismert"),
        (f"frissítve {hu_date(sync_stamp(inp)[:10])} {sync_stamp(inp)[11:]}" if sync_stamp(inp) != "—" else "frissítve —"),
    ]
    n_next = len(upcoming_bills(cur)) if cur.get("bill_recs") else 0
    next_line = (f'<p class="mast-next"><a href="mijon/index.html">Mi jön: {hu_num(n_next)} törvényjavaslat vár szavazásra →</a></p>'
                 if n_next else "")
    lw = latest_voting_week(cur)
    if lw:
        next_line = (f'<p class="mast-next"><a href="{cdir}het/{week_file(lw)}">A hét a Parlamentben: {esc(lw["label"])} →</a></p>' + next_line)
    page = page_head("karzat — az Országgyűlés szavazásai 1990 óta",
                     f"Az Országgyűlés szavazásai, név szerinti listái és felszólalásai {hu_date(tot['from'])[:4]} óta, ciklusonként: ki hogyan szavazott, mennyi kellett a döntéshez, ki mit mondott. Forrás: parlament.hu Web API.", 0,
                     feeds=[(f"{cdir}feed/kulonvelemeny.xml", f'karzat · különvélemények · {CURRENT_CYCLE}. ciklus'), (f"{cdir}feed/heti.xml", f'karzat · a hét számokban · {CURRENT_CYCLE}. ciklus'),
                            (f"{cdir}feed/felszolalasok.xml", f'karzat · felszólalások szövege · {CURRENT_CYCLE}. ciklus')]) + f"""
<header class="kz-topbar"><div class="l"><a class="brand" href="index.html" aria-current="page"><i></i>karzat</a></div><div class="r"><nav class="kv cyc" aria-label="Ciklus"><span class="hide-xs">Ciklus </span>{' <span class="sl">·</span> '.join(f'<a href="{cycle_dir(c)}index.html"{" class=near" if c == CURRENT_CYCLE else ""}>{c}</a>' for c in tot["cycles"])}</nav><span class="sep hide-sm"></span>{topbar_search("")}{updated_html(inp)}</div></header>
<main class="kz-main"><div class="wrap landing">
<section class="masthead">{CORNERS}
  <div class="mast-h"><h1>karzat</h1><p class="mast-lede">A magyar Országgyűlés munkája {hu_date(tot['from'])[:4]} óta, adatban — a karzatról nézve.</p>{next_line}</div>
  <figure class="chamber-today">{chamber}
    <figcaption><span class="label" data-kz-text>Az ülésterem ma</span> <span class="sub">{esc(hero_note)}</span><div class="legend">{legend_html}</div></figcaption>
    <div class="inspector" id="hall" aria-live="polite"><span class="insp-hint">Egy helyre mutatva: ki ül ott, és mit tett eddig a ciklusban. Kattintásra rögzül; a névre kattintva a képviselő oldala. Nyilakkal is járható.</span></div>
    <script type="application/json" id="hall-data" data-mp-base="{cdir}kepviselo/">{hall_json}</script>
  </figure>
</section>
<section class="counts land">
  <div class="c">{CORNERS}<b class="mono" data-kz-number="{n_cyc}">{n_cyc}</b><span data-kz-text>ciklus</span><span class="sub">{hu_date(tot['from'])} – {hu_date(tot['to'])}</span></div>
  <div class="c">{CORNERS}<b class="mono" data-kz-number="{tot['votes']}">{hu_num(tot['votes'])}</b><span data-kz-text>szavazás</span><span class="sub">mindegyik a saját oldalán, a szükséges többséggel</span></div>
  <div class="c">{CORNERS}<b class="mono" data-kz-number="{tot['roll_calls']}">{hu_num(tot['roll_calls'])}</b><span data-kz-text>név szerinti lista</span><span class="sub">1998 óta; előtte az API csak frakciónként számol</span></div>
  <div class="c">{CORNERS}<b class="mono" data-kz-number="{tot['people']}">{hu_num(tot['people'])}</b><span data-kz-text>képviselő</span><span class="sub">egy pályakép mindenkinek, ciklusokon át</span></div>
</section>
<section class="grid land">
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>Ciklusok {hu_date(tot['from'])[:4]} óta</span><span class="tag">mandátumok az {def_term("alakuló ülés", GATEWAY_DEFS)} napján · a képviselői adatlapokból</span></h2>
    <div class="cycles">{cycle_strip_html(li["rows"], tot)}</div>
  </section>
  <section class="panel">{CORNERS}
    <h2><span data-kz-text>A legutóbbi ülésnap</span><span class="tag">{esc(hu_date(last_day)) if last_day else "—"} · {hu_num(n_day)} szavazás · <a href="{cdir}index.html#dir">a {CURRENT_CYCLE}. ciklus szavazásai</a></span></h2>
    <div class="tablewrap" tabindex="0" style="border:0"><table><thead><tr><th scope="col">Idő</th><th scope="col">Tárgy</th><th scope="col">Eredmény</th></tr></thead><tbody>{rows_html or '<tr><td colspan="3">—</td></tr>'}</tbody></table></div>
    {(f'<div class="hero-meta" style="margin-top:6px">és még {hu_num(n_day - 8)} a ciklus oldalán</div>' if n_day > 8 else "")}
    {freshness_html(cur)}
    <div class="hero-meta" style="margin-top:10px">Csatornák: <a href="{cdir}feed/kulonvelemeny.xml">különvélemények</a> · <a href="{cdir}feed/heti.xml">a hét számokban</a> · <a href="{cdir}feed/felszolalasok.xml">felszólalások szövege</a> · <a href="{cdir}feed/index.html">minden értesítés</a></div>
  </section>
</section>
<section class="doors">
  <form class="panel door" action="{cdir}kepviselom/index.html" method="get">{CORNERS}
    <h2><span data-kz-text>Ki a képviselőm?</span></h2>
    <p>Település vagy budapesti kerület → választókerület → a képviselő. Ha témát is írsz, azt is megmutatja, hogyan szavazott róla.</p>
    <div class="row"><input type="search" name="t" placeholder="település" aria-label="Település vagy kerület" autocomplete="off"></div>
    <div class="row"><input type="search" name="k" placeholder="téma, ha van" aria-label="Téma: miről szavazott a képviselőd (nem kötelező)" autocomplete="off"><button type="submit">keresés</button></div>
  </form>
  <form class="panel door" action="kereses/index.html" method="get">{CORNERS}
    <h2><span data-kz-text>Keresés</span></h2>
    <p>Képviselők, pályaképek és irományok minden ciklusból, egy mezőben.</p>
    <div class="row"><input type="search" name="q" placeholder="név vagy iromány" aria-label="Keresés" autocomplete="off"><button type="submit">keresés</button></div>
  </form>
  <form class="panel door" action="{cdir}felszolalas/kereses.html" method="get">{CORNERS}
    <h2><span data-kz-text>A szavak</span></h2>
    <p>A felszólalások jegyzőkönyvi szövege szó szerint; a {CURRENT_CYCLE}. ciklus szövegeiben keres.</p>
    <div class="row"><input type="search" name="q" placeholder="szó, legalább 3 betű" aria-label="Keresés a felszólalásokban" autocomplete="off"><button type="submit">keresés</button></div>
  </form>
  {f'<a class="panel door" href="{cdir}javadalmazas/index.html">{CORNERS}<h2><span data-kz-text>Javadalmazás</span></h2><p>Mennyit keresnek a képviselők: {hu_num(n_paid)} képviselő egy hónapra kapott bruttó összege egy táblában, mellette a törvényi szorzók. Az adatlap csak a mostani ciklus hónapjait közli, a tábla a legutóbbit mutatja.</p><span class="go mono">{cdir}javadalmazas/ →</span></a>' if n_paid else ""}
  <a class="panel door" href="szemely/index.html">{CORNERS}<h2><span data-kz-text>Pályaképek</span></h2><p>{hu_num(tot['people'])} személy {hu_date(tot['from'])[:4]} óta: mandátumok, frakciók, szavazási mérleg ciklusonként, és az életút egy tengelyen.</p><span class="go mono">szemely/ →</span></a>
  <a class="panel door" href="arcel/index.html">{CORNERS}<h2><span data-kz-text>A Ház arcéle</span></h2><p>Ciklusonként hányan ülnek először a Házban, és mit rögzít a nyilvántartás a megválasztottak végzettségéről, nyelveiről, önkormányzati múltjáról.</p><span class="go mono">arcel/ →</span></a>
  {f'<a class="panel door" href="frakciovaltas/index.html">{CORNERS}<h2><span data-kz-text>Frakcióváltás</span></h2><p>Minden mandátum közbeni frakcióváltás 1990 óta, és hogy a két nyilvántartás ugyanazt mondja-e róla.</p><span class="go mono">frakciovaltas/ →</span></a>' if (inp.get("switches") or {}).get("items") else ""}
  {f'<a class="panel door" href="{cdir}beszedido/index.html">{CORNERS}<h2><span data-kz-text>Beszédidő</span></h2><p>Mire ment el a Ház ideje: melyik vita hány órát kapott, és abból melyik frakció mennyit beszélt — a jegyzőkönyv saját címkéi szerint.</p><span class="go mono">{cdir}beszedido/ →</span></a>' if has_floor(inp) else ""}
  {f'<a class="panel door" href="{cdir}visszhang/index.html">{CORNERS}<h2><span data-kz-text>Visszhang</span></h2><p>Szövegrészek, amelyek szó szerint két képviselő szájából is elhangzottak: hány szó, kik, mennyi idővel később.</p><span class="go mono">{cdir}visszhang/ →</span></a>' if (inp.get("echo") or {}).get("items") else ""}
  {f'<a class="panel door" href="riport/index.html">{CORNERS}<h2><span data-kz-text>Riport</span></h2><p>Kérdezd a teljes rekordot SQL-lel, és rajzold ki — a saját böngésződben, kiszolgáló nélkül.</p><span class="go mono">riport/ →</span></a>' if (inp.get("parquet") or {}).get("tables") else ""}
  <a class="panel door" href="lefedettseg/index.html">{CORNERS}<h2><span data-kz-text>Ameddig a jegyzőkönyv elér</span></h2><p>Hónapról hónapra: hol van név szerinti lista, hol csak összesítés, és mi az, ami már nem pótolható.</p><span class="go mono">lefedettseg/ →</span></a>
  <a class="panel door" href="modszer/index.html">{CORNERS}<h2><span data-kz-text>Módszer és adatok</span></h2><p>Minden szabály és számítás leírva; minden tábla letölthető CSV-ben és JSON-ban, ciklusonként az <span class="mono">adatok/</span> alatt.</p><span class="go mono">modszer/ →</span></a>
</section>
</div></main>
{terminal_html(inp, lines, open_method=True)}<script src="assets/karzat.js"></script>
</body>
</html>
"""
    return page


def build_all(out_dir: Path, index_only: bool = False, cycles: list[int] | None = None,
              pages_for: list[int] | None = None) -> dict:
    """Every cycle with derived inputs under out_dir/ckl<N>/, the landing page at out_dir/index.html, then one
    career page per person under out_dir/szemely/, assembled from every cycle's roster."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "assets").mkdir(parents=True, exist_ok=True)
    for name, body in build_assets().items():
        (out_dir / "assets" / name).write_text(body, encoding="utf-8")
    res = []
    for cycle in (cycles or available_cycles()):
        # pages_for narrows which cycles get their pages rewritten. A closed cycle's pages cannot change when
        # a vote is cast in the current one, so an intraday refresh writes only the open cycle's tree and
        # still assembles every cross-cycle page from all ten cycles' data.
        res.append(build_cycle(out_dir / cycle_dir(cycle), cycle, index_only=index_only,
                               light=pages_for is not None and cycle not in pages_for))
    people_n = 0
    full = not cycles or sorted(cycles) == sorted(available_cycles())
    if full:
        (out_dir / "index.html").write_text(build_landing(), encoding="utf-8")      # the site root: every cycle's door
        (out_dir / "404.html").write_text(build_404(), encoding="utf-8")            # what a static host serves for a wrong address
        (out_dir / "robots.txt").write_text(ROBOTS.format(site=SITE_URL or ""), encoding="utf-8")
        if FACTS_FILE.exists():                                                   # the footer's pool, for the rotate button
            (out_dir / "tenyek.json").write_text(json.dumps({"facts": facts()}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # the cross-cycle pages (careers, search index, method) are assembled from every cycle's build: a partial
    # `--cycle N` run leaves them alone rather than shrinking them to one cycle
    if not index_only and full:
        people: dict[str, list[dict]] = {}
        for r in res:
            for azon, st in r["per_mp"].items():
                people.setdefault(azon, []).append(st)
        inp = load_inputs(CURRENT_CYCLE)
        inp["facs_all"] = {}
        for c in available_cycles():
            for f in factions(c):
                inp["facs_all"].setdefault(f["id"], f["colour"])
        wide_inp = dict(inp, site_wide=True, base_depth=0)   # these live at the site root, not under a cycle
        md_ = out_dir / "modszer"; md_.mkdir(parents=True, exist_ok=True)
        (md_ / "index.html").write_text(build_method_page(wide_inp), encoding="utf-8")
        cd_ = out_dir / "lefedettseg"; cd_.mkdir(parents=True, exist_ok=True)     # where the record reaches, and where it stops
        (cd_ / "index.html").write_text(build_coverage_page(wide_inp, {r["cycle"]: r["coverage"] for r in res}), encoding="utf-8")
        pr_ = out_dir / "sajto"; pr_.mkdir(parents=True, exist_ok=True)           # who stands behind the numbers
        (pr_ / "index.html").write_text(build_press_page(wide_inp), encoding="utf-8")
        tm_ = out_dir / "felhasznalasi-feltetelek"; tm_.mkdir(parents=True, exist_ok=True)   # what is ours to allow
        (tm_ / "index.html").write_text(build_terms_page(wide_inp), encoding="utf-8")
        ad_ = out_dir / "arcel"; ad_.mkdir(parents=True, exist_ok=True)           # who sits there, across the ten cycles
        (ad_ / "index.html").write_text(build_profile_page(wide_inp, landing_inputs()["rows"]), encoding="utf-8")
        if (inp.get("parquet") or {}).get("tables"):                             # the corpus, queryable in a browser
            qd_ = out_dir / "riport"; qd_.mkdir(parents=True, exist_ok=True)
            (qd_ / "index.html").write_text(build_report_page(wide_inp), encoding="utf-8")
            # The page was `sql/` until it was renamed, and the deploy uploads without pruning, so the old
            # address stayed live — serving a page that queries `faction` against a table that now says
            # `frakcio`. A reader with the old link got a binder error, which is worse than a missing page:
            # it looks like the data is broken rather than the address. A rename owes its old address a
            # forwarding note, and the note is generated so it cannot drift from where it points.
            sq_ = out_dir / "sql"; sq_.mkdir(parents=True, exist_ok=True)
            (sq_ / "index.html").write_text(build_moved_page(wide_inp, "../riport/index.html", "Riport"),
                                            encoding="utf-8")
        if inp.get("bill_recs"):                                                 # what is still ahead of the House
            mj_ = out_dir / "mijon"; mj_.mkdir(parents=True, exist_ok=True)
            (mj_ / "index.html").write_text(build_upcoming_page(wide_inp), encoding="utf-8")
        if (inp.get("switches") or {}).get("items"):                             # every mid-term change of faction
            fd_ = out_dir / "frakciovaltas"; fd_.mkdir(parents=True, exist_ok=True)
            (fd_ / "index.html").write_text(build_switch_page(wide_inp), encoding="utf-8")
        items = [it for r in res for it in r["search"]]
        items += [{"k": "szemely", "c": 0, "t": stints[0]["name"], "s": f'pályakép · {", ".join(str(st["cycle"]) for st in sorted(stints, key=lambda r: r["cycle"]))}. ciklus', "u": f"szemely/{azon}.html"} for azon, stints in people.items()]
        items += [{"k": "szoszolo", "c": CURRENT_CYCLE, "t": r["name"],
                   "s": f'{r["nationality"] or ""} nemzetiségi szószóló · {", ".join(str(st["cycle"]) for st in sorted(r.get("cycles") or [], key=lambda x: x["cycle"]))}. ciklus'.strip(),
                   "u": f"szemely/{azon}.html"} for azon, r in ((inp["szoszolok"] or {}).get("people") or {}).items()]
        items += [{"k": "kormany", "c": CURRENT_CYCLE, "t": r["name"], "s": f'{r.get("office") or "kormánytag"} · kormánytag, nem képviselő',
                   "u": f"szemely/{azon}.html"} for azon, r in ((inp["kormany"] or {}).get("people") or {}).items()]
        sd_ = out_dir / "kereses"; sd_.mkdir(parents=True, exist_ok=True)
        (sd_ / "index.json").write_text(json.dumps(items, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        (sd_ / "index.html").write_text(build_search_page(wide_inp, len(items)), encoding="utf-8")
        pd = out_dir / "szemely"
        pd.mkdir(parents=True, exist_ok=True)
        pw = _Writer()
        sz_people = (inp["szoszolok"] or {}).get("people") or {}
        km_people = (inp["kormany"] or {}).get("people") or {}
        pw(pd / "index.html", build_person_index(wide_inp, people, sz_people, km_people))
        for azon, stints in people.items():
            pw(pd / f"{azon}.html", build_person_page(wide_inp, azon, stints))
            people_n += 1
        for azon, r in sz_people.items():
            pw(pd / f"{azon}.html", build_spokesperson_page(wide_inp, azon, r))     # the same address, no vote to count
            people_n += 1
        for azon, r in km_people.items():
            pw(pd / f"{azon}.html", build_kormany_page(wide_inp, azon, r))          # a minister without a mandate: likewise
            people_n += 1
        prune(pd, pw.written)
    # Last, because it reads the tree rather than being told about it. It used to be written with robots.txt,
    # before the cross-cycle pages and the career pages existed — so on a clean build it listed the ten cycles
    # and nothing else: no keresés, no módszer, no arcél, and none of the 1,619 people, who are the half its
    # own docstring calls the point. Every previous build was incremental, and found last time's szemely/ still
    # on disk, which is why this only appeared the first time I emptied site/ before building.
    if full:
        (out_dir / "sitemap.xml").write_text(sitemap(out_dir), encoding="utf-8")
    return {"index": res[0]["index"], "vote_pages": sum(r["vote_pages"] for r in res), "mp_pages": sum(r["mp_pages"] for r in res),
            "people": people_n, "cycles": res, "partial": not full}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="compare a fresh build of site/index.html and site/assets/* with the committed files; exit 1 on difference")
    ap.add_argument("--index-only", action="store_true", help="do not (re)generate the per-vote pages")
    ap.add_argument("--refresh", action="store_true",
                    help="intraday refresh: rewrite only the current cycle's pages and every cross-cycle page, "
                         "reading the closed cycles for their data alone — they cannot change until they reopen")
    ap.add_argument("--out", type=Path, default=SITE_DIR)
    ap.add_argument("--cycle", type=int, action="append", help="build only this cycle (repeatable); default: every cycle with derived inputs")
    args = ap.parse_args(argv)
    if args.check:
        page = build()
        current = SITE.read_text(encoding="utf-8") if SITE.exists() else ""
        stale = [str(SITE)] if current != page else []
        for name, body in build_assets().items():
            f = ASSETS_DIR / name
            if not f.exists() or f.read_text(encoding="utf-8") != body:
                stale.append(str(f))
        if stale:
            print("stale: " + ", ".join(stale) + " — rebuild with `python3 -m scripts.build_site`", file=sys.stderr)
            return 1
        print(f"ok: {SITE} and site/assets/* match a fresh build ({len(page):,} bytes index)")
        return 0
    res = build_all(args.out, index_only=args.index_only, cycles=args.cycle,
                    pages_for=[CURRENT_CYCLE] if args.refresh else None)
    for r in res["cycles"]:
        print(f"cycle {r['cycle']}: {r['index']} + {r['vote_pages']} vote pages + {r['mp_pages']} MP pages (+ .json/.csv, adatok/)")
    if res.get("people"):
        print(f"szemely/: {res['people']} career pages")
    if res.get("partial") and not args.index_only:
        print("partial build: szemely/, kereses/ and modszer/ left as they were (they span every cycle)")
    if not SITE_URL and not args.index_only:
        print("note: KARZAT_SITE_URL is not set — feed links are relative to the feed file and citations resolve in the browser; set it for the published build")
    return 0


if __name__ == "__main__":
    sys.exit(main())
