"""Pure openFDA search, candidate-ranking, and flattened-schema helpers.

HTTP calls and candidate retention live in labels.py. Ranking is a heuristic,
not product approval; only the flattened CSV presents the preferred candidate.
"""
from __future__ import annotations

import re
from typing import Any
DAILYMED_URL = "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid="

# Name fields searched (OR-ed together) for each drug.
SEARCH_FIELDS = ("openfda.generic_name", "openfda.brand_name", "openfda.substance_name")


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
