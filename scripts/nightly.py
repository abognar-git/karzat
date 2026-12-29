#!/usr/bin/env python3
"""One run of the whole chain: sync what is new, rebuild, prove it, publish.

    python3 -m scripts.nightly --dry-run          # say what it would do, touch nothing
    python3 -m scripts.nightly                    # sync and stop unless something changed
    python3 -m scripts.nightly --force            # rebuild and publish even with nothing new
    python3 -m scripts.nightly --no-deploy        # everything up to the upload

Written to run unattended, which sets its two rules.

**It stops when nothing happened.** The House sits about a hundred days a year; on the other nights the sync finds
no new vote and no new sitting day, and there is nothing to rebuild. The cheap half runs daily, the expensive half
only when the record moved — which is also what keeps a scheduled build from costing more than the site.

**It refuses to publish what it cannot prove.** The test suite and the README gate run between the build and the
upload, and a failure in either ends the run with the old site still live. A stale site is a smaller harm than a
wrong one, and an unattended job is exactly where that trade has to be made in advance.

Every step is the same command a person would type; nothing here reimplements the pipeline, so what runs nightly
is what was tested by hand.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

def cycle_dir(c: int) -> str:
    from scripts.build_site import cycle_dir as _cd
    return _cd(c)

FRESHNESS = ROOT / "data" / "derived" / "first_light.json"
CURRENT_CYCLE = 43
MIN_FREE_GB = 3.0                       # a full build writes about 6 GB; two builds died on a full volume


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}Z] {msg}", flush=True)


def run(cmd: list[str], *, dry: bool, allow_fail: bool = False) -> int:
    log("$ " + " ".join(cmd))
    if dry:
        return 0
    t0 = time.time()
    p = subprocess.run(cmd, cwd=ROOT)
    log(f"  → exit {p.returncode} in {time.time() - t0:.0f}s")
    if p.returncode and not allow_fail:
        raise SystemExit(f"step failed: {' '.join(cmd)}")
    return p.returncode


def advisory_command() -> list[str] | None:
    """The tests that warn and do not gate (see tests.advisory), or None without pytest.

    Under the stdlib runner there are no markers, so every test is a gate there and this has nothing to run."""
    try:
        import pytest                                                          # noqa: F401
    except ImportError:
        return None
    return ["-m", "pytest", "-q", "tests", "--ignore", BROWSER_TESTS, "-m", "advisory"]


def failed_tests() -> list[str]:
    """The tests pytest last recorded as failing, so an alert can name them.

    For six nights in December 2026 the alert said only "step failed: ... pytest ..." — the same words
    every night, for one wrong pattern in one test. An alert that does not say what broke gets skimmed."""
    try:
        d = json.loads((ROOT / ".pytest_cache" / "v" / "cache" / "lastfailed").read_text(encoding="utf-8"))
        return sorted(d)[:12]
    except Exception:
        return []


def forget_old_failures(dry: bool = False) -> None:
    """Drop pytest's record of earlier failures, so an alert names only what failed in THIS run.

    On 8 December 2026 one test failed and the alert named three: two had failed in some earlier run and
    were still on the list. A wrong name in an alert sends the reader to a test that is fine."""
    if not dry:
        (ROOT / ".pytest_cache" / "v" / "cache" / "lastfailed").unlink(missing_ok=True)


def sits_today(root: Path | None = None) -> bool:
    """Whether the House's own calendar, as last synced, has a sitting day today (Budapest time).

    Read from the cached sitting-day listings the nightly fetched this morning, so it costs no API call.
    An extraordinary sitting called after 04:10 for the same day is not in the cache and is missed until
    the night; that is the old behaviour, not a new fault."""
    from karzat.freshness import now_budapest
    from scripts.derive_first_light import load, parse_ulesnap
    today = now_budapest().date().isoformat()
    folder = (root or ROOT) / "data" / "raw" / "ulesnap"
    for f in sorted(folder.glob("*.xml")) if folder.exists() else []:
        try:
            if any(d.get("date") == today for d in parse_ulesnap(load(f))):
                return True
        except Exception:
            continue
    return False


def corpus_state() -> tuple[int, str]:
    """(votes listed, newest sitting day) for the current cycle — the two things a sitting changes."""
    if not FRESHNESS.exists():
        return (0, "")
    d = json.loads(FRESHNESS.read_text(encoding="utf-8"))
    return (int(d.get("votes") or 0), str((d.get("sitting_days") or {}).get("last") or ""))


def free_gb() -> float:
    return shutil.disk_usage(ROOT).free / 1e9


BROWSER_TESTS = "tests/test_a11y.py"          # drives a real Chrome; see test_commands()
LINK_TESTS = "tests/test_links.py"           # the whole-site walk; the quick path scopes it instead


def test_commands(quick: bool = False) -> list[list[str]]:
    """The proving run's test commands: parallel where this machine can, stdlib where it cannot.

    The gate's meaning must not depend on a third-party runner being installed — a clone with nothing but
    Python must still be able to prove the site, which is why `unittest discover` stays the documented path
    and the fallback here. Where pytest-xdist IS present the same tests run across the cores instead of one:
    42 minutes becomes 15 on eight cores, measured, on the same 428 tests.

    The accessibility file is not in that parallel pass. It launches a full headless Chrome per page kind,
    and under six busy workers Chrome failed to come up at all ("Chrome never wrote DevToolsActivePort") —
    a green suite that goes red under load is worse than a slow one, and the honest fix is to give the
    browser the machine rather than to retry it until it works. It runs on its own afterwards.
    """
    try:
        import pytest, xdist                                                   # noqa: F401
        import os
        # Each worker loads the whole corpus, and on 29 December 2026 six of them held 3 to 10 GB apiece on a
        # 16 GB machine: the swap filled the disk to 4 GB free while other work on the machine needed it. So
        # the count is bounded by memory as well as by cores — one worker per 6 GB — and can be set outright.
        try:
            ram_gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
        except (ValueError, OSError, AttributeError):
            ram_gb = 12
        n = max(2, min((os.cpu_count() or 4) - 2, int(ram_gb // 6)))
        n = int(os.environ.get("KARZAT_TEST_WORKERS") or n)
        base = ["-m", "pytest", "-q", "-p", "xdist", "-n", str(n), "tests", "--ignore", BROWSER_TESTS,
                "-m", "not advisory"]
        if quick:
            # The refresh leaves every untouched page byte-identical (proved against a full build), so the
            # whole-site sweeps are answering a question the refresh cannot have changed: the accessibility
            # audit reads templates that did not move, and the link walk reads 160,000 documents of which a
            # few thousand were rewritten. Those few thousand ARE checked — scoped_link_check() runs the same
            # karzat.linkcheck code over the rewritten prefixes. What is NOT skipped is everything that reads
            # the new data: the counts, the rules, the roster, the arithmetic.
            return [base + ["--ignore", LINK_TESTS]]
        return [base, ["-m", "pytest", "-q", BROWSER_TESTS]]
    except ImportError:
        return [["-m", "unittest", "discover", "-s", "tests", "-t", "."]]


def scoped_link_check() -> None:
    """Every reference on the pages the refresh rewrote, against the whole tree's files.

    Same walk as tests/test_links.py — karzat.linkcheck is the one implementation — narrowed to what changed.
    Fourteen seconds instead of four minutes, and it is the check that would have caught the nine cycles of
    dead CSV links this project shipped once already.
    """
    from karzat.linkcheck import check, file_set, report
    site = ROOT / "site"
    prefixes = [cycle_dir(CURRENT_CYCLE).rstrip("/"), "szemely", "kereses", "lefedettseg", "modszer",
                "arcel", "frakciovaltas", "riport", "index.html", "404.html"]
    prefixes = [p for p in prefixes if (site / p).exists()]
    t0 = time.time()
    checked, broken, missing = check(site, under=prefixes, files=file_set(site))
    log(f"scoped link check: {checked:,} references under {len(prefixes)} prefixes in {time.time() - t0:.0f}s")
    if broken:
        raise SystemExit("internal references that land on nothing:\n" + report(broken))
    if missing:
        raise SystemExit(f"{len(missing)} advertised data files do not exist, e.g. {missing[0]}")


def publish_age_days() -> float:
    """Days since the last successful publish, by this pipeline's own receipt; infinity when it never published."""
    f = ROOT / "data" / "last_publish.json"
    if not f.exists():
        return float("inf")
    try:
        t = datetime.fromisoformat(json.loads(f.read_text(encoding="utf-8"))["published_at"])
        return (datetime.now(timezone.utc) - t).total_seconds() / 86400
    except Exception:
        return float("inf")


FULL_PROOF_DAYS = 7


def full_proof_age_days() -> float:
    """Days since a publish that ran the whole proof — the browser audit and the whole-site link walk included —
    by the receipt; infinity when none is recorded (every receipt before this field existed counts as none)."""
    try:
        t = json.loads((ROOT / "data" / "last_publish.json").read_text(encoding="utf-8")).get("full_proof_at")
        return (datetime.now(timezone.utc) - datetime.fromisoformat(t)).total_seconds() / 86400 if t else float("inf")
    except Exception:
        return float("inf")


def previous_full_proof_at() -> str | None:
    try:
        return json.loads((ROOT / "data" / "last_publish.json").read_text(encoding="utf-8")).get("full_proof_at")
    except Exception:
        return None


def proves_quickly(quick_flag: bool, full_build: bool, proof_age: float) -> bool:
    """Whether this run may skip the whole-site sweeps (the browser audit and the 160,000-document link walk).

    A run that rebuilds only the open cycle may, for the reason --quick always could: the builder has not moved
    and the closed trees are byte-identical, so the templates the browser audit reads did not change, and the
    pages that did are link-checked by scoped_link_check(). Those sweeps were 6.6 of the nightly's 19 minutes
    of tests. But the audit also weighs pages, and a page grows with the record, not with the code — the bill
    index crossed its budget on a night no template moved. So the whole proof still runs at least weekly."""
    if quick_flag:
        return True
    return not full_build and proof_age < FULL_PROOF_DAYS


def builder_fingerprint() -> str:
    """A digest of the code and configuration the site's HTML is a function of.

    The freshness test below asks whether the *record* moved. But the site is a function of the builder as
    well, and that half had no test. A change that rewrites every page reached only the pages some later run
    happened to touch for another reason, and the rest kept the old markup for as long as the record stood
    still. The impressum in the footer was one: it shipped, the nightly said "nothing new — no build" on the
    days that followed, and 155,739 archive pages went on serving a footer with no impressum in it while the
    3,060 pages of the open cycle had one. Nothing was stale in the sense this project usually means — every
    number was right — but the site disagreed with itself, and no gate could see it, because every gate runs
    on the tree the build produced rather than on the tree that is live.

    This is the derive-subset bug one level up, and the same answer: name the whole set, not a useful part of
    it. Over-inclusion is the safe direction — a needless rebuild costs a quarter of an hour, a missed one is
    a site that quietly contradicts itself for a week."""
    h = hashlib.sha256()
    parts = [ROOT / "scripts" / "build_site.py", ROOT / "config" / "factions.yml"]
    parts += sorted((ROOT / "karzat").glob("*.py"))
    for f in sorted(parts):
        # the path, not the basename: a digest keyed on names alone cannot tell two files apart if one is
        # ever moved into another directory, and it is the set that is being hashed as much as the contents
        h.update(str(f.relative_to(ROOT)).encode("utf-8"))
        h.update(f.read_bytes() if f.exists() else b"")
    return h.hexdigest()[:16]


def published_fingerprint() -> str:
    """The builder digest of the last successful publish, or "" — which reads as "unknown", and rebuilds."""
    f = ROOT / "data" / "last_publish.json"
    if not f.exists():
        return ""
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("builder") or ""
    except Exception:
        return ""


def closed_inputs_digest() -> str:
    """A digest of everything a closed cycle's pages are built from (build_site.CLOSED_PAGE_INPUTS).

    The nightly used to rebuild all ten cycles whenever the record moved, which is nine cycles of pages that
    cannot change when a vote is cast in the tenth: about 155,000 of 162,000 pages, twelve minutes a night.
    They are rebuilt now only when this digest differs from the one the live closed tree was built with.

    It covers the builder's own code; each closed cycle's derived files; the reference files those pages read;
    the open cycle's roster ids — the only part of mps.json a closed page uses, for its links to the other
    cycles a member sat in; and the facts a closed page may carry, which are records held by a closed cycle and
    move only on the night one is broken. Reading tenyek.json directly rather than through the builder's
    cache keeps the digest honest about the file the build is about to read."""
    import scripts.build_site as b
    h = hashlib.sha256()
    h.update(builder_fingerprint().encode("utf-8"))
    roster = sorted((json.loads((ROOT / "data" / "derived" / "mps.json").read_text(encoding="utf-8")).get("mps") or {}))
    h.update(json.dumps(roster).encode("utf-8"))
    pool = json.loads((ROOT / "data" / "derived" / "tenyek.json").read_text(encoding="utf-8")).get("facts") or []
    h.update(json.dumps(b.closed_facts_from(pool), sort_keys=True, ensure_ascii=False).encode("utf-8"))
    for f in [ROOT / r for r in b.CLOSED_PAGE_INPUTS] + b.closed_cycle_files():
        h.update(str(f.relative_to(ROOT)).encode("utf-8"))
        h.update(f.read_bytes() if f.exists() else b"")
    return h.hexdigest()[:16]


def published_closed_digest() -> str:
    try:
        return json.loads((ROOT / "data" / "last_publish.json").read_text(encoding="utf-8")).get("closed_inputs") or ""
    except Exception:
        return ""


def closed_tree_present() -> bool:
    """A refresh writes only the open cycle and trusts the closed trees on disk to be the ones that are live.
    If they are not there at all — site/ cleared to make room, a fresh clone — trusting them would publish a
    site with nine cycles missing, so a missing tree means a full build."""
    import scripts.build_site as b
    for c in b.available_cycles():
        if c == b.CURRENT_CYCLE:
            continue
        d = ROOT / "site" / b.cycle_dir(c)
        if not (d / "index.html").exists() or not any((d / "szavazas").glob("*.html")):
            return False
    return True


LOAD_SIDECAR = "karzat.sqlite.inputs.json"     # beside data/karzat.sqlite; ignored by data/*.json
LOAD_RAW_DIRS = ("kepviselok", "kepviselo", "ulesnap", "szavazasok", "szavazas", "felszolalasok", "felszolalas",
                 "iromanyok", "iromany")


def load_inputs_digest(root: Path | None = None) -> tuple[str, dict]:
    """A digest of everything `karzat load` builds the corpus database from, by CONTENT.

    By content, because by date it would never match: every night sync-mps re-fetches all 1,638 member
    records and watch_source re-asks 120 old roll calls, so their files are rewritten with the same bytes and
    a fresh mtime. A file is re-hashed only when its size or mtime moved since the cached hash; the rest are
    trusted from the cache, so a night costs a stat of each file and a hash of the few hundred rewritten.

    The inputs: the raw payloads build_from_cache reads, the Wikidata snapshots that seed the resolver's
    aliases, the schema, and every module under karzat/ — the loader's own code is as much an input as the
    data it loads. Returns (digest, per-file cache)."""
    root = root or ROOT
    side = root / "data" / LOAD_SIDECAR
    try:
        cached = json.loads(side.read_text(encoding="utf-8")).get("files") or {}
    except Exception:
        cached = {}
    paths = []
    for d in LOAD_RAW_DIRS:
        base = root / "data" / "raw" / d
        if base.is_dir():
            paths += [p for p in base.rglob("*") if p.is_file()]
    paths += sorted((root / "reference" / "wikidata").glob("members_*.json"))
    paths += sorted((root / "karzat").glob("*.py"))
    paths += [root / "schema.sql"]
    files: dict[str, list] = {}
    h = hashlib.sha256()
    for p in sorted(paths):
        if not p.exists():
            continue
        st = p.stat()
        rel = str(p.relative_to(root))
        c = cached.get(rel)
        sha = c[2] if c and c[0] == st.st_size and c[1] == st.st_mtime_ns else hashlib.sha256(p.read_bytes()).hexdigest()
        files[rel] = [st.st_size, st.st_mtime_ns, sha]
        h.update(rel.encode("utf-8")); h.update(sha.encode("ascii"))
    return h.hexdigest()[:16], files


def corpus_db_is_current(digest: str, root: Path | None = None) -> bool:
    """The database was built from exactly these inputs — and is a database: a zero-byte file once stood in
    for one for a fortnight, and a file with no `vote` table is not something derive_facts can use."""
    import sqlite3
    root = root or ROOT
    db = root / "data" / "karzat.sqlite"
    try:
        built = json.loads((root / "data" / LOAD_SIDECAR).read_text(encoding="utf-8")).get("built_from")
    except Exception:
        return False
    if built != digest or not db.exists() or db.stat().st_size == 0:
        return False
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        ok = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vote'").fetchone() is not None
        con.close()
        return ok
    except Exception:
        return False


def save_load_sidecar(digest: str, files: dict, root: Path | None = None) -> None:
    root = root or ROOT
    (root / "data" / LOAD_SIDECAR).write_text(json.dumps({"built_from": digest, "files": files}) + "\n",
                                              encoding="utf-8")


def upload_cache(profile: str, bucket: str) -> None:
    """data/raw → s3://<ops>/cache and the sync state → state/, size-compared like the buildspec's own sync.

    boto3 rather than the aws CLI for the same reason deploy_aws uses it: it is the one AWS client this
    repository already depends on, and the machine this runs on has no working CLI to promise."""
    import boto3
    sess = boto3.Session(profile_name=profile) if profile else boto3.Session()
    s3 = sess.client("s3")
    have: dict[str, int] = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="cache/"):
        for o in page.get("Contents") or []:
            have[o["Key"]] = o["Size"]
    raw = ROOT / "data" / "raw"
    todo = [p for p in raw.rglob("*") if p.is_file()
            and have.get(f"cache/{p.relative_to(raw)}") != p.stat().st_size]
    log(f"cache upload: {len(todo):,} changed of {sum(1 for p in raw.rglob('*') if p.is_file()):,} files")
    import concurrent.futures as _cf
    with _cf.ThreadPoolExecutor(max_workers=16) as ex:
        list(ex.map(lambda p: s3.upload_file(str(p), bucket, f"cache/{p.relative_to(raw)}"), todo))
    for name in ("sync_state.json", "last_publish.json"):
        f = ROOT / "data" / name
        if f.exists():
            s3.upload_file(str(f), bucket, f"state/{name}")
    log(f"handed over to s3://{bucket}/ (cache + state)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the steps, run none of them")
    ap.add_argument("--force", action="store_true", help="rebuild and publish even when nothing changed")
    ap.add_argument("--no-deploy", action="store_true", help="stop before the upload")
    ap.add_argument("--no-sync", action="store_true",
                    help="skip every API call and work from the cache — how the pipeline is exercised while a "
                         "long fetch already holds the one polite request stream")
    ap.add_argument("--sync-only", action="store_true",
                    help="run the cheap half and hand it over: sync, then upload data/raw and the sync state to "
                         "the ops bucket for the scheduled build — for the machine whose network the API answers, "
                         "because parlament.hu serves the API to the reader's network and not to the datacenter's")
    ap.add_argument("--ops-bucket", default=os.environ.get("KARZAT_OPS_BUCKET", "karzat-ops"),
                    help="the bucket the scheduled build reads its cache and state from")
    ap.add_argument("--max-state-age", type=float, default=0, metavar="HOURS",
                    help="with --no-sync: refuse to run when the sync state is older than this many hours — the "
                         "guard that turns a silently dead local sync into a loud scheduled failure (0 = off)")
    ap.add_argument("--quick", action="store_true",
                    help="intraday refresh: rebuild only the open cycle and the cross-cycle pages, and prove "
                         "what that can break — for publishing a sitting day's votes while the House still "
                         "sits, rather than waiting for the nightly's full sweep")
    ap.add_argument("--handover", action="store_true",
                    help="after the sync, also upload data/raw and the state to the ops bucket on a full run — "
                         "keeps the scheduled build's cache current while the whole chain runs locally")
    ap.add_argument("--sns-topic", default="",
                    help="publish a failure alert to this SNS topic ARN when the run dies — the property the "
                         "whole nightly is built around is that failure is loud, wherever the run happens to live")
    ap.add_argument("--refresh-days", type=float, default=0, metavar="DAYS",
                    help="rebuild and publish even with nothing new once the last publish is older than this many "
                         "days, so the freshness stamp ages only so far through a recess (0 = off)")
    ap.add_argument("--days", type=int, default=10, help="how far back to re-list votes (default 10)")
    ap.add_argument("--profile", default=os.environ.get("KARZAT_AWS_PROFILE", "karzat"),
                    help='named AWS profile; pass "" in a role-based environment such as the scheduled build')
    ap.add_argument("--bucket", default=os.environ.get("KARZAT_BUCKET", "karzat-hu"))
    ap.add_argument("--sitting-days-only", action="store_true",
                    help="do nothing unless the House sits today — for the daytime job, which exists to put a "
                         "sitting day's votes out the same day and has no business running on any other")
    args = ap.parse_args(argv)
    if args.sitting_days_only and not sits_today():
        log("no sitting today — the daytime run has nothing to do")
        return 0
    # One run at a time. A daytime run a sleeping Mac delayed must not start beside the nightly: two syncs
    # would double the request rate the API is promised, and two builds would write the same tree.
    import fcntl
    lock = open(ROOT / "data" / ".nightly.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another run holds the lock — leaving it to finish")
        return 0
    try:
        return _run(args)
    except BaseException as e:
        code = e.code if isinstance(e, SystemExit) else 1
        _ft = failed_tests() if "pytest" in str(e) else []
        _named = ("\n\nMegbukott teszt:\n" + "\n".join(_ft)) if _ft else ""
        if args.sns_topic and not args.dry_run and code not in (0, None):
            try:
                import boto3
                sess = boto3.Session(profile_name=args.profile) if args.profile else boto3.Session()
                sess.client("sns", region_name="eu-central-1").publish(
                    TopicArn=args.sns_topic, Subject="karzat: az éjszakai futás elbukott",
                    Message=f"A helyi futás hibára futott: {e}\nAz oldal változatlan maradt. "
                            f"Napló: ~/Library/Logs/karzat-sync.log" + _named)
                log("failure alert published")
            except Exception as pub:
                log(f"the failure alert itself failed: {pub}")
        # Always, and whether or not SNS was even configured: the one channel that cannot share the failure.
        if code not in (0, None) and not args.dry_run:
            warn_locally("az éjszakai futás elbukott", (" · ".join(t.split("::")[-1] for t in _ft) + " — " if _ft else "") + str(e))
        raise


def weekly_traffic(args) -> None:
    """On a Monday, the week's readers from the CloudFront logs (scripts/traffic_report.py), sent to the same
    SNS topic as the failure alerts. Once a week, and never at the cost of the run: a report that cannot be
    made is logged and forgotten, because the site is the job and the report is about the site."""
    if args.dry_run or not args.sns_topic or datetime.now(timezone.utc).weekday() != 0:
        return
    # The report covers the Monday-to-Sunday week that ended yesterday and is named after it.
    iso = (datetime.now(timezone.utc) - timedelta(days=1)).isocalendar()
    if (ROOT / "data" / "traffic" / f"het-{iso[0]}-W{iso[1]:02d}.md").exists():
        return
    cmd = ["-m", "scripts.traffic_report", "--sns-topic", args.sns_topic]
    if args.profile:
        cmd += ["--profile", args.profile]
    run([sys.executable] + cmd, dry=False, allow_fail=True)


def warn_locally(subject: str, body: str) -> None:
    """Say it where nothing it depends on can also be broken.

    The SNS alert is published with the same AWS credentials the run was using when it failed, so the one
    failure it cannot report is the one where those credentials stop working. That happened: every run from
    late October onward died in the S3 handover with InvalidAccessKeyId, tried to publish the alert, got
    InvalidClientTokenId, and wrote both facts into a log nobody reads. Two months of a stale site and not
    one email. An alarm wired through the thing it is watching is not an alarm.

    So the local channel shares nothing with AWS: a marker file whose mtime is the time of the failure, and
    a desktop notification. Neither needs a network, a key or a region."""
    f = ROOT / "data" / "last_failure.json"
    try:
        f.write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(),
                                 "subject": subject, "body": body[:2000]}, ensure_ascii=False) + "\n",
                     encoding="utf-8")
    except Exception:
        pass
    try:
        esc = body[:180].replace("\\", " ").replace('"', "'").replace("\n", " ")
        subprocess.run(["osascript", "-e",
                        f'display notification "{esc}" with title "karzat" subtitle "{subject}"'],
                       capture_output=True, timeout=20)
    except Exception:
        pass


def advisory_alert(args, names: list[str]) -> None:
    """Say that the site went out with a wording check failing. Never raises: it must not stop the publish."""
    body = ("Az oldal frissült, de egy figyelmeztető (szövegezési) teszt megbukott:\n" + "\n".join(names)
            + "\nAz adat kiment; a mondatot érdemes megnézni. Napló: ~/Library/Logs/karzat-sync.log")
    try:
        if args.sns_topic:
            import boto3
            sess = boto3.Session(profile_name=args.profile) if args.profile else boto3.Session()
            sess.client("sns", region_name="eu-central-1").publish(
                TopicArn=args.sns_topic, Subject="karzat: kiment, de egy szövegteszt megbukott", Message=body)
    except Exception as pub:
        log(f"the advisory alert failed: {pub}")
    try:
        subprocess.run(["osascript", "-e", 'display notification "kiment, de egy szövegteszt megbukott" with title "karzat"'],
                       capture_output=True, timeout=20)
    except Exception:
        pass


def clear_local_warning() -> None:
    """A marker nobody clears is a marker nobody believes."""
    try:
        (ROOT / "data" / "last_failure.json").unlink(missing_ok=True)
    except Exception:
        pass


def beat(args: argparse.Namespace, outcome: str, state: tuple[int, str], builder: str) -> None:
    """Leave a heartbeat on the live site: this run reached a healthy end.

    The live page's own date cannot be the signal, because a healthy pipeline legitimately leaves it alone:
    when the House does not sit, nothing is rebuilt for up to --refresh-days. So a watchdog reading the page
    must either wait a week before it may worry or cry wolf every recess. The heartbeat is written on both
    healthy exits — "published" and "nothing new" — and on no other, so its age is the time since the
    pipeline last finished properly, whatever the record did.

    It is read from OUTSIDE (.github/workflows/freshness-watch.yml), on purpose: every alarm this project
    had originated on this laptop, so a laptop that is asleep, offline, or never starts the job had nothing
    left that could say so. A file that stops changing is something a third party can notice.

    The watchdog's thresholds come from here rather than from a copy: refresh_days is the producer's own
    promise about how long a healthy site may go unpublished.

    When the build moves to the scheduled CodeBuild run (see the plist), this must move with it — a
    --sync-only run has not published anything and must not claim to have."""
    if args.dry_run:
        log(f"would write the heartbeat ({outcome})")
        return
    pub = ""
    try:
        pub = json.loads((ROOT / "data" / "last_publish.json").read_text(encoding="utf-8")).get("published_at", "")
    except Exception:
        pass
    body = json.dumps({
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "outcome": outcome,
        "published_at": pub,
        "newest_sitting_day_listed": state[1],     # the index lists sittings already scheduled
        "votes_listed": state[0],
        "refresh_days": args.refresh_days,
        "builder": builder,
    }, ensure_ascii=False, indent=1) + "\n"
    from scripts.deploy_aws import HEARTBEAT, HEARTBEAT_CACHE
    (ROOT / "site").mkdir(exist_ok=True)
    (ROOT / "site" / HEARTBEAT).write_text(body, encoding="utf-8")
    try:
        import boto3
        sess = boto3.Session(profile_name=args.profile) if args.profile else boto3.Session()
        sess.client("s3").put_object(Bucket=args.bucket, Key=HEARTBEAT, Body=body.encode("utf-8"),
                                     ContentType="application/json; charset=utf-8",
                                     CacheControl=HEARTBEAT_CACHE)
        log(f"heartbeat: {outcome}, published {pub or 'never'}")
    except Exception as e:
        # Not raised. A heartbeat that cannot be written is exactly what the watchdog exists to notice, and
        # it will — but the local channel is told too, so this machine does not keep it a secret.
        log(f"the heartbeat could not be written: {e}")
        warn_locally("a szívverés nem ment ki", str(e))


def _run(args: argparse.Namespace) -> int:
    dry = args.dry_run
    py = [sys.executable]

    log(f"karzat nightly · {free_gb():.1f} GB free · cycle {CURRENT_CYCLE}")
    # If the last run died, say so in the first three lines rather than leaving it forty thousand lines
    # down. The log is append-only and nobody reads the middle of it.
    _mark = ROOT / "data" / "last_failure.json"
    prev_failed = _mark.exists()
    if _mark.exists():
        try:
            _m = json.loads(_mark.read_text(encoding="utf-8"))
            log(f"!! the previous run failed at {_m.get('at', '?')}: {str(_m.get('body'))[:200]}")
        except Exception:
            log("!! the previous run left a failure marker that cannot be read")
    # First, not last: on 14 December 2026 the Monday report was due at the end of a run that failed, and the
    # week's readers went unreported. The report reads the logs, not the build, so it owes nothing to the run.
    weekly_traffic(args)
    before = corpus_state()
    log(f"before: {before[0]:,} votes listed, last sitting day {before[1] or '—'}")

    # ---- the cheap half: ask the API what is new -------------------------------------------------
    if args.no_sync:
        log("--no-sync: not calling the API at all; working from the cache as it stands")
        if args.max_state_age and not dry:
            st = ROOT / "data" / "sync_state.json"
            last = datetime.fromisoformat(json.loads(st.read_text(encoding="utf-8"))["last_sync_at"])                 if st.exists() else None
            age_h = (datetime.now(timezone.utc) - last).total_seconds() / 3600 if last else float("inf")
            if age_h > args.max_state_age:
                raise SystemExit(f"the sync state is {age_h:.0f} hours old (limit {args.max_state_age:.0f}) — "
                                 "the local sync that feeds this build has not run; stopping loudly")
            log(f"sync state is {age_h:.1f} hours old — within the {args.max_state_age:.0f}-hour limit")
    # a window rather than "since yesterday": the listing is re-read for the last few days because a sitting day's
    # rows can be completed after the fact, and re-listing a day that has not changed costs one call
    today = datetime.now(timezone.utc).date()
    since = today - timedelta(days=args.days)
    if not args.no_sync:
        run(py + ["-m", "karzat", "sync-votes", "--from", str(since), "--to", str(today)], dry=dry)
        run(py + ["-m", "karzat", "sync-speeches", "--ckl", str(CURRENT_CYCLE)], dry=dry)
        run(py + ["-m", "karzat", "sync-speech-texts", "--ckl", str(CURRENT_CYCLE)], dry=dry, allow_fail=True)
        run(py + ["-m", "karzat", "sync-committees"], dry=dry, allow_fail=True)   # they carry the next sitting's invitation
        # The members' own datasheets, refreshed: a motion submitted today appears in the register's listing
        # immediately, and in the submitter's record only when the record is refetched. Nothing here asked for
        # it, so the two sources drifted apart on the first sitting day and the reconciliation test — rightly —
        # refused the publish. 212 calls, about two minutes at the polite pace.
        run(py + ["-m", "karzat", "sync-mps", "--refresh"], dry=dry, allow_fail=True)
        run(py + ["-m", "karzat", "sync-bills", "--cached"], dry=dry, allow_fail=True)
        # Ask the source whether it still says what it said. A closed vote's detail is a historical fact, so a
        # change there is news and nobody else is looking; 120 a night is a two-year sweep of the 79,829 cached
        # records, which is the right pace for an integrity check running on somebody else's server.
        if not args.quick:
            run(py + ["-m", "scripts.watch_source", "--calls", "120"], dry=dry, allow_fail=True)

    if args.sync_only or args.handover:
        if dry:
            log("would upload data/raw and the sync state to the ops bucket")
        else:
            upload_cache(args.profile, args.ops_bucket)
    if args.sync_only:
        log("synced and handed over; the scheduled build takes it from here" if not dry else "--sync-only: would stop here")
        return 0

    # ---- did anything move? ----------------------------------------------------------------------
    run(py + ["-m", "scripts.derive_first_light"], dry=dry)
    after = corpus_state()
    log(f"after:  {after[0]:,} votes listed, last sitting day {after[1] or '—'}")
    stamp_age = publish_age_days()
    fp, fp_was = builder_fingerprint(), published_fingerprint()
    builder_moved = fp != fp_was
    if after == before and not args.force and not dry:
        if builder_moved:
            log(f"the record stood still, but the builder moved ({fp_was or 'unknown'} → {fp}) — rebuilding, "
                "because every page is a function of the code as much as of the data")
        elif prev_failed:
            # A failed night has already taken in what was new: its sync moved the cache, then a later step
            # died. The next night's "before" therefore equals its "after", and this branch used to say
            # "nothing new" and clear the warning — with the new record still unpublished. It happened on
            # 26 November 2026 and the site stood still for six days behind a green heartbeat.
            log("nothing new tonight, but the previous run failed before it could publish — rebuilding")
        elif args.refresh_days and stamp_age > args.refresh_days:
            log(f"nothing new, but the last publish is {stamp_age:.1f} days old (limit {args.refresh_days:.0f}) — "
                "rebuilding so the freshness stamp stays honest about being checked")
        else:
            log("nothing new — no build, no upload. (--force overrides)")
            clear_local_warning()
            beat(args, "nothing new", after, fp)
            return 0
    log("dry run: every step below would run" if dry else ("the record moved" if after != before else "forced"))

    if free_gb() < MIN_FREE_GB and not dry:
        raise SystemExit(f"only {free_gb():.1f} GB free, want {MIN_FREE_GB} — stopping before the build")

    # ---- the expensive half ----------------------------------------------------------------------
    # Every derivation the site reads from, not a subset. The subset was the bug: for a while this ran seven of the
    # twelve, so a nightly refreshed the votes and the speeches while the footer's facts, the ministerial bench, the
    # seating plan and the repeated-passage index kept yesterday's answer — and the page still said "frissítve ma".
    # A stale number under a fresh timestamp is the one failure this project is built to prevent, and the pipeline
    # was quietly producing it. tests/test_site.py::NightlyRunsEveryDerivation now fails if a new derive script is
    # added without being wired in here.
    derive_failed: list[str] = []
    for step in (["-m", "scripts.derive_mps"], ["-m", "scripts.derive_seating"],
                 ["-m", "scripts.derive_speeches", "--cycle", str(CURRENT_CYCLE)],
                 ["-m", "scripts.derive_speech_texts", "--cycle", str(CURRENT_CYCLE)],
                 ["-m", "scripts.derive_committees"], ["-m", "scripts.derive_szoszolok"],
                 ["-m", "scripts.derive_kormany"], ["-m", "scripts.derive_bills"],
                 ["-m", "scripts.derive_echo", "--cycle", str(CURRENT_CYCLE)],
                 ["-m", "scripts.derive_faction_switches"],
                 # derive_facts is the only step that reads the SQLite corpus, and nothing else in the
                 # chain builds it. So it failed every night — silently at first ("no database", exit 1),
                 # then loudly-but-still-swallowed once a stray zero-byte file made `DB.exists()` true and
                 # the query hit `no such table: vote`. Either way the footer's rotating facts stopped
                 # moving on 20 August while the page went on stamping today's date. An input a step needs
                 # is the chain's job to produce, not the step's job to do without.
                 ["-m", "karzat", "load", "--since", "1990-01-01"],
                 ["-m", "scripts.derive_facts"], ["-m", "scripts.derive_parquet"],
                 # after the parquet, which it reads; and only the open cycle, because a closed parliament's
                 # votes are finished and refitting all eight takes a quarter of an hour every night
                 ["-m", "scripts.derive_idealpoints", "--cycle", str(CURRENT_CYCLE)],
                 # last of all: the receipt hashes what everything above just wrote
                 ["-m", "scripts.derive_receipt"]):
        # allow_fail keeps a single bad step from taking the whole chain down — but a swallowed failure is
        # how the speech list stopped updating on 18 August and nobody noticed for a fortnight: the call was
        # missing --cycle, argparse exited 2 in zero seconds, and the run carried on and built the site from
        # a fresh speech-text file and a stale speech list. The two disagreed, the echo pointed at a page
        # that was never written, and the gate went red — three weeks downstream of the actual fault.
        # So the failures are collected, named, and they stop the publish.
        if step[:3] == ["-m", "karzat", "load"]:
            # The database feeds one step, derive_facts, and is a pure function of its inputs: rebuilt only
            # when they changed. On a night that builds for another reason — the builder moved, the weekly
            # refresh — that is nine minutes saved; on a night with new votes it is rebuilt, as it must be.
            digest, files = load_inputs_digest()
            if not dry and corpus_db_is_current(digest):
                log(f"corpus database: built from these exact inputs already ({digest}), not rebuilt")
                continue
            if run(py + step, dry=dry, allow_fail=True):
                derive_failed.append(" ".join(step))
            elif not dry:
                save_load_sidecar(digest, files)
            continue
        if run(py + step, dry=dry, allow_fail=True):
            derive_failed.append(" ".join(step))
    run(py + ["-m", "karzat", "freshness"], dry=dry, allow_fail=True)
    if derive_failed:
        raise SystemExit("derivations failed, so the site would be built from a mix of fresh and stale "
                         "inputs — refusing to build:\n  " + "\n  ".join(derive_failed))
    closed_digest = closed_inputs_digest()
    full = builder_moved or closed_digest != published_closed_digest() or not closed_tree_present()
    if full:
        why = ("the builder moved" if builder_moved else "the closed cycles' trees are not on disk"
               if not closed_tree_present() else "something a closed cycle's pages are built from changed")
        log(f"full build: {why} ({published_closed_digest() or 'unknown'} → {closed_digest})")
    else:
        log("open-cycle build: nothing a closed cycle's pages are built from has changed")
    run(py + ["-m", "scripts.build_site"] + ([] if full else ["--refresh"]), dry=dry)
    run(py + ["-m", "scripts.make_share_images"], dry=dry)          # the pictures a shared link shows; only changed ones are redrawn

    # ---- prove it before publishing --------------------------------------------------------------
    # The README's registered figures move with the record (sitting days, vote counts), and the gate
    # refuses drift — so the pipeline first syncs the REGISTERED numbers (never prose), and the gate
    # then holds everything else. The first sitting the hybrid ever synced proved this order matters:
    # two announced sitting days arrived, the gate caught the stale sentence, and the run stopped short.
    run(py + ["-m", "scripts.check_readme", "--sync"], dry=dry)
    quick_proof = proves_quickly(args.quick, full, full_proof_age_days())
    if quick_proof and not args.quick:
        log("open-cycle build: the whole-site sweeps last ran within the week, so only what changed is proved")
    forget_old_failures(dry)
    for cmd in test_commands(quick=quick_proof):
        run(py + cmd, dry=dry)
    # After the gate, the wording checks: they warn and the data still goes out.
    adv = advisory_command()
    # pytest exits 5 when no test carries the marker; that is not a failure
    if adv and run(py + adv, dry=dry, allow_fail=True) not in (0, 5):
        names = failed_tests()
        log("advisory tests failed — publishing anyway: " + (", ".join(names) or "see the log above"))
        advisory_alert(args, names)
    if quick_proof and not dry:
        scoped_link_check()
    run(py + ["-m", "scripts.check_readme"], dry=dry)

    if args.no_deploy:
        log("built and proven; --no-deploy, so stopping here")
        return 0
    deploy = ["-m", "scripts.deploy_aws", "--bucket", args.bucket, "--workers", "24"]
    if args.profile:
        deploy += ["--profile", args.profile]
    run(py + deploy, dry=dry)
    if not dry:
        (ROOT / "data" / "last_publish.json").write_text(
            json.dumps({"published_at": datetime.now(timezone.utc).isoformat(), "builder": fp,
                        # the digest the LIVE closed trees were built with: refreshed only by a full build,
                        # carried forward by an open-cycle one, so it always describes what is actually up
                        "closed_inputs": closed_digest if full else published_closed_digest(),
                        # when the whole proof last ran on a publish: carried forward by a quick one
                        "full_proof_at": (datetime.now(timezone.utc).isoformat() if not quick_proof
                                          else previous_full_proof_at())}) + "\n",
            encoding="utf-8")
    clear_local_warning()
    log("published")
    beat(args, "published", after, fp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
