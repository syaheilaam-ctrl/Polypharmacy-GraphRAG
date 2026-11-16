# Look up FDA drug labels (package inserts) by drug name.

# Endpoint docs:   https://open.fda.gov/apis/drug/label/
# Field reference: https://open.fda.gov/apis/drug/label/searchable-fields/

# Matching by name is a heuristic. PrimeKG drug names come from DrugBank
# (e.g. "Metformin"), while labels use FDA names (e.g. "METFORMIN HYDROCHLORIDE"),
# and one drug usually has many labels (one per manufacturer or product). So each
# lookup searches generic, brand and substance names in a single request, picks
# the closest label (see `match_rank`), and reports how it matched in the
# `fda_match_type` column.


from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from .client import OpenFDAClient, OpenFDAError

logger = logging.getLogger(__name__)

LABEL_ENDPOINT = "drug/label.json"
DAILYMED_URL = "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid="

# Name fields searched (OR-ed together) for each drug.
SEARCH_FIELDS = ("openfda.generic_name", "openfda.brand_name", "openfda.substance_name")

# Candidate labels fetched per drug; the best one is picked from these.
DEFAULT_CANDIDATES = 10

# Short metadata from the label's "openfda" block. Each becomes an fda_<name> column.
OPENFDA_FIELDS = (
    "brand_name",
    "generic_name",
    "substance_name",
    "manufacturer_name",
    "product_type",
    "route",
    "application_number",
    "rxcui",
    "unii",
    "pharm_class_epc",
    "pharm_class_moa",
)



TEXT_FIELDS = (
    "boxed_warning",
    "warnings_and_cautions",
    "warnings",
    "precautions",
    "contraindications",
    "indications_and_usage",
    "dosage_and_administration",
    "adverse_reactions",
    "drug_interactions",
    "use_in_specific_populations",
    "pregnancy",
    "overdosage",
    "mechanism_of_action",
    "purpose",
    "do_not_use",
    "ask_doctor",
    "stop_use",
)

STATUS_FOUND = "found"
STATUS_NOT_FOUND = "not_found"
STATUS_ERROR = "error"

RESULT_COLUMNS = (
    "fda_status",
    "fda_match_type",
    "fda_total_matches",
    "fda_search_query",
    "fda_error",
    "fda_label_id",
    "fda_set_id",
    "fda_version",
    "fda_effective_time",
    "fda_dailymed_url",
    *(f"fda_{name}" for name in OPENFDA_FIELDS),
    *(f"fda_{name}" for name in TEXT_FIELDS),
)


@dataclass
class LabelLookupResult:
    """Outcome of looking up one drug name."""

    drug_name: str
    status: str
    match_type: str = ""
    total_matches: int | None = None
    search_query: str = ""
    error: str = ""
    label_fields: dict[str, str] = field(default_factory=dict)

    def to_columns(self) -> dict[str, Any]:
        """Flatten into {column: value} for every name in RESULT_COLUMNS ("" when missing)."""
        row: dict[str, Any] = dict.fromkeys(RESULT_COLUMNS, "")
        row.update(self.label_fields)
        row.update(
            fda_status=self.status,
            fda_match_type=self.match_type,
            fda_total_matches="" if self.total_matches is None else self.total_matches,
            fda_search_query=self.search_query,
            fda_error=self.error,
        )
        return row


class DrugLabelService:
    #Finds the best-matching FDA label for a drug name. Results are cached per name,
    #so a drug that appears in many rows costs only one API request.

    def __init__(
        self,
        client: OpenFDAClient,
        *,
        candidates: int = DEFAULT_CANDIDATES,
        max_text_chars: int | None = None,
    ) -> None:
        self.client = client
        self.candidates = candidates
        self.max_text_chars = max_text_chars
        self._cache: dict[str, LabelLookupResult] = {}

    def lookup(self, drug_name: str) -> LabelLookupResult:
        key = normalize_name(drug_name)
        if key in self._cache:
            logger.debug("Cache hit for %r", drug_name)
        else:
            self._cache[key] = self._fetch(drug_name)
        return self._cache[key]

    def _fetch(self, drug_name: str) -> LabelLookupResult:
        term = clean_search_term(drug_name)
        if not term:
            return LabelLookupResult(drug_name, STATUS_ERROR, error="Drug name is empty")

        query = build_search_query(term)
        try:
            payload = self.client.get(LABEL_ENDPOINT, {"search": query, "limit": self.candidates})
        except OpenFDAError as exc:
            if exc.fatal:
                raise
            return LabelLookupResult(drug_name, STATUS_ERROR, search_query=query, error=str(exc))

        labels = (payload or {}).get("results") or []
        if not labels:
            return LabelLookupResult(drug_name, STATUS_NOT_FOUND, total_matches=0, search_query=query)

        total = ((payload.get("meta") or {}).get("results") or {}).get("total", len(labels))
        best, match_type = pick_best_label(labels, term)
        return LabelLookupResult(
            drug_name,
            STATUS_FOUND,
            match_type=match_type,
            total_matches=total,
            search_query=query,
            label_fields=flatten_label(best, self.max_text_chars),
        )


# Search helpers

_UNSAFE_CHARS = re.compile(r"[^\w\s\-.,']")  # anything that could break a quoted phrase
_NON_WORD = re.compile(r"[\W_]+")


def clean_search_term(name: str) -> str:
    """Make a name safe inside a quoted openFDA phrase (drops quotes, brackets, colons...)."""
    return " ".join(_UNSAFE_CHARS.sub(" ", name).split())


def build_search_query(term: str) -> str:
    """openfda.generic_name:"x" OR openfda.brand_name:"x" OR openfda.substance_name:"x" """
    return " OR ".join(f'{name}:"{term}"' for name in SEARCH_FIELDS)


def normalize_name(name: str) -> str:
    """Lower-case and turn punctuation into single spaces, for comparing names."""
    return " ".join(_NON_WORD.sub(" ", name.casefold()).split())


def match_rank(label: dict[str, Any], term: str) -> tuple[int, str]:
    """Score how well a label matches the searched name (higher is better)."""
    name = normalize_name(term)
    openfda = label.get("openfda") or {}
    generic = [normalize_name(v) for v in _as_list(openfda.get("generic_name"))]
    substance = [normalize_name(v) for v in _as_list(openfda.get("substance_name"))]
    brand = [normalize_name(v) for v in _as_list(openfda.get("brand_name"))]
    single_ingredient = len(substance) <= 1

    if name in generic:
        return 5, "exact_generic_name"
    if single_ingredient and name in substance:
        return 4, "exact_substance_name"
    if name in brand:
        return 3, "exact_brand_name"
    if single_ingredient and any(v.startswith(name + " ") for v in generic + substance):
        return 2, "salt_or_variant"  # e.g. "metformin hydrochloride" for "Metformin"
    return 1, "partial_or_combination"  # e.g. a combination product containing the drug


def pick_best_label(labels: list[dict[str, Any]], term: str) -> tuple[dict[str, Any], str]:
    """Return the best-matching label and its match type; ties go to the newest label."""

    def sort_key(label: dict[str, Any]) -> tuple[int, str]:
        return match_rank(label, term)[0], str(label.get("effective_time", ""))

    best = max(labels, key=sort_key)
    return best, match_rank(best, term)[1]


# --- Flattening a label into CSV columns 


def flatten_label(label: dict[str, Any], max_text_chars: int | None = None) -> dict[str, str]:
    """Turn one label record into flat fda_* columns."""
    openfda = label.get("openfda") or {}
    set_id = str(label.get("set_id", ""))
    fields = {
        "fda_label_id": str(label.get("id", "")),
        "fda_set_id": set_id,
        "fda_version": str(label.get("version", "")),
        "fda_effective_time": _format_date(str(label.get("effective_time", ""))),
        "fda_dailymed_url": f"{DAILYMED_URL}{set_id}" if set_id else "",
    }
    for name in OPENFDA_FIELDS:
        fields[f"fda_{name}"] = _join_unique(openfda.get(name))
    for name in TEXT_FIELDS:
        fields[f"fda_{name}"] = _join_text(label.get(name), max_text_chars)
    return fields


def _as_list(value: Any) -> list[str]:
    """openFDA returns most fields as lists of strings; accept a bare value too."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value if v is not None]
    return [str(value)]


def _join_unique(value: Any) -> str:
    """["ORAL", "ORAL"] -> "ORAL"; ["A", "B"] -> "A; B" """
    return "; ".join(dict.fromkeys(v.strip() for v in _as_list(value) if v.strip()))


def _join_text(value: Any, max_chars: int | None) -> str:
    """Collapse the irregular whitespace in label text and keep paragraphs apart."""
    paragraphs = (" ".join(p.split()) for p in _as_list(value))
    text = "\n\n".join(p for p in paragraphs if p)
    if max_chars and len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _format_date(yyyymmdd: str) -> str:
    """20240131 -> 2024-01-31 (anything else is returned unchanged)."""
    if len(yyyymmdd) == 8 and yyyymmdd.isdigit():
        return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"
    return yyyymmdd
