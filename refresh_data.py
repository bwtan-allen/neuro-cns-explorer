#!/usr/bin/env python3
"""Refresh the registry's unified PubMed evidence and publish the app snapshot.

All journals and roster groups use the same counter. --full forces recounts;
--name/--id/--limit allow smaller runs. A full-roster run extends the published
window through the last complete calendar year. A different --output is a preview
and works on its own copy of the evidence. --legacy-discovery retains the historical
institution-discovery pipeline. Failed subprocesses stop snapshot publication.
"""
import argparse
import contextlib
import os, sys, glob, json, shutil, subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = os.path.dirname(os.path.abspath(__file__))
PIPE = os.path.join(ROOT, "pipeline")
DATA = os.path.join(ROOT, "data")
sys.path.insert(0, PIPE)
ALLYRS = set(range(2016, 2026))


def log(msg):
    print(f"[refresh] {msg}", flush=True)


def run(script, *args, cwd=DATA):
    subprocess.run([sys.executable, os.path.join(PIPE, script), *args], cwd=cwd, check=True)


def run_module(module, *args):
    subprocess.run([sys.executable, "-m", module, *args], cwd=ROOT, check=True)


@contextlib.contextmanager
def preview_evidence(published, sidecar):
    """Lend one preview at a time its own copy of the published evidence; keep that copy only if the preview works."""
    staging = sidecar.with_name(sidecar.name + ".partial")
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    staging.mkdir()
    try:
        if published.exists():
            shutil.copyfile(published, staging / sidecar.name)
        yield staging / sidecar.name
        os.replace(staging / sidecar.name, sidecar)
    finally:
        shutil.rmtree(staging)


def aggregate():
    from storage import write_json

    log("aggregating candidates")
    with open(os.path.join(DATA, "hhmi_exclude.json"), encoding="utf-8") as handle:
        hhmi_ex = set(json.load(handle))
    recs = defaultdict(lambda: {"pmids": set(), "yrs": [], "insts": set(), "aff": "", "name": ""})
    for fn in glob.glob(os.path.join(DATA, "disc_*.json")):
        with open(fn, encoding="utf-8") as handle:
            papers = json.load(handle)
        for x in papers:
            if not x["neuro"] or f"{x['ln']} {x['ini'].lower()}" in hhmi_ex:
                continue
            r = recs[(x["ln"], x["ini"])]
            r["insts"].add(x["inst"])
            if x["pmid"] in r["pmids"]:
                continue
            r["pmids"].add(x["pmid"])
            r["yrs"].append(x["yr"])
            r["aff"] = r["aff"] or x["aff"]
            r["name"] = x["name"]

    established, rising = [], []
    for (ln, ini), r in recs.items():
        n = len(r["pmids"]); ys = sorted(set(r["yrs"]))
        row = {"ln": ln, "ini": ini, "name": r["name"], "cns": n, "cns_yrs": len(ys),
               "cns_years": ys, "cns_gaps": sorted(ALLYRS - set(ys)), "insts": sorted(r["insts"]), "aff": r["aff"]}
        if n >= 5:
            established.append(row)
        elif n >= 2:
            rising.append(row)
    established.sort(key=lambda x: -x["cns"])
    rising.sort(key=lambda x: -x["cns"])
    write_json(os.path.join(DATA, "candidates2.json"), established)
    write_json(os.path.join(DATA, "rising_base.json"), rising)
    log(f"established={len(established)}  rising={len(rising)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true",
                        help="Force unified recounts; in legacy mode, also clear enrichment/ORCID caches.")
    parser.add_argument("--hhmi", action="store_true",
                        help="Also recompute HHMI legacy caches in legacy mode; unified mode already includes HHMI.")
    parser.add_argument("--legacy-discovery", action="store_true",
                        help="Explicitly run the older institution-discovery/enrichment pipeline.")
    parser.add_argument("--name", action="append", help="Recount selected registry names only.")
    parser.add_argument("--id", action="append", dest="ids", help="Recount selected stable researcher IDs only.")
    parser.add_argument("--limit", type=int, help="Limit a unified recount for a small rollout.")
    parser.add_argument("--start-year", type=int)
    parser.add_argument("--end-year", type=int)
    parser.add_argument("--output", type=Path, default=Path(ROOT) / "neuro_stats.json",
                        help="Another path is a preview: published evidence, snapshot, and exports stay untouched.")
    parser.add_argument("--accept-losses-for", action="append", default=[], metavar="ID",
                        help="Researcher ID whose lost papers were reviewed after a profile correction.")
    parser.add_argument("--accept-losses", action="store_true",
                        help="Skip the lost-paper check for everyone; only for a reviewed change to the counting method.")
    args = parser.parse_args(argv)
    # Subprocesses run from the repository root, so settle a relative path against the caller's directory here.
    args.output = args.output.resolve()
    published = (Path(ROOT) / "neuro_stats.json").resolve()
    # samefile() also recognizes NEURO_STATS.JSON on a case-insensitive disk.
    preview = not (args.output.exists() and published.exists() and args.output.samefile(published)) and args.output != published
    if preview and any(folder.exists() and parent.exists() and parent.samefile(folder)
                       for folder in (Path(DATA), Path(ROOT) / "exports") for parent in args.output.parents):
        parser.error("Write previews outside data/ and exports/, which hold published files.")
    if not args.legacy_discovery:
        registry = Path(DATA) / "researchers.json"
        if not registry.exists():
            parser.error("data/researchers.json is missing. Restore it, or choose --legacy-discovery explicitly.")
        from pipeline.unified_recount import last_complete_year

        with published.open(encoding="utf-8") as handle:
            window = json.load(handle)["years"]
        partial = bool(args.name or args.ids or args.limit is not None)
        start_year = args.start_year if args.start_year is not None else window[0]
        end_year = args.end_year if args.end_year is not None else (
            window[-1] if partial else max(window[-1], last_complete_year()))
        if partial and not preview and (start_year, end_year) != (window[0], window[-1]):
            parser.error("Refreshing selected researchers cannot change the published window, because everyone else "
                         "would become incomplete. Refresh the full roster, or preview with --output.")
        selected = []
        for name in args.name or []:
            selected.extend(["--name", name])
        for researcher_id in args.ids or []:
            selected.extend(["--id", researcher_id])
        if args.limit is not None:
            selected.extend(["--limit", str(args.limit)])
        if args.full:
            selected.append("--force")
        accepted = [value for researcher_id in args.accept_losses_for for value in ("--accept-losses-for", researcher_id)]
        evidence = Path(DATA) / "publications.sqlite3"
        sidecar = args.output.with_name(args.output.stem + ".evidence.sqlite3")
        try:
            with preview_evidence(evidence, sidecar) if preview else contextlib.nullcontext(evidence) as database:
                common = ["--registry", str(registry), "--database", str(database),
                          "--start-year", str(start_year), "--end-year", str(end_year)]
                log("unified all-journal recount (HHMI and non-HHMI use the same rules)")
                run_module("pipeline.unified_recount", *common, *selected)
                log("publishing registry-linked snapshot")
                run_module("pipeline.snapshot", *common, "--input", str(published), "--output", str(args.output),
                           *accepted, *(["--accept-losses"] if args.accept_losses else []))
        except FileExistsError as error:
            parser.error(f"Another preview is using {error.filename}. If none is running, an earlier one was interrupted: "
                         "delete that folder and try again.")
        if not preview:
            run("make_exports.py")
        log("DONE")
        return 0
    if args.name or args.ids or args.limit is not None or args.start_year is not None or args.end_year is not None:
        parser.error("Selected researchers/windows require the unified registry pipeline, not legacy discovery.")
    if preview:
        parser.error("Preview output paths require the unified registry pipeline.")
    import discover

    os.makedirs(DATA, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".discovery-", dir=DATA) as staging:
        for inst in discover.INST:
            log(f"discovery: {inst}")
            run("discover.py", inst, cwd=staging)
        for inst in discover.INST:
            filename = f"disc_{inst.replace(' ', '_')}.json"
            os.replace(os.path.join(staging, filename), os.path.join(DATA, filename))
    aggregate()

    if args.full:
        for cache in ("cand_noncns.json", "enrich.json", "awards_enrich.json", "labstart.json"):
            path = os.path.join(DATA, cache)
            if os.path.exists(path):
                os.remove(path)
    for script, message in (
        ("cand_noncns.py", "non-CNS for established candidates"),
        ("enrich.py", "career proxies and non-CNS for rising candidates"),
        ("orcid_start.py", "ORCID employment proxies and full names"),
        ("build_awards.py", "compiling award recipients"),
        ("awards_ingest.py", "enriching award recipients"),
    ):
        log(message)
        run(script)
    log("per-person CNS / Neuron+NatNeuro / eLife recount")
    run("recount.py", *(("--force",) if args.full else ()))
    if args.hhmi:
        log("refreshing HHMI legacy tallies")
        run("pm_all2.py")
        run("noncns_all.py")
    log("building neuro_stats.json")
    run("build_dataset.py", DATA, os.path.join(ROOT, "neuro_stats.json"))
    log("writing exports/*.csv")
    run("make_exports.py")
    log("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
