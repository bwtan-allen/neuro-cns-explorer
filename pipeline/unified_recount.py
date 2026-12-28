"""All-journal last-author evidence using stable identities and one counting policy.

python -m pipeline.unified_recount --name 'Xiaowei Zhuang' --database /tmp/review.sqlite3
"""
import argparse
import datetime
import re
import string
from collections import Counter
from pathlib import Path

from . import person_cns as pubmed
from .evidence import DEFAULT_DATABASE, EvidenceStore
from .inst_keywords import ROSTER_LABELS, keywords_for
from .profiles import DEFAULT_REGISTRY, load_registry, matching_fingerprint, normalize, normalize_orcid
from .taxonomy import classify, retag_paper


METHOD_VERSION = 4
DEFAULT_START_YEAR = 2016
NAMESAKES_PER_YEAR = 20
PUBLICATION_LAG_YEARS = 5
REPAIR_ROUNDS = 5
BAD_TYPES = pubmed.BAD_PUBTYPES | {"preprint"}
COUNT_POLICY = (
    "All journals; last personal author (consortium names closing a byline are skipped); affiliation-scoped query plus "
    "full-name queries at any institution for names that are not too common; compatible given-name components "
    "with at least one shared full component plus a known affiliation in one of the last author's own addresses, "
    "linked ORCID, or source-backed override; electronic year preferred; Journal Article required; "
    "commentary/notices/retractions/preprints excluded."
)


def last_complete_year():
    return datetime.date.today().year - 1


def given_components(value):
    return [normalize(part).replace(" ", "") for part in re.split(r"[\s.]+", value) if normalize(part)]


def has_full_given_name(value):
    return any(len(part) > 1 for part in given_components(value))


def given_relation(expected, observed):
    expected_parts, observed_parts = given_components(expected), given_components(observed)
    if not expected_parts or not observed_parts:
        return "incomplete"
    if ("".join(expected_parts) == "".join(observed_parts)
            and has_full_given_name(expected) and has_full_given_name(observed)):
        return "matched"
    full_component = False
    for left, right in zip(expected_parts, observed_parts):
        if left == right:
            full_component |= len(left) > 1
        elif not ((len(left) == 1 or len(right) == 1) and left[0] == right[0]):
            return "conflict"
    return "matched" if full_component else "incomplete"


def abbreviates(short, full):
    """Whether given-name components are a shorter form of others, as 'David J' is of 'David Jeffrey'."""
    return short != full and len(short) <= len(full) and all(
        left == right or (len(left) == 1 and right.startswith(left)) for left, right in zip(short, full))


def alias_relations(aliases, observed):
    """Compare a published given name with each alias.

    An abbreviated alias cannot accept a name that its own fuller form contradicts: "David J." must not match
    David James when the profile also records David Jeffrey.
    """
    relations = [given_relation(alias["given"], observed) for alias in aliases]
    components = [given_components(alias["given"]) for alias in aliases]
    return [
        "conflict" if relation == "matched" and any(
            other_relation == "conflict" and abbreviates(own, other)
            for other, other_relation in zip(components, relations)
        ) else relation
        for own, relation in zip(components, relations)
    ]


def affiliation_terms(profile, year=None):
    """Distinctive institution phrases; given a year, skip affiliations that had clearly ended by then."""
    terms = []
    for affiliation in profile["affiliations"]:
        ended = affiliation.get("end_year")
        if year is not None and ended is not None and year > ended + PUBLICATION_LAG_YEARS:
            continue
        label = affiliation["institution"]
        for institution in ROSTER_LABELS.get(label, (label,)):
            for term in [institution, *keywords_for(institution, fallback=False)]:
                if normalize(term) and normalize(term) not in {"la jolla", "riverside", "california", "florida"}:
                    terms.append(term)
    return list(dict.fromkeys(terms))


def mentions(text, term):
    """Match a phrase from a word start, so 'emory' is not found in 'memory'.

    Only acronyms need a strict right edge; PubMed sometimes fuses addresses ("BerkeleyBerkeley").
    """
    phrase = normalize(term)
    edge = r"(?!\w)" if len(phrase) <= 4 else ""
    return re.search(r"(?<!\w)" + re.escape(phrase) + edge, normalize(text)) is not None


def known_affiliation(profile, paper):
    # Check each address separately; a phrase must not be assembled across two of them.
    addresses = [address for value in paper["last_author_affiliations"] for address in value.split(";")]
    terms = affiliation_terms(profile, paper["year"])
    return any(mentions(address, term) for address in addresses for term in terms)


def affiliation_clause(term):
    # PubMed's affiliation phrases stop at commas: "University of California, Berkeley"[ad] only finds addresses
    # written without one. decide() still requires the whole phrase in the last author's own address.
    parts = [part.strip() for part in term.split(",") if part.strip()]
    clause = " AND ".join(f'"{part}"[ad]' for part in parts)
    return f"({clause})" if len(parts) > 1 else clause


def query_for(profile, start_year, end_year):
    authors = []
    for alias in profile["aliases"]:
        given = alias["given"].strip()
        if has_full_given_name(given):
            # LAUT does not expand D to DJ automatically; the explicit prefix keeps middle initials.
            authors.append(f'"{alias["family"]} {given[0]}*"[LAUT]')
    clauses = []
    affiliations = affiliation_terms(profile)
    if authors and affiliations:
        author_query = " OR ".join(dict.fromkeys(authors))
        affiliation_query = " OR ".join(affiliation_clause(term) for term in affiliations)
        clauses.append(f'(({author_query}) AND ({affiliation_query}))')
    if profile["orcid"]["status"] == "source-backed":
        clauses.append(f'"{normalize_orcid(profile["orcid"]["value"])}"[AUID]')
    if not clauses:
        raise ValueError(f"{profile['name']}: a full given-name alias with known affiliations, or a source-backed ORCID, is required.")
    return f'({" OR ".join(clauses)}) AND ("{start_year}"[dp]:"{end_year}"[dp])'


def full_name_searches(profile, start_year, end_year):
    """Queries for last-author papers under each full name at any institution, with the review limit.

    Each name is searched separately so that one common alias cannot disable the others. A name matches alone or
    before a middle name or initial; a plain "Ye Li*" would also match Lixing and exceed the limit for no reason.
    A longer given name is also searched whole: "Sung Soo Kim" and "Richard S. Smith" are far rarer than their
    first names alone.
    """
    limit = NAMESAKES_PER_YEAR * (end_year - start_year + 1)
    queries = []
    for alias in profile["aliases"]:
        parts = alias["given"].replace(".", " ").split()
        first_full = next((index for index, part in enumerate(parts) if has_full_given_name(part)), None)
        for last in () if first_full is None else (first_full, len(parts) - 1):
            name = " ".join([alias["family"], *parts[:last + 1]])
            forms = ([name, *(f"{name} {letter}*" for letter in string.ascii_uppercase)] if has_full_given_name(parts[last])
                     else [f"{name}*"])
            forms = " OR ".join(f'"{form}"[FAU]' for form in forms)
            queries.append(f'"{alias["family"]} {parts[0][0]}*"[LAUT] AND ({forms}) '
                           f'AND ("{start_year}"[dp]:"{end_year}"[dp])')
    return [{"query": query, "limit": limit} for query in dict.fromkeys(queries)]


def search_full_names(profile, start_year, end_year):
    """Find papers the affiliation-scoped query cannot see, such as those from an unrecorded institution.

    decide() leaves them unresolved unless an address is known. The limit keeps very common names from flooding
    the review queue; it scales with the window so that adding a year rarely disables a search.
    """
    ids, searches = [], []
    for search in full_name_searches(profile, start_year, end_year):
        found = pubmed.esearch_within(search["query"], search["limit"])
        if found is None:
            raise RuntimeError(f"PubMed full-name search failed for {profile['name']}; previous evidence was retained.")
        matches, matched = found
        ids.extend(matched or [])
        searches.append({**search, "matches": matches, "used": matched is not None})
    return ids, searches


def search(profile, start_year, end_year):
    query = query_for(profile, start_year, end_year)
    try:
        ids = pubmed.esearch_all(query)
    except pubmed.SearchTooLarge:
        if start_year == end_year:
            raise pubmed.SearchTooLarge(f"{profile['name']}: even a one-year author search is too broad; curate identity aliases.")
        middle = (start_year + end_year) // 2
        left = search(profile, start_year, middle)
        right = search(profile, middle + 1, end_year)
        return list(dict.fromkeys(left + right))
    if ids is None:
        raise RuntimeError(f"PubMed search failed for {profile['name']}; previous evidence was retained.")
    return ids


def usable_identity(profile):
    """Without a full given name or a sourced ORCID, papers cannot be attributed and counts stay unknown."""
    return (any(has_full_given_name(alias["given"]) for alias in profile["aliases"])
            or profile["orcid"]["status"] == "source-backed")


def eligibility(paper, start_year, end_year):
    types = {value.casefold() for value in paper["publication_types"]}
    if types & BAD_TYPES or paper.get("retracted"):
        return "excluded", "excluded_publication_type_or_retraction"
    if "journal article" not in types:
        return "excluded", "not_indexed_as_journal_article"
    if re.match(r"^(?:author |publisher )?(?:correction|erratum|retraction)\s*:", paper["title"], re.I):
        return "excluded", "correction_notice"
    if paper["year"] is None:
        return "unresolved", "missing_publication_year"
    if not start_year <= paper["year"] <= end_year:
        return "excluded", "outside_publication_window"
    return None


def identity_decision(profile, paper):
    """What overrides, ORCID, and names decide on their own; None when a full name matches and the affiliation decides."""
    override = next((item for item in profile["paper_overrides"] if str(item["pmid"]) == paper["pmid"]), None)
    if override:
        if override["decision"] == "include" and not any(
            normalize(alias["family"]) == normalize(paper["last_author_family"])
            for alias in profile["aliases"]
        ):
            return "unresolved", "include_override_requires_last_author_family_alias"
        return ("included" if override["decision"] == "include" else "excluded"), "source_backed_override: " + override["reason"]
    orcid = profile["orcid"]
    identifiers = set()
    if orcid["status"] == "source-backed":
        target = normalize_orcid(orcid["value"])
        for identifier in paper["last_author_orcids"]:
            try:
                matched = normalize_orcid(identifier)
            except ValueError:
                warnings = paper.setdefault("metadata_warnings", [])
                warning = "Invalid last-author ORCID supplied by PubMed."
                if warning not in warnings:
                    warnings.append(warning)
                continue
            identifiers.add(matched)
        if identifiers == {target}:
            return "included", "last_author_orcid"
    aliases = [alias for alias in profile["aliases"]
               if normalize(alias["family"]) == normalize(paper["last_author_family"])]
    if not aliases:
        return "excluded", "different_last_author_family_name"
    relations = alias_relations(aliases, paper["last_author_given"])
    if "matched" not in relations and "incomplete" in relations:
        return "unresolved", "incomplete_given_name_metadata"
    if "matched" not in relations:
        return "excluded", "different_full_given_name"
    if identifiers:  # The same name with another ORCID; under another name, it is simply a co-author's paper.
        return "unresolved", "conflicting_last_author_orcid"
    return None


def decide(profile, paper, start_year, end_year):
    decided = eligibility(paper, start_year, end_year) or identity_decision(profile, paper)
    if decided:
        return decided
    if known_affiliation(profile, paper):
        return "included", "last_author_full_name_and_known_affiliation"
    return "unresolved", "full_name_matches_but_affiliation_unconfirmed"


def recount(profile, start_year, end_year):
    query = query_for(profile, start_year, end_year)
    ids = search(profile, start_year, end_year)
    name_ids, name_searches = search_full_names(profile, start_year, end_year)
    ids = list(dict.fromkeys([*ids, *name_ids, *(str(item["pmid"]) for item in profile["paper_overrides"])]))
    papers = []
    fetched_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    for index in range(0, len(ids), 200):
        batch = ids[index:index + 200]
        xml = pubmed.call("efetch.fcgi", {"db": "pubmed", "id": ",".join(batch), "retmode": "xml"}, "xml")
        if xml is None:
            raise RuntimeError(f"PubMed article retrieval failed for {profile['name']}; previous evidence was retained.")
        for paper in pubmed.parse_articles(xml, batch):
            decision, reason = decide(profile, paper, start_year, end_year)
            tags = classify(paper["title"], paper["mesh"], paper["keywords"])
            papers.append({**paper, **tags, "decision": decision, "reason": reason, "retrieved_at": fetched_at})
    missing_overrides = {str(item["pmid"]) for item in profile["paper_overrides"]} - {paper["pmid"] for paper in papers}
    if missing_overrides:
        raise ValueError(f"Override PMIDs are not available as PubMed article records: {', '.join(sorted(missing_overrides))}")
    return {
        "researcher_id": profile["id"], "query": query, "name_searches": name_searches,
        "start_year": start_year, "end_year": end_year,
        "method_version": METHOD_VERSION, "profile_fingerprint": matching_fingerprint(profile),
        "fetched_at": fetched_at, "papers": papers,
        "retrieved_records": len(ids), "parsed_article_records": len(papers),
        "omitted_non_article_records": len(ids) - len(papers),
        "count_policy": COUNT_POLICY,
    }


def same_queries(metadata, profile):
    window = metadata["start_year"], metadata["end_year"]
    saved = [{key: search[key] for key in ("query", "limit")} for search in metadata.get("name_searches", [])]
    try:
        return metadata.get("query") == query_for(profile, *window) and saved == full_name_searches(profile, *window)
    except ValueError:
        return False


def run_is_current(metadata, profile):
    """Whether a saved run used today's method, profile, and searches, and its shared articles are unchanged."""
    return (metadata.get("method_version") == METHOD_VERSION
            and metadata.get("profile_fingerprint") == matching_fingerprint(profile)
            and not metadata.get("shared_evidence_changed")
            and same_queries(metadata, profile))


def identity_contradicted(profile, papers):
    """Whether the profile's current names, ORCID, or overrides say that a counted paper is someone else's.

    An affiliation that no longer matches is not a contradiction: it only makes the saved search outdated. A paper
    saved without its author's name cannot be confirmed, so it counts as one.
    """
    unrecorded = {"last_author_family": "", "last_author_given": "", "last_author_orcids": []}
    decisions = (identity_decision(profile, {**unrecorded, **paper}) for paper in papers)
    return any(decision is not None and decision[0] != "included" for decision in decisions)


def reclassify(profile, result):
    """Reuse raw evidence only when the current query covers exactly the same input scope."""
    if result["method_version"] != METHOD_VERSION:
        raise ValueError("A changed retrieval method requires fresh PubMed evidence.")
    if not same_queries(result, profile):
        raise ValueError(f"{profile['name']}: changed query scope requires a fresh recount, not offline reclassification.")
    required = {str(item["pmid"]) for item in profile["paper_overrides"]}
    if not required <= {paper["pmid"] for paper in result["papers"]}:
        raise ValueError(f"{profile['name']}: newly referenced override papers require a fresh recount.")
    papers = []
    for original in result["papers"]:
        paper = retag_paper(original)
        decision, reason = decide(profile, paper, result["start_year"], result["end_year"])
        papers.append({**paper, "decision": decision, "reason": reason})
    # Every saved article was just decided again, so an earlier correction to a shared one is now accounted for.
    kept = {key: value for key, value in result.items() if key != "shared_evidence_changed"}
    return {
        **kept, "papers": papers, "profile_fingerprint": matching_fingerprint(profile),
        "count_policy": COUNT_POLICY,
        "reclassified_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }


def runs_to_repair(store, profiles):
    """People whose saved decisions predate a correction to an article they share with someone else."""
    return [key for key in store.outdated_runs() if key in profiles and usable_identity(profiles[key])]


def cache_current(metadata, profile, start_year, end_year, max_age_days=30):
    if not metadata or not run_is_current(metadata, profile):
        return False
    if metadata["start_year"] > start_year or metadata["end_year"] < end_year:
        return False
    # A wider search that skipped a common name does not cover a narrower one that would have fit the limit.
    if ((metadata["start_year"], metadata["end_year"]) != (start_year, end_year)
            and any(not search["used"] for search in metadata.get("name_searches", []))):
        return False
    try:
        fetched_at = datetime.datetime.fromisoformat(metadata.get("fetched_at", ""))
    except (ValueError, TypeError):
        return False
    if fetched_at.tzinfo is None:
        return False
    now = datetime.datetime.now(datetime.timezone.utc)
    if fetched_at.year <= end_year < now.year:  # Searched before that year was over, so its last papers are missing.
        return False
    return datetime.timedelta(0) <= now - fetched_at < datetime.timedelta(days=max_age_days)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--name", action="append", help="Exact registry name; ambiguous names require --id.")
    parser.add_argument("--id", action="append", dest="ids", help="Stable researcher ID.")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--start-year", type=int, default=DEFAULT_START_YEAR)
    parser.add_argument("--end-year", type=int, default=last_complete_year(),
                        help="Default: the last complete calendar year.")
    parser.add_argument("--max-age-days", type=int, default=30)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reclassify-only", action="store_true",
                        help="Re-evaluate existing raw evidence without network calls; changed queries require a fresh recount.")
    args = parser.parse_args(argv)
    if not 1800 <= args.start_year <= args.end_year <= datetime.date.today().year:
        parser.error("Choose a valid publication window, ending no later than the current year.")
    if args.limit is not None and args.limit < 1 or args.max_age_days < 0:
        parser.error("Limit must be positive and cache age cannot be negative.")
    registry = load_registry(args.registry)
    profiles = registry["profiles"]
    selected = list(profiles) if not args.ids and not args.name else list(args.ids or [])
    if any(researcher_id not in profiles for researcher_id in selected):
        parser.error("An unknown researcher ID was selected.")
    for name in args.name or []:
        matches = [key for key, profile in profiles.items() if profile["name"] == name]
        if len(matches) != 1:
            parser.error(f"Name {name!r} has {len(matches)} registry matches; choose an exact --id.")
        selected.extend(matches)
    selected = list(dict.fromkeys(selected))
    if args.limit:
        selected = selected[:args.limit]
    if args.dry_run:
        for researcher_id in selected:
            print(researcher_id, profiles[researcher_id]["name"])
        return 0
    completed = 0
    skipped = 0
    with EvidenceStore(args.database) as store:
        pending = selected
        for attempt in range(1 + REPAIR_ROUNDS):
            for researcher_id in pending:
                profile = profiles[researcher_id]
                if not usable_identity(profile):
                    if args.ids or args.name:
                        raise ValueError(f"{profile['name']}: curate a full given-name alias or linked ORCID before recounting.")
                    print(f"NEEDS IDENTITY REVIEW: {profile['name']} ({researcher_id}); retained as legacy, not counted as zero.",
                          flush=True)
                    skipped += 1
                    continue
                if args.reclassify_only:
                    existing = store.result(researcher_id)
                    if existing is None:
                        print(f"NEEDS INITIAL FETCH: {profile['name']} ({researcher_id}); no evidence to reclassify.", flush=True)
                        skipped += 1
                        continue
                    store.save(researcher_id, reclassify(profile, existing))
                    completed += 1
                    continue
                start_year, end_year = args.start_year, args.end_year
                metadata = store.metadata(researcher_id)
                if attempt:
                    start_year, end_year = metadata["start_year"], metadata["end_year"]
                elif not args.force and cache_current(metadata, profile, start_year, end_year, args.max_age_days):
                    continue
                result = recount(profile, start_year, end_year)
                store.save(researcher_id, result)
                counts = Counter(paper["decision"] for paper in result["papers"])
                completed += 1
                print(f"{profile['name']}: {dict(counts)}", flush=True)
            if args.reclassify_only:
                break
            # A correction to a shared article can outdate a decision saved for someone else, so count them again too.
            pending = runs_to_repair(store, profiles)
            if not pending:
                break
        else:
            raise RuntimeError("Shared articles kept changing while they were counted, so some saved decisions are outdated: "
                               f"{', '.join(profiles[key]['name'] for key in pending)}. Run the refresh again.")
    print(f"Unified evidence updated for {completed} researchers; {skipped} skipped (see explicit reasons above).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
