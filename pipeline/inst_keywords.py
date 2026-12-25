"""Curated institution -> distinctive PubMed [ad] affiliation keyword(s).

Returns a list of quoted phrases suitable for an OR'd [ad] filter that uniquely
identifies the institution WITHOUT collision (e.g. UCSF must NOT match all of
'California', WashU-StLouis must NOT match 'University of Washington' in Seattle).
"""
import re

# Roster labels that abbreviate an institution or annotate a move or a second site. They are listed one by one
# because the literal label matches no PubMed address, and free-text annotations are not identity evidence.
ROSTER_LABELS = {
    "Baylor→Stanford": ("Baylor College of Medicine", "Stanford University"),
    "Harvard Med (BCH)": ("Harvard", "Boston Children's Hospital"),
    "Harvard Med (BIDMC)": ("Harvard", "Beth Israel Deaconess Medical Center"),
    "Harvard Med (Brigham)": ("Harvard", "Brigham and Women's Hospital"),
    "Harvard Med (MGH)": ("Harvard", "Massachusetts General Hospital"),
    "Penn (←Hopkins)": ("University of Pennsylvania", "Johns Hopkins University"),
    "UC Irvine": ("University of California, Irvine",),
    "UC San Diego": ("University of California, San Diego",),
    "UCSD (←UTSW)": ("University of California, San Diego", "UT Southwestern Medical Center"),
}


def _uc_campus(city, *acronyms):
    return [f'University of California, {city}', f'University of California at {city}', f'UC {city}', *acronyms]


WASHU = ['Washington University in St. Louis', 'Washington University School of Medicine',
         'Washington University, St. Louis', 'Washington University in Saint Louis']
UMASS_CHAN = ['University of Massachusetts Chan Medical School', 'University of Massachusetts Medical School',
              'UMass Chan', 'UMass Medical School']  # renamed in 2021

# order matters: check longer / more specific substrings first
INST_MAP = [
    ("university of california, san francisco", _uc_campus('San Francisco', 'UCSF')),
    ("ucsf", _uc_campus('San Francisco', 'UCSF')),
    ("university of california, san diego", [*_uc_campus('San Diego', 'UCSD'), 'La Jolla']),
    ("ucsd", [*_uc_campus('San Diego', 'UCSD'), 'La Jolla']),
    ("university of california, los angeles", _uc_campus('Los Angeles', 'UCLA')),
    ("ucla", _uc_campus('Los Angeles', 'UCLA')),
    ("university of california, berkeley", _uc_campus('Berkeley')),
    ("berkeley", _uc_campus('Berkeley')),
    ("university of california, davis", _uc_campus('Davis')),
    ("university of california, irvine", _uc_campus('Irvine')),
    ("university of california, santa barbara", ['Santa Barbara']),
    ("santa barbara", ['Santa Barbara']),
    ("university of california, riverside", [*_uc_campus('Riverside'), 'Riverside']),
    ("california institute of technology", ['California Institute of Technology', 'Caltech']),
    ("caltech", ['California Institute of Technology', 'Caltech']),
    ("washington university in st", WASHU),
    ("washu", WASHU),
    ("university of washington", ['University of Washington']),
    ("stanford", ['Stanford']),
    ("harvard medical school", ['Harvard Medical School']),
    ("harvard university", ['Harvard University']),
    ("harvard", ['Harvard']),
    ("massachusetts institute of technology", ['Massachusetts Institute of Technology', 'MIT, Cambridge']),
    ("mit", ['Massachusetts Institute of Technology', 'MIT, Cambridge']),
    ("rockefeller", ['Rockefeller']),
    ("university of british columbia", ['University of British Columbia', 'UBC']),
    ("ubc", ['University of British Columbia', 'UBC']),
    ("columbia", ['Columbia University']),
    ("weill cornell", ['Weill Cornell']),
    ("cornell", ['Cornell University']),
    ("new york university", ['New York University', 'NYU ']),
    ("nyu", ['New York University']),
    ("mount sinai", ['Mount Sinai']),
    ("icahn", ['Icahn School of Medicine', 'Mount Sinai']),
    ("princeton", ['Princeton']),
    ("yale", ['Yale']),
    ("johns hopkins", ['Johns Hopkins']),
    ("ut southwestern", ['Southwestern Medical', 'UT Southwestern']),
    ("southwestern medical", ['Southwestern Medical', 'UT Southwestern']),
    ("baylor college", ['Baylor College of Medicine']),
    ("duke", ['Duke University']),
    ("scripps", ['Scripps Research']),
    ("salk", ['Salk Institute']),
    ("cold spring harbor", ['Cold Spring Harbor']),
    ("allen institute", ['Allen Institute']),
    ("janelia", ['Janelia']),
    ("max planck florida", ['Max Planck Florida']),
    ("university of pennsylvania", ['University of Pennsylvania', 'Perelman']),
    ("perelman", ['Perelman', 'University of Pennsylvania']),
    ("university of southern california", ['Southern California']),
    ("northwestern", ['Northwestern University']),
    ("boston children", ["Boston Children's Hospital"]),
    ("boston university", ['Boston University']),
    ("brandeis", ['Brandeis']),
    ("university of michigan", ['University of Michigan']),
    ("university of chicago", ['University of Chicago']),
    ("university of pittsburgh", ['University of Pittsburgh']),
    ("brown university", ['Brown University']),
    ("emory", ['Emory']),
    ("vanderbilt", ['Vanderbilt']),
    ("university of colorado", ['University of Colorado']),
    ("university of utah", ['University of Utah']),
    ("university of florida", ['University of Florida']),
    ("university of oregon", ['University of Oregon']),
    ("oregon health", ['Oregon Health']),
    ("university of minnesota", ['University of Minnesota']),
    ("university of wisconsin", ['University of Wisconsin']),
    ("university of north carolina", ['University of North Carolina', 'Chapel Hill']),
    ("chapel hill", ['University of North Carolina', 'Chapel Hill']),
    ("university of maryland", ['University of Maryland']),
    ("university of rochester", ['University of Rochester']),
    ("university of virginia", ['University of Virginia']),
    ("university of texas at austin", ['Texas at Austin']),
    ("rutgers", ['Rutgers']),
    ("dartmouth", ['Dartmouth']),
    ("indiana university", ['Indiana University']),
    ("texas a&m", ['Texas A&M']),
    ("georgia institute", ['Georgia Institute of Technology']),
    ("university of georgia", ['University of Georgia']),
    ("fordham", ['Fordham']),
    ("cedars-sinai", ['Cedars-Sinai']),
    ("van andel", ['Van Andel']),
    ("umass chan", UMASS_CHAN),
    ("umass medical", UMASS_CHAN),
    ("university of massachusetts medical school", UMASS_CHAN),
    ("massachusetts general", ['Massachusetts General Hospital']),
    ("whitehead", ['Whitehead Institute']),
    ("broad institute", ['Broad Institute']),
    ("gladstone", ['Gladstone']),
    ("flatiron", ['Flatiron']),
    ("simons foundation", ['Simons Foundation', 'Flatiron']),
    ("monell", ['Monell']),
    ("dana-farber", ['Dana-Farber']),
    ("albert einstein", ['Albert Einstein College']),
    ("einstein", ['Albert Einstein College']),
    ("fred hutchinson", ['Fred Hutchinson']),
    ("sloan kettering", ['Sloan Kettering']),
    ("stowers", ['Stowers Institute']),
    ("marine biological", ['Marine Biological Laboratory']),
    ("national institutes of health", ['National Institutes of Health']),
    ("nih", ['National Institutes of Health']),
    ("university of alabama", ['University of Alabama']),
    ("suny", ['State University of New York', 'SUNY']),
    ("university of kansas", ['University of Kansas']),
    ("university of colorado", ['University of Colorado']),
    ("children's national", ["Children's National"]),
    ("van andel", ['Van Andel']),
]


def keywords_for(institution, fallback=True):
    """Return list of distinctive [ad] phrases for an institution string.
    institution may contain ';' for multiple; handles the first known match per part."""
    out = []
    for part in institution.split(';'):
        low = part.strip().lower()
        matched = None
        for key, kws in INST_MAP:
            if re.search(r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])", low):
                matched = kws
                break
        if matched:
            for k in matched:
                if k not in out:
                    out.append(k)
        elif fallback:
            # conservative fallback: strip generic words, quote the remaining distinctive phrase
            cleaned = re.sub(r'\b(university|the|of|college|school|medicine|medical|institute|for|'
                             r'center|centre|research|sciences|science|health|and|at|department)\b',
                             ' ', low)
            toks = [t.capitalize() for t in re.split(r'[^a-z]+', cleaned) if len(t) > 3]
            if toks:
                out.append(' '.join(toks[:2]))
    return out or ([institution.split(',')[0].strip()] if fallback else [])
