"""Project publication windows and publish registry-linked, evidence-backed snapshots."""
import argparse
import copy
import datetime
import json
import re
from collections import Counter
from pathlib import Path

from .data_quality import audit_dataset, count_available
from .evidence import DEFAULT_DATABASE, EvidenceStore
from .profiles import (
    DEFAULT_REGISTRY, institution_name, load_registry, matching_fingerprint, normalize_orcid, profile_for, research_context,
)
from .storage import write_json
from .taxonomy import TAG_METHOD_VERSION, retag_paper
from .unified_recount import METHOD_VERSION, identity_contradicted, run_is_current, runs_to_repair, usable_identity


PREFIXES = ("cns", "noncns", "fieldtier", "elife")
INSTITUTION_WORDS = re.compile(r"universi|institut|college|hospital|campus|laborator|cent(?:er|re)|school", re.I)
ROOT = Path(__file__).resolve().parents[1]


def window_record(record, years):
    """Recompute every displayed total for the selected years; null stays unknown."""
    row = copy.deepcopy(record)
    years = [str(year) for year in years]
    for prefix in PREFIXES:
        source = row.get(f"{prefix}_by_year", {})
        original_total = record.get(f"{prefix}_total")
        if (original_total is not None and source and all(value is not None for value in source.values())
                and original_total != sum(source.values())):
            note = f"{prefix}: source total {original_total} differs from its saved annual sum {sum(source.values())}."
            notes = row.setdefault("source_review_notes", [])
            if note not in notes:
                notes.append(note)
        if not row.get("yearly_coverage_explicit") and not count_available(row, prefix):
            source = {}
        annual = {year: source.get(year) for year in years}
        available = all(value is not None for value in annual.values())
        row[f"{prefix}_by_year"] = annual
        row[f"{prefix}_total"] = sum(annual.values()) if available else None
        if prefix in ("cns", "noncns"):
            row[f"{prefix}_available"] = available
    row["fieldjournals_available"] = row["fieldtier_total"] is not None and row["elife_total"] is not None
    row["cns_gap_years"] = [year for year in years if row["cns_by_year"][year] == 0] if row["cns_available"] else None
    row["cns_years_covered"] = (len(years) - len(row["cns_gap_years"])) if row["cns_available"] else None
    row["publications"] = [retag_paper(paper) for paper in row.get("publications", []) if str(paper["year"]) in years]
    row["excluded_publications"] = [paper for paper in row.get("excluded_publications", [])
                                    if paper.get("year") is None or str(paper["year"]) in years]
    row["unresolved_papers"] = sum(paper.get("decision") == "unresolved" for paper in row["excluded_publications"])
    row["topics"] = sorted({tag for paper in row["publications"] for tag in paper.get("topics", [])})
    row["methods"] = sorted({tag for paper in row["publications"] for tag in paper.get("methods", [])})
    row.pop("organisms", None)
    row["paper_species_mentions"] = sorted({tag for paper in row["publications"] for tag in paper.get("species_mentions", [])})
    row["tag_method_version"] = TAG_METHOD_VERSION
    end_year = int(years[-1])
    profile = row.get("profile", {})
    row.update(research_context(profile))
    career = profile.get("career", {}).get("lab_start_year", {})
    verified = career.get("status") == "source-backed" and career.get("value") is not None
    row["lab_start_verified"] = verified
    row["active_years_in_window"] = None
    row["cns_per_active_year"] = None
    if verified:
        start = career["value"]
        row["lab_start_year"] = start
        row["lab_age"] = max(0, end_year - start) if start <= end_year else None
        row["lab_age_source"] = "source-backed independent-lab start"
        active = sum(int(year) >= start for year in years)
        row["active_years_in_window"] = active
        if active and row["cns_total"] is not None:
            row["cns_per_active_year"] = round(
                sum(value for year, value in row["cns_by_year"].items() if int(year) >= start) / active, 2
            )
    else:
        proxies = profile.get("career_proxies") or row.get("career_proxies") or {
            "orcid_employment_year": record.get("lab_start_year"),
            "first_senior_paper_year": record.get("first_senior_paper_yr"),
        }
        row["career_proxies"] = copy.deepcopy(proxies)
        row["lab_start_year"] = None
        start = proxies.get("orcid_employment_year") or proxies.get("first_senior_paper_year")
        row["lab_age"] = end_year - start if start is not None and start <= end_year else None
        row["lab_age_source"] = ("ORCID employment (unverified)" if proxies.get("orcid_employment_year")
                                 else "first-paper proxy" if start is not None else "")
    row["career_reference_year"] = end_year
    row["yearly_coverage_explicit"] = True
    if row.get("publication_model") == "unified-papers" and row.get("count_method_version") != METHOD_VERSION:
        row["evidence_needs_refresh"] = True
    return row


def year_is_partial(records, year):
    """Whether the year is still running, or a saved search that covers it ran before it was over."""
    return year == datetime.date.today().year or any(
        int(record["count_fetched_at"][:4]) <= year <= record["count_coverage"]["end_year"]
        for record in records if record.get("count_fetched_at") and record.get("count_coverage"))


def project_snapshot(snapshot, start_year=None, end_year=None):
    years = snapshot["years"]
    start_year = years[0] if start_year is None else start_year
    end_year = years[-1] if end_year is None else end_year
    selected = [year for year in years if start_year <= year <= end_year]
    if not selected or start_year not in years or end_year not in years:
        raise ValueError("The selected window must be within the published snapshot.")
    return {**snapshot, "years": selected, "records": [window_record(record, selected) for record in snapshot["records"]],
            "career_reference_year": selected[-1], "partial_calendar_year": year_is_partial(snapshot["records"], selected[-1])}


def profile_record(record, profile):
    row = copy.deepcopy(record)
    row["researcher_id"] = profile["id"]
    row["name"] = profile["name"]
    row["profile"] = copy.deepcopy(profile)
    row.update(research_context(profile))
    current_year = datetime.date.today().year
    current = [item["institution"] for item in profile["affiliations"]
               if item.get("current") is True and item["status"] == "source-backed"
               and (item.get("start_year") is None or item["start_year"] <= current_year)
               and (item.get("end_year") is None or item["end_year"] >= current_year)]
    row["current_institution"] = "; ".join(current) if current else None
    row["institution"] = row["current_institution"] or "; ".join(
        dict.fromkeys(institution_name(label) for label in record["institution"].split(";") if label.strip())
    )
    row["institution_status"] = "source-backed current profile" if current else "unreviewed roster label"
    row["identity_status"] = profile["identity"]["status"]
    faculty = profile["career"]["faculty_appointment_year"]
    row["faculty_appointment_year"] = faculty["value"] if faculty["status"] == "source-backed" else None
    row["faculty_appointment_status"] = faculty["status"]
    row["orcid"] = profile["orcid"]["value"] if profile["orcid"]["status"] == "source-backed" else None
    row["hhmi_status"] = profile["hhmi"]["value"]
    row["hhmi_source_status"] = profile["hhmi"]["status"]
    row["awards"] = [{"award": item["value"], "year": item.get("year"), "status": item["status"],
                      "sources": item["sources"]} for item in profile["awards"] if item["value"]]
    row["award_names"] = ", ".join(sorted({item["award"] for item in row["awards"]}))
    row["n_awards"] = len(row["awards"])
    row["publication_model"] = row.get("publication_model", "legacy-aggregates")
    return row


def last_author_orcids(paper):
    found = set()
    for identifier in paper["last_author_orcids"]:
        try:
            found.add(normalize_orcid(identifier))
        except ValueError:
            continue
    return found


def recall_evidence(decisions, result):
    """What the whole saved search suggests may be missing; independent of the window a reader selects."""
    counted_orcids = set().union(*(last_author_orcids(paper) for paper in decisions if paper["decision"] == "included"))
    elsewhere = [paper for paper in decisions if paper["reason"] == "full_name_matches_but_affiliation_unconfirmed"
                 and any(address.strip() for address in paper["last_author_affiliations"])]
    institutions = Counter(
        name for paper in elsewhere for name in {
            part.strip(" .") for address in paper["last_author_affiliations"] for part in re.split(r"[,;]", address)
        } if INSTITUTION_WORDS.search(name)
    )
    return {
        "included": sum(paper["decision"] == "included" for paper in decisions),
        "unrecorded_institution_papers": len(elsewhere),
        "unrecorded_sharing_orcid": sum(bool(last_author_orcids(paper) & counted_orcids) for paper in elsewhere),
        "unrecorded_institutions": [name for name, _ in sorted(institutions.items(), key=lambda item: (-item[1], item[0]))[:3]],
        "name_searches": result.get("name_searches", []),
        "start_year": result["start_year"], "end_year": result["end_year"],
    }


def with_evidence(record, profile, result, years):
    """Attach a saved run with the decisions made when it was fetched or explicitly reclassified.

    Deciding again here would apply today's profile and rules to a search that never looked for today's candidates.
    """
    row = copy.deepcopy(record)
    if record.get("publication_model") == "unresolved-identity":
        row.pop("identity_warning", None)
    covered = {year for year in years if result["start_year"] <= year <= result["end_year"]}
    decisions = [{**retag_paper(paper), "match": paper["reason"], "given_name_warning": ""} for paper in result["papers"]]
    included = [paper for paper in decisions if paper["decision"] == "included"]
    by_tier = Counter((paper["tier"], paper["year"]) for paper in included)
    for prefix, tiers in (("cns", ("cns",)), ("noncns", ("field", "elife", "other")),
                           ("fieldtier", ("field",)), ("elife", ("elife",))):
        row[f"{prefix}_by_year"] = {
            str(year): sum(by_tier[tier, year] for tier in tiers) if year in covered else None for year in years
        }
        values = row[f"{prefix}_by_year"].values()
        row[f"{prefix}_total"] = sum(values) if all(value is not None for value in values) else None
    row.pop("source_review_notes", None)
    row["publications"] = included
    review_fields = ("pmid", "year", "journal", "title", "last_author", "decision", "reason",
                     "url", "doi", "publication_types", "match")
    row["excluded_publications"] = [
        {key: paper[key] for key in (*review_fields, *(["last_author_affiliations"] if paper["decision"] == "unresolved" else []))}
        for paper in decisions if paper["decision"] != "included"
    ]
    row["recall_evidence"] = recall_evidence(decisions, result)
    row["count_source"] = "unified_pubmed(full-name/affiliation-or-ORCID)"
    row["count_method_version"] = result["method_version"]
    row["count_fetched_at"] = result["fetched_at"]
    row["count_query"] = result["query"]
    row["count_policy"] = result["count_policy"]
    row["count_coverage"] = {"start_year": result["start_year"], "end_year": result["end_year"]}
    row["evidence_needs_refresh"] = not run_is_current(result, profile)
    row["publication_model"] = "unified-papers"
    row["yearly_coverage_explicit"] = True
    return window_record(row, years)


def published_run_is_current(record, profile):
    """run_is_current() for a rebuild without the evidence database; whatever the record does not carry is outdated."""
    try:
        return not record["evidence_needs_refresh"] and run_is_current({
            **record["count_coverage"], "method_version": record["count_method_version"], "query": record["count_query"],
            "name_searches": record["recall_evidence"]["name_searches"],
            "profile_fingerprint": matching_fingerprint(record["profile"]),
        }, profile)
    except KeyError:
        return False


def build_snapshot(source, registry, store=None, start_year=None, end_year=None):
    if not source["records"]:
        raise ValueError("The source roster is empty; refusing to replace the published snapshot.")
    start_year = source["years"][0] if start_year is None else start_year
    end_year = source["years"][-1] if end_year is None else end_year
    if not 1800 <= start_year <= end_year <= datetime.date.today().year:
        raise ValueError("Invalid publication window.")
    waiting = runs_to_repair(store, registry["profiles"]) if store is not None else []
    if waiting:
        raise ValueError("Shared articles were corrected after these people were counted, so their saved decisions may be wrong: "
                         f"{', '.join(registry['profiles'][key]['name'] for key in waiting)}. Run the refresh again.")
    years = list(range(start_year, end_year + 1))
    records = []
    for record in source["records"]:
        profile = profile_for(record, registry)
        row = profile_record(record, profile)
        usable = usable_identity(profile)
        result = store.result(profile["id"]) if store is not None else None
        if result is not None:
            counted = [paper for paper in result["papers"] if paper["decision"] == "included"]
        elif record.get("publication_model") == "unified-papers":
            counted = record.get("publications", [])
            row["evidence_needs_refresh"] = not published_run_is_current(record, profile)
        else:
            counted = []
        # Papers counted under an identity that the profile has since dropped may belong to someone else, so the
        # counts stay unknown until the person is counted under the corrected one.
        if not usable or identity_contradicted(profile, counted):
            result = None
            if "legacy_counts" not in row:
                row["legacy_counts"] = {
                    key: copy.deepcopy(value) for key, value in record.items()
                    if key == "count_source" or any(key in (f"{prefix}_total", f"{prefix}_by_year") for prefix in PREFIXES)
                }
            for prefix in PREFIXES:
                row[f"{prefix}_by_year"] = {str(year): None for year in years}
                row[f"{prefix}_total"] = None
            row["publications"] = []
            row["excluded_publications"] = []
            for field in ("count_query", "count_policy", "count_coverage", "recall_evidence", "evidence_needs_refresh"):
                row.pop(field, None)
            row["count_method_version"] = None
            row["count_fetched_at"] = None
            row["count_source"] = "unresolved identity; legacy aggregates archived"
            row["publication_model"] = "unresolved-identity"
            row["yearly_coverage_explicit"] = True
            row["identity_warning"] = (
                "The profile's name, ORCID, or paper overrides changed and no longer support every counted paper; "
                "counts are unavailable until this person is counted again." if usable else
                "No usable full given-name alias or sourced ORCID; legacy counts are archived, not treated as established matches.")
        records.append(with_evidence(row, profile, result, years) if result is not None else window_record(row, years))
    snapshot = {
        **source, "years": years, "records": records, "schema_version": 4, "tag_method_version": TAG_METHOD_VERSION,
        "generated": datetime.date.today().isoformat(),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "authorship_measure": "last-author matches, not verified corresponding authorship",
        "career_reference_year": end_year, "partial_calendar_year": year_is_partial(records, end_year),
    }
    snapshot["coverage"] = {
        "registered": len(records),
        "unified_evidence": sum(record["publication_model"] == "unified-papers" for record in records),
        "source_backed_identities": sum(record["identity_status"] == "source-backed" for record in records),
        "source_backed_lab_starts": sum(record.get("lab_start_verified", False) for record in records),
        "source_backed_award_claims": sum(
            award["status"] == "source-backed" for record in records for award in record.get("awards", [])
        ),
        "source_backed_contribution_profiles": sum(bool(record["contribution_titles"]) for record in records),
        "contribution_profiles_reviewed": sum(
            bool(record["contribution_titles"]) or bool(record["profile"].get("contribution_review"))
            for record in records
        ),
        "contribution_profiles_needing_review": sum(
            record["profile"].get("contribution_review", {}).get("status") == "needs-review"
            for record in records
        ),
        "source_backed_model_profiles": sum(bool(record["model_organisms"]) for record in records),
    }
    issues = audit_dataset(snapshot)
    fatal = {"duplicate_pmid", "paper_evidence_mismatch"}
    if any(issue["Code"] in fatal or issue["Code"].endswith("_total_mismatch") for issue in issues):
        raise ValueError("Counts or saved paper evidence disagree; the published snapshot was not replaced.")
    return snapshot


def counted_pmids(snapshot, years):
    return {
        record["researcher_id"]: {paper["pmid"] for paper in record.get("publications", []) if paper["year"] in years}
        for record in snapshot["records"] if record.get("publication_model") == "unified-papers"
    }


def check_retention(previous, current, accepted=()):
    """Refuse to publish when previously counted papers vanish on a scale that corrections do not explain.

    Totals cannot show this: gains elsewhere hide one person's collapse, and losing every paper of everyone with
    a handful of papers barely moves the sum. So compare the counted PMIDs person by person over shared years.
    Accepted researcher IDs are reviewed corrections; their losses are printed and everyone else stays protected.
    """
    years = set(previous["years"]) & set(current["years"])
    before, after = counted_pmids(previous, years), counted_pmids(current, years)
    names = {record.get("researcher_id"): record["name"] for record in previous["records"]}
    lost = {key: pmids - after.get(key, set()) for key, pmids in before.items()}
    print(f"Counted papers versus the previous snapshot over {len(years)} shared years: "
          f"{sum(len(pmids - before.get(key, set())) for key, pmids in after.items())} gained, "
          f"{sum(map(len, lost.values()))} lost.")
    for key in accepted:
        print(f"  Accepted after review: {names.get(key, key)}, {len(lost.get(key, ()))} lost.")
    checked = {key: pmids for key, pmids in before.items() if key not in accepted}
    lost_total = sum(len(lost[key]) for key in checked)
    problems = []
    if lost_total > 0.05 * sum(map(len, checked.values())):
        problems.append(f"{lost_total} previously counted papers are gone")
    collapsed = [f"{names[key]} ({key})" for key, pmids in checked.items() if len(pmids) >= 5 and 2 * len(lost[key]) > len(pmids)]
    if collapsed:
        problems.append(f"more than half of the papers are gone for {', '.join(collapsed[:10])}")
    emptied = [f"{names[key]} ({key})" for key, pmids in checked.items() if pmids and not after.get(key)]
    if len(emptied) > 0.01 * len(before):
        problems.append(f"{len(emptied)} researchers fell to zero, including {', '.join(emptied[:10])}")
    if sum(map(len, before.values())) >= 20 * len(years):
        for year in sorted(set(current["years"]) - set(previous["years"])):
            searched = sum((record.get("cns_by_year") or {}).get(str(year)) is not None for record in current["records"])
            if 2 * searched > len(before) and not any(counted_pmids(current, {year}).values()):
                problems.append(f"nobody has a counted paper in the added year {year}")
    if problems:
        raise ValueError(f"Refusing to publish: {'; '.join(problems)}. Check the PubMed searches. For a reviewed "
                         "correction to one person, rerun with --accept-losses-for and that researcher ID.")


def check_coverage(previous, current):
    """Refuse to replace known totals with a window that was not searched for everyone, or with a smaller roster."""
    kept = {record["researcher_id"] for record in current["records"]
            if record["cns_total"] is not None or record["publication_model"] == "unresolved-identity"}
    lost = [record["name"] for record in previous["records"]
            if record.get("researcher_id") and record.get("cns_total") is not None and record["researcher_id"] not in kept]
    if lost:
        raise ValueError(f"Refusing to publish: {len(lost)} researchers would lose their totals, including {', '.join(lost[:5])}. "
                         f"They are missing from the input or were not searched for all of {current['years'][0]}-"
                         f"{current['years'][-1]}. Refresh the full roster for that window, or write a preview to a new path.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "neuro_stats.json")
    parser.add_argument("--output", type=Path, default=ROOT / "neuro_stats.json")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--database", type=Path,
                        help="Default: data/publications.sqlite3 or, without that file, the papers saved in --input.")
    parser.add_argument("--start-year", type=int)
    parser.add_argument("--end-year", type=int)
    parser.add_argument("--accept-losses-for", action="append", default=[], metavar="ID",
                        help="Researcher ID whose lost papers were reviewed; everyone else stays protected.")
    parser.add_argument("--accept-losses", action="store_true",
                        help="Skip the check for everyone; only for a reviewed change to the counting method.")
    args = parser.parse_args(argv)
    if args.database is not None and not args.database.exists():
        parser.error(f"There is no evidence database at {args.database}.")
    database = args.database or DEFAULT_DATABASE
    with args.input.open(encoding="utf-8") as handle:
        source = json.load(handle)
    registry = load_registry(args.registry)
    if database.exists():
        with EvidenceStore(database, readonly=True) as store:
            snapshot = build_snapshot(source, registry, store, args.start_year, args.end_year)
    else:
        snapshot = build_snapshot(source, registry, None, args.start_year, args.end_year)
    # Protect whatever is being replaced, which is not necessarily the input.
    previous = source
    if args.output.exists():
        with args.output.open(encoding="utf-8") as handle:
            previous = json.load(handle)
        check_coverage(previous, snapshot)
    if not args.accept_losses:
        check_retention(previous, snapshot, args.accept_losses_for)
    write_json(args.output, snapshot)
    print(f"Published {len(snapshot['records'])} registry-linked records; coverage: {snapshot['coverage']}")


if __name__ == "__main__":
    main()
