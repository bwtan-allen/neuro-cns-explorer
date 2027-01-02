# Neuroscience Publication Explorer

**[Open the live app](https://neuro-cns-explorer-dnhpvlp4xxkq7zfvfnrmq4.streamlit.app/)**.
Streamlit pauses it when nobody has visited for a while. If it says that it has gone to
sleep, choose **Yes, get this app back up!**, wait about a minute, and reload the page.

An auditable researcher-discovery app built around **stable researcher IDs,
source-bearing profiles, and paper-level PubMed evidence**. The roster combines HHMI
profiles, institution-based discovery, early-career awards, and manual supplements. It is
not a complete or current institutional census. The default publication window starts in
2016 and ends with the last complete calendar year at the time of the last full refresh.

**Last author is not necessarily corresponding author. Counts and journal names
are not measures of researcher quality.** Use this for finding relevant people and
papers, not automated hiring, funding, or promotion judgments.

## Run the app

Use **Python 3.11** (the CI runtime). Install the declared dependencies rather
than relying on packages left over from an older Streamlit deployment.

```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```

The explorer supports publication-window selection, shared sidebar filters,
source-backed discovery/contribution keywords and lab models, paper-derived
topic/method/species mentions, researcher comparisons, source-bearing profiles,
included/excluded paper evidence, and a data-quality review queue.
Only the selected view is rendered. A changed snapshot invalidates the app cache.
The app itself does not make PubMed calls or modify profiles.

Backend source changes also invalidate the caches. `app_runtime.py` captures and
hashes the local `pipeline` source, then loads each revision into its own module
namespace. Long-lived Streamlit sessions cannot accidentally reuse old
`pipeline.*` imports with newer app data, and active sessions keep a coherent
revision without global module deletion or on-disk bytecode-cache edits.
Presentation-status labels are recomputed from profiles; source-backed
contribution/model claims and publication counts remain strictly validated.

## Data architecture

```text
researchers.json (stable identities, aliases, claims, change history)
       |
       v
unified PubMed queries + shared article XML parser
       |
       v
publications.sqlite3 (one PMID catalog, per-person decisions, completed queries)
       |
       v
neuro_stats.json + CSV exports -> Streamlit
```

| File | Responsibility |
|------|----------------|
| `data/researchers.json` | Persistent `pi_...` IDs; separate given/family aliases; ORCID, affiliation history, career, HHMI, and award claims |
| `data/publications.sqlite3` | Normalized PMID evidence, included/excluded/unresolved decisions, source queries, retrieval dates, and method versions |
| `neuro_stats.json` | Published app snapshot; contains explicit coverage and source statuses |
| `pipeline/profiles.py` | Identity and research-profile curation, contribution/team attribution, lab-model claims, and change history |
| `app_runtime.py` | Revision-isolated backend loading and cache invalidation for hosted Streamlit updates |
| `pipeline/person_cns.py` | Shared PubMed transport/XML parsing; older tier-only counter retained for compatibility |
| `pipeline/unified_recount.py` | All-journal identity matching and resumable evidence refresh |
| `pipeline/snapshot.py` | Registry linkage, evidence-derived counts, and shared publication-window calculations |
| `pipeline/taxonomy.py` | Versioned topic/method/species-mention rules; never inferred lab-model claims |
| `pipeline/award_sources.py` | Conservative source corroboration of existing McKnight Scholar claims |
| `pipeline/data_quality.py` | Read-only arithmetic, identity, coverage, and provenance review flags |
| `refresh_data.py` | Refresh orchestration; legacy discovery runs only when requested explicitly |
| `exports/` | Source/status-aware CSV exports with stable IDs |

## What is and is not established

Each profile claim has a **value, status, and sources**. Sources record an HTTP(S)
URL, access date, and the specific fact supported.

| Status or measure | Interpretation |
|-------------------|----------------|
| `source-backed` | An explicit claim linked to supporting evidence; not a guarantee that the source will remain current |
| `unreviewed` | A reported value preserved for review, including imported roster labels |
| `unknown` | No established value; not false, zero, or evidence of absence |
| Stable researcher ID | A persistent record key, not proof that an imported identity is correct |
| Current institution | Only displayed as source-backed/current when the profile explicitly records that claim |
| Independent lab start | Only a source-backed statement of independence is used for active-lab-year rates |
| Career proxy | ORCID employment or first last-author paper; neither proves when an independent lab began |
| HHMI / award cohort | Historical discovery labels; do not infer current status from the cohort alone |
| Count of zero | Zero included matches under the recorded query and matching policy, not proof of no publications |
| `Count_check` | A reason to check the count first: nothing matched, papers under the same name have addresses that do not match the profile, or the name is too common to search fully. A lead, not a finding that papers are missing. "Not assessed" until the person is counted with the current method and profile |
| Missing count | Unavailable coverage, not zero |
| Snapshot build date | Assembly date, not the date every underlying claim or paper was refreshed |
| Source-backed lab model | A separately sourced description of lab/historical research, not a species word found in a paper |
| Paper species mention | A title, keyword, or taxon heading; not proof of the study organism, participants, or a lab's models |
| Selected contribution | A sourced, team-attributed career-wide example; not an exhaustive list or a merit ranking |

ORCID links imported from the old pipeline remain unreviewed until a source
establishes the link. Name-only ORCID search results are not promoted to identity
evidence. Legacy employment years are retained as proxies, not migrated into
verified lab-start fields.

See [ICMJE's author-role definitions](https://www.icmje.org/recommendations/browse/roles-and-responsibilities/defining-the-role-of-authors-and-contributors.html)
and [DORA's research-assessment recommendations](https://sfdora.org/read/).

## One counting model for every journal

The unified engine uses the same identity, publication-type, and date rules for
CNS and non-CNS. Its mutually exclusive paper buckets are:

- **CNS:** Cell, Nature, and Science, including Science's full XML journal title.
- **Field:** Neuron and Nature Neuroscience.
- **eLife.**
- **Other journals.**

**non-CNS = Field + eLife + Other**, derived from the same included PMID list.
These subsets must not be added to non-CNS again.

Each researcher has two searches of PubMed's last-author index, with explicit
initial-prefix expansion so `D` does not accidentally omit `DJ`:

1. **Known institutions.** Name plus institutional keywords; source-backed ORCID queries
   are also supported. PubMed's affiliation phrases stop at commas, so
   `University of California, Berkeley` is searched by segment. Searching for the whole
   phrase misses most papers from such institutions.
2. **Full name at any institution**, one search per name: the first name alone or followed
   by a middle name or initial, and any longer documented form on its own. This finds papers from an institution that the profile lacks.
   They stay unresolved, and the review queue names the institution so it can be recorded.
   Many of them belong to namesakes, so they are leads, not evidence. A name that matches
   more than 20 papers per window year is too common to review; that search is skipped and
   the skip is reported.

An included identity match requires a full given-name/family-name alias plus a
known affiliation, a source-backed ORCID matching the last author, or a documented
paper override. The affiliation must appear within one of the last author's own
addresses, not a co-author's, and an affiliation that ended more than five years before
publication does not count. Institution moves must therefore be recorded in the registry
before their papers are counted. A source-backed ORCID also covers papers whose address
PubMed cut off or misspelled; the same name with a different ORCID stays unresolved.
Different full given names are excluded rather than
merged, and a short alias cannot accept a name that a fuller alias contradicts.
Given-name components must be compatible and share at least one full component:
`H. Robert` can match `Howard Robert`, but `H R` alone is insufficient.
Initial-only or unconfirmed matches stay unresolved. Researchers without a usable
given-name alias or sourced ORCID are explicitly reported for identity curation,
not silently assigned zero counts.

The last author is the last *person* in the byline, as in PubMed's own index; a
consortium name that closes the byline is kept as metadata. The engine prefers
electronic publication years, then print/Medline years. The Journal Article
publication type is required; listed news/editorial/comment, correction, retraction,
and preprint categories are excluded. A `Video-Audio Media` label does not exclude an
article: PubMed adds it to research papers with a video abstract and to JoVE articles. **Reviews may be
included when PubMed also indexes them as Journal Article**; this is not a
primary-research-only classifier. A paper about biological axon retraction is not
mistaken for a retraction notice.

Each completed query retains its window, policy, method version, profile-input
fingerprint, and retrieval date. The snapshot uses the decisions saved with each run and
never decides again: today's rules or profile cannot be applied to a search that did not
look for the same papers. Counts from an earlier method, search, or profile are marked as
needing a refresh. If the profile's current names, ORCID, or paper overrides contradict a
counted paper, the counts become unknown until the person is counted again. When a refresh
finds a correction to an article shared by several researchers, it counts the others again
too, and stops without publishing if the articles keep changing. Every parsed article has
an inclusion, exclusion, or unresolved decision with a reason.
Publication metadata includes PMID, DOI,
title, journal, dates, last-author evidence, MeSH/keywords, and source URL.
Contact email addresses are removed from newly parsed affiliation text.

Oversized PubMed searches are split by year range, and boundary PMIDs are
deduplicated. Incomplete searches/XML fail rather than being saved as complete
zero results. Each researcher update is transactional; a failed run keeps that
person's previous result. The published JSON is replaced atomically only after
assembly succeeds.

## Discovery, windows, and comparisons

Topic and method tags are **rule-inferred mentions from included paper titles,
MeSH headings, and keywords**. Untagged records are unclassified, not irrelevant.
Model organisms are now a different kind of information:

- **Lab models:** only source-backed profile claims enter this filter. Missing
  curation means **unknown**, not no animal/human work. Sources distinguish lab
  research from historical work; neither automatically follows the count window.
- **Paper species mentions:** exact taxon phrases retained for literature
  discovery, with the originating title, keyword, or MeSH heading shown. These
  must not be read as a lab's models or evidence of human participants.

The previous version incorrectly promoted every matched species term from any
included article into a researcher-level `Organisms` label. PubMed's **Humans**
heading occurred in reviews and in mouse disease-model papers, creating misleading
Human labels. That heading alone no longer produces a Human species tag. Title or
keyword mentions remain visibly distinct from lab models. `humanized` does not
match `human`, `non-human primates` does not create a Human tag, and `rates` does
not match `rat`. The generic word `patient` is not used as a species classifier.
Human-derived cells/tissue and human participants require separate explicit
profile claims rather than a generic Human model label.

Tag-method version 2 is rebuilt from saved paper metadata during evidence reads
and snapshot assembly. This does not fetch new papers, change authorship decisions,
alter publication counts, or invent new retrieval dates. The old ambiguous
`Organisms` CSV column is replaced by `Model_organisms`, `Model_organism_status`,
and `Paper_species_mentions`.

Selected publication windows recompute totals, gap years, paper lists, tags, and
downloads consistently. Missing years remain null. Current partial calendar years
are labeled; the app does not extrapolate them to a full year's output.
Full-window averages use the selected number of calendar years. Active-lab-year
rates are available only for source-backed independence dates and use publications
within those active years, not all pre-lab papers.

## Selected discoveries and scientific contributions

Researcher profiles support **discovery, tool, method, and resource** contributions,
with short search keywords, a bounded summary, publication year, explicit team
attribution, and source links. They are **career-wide**: a 1999 method or a 2003
software contribution remains visible while comparing 2020-2025 paper counts.
These curated references do not enter the last-author count automatically.

The initial Svoboda/Luo examples are preserved as contribution coverage expands
across the roster. Career-wide primary-paper candidates are reviewed for scientific
scope and collaborative authorship before claims are added. Citation counts help
locate candidate papers; they neither rank scientists nor establish that a paper
is a person's defining achievement. A research example is not automatically a
first-discovery, independent-lab, or sole-inventor claim.

Contribution keywords and sourced lab-model filters use established claims only.
Unreviewed suggestions retain their status but are not promoted into filters.
Profiles with unresolved identity/source evidence show a specific follow-up reason
rather than an invented contribution. Missing curation is not absence of scientific
contributions. Neither the selected examples nor the paper candidate search are
an exhaustive account of a scientist's career.

The **2026-09-05 roster-wide review** addressed all **542 registry entries** and
retained **1,570 contribution families across 539 source-backed profiles**.
The three unassigned legacy rows are explicit data-quality exceptions, not
claims that those scientists lack contributions: `Jieli Li` duplicates the
canonical Nuo Li profile; `Josie Clowney` duplicates E. Josephine Clowney; and
`Zhang K` combines evidence for Kun Zhang and Kang Zhang. Their contributions
are not merged into fictitious careers. The live coverage counters and
`data/contribution_review.json` expose the current review status and reasons.

Table/profile/comparison views and downloads distinguish contribution metadata
from window-dependent counts. `exports/researcher_contributions.csv` retains
summary, attribution, category/year, scope, source URL, and access date;
`exports/researcher_model_organisms.csv` retains model claims with their research
scope and sources. Both are career-wide even when count exports use a smaller
publication window.

Comparison views retain identity/source status and distinguish legacy aggregates
from unified evidence. Mixed-method or unreviewed comparisons require caution.
The app's coverage indicators show how much of the roster has unified evidence
and source-backed profile claims; a new schema does not make old facts verified.

## Curate profiles without losing identity

Migration is idempotent and does not merge people by surname/initials:

```bash
python -m pipeline.profiles migrate
python -m pipeline.profiles show --name 'Xiaowei Zhuang'
```

For a separate migration preview:

```bash
python -m pipeline.profiles --registry /tmp/neuro-registry-preview.json migrate --limit 3
```

Apply a JSON list of reviewed changes:

```bash
python -m pipeline.profiles apply /path/to/profile-updates.json
```

Each update needs `researcher_id`, `reason`, and `changes`. Use an ID from `show`,
not a display-name guess. Editable top-level fields include `name`, `identity`,
`aliases`, `orcid`, `affiliations`, `career`, `hhmi`, `awards`, `paper_overrides`,
`contributions`, and `model_organisms`.
Provided fields/lists replace those fields; include the complete claim/list,
including its statuses and sources. IDs and legacy links cannot be changed by
this command. Before/after values are retained in the registry's change history.

Source-backed claims require citations; linked ORCIDs must pass their checksum.
An affiliation's observation date is not an invented start date. A faculty
appointment is not automatically a lab-independence date. Paper overrides require
a PMID, decision, reason, and sources, and do not bypass publication/date
eligibility rules.

Counts change only after the person is counted again. Use
`python refresh_data.py --name 'Exact Name'` after editing names, institutions, an ORCID,
or paper overrides.

A `contributions` entry includes a stable per-profile kebab-case `id`, title in
`value`, `category`, `year` (or null), `keywords`, `summary`, `attribution`,
`scope: "career-wide"`, `status`, and `sources`. Cite the primary paper or official
tool/lab source supporting the specific contribution and attribution; an isolated
name match or high publication count is insufficient. Sources can additionally
carry `title`, `pmid`, and `doi`.

A `model_organisms` entry uses the existing value/status/source claim format plus
`scope: "lab research"` or `"historical research"`. Use official descriptions or
explicitly reviewed evidence, not automatic MeSH unions. For human-related work,
use a precise label such as `Human participants` or `Human-derived cells/tissue`.
Omitted or empty contribution/model lists mean not yet curated.

### Roster-wide contribution review

The repeatable backfill keeps sourcing separate from achievement curation:

```bash
python -m pipeline.contribution_sources --output /path/to/review-workspace/candidates.json
python -m pipeline.contribution_backfill --candidates /path/to/review-workspace/candidates.json prepare \
  --directory /path/to/review-workspace/batches
python -m pipeline.contribution_backfill --candidates /path/to/review-workspace/candidates.json audit \
  /path/to/reviewed-curations.json --require-all
python -m pipeline.contribution_backfill --candidates /path/to/review-workspace/candidates.json apply \
  /path/to/reviewed-curations.json --report /path/to/review-report.json --require-all
```

Candidates come from Europe PMC's PubMed-indexed records, using career-wide
full-name author searches plus last-author and coauthor searches. Broad initials
alone can bury the correct scientist under namesake results, so unresolved cases
need direct primary-paper or official-profile lookup, not guessed achievements.
Full-name matching,
authorship position, publication type, abstract, and institutional context are
review material, not automatically established contributions. Reviews, retractions,
notices, and namesake mismatches are excluded from ordinary candidate selection.
Initial-only identities require additional source evidence.

The review output uses the same contribution schema as the original pilot and
preserves team credit. The importer validates source PMID/DOI/title and anchor-year
consistency, guards existing curated entries, and records a per-profile review
status/reason. It does not alter the publication-count ledger or assert lab models
from paper metadata. Keep raw candidate abstracts in the review workspace; publish
only bounded original summaries and bibliographic citations.

`--require-all` prevents accidentally publishing a partially addressed roster.
Explicit source/identity corrections can replace draft entries using repeated
`--override` files; overlapping ordinary batches are rejected. Already curated
profiles are protected from implicit overwrites. Identity corrections retain
stable IDs and change history; wrong-person identifiers or career proxies are
cleared rather than copied to the corrected person.

Existing McKnight Scholar claims can be corroborated against the official cohort
page without promoting other awards or current-affiliation claims:

```bash
python -m pipeline.award_sources          # source-matching preview, no edits
python -m pipeline.award_sources --apply  # record uniquely corroborated claims
```

The award year, compatible full name, and a known institutional label must all
match a unique registry identity. Initial-only identities, ambiguous matches, and unmatched claims remain
unreviewed; lack of a match is not treated as proof an award claim is false.

## Review and refresh

Local, read-only review:

```bash
python -m pipeline.data_quality
python -m pipeline.data_quality --strict  # nonzero if counts conflict
```

Inspect a small sample in a separate evidence database before changing a bulk
matching policy:

```bash
python -m pipeline.unified_recount --limit 3 --dry-run
python -m pipeline.unified_recount --name 'Xiaowei Zhuang' --database /tmp/neuro-review.sqlite3
python -m pipeline.snapshot --database /tmp/neuro-review.sqlite3 --output /tmp/neuro-review.json
```

After approval, refresh the registry roster:

```bash
python refresh_data.py
python refresh_data.py --full            # force all identified registry entries
python refresh_data.py --name 'Xiaowei Zhuang'
python refresh_data.py --start-year 2016 --end-year 2026  # in 2026: includes a labeled partial year
python refresh_data.py --limit 3 --output /tmp/preview.json  # preview on a copy of the evidence
```

A full-roster refresh extends the window through the last complete calendar year.
In January that newest year can still lack a few late-December papers that PubMed is
indexing; later refreshes add them. A run limited by `--name`, `--id`, or `--limit`
cannot change the published window, because everyone else would become incomplete.
Any other `--output` path outside `data/` and `exports/` is a preview. It starts from the
published evidence, keeps its own copy beside the output, and leaves published files alone.
Only one preview at a time can write to the same path.

Recount caches expire after 30 days and invalidate on matching inputs, query
policy, or method changes, or once a year that was still running when it was searched
has ended. A failed subprocess stops snapshot publication.

Before replacing the snapshot, the pipeline compares counted PMIDs person by person
and refuses to publish if more than 5% of them are gone, if anyone with at least five
papers loses more than half, if more than 1% of researchers fall to zero, or if nobody
has a paper in a newly added year. Totals are not enough: gains elsewhere would hide such
a loss. If you corrected a profile and the person rightly loses papers, name that person;
everyone else stays protected:

```bash
python refresh_data.py --name 'Exact Name' --accept-losses-for pi_...
```

`--accept-losses` skips the check for everyone. Reserve it for a reviewed change to the
counting method. Nothing skips the last check: a smaller roster, or a window that was not
searched for everyone, cannot replace known totals. Write it to a new path instead.
Unresolved identities and unsourced profile facts remain visibly outstanding.
HHMI and non-HHMI researchers use the same unified counter.

To publish already-fetched evidence, or export a smaller time window, without
new API calls:

```bash
python -m pipeline.snapshot
python pipeline/make_exports.py
python pipeline/make_exports.py --start-year 2020 --end-year 2025 --output-dir /tmp/neuro-exports
```

`python -m pipeline.unified_recount --reclassify-only` reapplies matching decisions
to cached raw evidence without network calls or a fabricated retrieval date.
It refuses changed query scopes, which require a fresh recount instead.

Legacy CSV filenames containing `corresponding` are retained for compatibility;
the `Authorship_measure` column identifies the last-author proxy. Exports carry
IDs, source/status fields, discovery tags, and selected-window values.

The old institution-discovery/enrichment pipeline remains available explicitly:

```bash
python refresh_data.py --legacy-discovery
```

It retains its historical 2016-2025 discovery window and name-keyed caches.
Newly discovered identities require review; legacy enrichments do not overwrite
sourced registry claims. The older `pipeline/recount.py` is a tier-only legacy
utility, not the default all-journal counter.

## Automated coverage and deployment

```bash
python -m unittest discover -s tests
```

The offline suite covers registry identity/provenance invariants, namesakes and
middle initials, shared journal rules, missing coverage, transactional updates,
publication windows, source-backed rates, and Streamlit interactions.

GitHub Actions runs these regressions and a scheduled monthly refresh. The refresh uses
`--full`, because a 30-day cache outlives a 28-30 day month and would let a scheduled
run change nothing but the build date. It commits data only after the refresh succeeds
and the app opens the new snapshot in every view. The push fails if the branch moved
meanwhile, because the data was built from the earlier code and registry; rerun it.

Merging a new matching policy into the default branch enables it for the next scheduled
refresh, so review a sample first.

`NCBI_API_KEY` is an optional repository secret for a higher request allowance.
`NCBI_EMAIL` is optional for the primary PubMed client. Requests are paced and
secrets are not printed in URLs. Streamlit Community Cloud can deploy
`streamlit_app.py` directly from the repo.

### Import errors immediately after a hosted update

Community Cloud can retain imported Python modules from a previous app process.
If a newly deployed import reports that a helper is missing even though it is
present in the committed module, reboot the app rather than adding a duplicate
helper or mixing old and new module versions.

From the app, select **Manage app > menu > Reboot app**, or use **Reboot** beside
the app at [share.streamlit.io](https://share.streamlit.io/). A browser refresh,
script rerun, or clearing cached data is not a replacement for a process reboot.
See [Streamlit's reboot instructions](https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app/reboot-your-app).
The Streamlit dependency is pinned to the CI-exercised runtime; dependency changes
also prompt Community Cloud to rebuild its environment.

The optional `com.neuro.cns.refresh.plist` is a local macOS template. Update its
Python executable, repository path, working directory, and log paths before use.

## Remaining curation is explicit

The original 2026-09-01 snapshot had 13 total-level journal-subset conflicts,
50 annual subset conflicts, 63 unavailable non-CNS entries, and 49 unverified
ORCID-derived career dates. These categories overlap. Current counts and review
coverage are reported by the app and audit command rather than hard-coded here.

Further improvement now means reviewing identities and aliases, citing historical
appointments and awards, resolving ambiguous papers, and expanding coverage with
measured attribution precision/recall. Do not replace that work with a larger
prestige score or pretend that automated source matching establishes every fact.
