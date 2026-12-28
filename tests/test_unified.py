import contextlib
import copy
import datetime
import http.client
import json
import sqlite3
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from fixtures import record, snapshot
from pipeline.data_quality import audit_dataset
from pipeline.evidence import EvidenceStore
from pipeline.profiles import claim, matching_fingerprint, migrate
from pipeline.inst_keywords import keywords_for
from pipeline.snapshot import build_snapshot, check_coverage, check_retention, main as snapshot_main, project_snapshot
from pipeline.storage import write_json
from pipeline.taxonomy import classify
from pipeline import unified_recount as unified


SOURCE = {"url": "https://example.org/fixture", "accessed": "2026-09-04", "supports": "Synthetic fixture claim"}


def paper(pmid="1", tier="cns", year=2019, **overrides):
    value = {
        "pmid": pmid, "title": "Mouse neural circuits imaged with calcium imaging",
        "journal": "Science", "journal_abbreviation": "Science", "doi": "",
        "tier": tier, "year": year, "electronic_year": year, "print_year": year,
        "publication_types": ["Journal Article"], "retracted": False,
        "last_author": "Xiaowei Zhuang", "last_author_given": "Xiaowei",
        "last_author_family": "Zhuang", "last_author_initials": "X",
        "last_author_affiliations": ["Harvard University, Cambridge, MA"],
        "last_author_orcids": [], "mesh": ["Mice", "Neurons"], "keywords": [],
        "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/", "retrieved_at": "2026-09-04T00:00:00+00:00",
    }
    value.update(overrides)
    value.update(classify(value["title"], value["mesh"], value["keywords"]))
    return value


def result(profile, papers):
    decisions = []
    for item in papers:
        decision, reason = unified.decide(profile, item, 2019, 2020)
        decisions.append({**item, "decision": decision, "reason": reason})
    return {
        "researcher_id": profile["id"], "query": unified.query_for(profile, 2019, 2020),
        "name_searches": [{**search, "matches": len(papers), "used": True}
                          for search in unified.full_name_searches(profile, 2019, 2020)],
        "start_year": 2019, "end_year": 2020,
        "method_version": unified.METHOD_VERSION, "profile_fingerprint": matching_fingerprint(profile),
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "papers": decisions, "count_policy": "Synthetic all-journal fixture",
    }


class UnifiedTests(unittest.TestCase):
    def setUp(self):
        self.source = snapshot(record("Xiaowei Zhuang", "Harvard University"))
        self.registry = migrate(self.source)
        self.profile = next(iter(self.registry["profiles"].values()))

    def test_full_given_name_collision_is_excluded(self):
        self.assertEqual(unified.decide(self.profile, paper(last_author_given="Xiaoxi"), 2019, 2020),
                         ("excluded", "different_full_given_name"))

    def test_all_journal_tiers_use_the_same_matching_policy(self):
        for tier in ("cns", "field", "elife", "other"):
            with self.subTest(tier=tier):
                self.assertEqual(unified.decide(self.profile, paper(tier=tier), 2019, 2020)[0], "included")
                self.assertEqual(unified.decide(self.profile, paper(tier=tier, last_author_given="Xiaoxi"),
                                                2019, 2020)[0], "excluded")

    def test_missing_full_name_or_affiliation_remains_unresolved(self):
        self.assertEqual(unified.decide(self.profile, paper(last_author_given="X"), 2019, 2020)[0], "unresolved")
        self.assertEqual(unified.decide(self.profile, paper(last_author_affiliations=[]), 2019, 2020)[0], "unresolved")

    def test_explicit_aliases_can_resolve_a_name_variant(self):
        variant = paper(last_author_given="Wei")
        self.assertEqual(unified.decide(self.profile, variant, 2019, 2020)[0], "excluded")
        self.profile["aliases"].append({**claim("Wei Zhuang"), "given": "Wei", "family": "Zhuang"})
        self.assertEqual(unified.decide(self.profile, variant, 2019, 2020)[0], "included")

    def test_leading_initials_need_a_shared_full_given_component(self):
        for expected, observed, matched in (
            ("H. Robert", "H Robert", True), ("H. Robert", "Howard Robert", True),
            ("S. Lawrence", "S Lawrence", True), ("E. Josephine", "E Josephine", True),
            ("H. Robert", "H R", False), ("David J", "D John", False),
            ("David J", "David X", False), ("Li-Huei", "Li Huei", True),
        ):
            with self.subTest(expected=expected, observed=observed):
                self.assertEqual(unified.given_relation(expected, observed) == "matched", matched)

    def test_only_source_backed_orcid_bypasses_name_and_affiliation(self):
        self.profile["orcid"] = claim("0000-0002-1825-0097")
        candidate = paper(last_author_given="W", last_author_affiliations=[],
                          last_author_orcids=["0000-0002-1825-0097"])
        self.assertEqual(unified.decide(self.profile, candidate, 2019, 2020)[0], "excluded")
        self.profile["orcid"] = claim("0000-0002-1825-0097", "source-backed", [SOURCE])
        self.assertEqual(unified.decide(self.profile, candidate, 2019, 2020),
                         ("included", "last_author_orcid"))

    def test_conflicting_orcid_cannot_fall_back_to_a_weaker_name_match(self):
        self.profile["orcid"] = claim("0000-0002-1825-0097", "source-backed", [SOURCE])
        candidate = paper(last_author_orcids=["0000-0001-6175-3872"])
        self.assertEqual(unified.decide(self.profile, candidate, 2019, 2020),
                         ("unresolved", "conflicting_last_author_orcid"))
        coauthored = {**candidate, "last_author": "Ada Smith", "last_author_given": "Ada", "last_author_family": "Smith"}
        self.assertEqual(unified.decide(self.profile, coauthored, 2019, 2020),
                         ("excluded", "different_last_author_family_name"))

    def test_universal_eligibility_cannot_be_overridden(self):
        self.profile["paper_overrides"] = [{"pmid": "1", "decision": "include", "reason": "Fixture", "sources": [SOURCE]}]
        for candidate in (paper(year=2021), paper(retracted=True), paper(publication_types=["News"])):
            with self.subTest(candidate=candidate):
                self.assertEqual(unified.decide(self.profile, candidate, 2019, 2020)[0], "excluded")

    def test_biological_retraction_is_not_a_retraction_notice(self):
        self.assertEqual(unified.decide(self.profile, paper(title="Axon retraction in developing neurons"), 2019, 2020)[0],
                         "included")

    def test_query_uses_last_author_index_without_journal_restrictions(self):
        query = unified.query_for(self.profile, 2019, 2020)
        self.assertIn("[LAUT]", query)
        self.assertIn('"Zhuang X*"[LAUT]', query)
        self.assertIn('"Harvard University"[ad]', query)
        self.assertIn('"2019"[dp]:"2020"[dp]', query)
        self.assertNotIn("Science", query)

    def test_comma_separated_institutions_are_searched_by_segment(self):
        # PubMed affiliation phrases stop at commas, so the whole phrase misses the usual way of writing a UC campus.
        profile = next(iter(migrate(snapshot(record("Diana Bautista", "University of California, Berkeley")))["profiles"].values()))
        query = unified.query_for(profile, 2019, 2020)
        self.assertIn('("University of California"[ad] AND "Berkeley"[ad])', query)
        self.assertNotIn('"University of California, Berkeley"[ad]', query)
        bautista = {"last_author_given": "Diana M", "last_author_family": "Bautista"}
        for address, decision in (
            ("Department of Molecular and Cell Biology, University of California, Berkeley, CA", "included"),
            ("Helen Wills Neuroscience Institute, UC Berkeley, Berkeley, CA", "included"),
            ("University of California, Davis, CA; Berkeley Lab, Berkeley, CA", "unresolved"),
        ):
            with self.subTest(address=address):
                self.assertEqual(unified.decide(profile, paper(last_author_affiliations=[address], **bautista), 2019, 2020)[0],
                                 decision)
        split = paper(last_author_affiliations=["Office of the President, University of California", "Berkeley Lab"], **bautista)
        self.assertEqual(unified.decide(profile, split, 2019, 2020)[0], "unresolved")

    def test_annotated_roster_labels_resolve_to_real_institutions(self):
        profile = next(iter(migrate(snapshot(record("Hongjun Song", "Penn (←Hopkins)")))["profiles"].values()))
        terms = unified.affiliation_terms(profile)
        self.assertIn("University of Pennsylvania", terms)
        self.assertIn("Johns Hopkins University", terms)
        self.assertNotIn("Penn (←Hopkins)", terms)

    def test_renamed_and_differently_written_institutions_are_one_institution(self):
        for label, address in (
            ("UMass Medical School", "University of Massachusetts Chan Medical School, Worcester, MA"),
            ("Washington University in St. Louis", "Department of Biology, Washington University, St. Louis, MO"),
            ("University of Texas Southwestern Medical Center", "Department of Neuroscience, UT Southwestern, Dallas, TX"),
            ("Massachusetts Institute of Technology", "The Picower Institute for Learning and Memory, MIT, Cambridge, MA"),
        ):
            with self.subTest(label=label):
                self.profile["affiliations"][0]["institution"] = label
                self.assertEqual(unified.decide(self.profile, paper(last_author_affiliations=[address]), 2019, 2020)[0], "included")

    def test_institution_phrases_match_from_a_word_start(self):
        for text, term, matched in (
            ("Center for Learning and Memory", "Emory", False), ("Emory University", "Emory", True),
            ("Subcellular Structure Unit", "UBC", False), ("UBC, Vancouver", "UBC", True),
            ("University of California, BerkeleyBerkeley, CA", "University of California, Berkeley", True),
        ):
            with self.subTest(text=text):
                self.assertEqual(unified.mentions(text, term), matched)

    def test_long_ended_affiliation_does_not_confirm_a_later_paper(self):
        self.profile["affiliations"][0]["end_year"] = 2012
        self.assertEqual(unified.decide(self.profile, paper(year=2017), 2010, 2020)[0], "included")
        self.assertEqual(unified.decide(self.profile, paper(year=2018), 2010, 2020)[0], "unresolved")

    def test_short_alias_cannot_accept_what_the_fuller_alias_contradicts(self):
        self.profile["aliases"] = [{**claim("Richard S. Smith"), "given": "Richard S.", "family": "Smith"},
                                   {**claim("Richard Smith"), "given": "Richard", "family": "Smith"}]
        for given, decision in (("Richard S", "included"), ("Richard", "included"), ("Richard J H", "excluded")):
            with self.subTest(given=given):
                self.assertEqual(unified.decide(self.profile, paper(last_author_given=given, last_author_family="Smith"),
                                                2019, 2020)[0], decision)
        for aliases, observed, matched in (
            (("David Jeffrey", "David J."), "David James", False), (("David Jeffrey", "David J."), "David J", True),
            (("S. Thomas", "Stanley Thomas"), "Stephen Thomas", False), (("S. Thomas", "Stanley Thomas"), "S Thomas", True),
            (("Z. Josh", "Josh"), "Z Josh", True), (("X. William", "X William"), "X William", True),
        ):
            with self.subTest(aliases=aliases, observed=observed):
                relations = unified.alias_relations([{"given": given} for given in aliases], observed)
                self.assertEqual("matched" in relations, matched)

    def test_full_name_searches_match_the_name_itself_at_any_institution(self):
        self.profile["aliases"] = [{**claim("Li Ye"), "given": "Li", "family": "Ye"},
                                   {**claim("Sung Soo Ye"), "given": "Sung Soo", "family": "Ye"}]
        queries = [search["query"] for search in unified.full_name_searches(self.profile, 2019, 2020)]
        self.assertEqual(len(queries), 3)
        documented = {"aliases": [{"given": "Richard S.", "family": "Smith"}, {"given": "Richard", "family": "Smith"}]}
        broad, narrow = [search["query"] for search in unified.full_name_searches(documented, 2019, 2020)]
        self.assertIn('("Smith Richard"[FAU] OR', broad)
        self.assertIn('("Smith Richard S*"[FAU])', narrow)
        self.assertIn('"Ye L*"[LAUT] AND ("Ye Li"[FAU] OR "Ye Li A*"[FAU]', queries[0])
        self.assertNotIn('"Ye Li*"[FAU]', queries[0])
        self.assertIn('"Ye Sung Soo"[FAU]', queries[2])
        self.assertFalse(any("[ad]" in query for query in queries))

    def test_a_common_name_does_not_disable_the_search_for_another_alias(self):
        self.profile["aliases"] = [{**claim("Herbert Wu"), "given": "Herbert", "family": "Wu"},
                                   {**claim("Zheng Wu"), "given": "Zheng", "family": "Wu"}]
        answers = [{"esearchresult": {"count": "2", "idlist": ["1", "2"]}},
                   {"esearchresult": {"count": "41", "idlist": [str(number) for number in range(40)]}}]
        with mock.patch.object(unified.pubmed, "call", side_effect=answers):
            ids, searches = unified.search_full_names(self.profile, 2019, 2020)
        self.assertEqual(ids, ["1", "2"])
        self.assertEqual([(search["matches"], search["limit"], search["used"]) for search in searches],
                         [(2, 40, True), (41, 40, False)])

    def test_large_search_splits_and_deduplicates_boundary_papers(self):
        with mock.patch.object(unified.pubmed, "esearch_all", side_effect=[
            unified.pubmed.SearchTooLarge("fixture"), ["1"], ["1", "2"],
        ]):
            self.assertEqual(unified.search(self.profile, 2019, 2020), ["1", "2"])

    def test_dropped_connections_and_long_streaks_of_server_errors_are_retried(self):
        dropped, complete = mock.MagicMock(), mock.MagicMock()
        dropped.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"<Pub")
        complete.__enter__.return_value.read.return_value = b"<PubmedArticleSet/>"
        broken = urllib.error.HTTPError("https://example.org", 500, "Internal Server Error", None, None)
        with mock.patch("urllib.request.urlopen", side_effect=[dropped, *[broken] * 12, complete]), \
                mock.patch.object(unified.pubmed.time, "sleep"), mock.patch("sys.stderr"):
            self.assertEqual(unified.pubmed.call("efetch.fcgi", {"id": "1"}, "xml"), "<PubmedArticleSet/>")

    def test_retrieval_failure_does_not_return_successful_empty_result(self):
        with mock.patch.object(unified.pubmed, "esearch_all", return_value=["1"]), \
                mock.patch.object(unified.pubmed, "call", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "full-name search failed.*previous evidence"):
                unified.recount(self.profile, 2019, 2020)
            with mock.patch.object(unified.pubmed, "esearch_within", return_value=(0, [])):
                with self.assertRaisesRegex(RuntimeError, "article retrieval failed.*previous evidence"):
                    unified.recount(self.profile, 2019, 2020)

    def test_window_and_profile_changes_invalidate_cache(self):
        metadata = result(self.profile, [])
        self.assertTrue(unified.cache_current(metadata, self.profile, 2019, 2020))
        self.assertFalse(unified.cache_current(metadata, self.profile, 2019, 2021))
        self.assertTrue(unified.cache_current(metadata, self.profile, 2020, 2020))
        capped = copy.deepcopy(metadata)
        capped["name_searches"][0]["used"] = False
        self.assertTrue(unified.cache_current(capped, self.profile, 2019, 2020))
        self.assertFalse(unified.cache_current(capped, self.profile, 2020, 2020))
        self.assertFalse(unified.cache_current({**metadata, "shared_evidence_changed": True}, self.profile, 2019, 2020))
        updated = copy.deepcopy(self.profile)
        updated["affiliations"] = []
        self.assertFalse(unified.cache_current(metadata, updated, 2019, 2020))

    def test_offline_reclassification_preserves_retrieval_date(self):
        original = result(self.profile, [paper()])
        updated = unified.reclassify(self.profile, original)
        self.assertEqual(updated["fetched_at"], original["fetched_at"])
        self.assertIn("reclassified_at", updated)
        self.profile["affiliations"].append({**claim("MIT"), "institution": "Massachusetts Institute of Technology"})
        with self.assertRaisesRegex(ValueError, "fresh recount"):
            unified.reclassify(self.profile, original)

    def test_new_override_ids_require_retrieval_not_offline_relabeling(self):
        original = result(self.profile, [paper()])
        self.profile["paper_overrides"] = [{"pmid": "2", "decision": "exclude", "reason": "Fixture", "sources": [SOURCE]}]
        with self.assertRaisesRegex(ValueError, "fresh recount"):
            unified.reclassify(self.profile, original)

    def test_institution_aliases_do_not_guess_other_institutions(self):
        self.assertEqual(keywords_for("Smith College", fallback=False), [])
        self.assertIn("University of British Columbia", keywords_for("University of British Columbia", fallback=False))
        self.assertNotIn("Columbia University", keywords_for("University of British Columbia", fallback=False))
        self.assertNotIn("Massachusetts", keywords_for("University of Massachusetts Medical School", fallback=False))

    def test_taxonomy_does_not_infer_rat_from_rates(self):
        tags = classify("Firing rates in neural circuits")
        self.assertNotIn("Rat", tags["species_mentions"])
        self.assertIn("Mouse", classify("Mouse neuronal imaging")["species_mentions"])
        self.assertIn("Calcium imaging", classify("Calcium imaging of neurons")["methods"])


class EvidenceAndWindowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "evidence.sqlite3"
        self.source = snapshot(record("Xiaowei Zhuang", "Harvard University"))
        self.registry = migrate(self.source)
        self.profile = next(iter(self.registry["profiles"].values()))
        self.papers = [paper("1", "cns", 2019), paper("2", "field", 2019),
                       paper("3", "elife", 2020), paper("4", "other", 2020)]

    def publish(self):
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], result(self.profile, self.papers))
            return build_snapshot(self.source, self.registry, store)

    def test_one_ledger_derives_consistent_all_journal_counts(self):
        snapshot_data = self.publish()
        row = snapshot_data["records"][0]
        self.assertEqual(row["cns_total"], 1)
        self.assertEqual(row["noncns_total"], 3)
        self.assertEqual(row["fieldtier_total"], 1)
        self.assertEqual(row["elife_total"], 1)
        self.assertEqual(row["publication_model"], "unified-papers")
        self.assertFalse(any(issue["Severity"] == "Conflict" for issue in audit_dataset(snapshot_data)))

    def test_successful_identity_recount_clears_the_old_generated_warning(self):
        self.source["records"][0]["publication_model"] = "unresolved-identity"
        self.source["records"][0]["identity_warning"] = "No usable full given-name alias or sourced ORCID; legacy counts are archived."
        data = self.publish()
        self.assertNotIn("identity_warning", data["records"][0])
        self.assertEqual(data["records"][0]["publication_model"], "unified-papers")

    def test_publications_are_normalized_across_researcher_runs(self):
        second = copy.deepcopy(self.profile)
        second["id"] = "pi_" + "a" * 32
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], result(self.profile, [self.papers[0]]))
            store.save(second["id"], result(second, [self.papers[0]]))
            self.assertEqual(store.coverage(), {"researchers": 2, "publications": 1})

    def test_failed_update_rolls_back_metadata_and_matches(self):
        original = result(self.profile, [self.papers[0]])
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], original)
            broken = result(self.profile, [self.papers[1], self.papers[2]])
            broken["papers"][1]["title"] = object()
            with self.assertRaises(TypeError):
                store.save(self.profile["id"], broken)
            self.assertEqual(store.result(self.profile["id"])["papers"][0]["pmid"], "1")
            self.assertEqual(store.coverage(), {"researchers": 1, "publications": 1})

    def test_cached_organism_tags_are_upgraded_without_new_queries_or_dates(self):
        old = copy.deepcopy(self.papers[0])
        old.pop("tag_method_version")
        old.pop("species_mentions")
        old["organisms"] = ["Human", "Mouse"]
        old["mesh"] = ["Humans", "Mice"]
        old["tag_evidence"] = {"organisms:Human": ["humans"]}
        original = result(self.profile, [old])
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], original)
            updated = store.result(self.profile["id"])
            self.assertEqual(updated["fetched_at"], original["fetched_at"])
            self.assertEqual(updated["papers"][0]["species_mentions"], ["Mouse"])
            self.assertNotIn("organisms", updated["papers"][0])
            self.assertEqual(updated["papers"][0]["decision"], "included")
            saved = store.connection.execute("SELECT evidence FROM publications WHERE pmid = ?", (old["pmid"],)).fetchone()
            self.assertIn('"organisms"', saved["evidence"])

    def test_selected_years_recompute_counts_and_tags(self):
        data = self.publish()
        selected = project_snapshot(data, 2020, 2020)
        row = selected["records"][0]
        self.assertEqual(selected["years"], [2020])
        self.assertEqual(row["cns_total"], 0)
        self.assertEqual(row["noncns_total"], 2)
        self.assertEqual(row["fieldtier_total"], 0)
        self.assertEqual({item["pmid"] for item in row["publications"]}, {"3", "4"})

    def test_uncounted_years_remain_unknown_and_old_window_remains_usable(self):
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], result(self.profile, self.papers))
            expanded = build_snapshot(self.source, self.registry, store, 2019, 2021)
        self.assertIsNone(expanded["records"][0]["cns_total"])
        self.assertIsNone(expanded["records"][0]["cns_by_year"]["2021"])
        self.assertEqual(project_snapshot(expanded, 2019, 2020)["records"][0]["cns_total"], 1)

    def test_active_year_rate_requires_source_backed_independence(self):
        data = self.publish()
        self.assertIsNone(data["records"][0]["cns_per_active_year"])
        self.profile["career"]["lab_start_year"] = claim(2020, "source-backed", [SOURCE])
        with EvidenceStore(self.database, readonly=True) as store:
            updated = build_snapshot(self.source, self.registry, store)
        self.assertTrue(updated["records"][0]["lab_start_verified"])
        self.assertEqual(updated["records"][0]["active_years_in_window"], 1)
        self.assertEqual(updated["records"][0]["cns_per_active_year"], 0.0)

    def test_excluded_namesakes_are_visible_but_not_counted(self):
        self.papers.append(paper("5", "field", 2020, last_author_given="Xiaoxi"))
        data = self.publish()
        row = data["records"][0]
        self.assertEqual(row["fieldtier_total"], 1)
        self.assertEqual(row["excluded_publications"][0]["reason"], "different_full_given_name")
        self.assertIn("excluded_given_names", {item["Code"] for item in audit_dataset(data)})

    def test_unresolved_initial_only_identity_does_not_inherit_legacy_zeros(self):
        source = snapshot(record("Zhang K", cns_total=0, cns_by_year={"2019": 0, "2020": 0}))
        data = build_snapshot(source, migrate(source))
        row = data["records"][0]
        self.assertIsNone(row["cns_total"])
        self.assertIsNone(row["noncns_total"])
        self.assertEqual(row["legacy_counts"]["cns_total"], 0)
        self.assertEqual(row["publication_model"], "unresolved-identity")

    def test_older_method_keeps_its_own_decisions_and_asks_for_a_refresh(self):
        saved = result(self.profile, [paper("1", publication_types=["Journal Article", "Video-Audio Media"])])
        saved["method_version"] = unified.METHOD_VERSION - 1
        saved["papers"][0].update(decision="excluded", reason="excluded_publication_type_or_retraction")
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], saved)
            row = build_snapshot(self.source, self.registry, store)["records"][0]
        self.assertEqual(row["cns_total"], 0)
        self.assertEqual(row["count_method_version"], unified.METHOD_VERSION - 1)
        self.assertTrue(row["evidence_needs_refresh"])

    def test_profile_edits_do_not_change_counts_until_the_evidence_is_refreshed(self):
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], result(self.profile, self.papers))
            current = build_snapshot(self.source, self.registry, store)["records"][0]
            self.profile["affiliations"][0]["institution"] = "Stanford University"
            edited = build_snapshot(self.source, self.registry, store)
            without_database = build_snapshot({**self.source, "records": [current]}, self.registry)["records"][0]
            self.profile["aliases"] = []
            withdrawn = build_snapshot(self.source, self.registry, store)["records"][0]
            self.profile["aliases"] = [{**claim("Xiaoxi Zhuang"), "given": "Xiaoxi", "family": "Zhuang"}]
            corrected = build_snapshot(self.source, self.registry, store)["records"][0]
            corrected_without_database = build_snapshot({**self.source, "records": [current]}, self.registry)["records"][0]
        self.assertFalse(current["evidence_needs_refresh"])
        for row in (edited["records"][0], without_database):
            self.assertEqual((row["cns_total"], row["noncns_total"]), (1, 3))
            self.assertTrue(row["evidence_needs_refresh"])
        for row in (withdrawn, corrected, corrected_without_database):
            self.assertIsNone(row["cns_total"])
            self.assertEqual((row["publication_model"], row["publications"]), ("unresolved-identity", []))
        self.assertIn("no longer support every counted paper", corrected["identity_warning"])

    def test_papers_counted_by_a_revoked_orcid_or_override_do_not_return_with_a_new_identity(self):
        old, new = "0000-0002-1825-0097", "0000-0001-5109-3700"
        namesake = paper("7", last_author_given="Xiaoxi", last_author_affiliations=["Elsewhere"], last_author_orcids=[old])
        override = {"pmid": "7", "decision": "include", "reason": "reviewed", "sources": [SOURCE]}
        original = copy.deepcopy(self.profile)
        for supported, revoked, reason, counted_paper in (
                ({"orcid": claim(old, "source-backed", [SOURCE])}, {"orcid": claim(new, "source-backed", [SOURCE])},
                 "conflicting_last_author_orcid", {**namesake, "last_author_given": "Xiaowei"}),
                ({"paper_overrides": [override]}, {"paper_overrides": []}, "different_full_given_name", namesake),
                ({"paper_overrides": [override]}, {"paper_overrides": [{**override, "decision": "exclude"}]},
                 "source_backed_override: reviewed", namesake)):
            with self.subTest(reason=reason), EvidenceStore(self.database) as store:
                self.profile.update(copy.deepcopy(original))
                self.assertEqual(unified.identity_decision({**original, **revoked}, counted_paper)[1], reason)
                self.profile.update(supported)
                store.save(self.profile["id"], result(self.profile, [counted_paper]))
                counted = build_snapshot(self.source, self.registry, store)
                self.assertEqual(counted["records"][0]["cns_total"], 1)
                self.profile.update(revoked)
                for row in (build_snapshot(self.source, self.registry, store), build_snapshot(counted, self.registry)):
                    self.assertIsNone(row["records"][0]["cns_total"])
                    self.assertEqual(row["records"][0]["publications"], [])

    def test_changed_institution_keywords_make_a_saved_search_outdated(self):
        saved = result(self.profile, self.papers)
        saved["query"] = saved["query"].replace("Harvard University", "An earlier keyword")
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], saved)
            row = build_snapshot(self.source, self.registry, store)["records"][0]
        self.assertEqual(row["cns_total"], 1)
        self.assertTrue(row["evidence_needs_refresh"])

    def test_a_published_record_without_a_profile_is_outdated_rather_than_an_error(self):
        current = self.publish()["records"][0]
        current.pop("profile")
        for saved in current["publications"]:
            for field in ("publication_types", "last_author_affiliations", "last_author_orcids"):
                saved.pop(field)
        row = build_snapshot({**self.source, "records": [current]}, self.registry)["records"][0]
        self.assertTrue(row["evidence_needs_refresh"])
        nameless = [{key: value for key, value in saved.items() if key != "last_author_family"} for saved in current["publications"]]
        self.assertFalse(unified.identity_contradicted(self.profile, current["publications"]))
        self.assertTrue(unified.identity_contradicted(self.profile, nameless))
        self.profile["aliases"] = [{**claim("Xiaoxi Zhuang"), "given": "Xiaoxi", "family": "Zhuang"}]
        row = build_snapshot({**self.source, "records": [current]}, self.registry)["records"][0]
        self.assertEqual((row["publication_model"], row["cns_total"]), ("unresolved-identity", None))

    def test_rebuilding_without_the_database_keeps_an_outdated_warning(self):
        current = self.publish()
        self.assertFalse(build_snapshot(current, self.registry)["records"][0]["evidence_needs_refresh"])
        self.profile["affiliations"][0]["institution"] = "Stanford University"
        for _ in range(2):
            current = build_snapshot(current, self.registry)
            self.assertTrue(current["records"][0]["evidence_needs_refresh"])

    def test_people_sharing_a_corrected_article_are_counted_again_in_the_same_run(self):
        other = {**copy.deepcopy(self.profile), "id": "pi_" + "a" * 32, "name": "Other Zhuang", "legacy_keys": []}
        self.registry["profiles"][other["id"]] = other
        path = Path(self.directory.name) / "registry.json"
        write_json(path, self.registry)
        corrected = {**self.papers[0], "retracted": True}
        with EvidenceStore(self.database) as store:
            store.save(other["id"], result(other, [self.papers[0]]))
        with mock.patch.object(unified, "recount", side_effect=lambda profile, *window: result(profile, [corrected])) as recount:
            unified.main(["--registry", str(path), "--database", str(self.database), "--id", self.profile["id"],
                          "--start-year", "2020", "--end-year", "2020"])
        self.assertEqual([call.args[0]["id"] for call in recount.call_args_list], [self.profile["id"], other["id"]])
        self.assertEqual(recount.call_args_list[1].args[1:], (2019, 2020))
        with EvidenceStore(self.database, readonly=True) as store:
            self.assertEqual(store.outdated_runs(), [])
            self.assertEqual(store.result(other["id"])["papers"][0]["decision"], "excluded")

        versions = iter(range(100))
        def unstable(profile, *window):
            return result(profile, [{**self.papers[0], "title": f"Version {next(versions)}"}])
        with mock.patch.object(unified, "recount", side_effect=unstable), \
                self.assertRaisesRegex(RuntimeError, "kept changing while they were counted.*Zhuang"):
            unified.main(["--registry", str(path), "--database", str(self.database), "--id", self.profile["id"],
                          "--start-year", "2019", "--end-year", "2020", "--force"])

    def test_recall_describes_the_whole_search_not_the_published_window(self):
        self.papers = [self.papers[0]]
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], result(self.profile, self.papers))
            narrowed = build_snapshot(self.source, self.registry, store, 2020, 2020)
        self.assertEqual(narrowed["records"][0]["cns_total"], 0)
        self.assertEqual(narrowed["records"][0]["recall_evidence"]["included"], 1)
        self.assertNotIn("no_matched_papers", {issue["Code"] for issue in audit_dataset(narrowed)})

    def test_a_correction_to_a_shared_article_flags_the_other_researchers_run(self):
        other = {**copy.deepcopy(self.profile), "id": "pi_" + "a" * 32}
        with EvidenceStore(self.database) as store:
            for profile in (other, self.profile):
                store.save(profile["id"], result(profile, [self.papers[0]]))
            self.assertNotIn("shared_evidence_changed", store.metadata(other["id"]))
            store.save(self.profile["id"], result(self.profile, [{**self.papers[0], "retracted": True}]))
            self.assertTrue(store.metadata(other["id"])["shared_evidence_changed"])
            self.assertNotIn("shared_evidence_changed", store.metadata(self.profile["id"]))
            registry = {**self.registry, "profiles": {**self.registry["profiles"], other["id"]: {**other, "name": "Other Zhuang"}}}
            with self.assertRaisesRegex(ValueError, "corrected after these people were counted.*Other Zhuang"):
                build_snapshot(self.source, registry, store)
            store.save(other["id"], result(other, [{**self.papers[0], "retracted": True}]))
            self.assertNotIn("shared_evidence_changed", store.metadata(other["id"]))

    def test_same_name_papers_from_an_unrecorded_institution_are_reported_not_counted(self):
        orcid = "0000-0002-1825-0097"
        self.papers = [paper(str(number), last_author_affiliations=["Janelia Research Campus, Ashburn, VA"],
                             last_author_orcids=[orcid] if number else []) for number in range(3)]
        self.papers.append(paper("9", "other", last_author_orcids=[f"https://orcid.org/{orcid}"]))
        issues = {issue["Code"]: issue["Issue"] for issue in audit_dataset(self.publish())}
        self.assertIn("2 of them share an ORCID with a counted paper", issues["unconfirmed_same_name"])
        self.papers.pop()
        row = self.publish()["records"][0]
        self.assertEqual(row["cns_total"], 0)
        self.assertEqual(row["recall_evidence"]["unrecorded_institutions"], ["Janelia Research Campus"])
        issues = {issue["Code"]: issue["Issue"] for issue in audit_dataset(self.publish())}
        self.assertIn("3 last-author papers carry this name", issues["unconfirmed_same_name"])
        self.assertIn("Janelia Research Campus", issues["unconfirmed_same_name"])
        self.assertIn("no_matched_papers", issues)
        self.assertEqual(row["excluded_publications"][0]["last_author_affiliations"], ["Janelia Research Campus, Ashburn, VA"])
        with EvidenceStore(self.database, readonly=True) as store:
            self.profile["affiliations"][0]["institution"] = "Janelia Research Campus"
            codes = {issue["Code"] for issue in audit_dataset(build_snapshot(self.source, self.registry, store))}
        self.assertIn("changed_identity_inputs", codes)
        self.assertFalse(codes & {"unconfirmed_same_name", "no_matched_papers"})

    def test_publishing_is_refused_when_one_persons_papers_collapse_behind_gains(self):
        def ledger(**people):
            return {"years": [2019, 2020], "records": [
                {"researcher_id": name, "name": name, "publication_model": "unified-papers",
                 "publications": [{"pmid": f"{name}{number}", "year": 2019} for number in numbers]}
                for name, numbers in people.items()]}
        before = ledger(large=range(200), small=range(6))
        check_retention(before, ledger(large=range(1, 260), small=range(6)))
        with self.assertRaisesRegex(ValueError, "more than half of the papers are gone for small"):
            check_retention(before, ledger(large=range(260), small=range(2)))
        with self.assertRaisesRegex(ValueError, "previously counted papers are gone"):
            check_retention(before, ledger(large=range(150), small=range(6)))
        few = {f"p{number}": range(1) for number in range(150)}
        with self.assertRaisesRegex(ValueError, "researchers fell to zero"):
            check_retention(ledger(large=range(900), **few), ledger(large=range(1100), **{**few, "p1": [], "p2": []}))
        check_retention(before, ledger(large=range(260), small=[]), accepted=["small"])
        with self.assertRaisesRegex(ValueError, "more than half of the papers are gone for large"):
            check_retention(before, ledger(large=[], small=[]), accepted=["small"])
        extended = {**copy.deepcopy(before), "years": [2019, 2020, 2021]}
        check_retention(before, extended)
        for record in extended["records"]:
            record["cns_by_year"] = {"2021": 0}
        with self.assertRaisesRegex(ValueError, "added year 2021"):
            check_retention(before, extended)

    def test_retention_protects_the_replaced_snapshot_whatever_the_input_is(self):
        published = self.publish()
        root = Path(self.directory.name)
        many = [{**published["records"][0], "publications": [{**self.papers[0], "pmid": str(number), "match": "fixture"}
                                                              for number in range(9)]}]
        write_json(root / "published.json", {**published, "records": many})
        write_json(root / "input.json", published)
        write_json(root / "registry.json", self.registry)
        arguments = ["--input", str(root / "input.json"), "--output", str(root / "published.json"),
                     "--registry", str(root / "registry.json"), "--database", str(self.database)]
        with self.assertRaisesRegex(ValueError, "Refusing to publish"):
            snapshot_main(arguments)
        self.assertEqual(len(json.loads((root / "published.json").read_text())["records"][0]["publications"]), 9)
        snapshot_main([*arguments, "--accept-losses"])
        self.assertEqual(len(json.loads((root / "published.json").read_text())["records"][0]["publications"]), 4)

    def test_a_window_that_was_never_searched_cannot_replace_known_totals(self):
        root = Path(self.directory.name)
        write_json(root / "published.json", self.publish())
        write_json(root / "registry.json", self.registry)
        before = (root / "published.json").read_bytes()
        arguments = ["--input", str(root / "published.json"), "--registry", str(root / "registry.json"),
                     "--database", str(self.database), "--accept-losses"]
        for window in (["--end-year", "2021"], ["--start-year", "2021", "--end-year", "2021"]):
            with self.subTest(window=window), self.assertRaisesRegex(ValueError, "would lose their totals.*Xiaowei Zhuang"):
                snapshot_main([*arguments, *window, "--output", str(root / "published.json")])
        published = json.loads(before)
        absent = {**published["records"][0], "researcher_id": "pi_" + "b" * 32, "name": "Left Out", "publications": []}
        check_coverage(published, published)
        with self.assertRaisesRegex(ValueError, "1 researchers would lose their totals, including Left Out"):
            check_coverage({**published, "records": [*published["records"], absent]}, published)
        self.assertEqual((root / "published.json").read_bytes(), before)
        snapshot_main([*arguments, "--end-year", "2021", "--output", str(root / "preview.json")])
        self.assertIsNone(json.loads((root / "preview.json").read_text())["records"][0]["cns_total"])

    def test_a_recount_cannot_change_the_evidence_while_a_snapshot_reads_it(self):
        self.publish()
        with EvidenceStore(self.database, readonly=True) as reader, \
                contextlib.closing(sqlite3.connect(self.database, timeout=0)) as writer:
            reader.outdated_runs()
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"), writer:
                writer.execute("UPDATE researcher_runs SET metadata = '{}'")

    def test_a_search_made_before_its_last_year_ended_stays_partial(self):
        saved = {**result(self.profile, self.papers), "fetched_at": "2020-12-10T00:00:00+00:00"}
        with mock.patch.object(unified.datetime, "datetime", wraps=datetime.datetime) as clock:
            clock.now.return_value = datetime.datetime(2020, 12, 20, tzinfo=datetime.timezone.utc)
            self.assertTrue(unified.cache_current(saved, self.profile, 2019, 2020))
            clock.now.return_value = datetime.datetime(2021, 1, 2, tzinfo=datetime.timezone.utc)
            self.assertFalse(unified.cache_current(saved, self.profile, 2019, 2020))
            self.assertTrue(unified.cache_current(saved, self.profile, 2019, 2019))
        with EvidenceStore(self.database) as store:
            store.save(self.profile["id"], saved)
            longer = build_snapshot(self.source, self.registry, store, 2019, 2021)
            self.assertFalse(longer["partial_calendar_year"])
            for partial in (build_snapshot(self.source, self.registry, store), project_snapshot(longer, 2019, 2020)):
                self.assertTrue(partial["partial_calendar_year"])
            self.assertFalse(build_snapshot(self.source, self.registry, store, 2019, 2019)["partial_calendar_year"])

    def test_empty_roster_cannot_replace_a_published_snapshot(self):
        with self.assertRaisesRegex(ValueError, "source roster is empty"):
            build_snapshot(snapshot(), self.registry)


if __name__ == "__main__":
    unittest.main()
