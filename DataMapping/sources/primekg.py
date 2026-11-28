## Read selected rows from PrimeKG's kg.csv.


from __future__ import annotations
import logging
from collections.abc import Collection
from pathlib import Path
import pandas as pd

logger = logging.getLogger(__name__)

DRUG_TYPE = "drug"
REQUIRED_COLUMNS = ("relation", "x_type", "x_name", "x_id", "x_source",
                    "y_type", "y_name", "y_id", "y_source")

# The 30 relation types in the Dataverse release of kg.csv. Rows involving drugs
# use: indication, contraindication, off-label use, drug_protein, drug_drug, drug_effect.

KNOWN_RELATIONS = frozenset({
    "anatomy_anatomy", "anatomy_protein_absent", "anatomy_protein_present",
    "bioprocess_bioprocess", "bioprocess_protein", "cellcomp_cellcomp",
    "cellcomp_protein", "contraindication", "disease_disease",
    "disease_phenotype_negative", "disease_phenotype_positive", "disease_protein",
    "drug_drug", "drug_effect", "drug_protein", "exposure_bioprocess",
    "exposure_cellcomp", "exposure_disease", "exposure_exposure", "exposure_molfunc",
    "exposure_protein", "indication", "molfunc_molfunc", "molfunc_protein",
    "off-label use", "pathway_pathway", "pathway_protein", "phenotype_phenotype",
    "phenotype_protein", "protein_protein",
})

# How rows are chosen:
#   first        the first N rows of the file, whatever they contain
#   drug         the first N rows that involve a drug
#   unique-drug  like "drug", but each row must bring in a drug not seen yet
SELECT_MODES = ("first", "drug", "unique-drug")

# Read everything as text so IDs keep their exact form and nothing turns into NaN.
_READ_OPTIONS = {"dtype": str, "keep_default_na": False}
_CHUNK_ROWS = 200_000
_PROGRESS_EVERY_ROWS = 1_000_000


def load_rows(
    path: str | Path,
    n: int | None = 20,
    select: str = "unique-drug",
    relations: Collection[str] | None = None,
    start: int = 0,
    end: int | None = None,
    chunk_rows: int = _CHUNK_ROWS,
) -> pd.DataFrame:
    # Return up to `n` rows of kg.csv, chosen as described for SELECT_MODES.

    # Row numbers are 0-based positions in kg.csv (header not counted), the same
    # numbers as the `kg_row` output column and the index of the returned DataFrame.
    # Only rows from `start` to `end` (both included) are considered; `end=None`
    # means "to the end of the file". `n=None` means no limit on how many rows are
    # returned. If `relations` is given, only rows with one of those relation types
    # are considered.
    
    path = Path(path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"PrimeKG CSV not found: {path}")
    if n is not None and n < 1:
        raise ValueError("n must be at least 1")
    if start < 0:
        raise ValueError("start can't be negative")
    if end is not None and end < start:
        raise ValueError(f"end ({end}) can't be before start ({start})")
    if select not in SELECT_MODES:
        raise ValueError(f"select must be one of {SELECT_MODES}, not {select!r}")
    relations = set(relations or ())
    if unknown := relations - KNOWN_RELATIONS:
        logger.warning("Not a relation type in kg.csv: %s", ", ".join(sorted(unknown)))

    picked: list[pd.DataFrame] = []
    picked_count = 0
    scanned = 0
    seen_drugs: set[str] = set()
    columns: list[str] = []
    next_progress_log = _PROGRESS_EVERY_ROWS
    limit = "" if n is None else f"/{n}"

    read_until = None if end is None else end + 1

    
    with pd.read_csv(path, chunksize=chunk_rows, nrows=read_until, **_READ_OPTIONS) as reader:
        for chunk in reader:
            if not columns:
                _check_columns(chunk, path)
                columns = list(chunk.columns)
            scanned += len(chunk)

            in_range = chunk[chunk.index >= start]
            hits = _matching_rows(in_range, select, relations, seen_drugs)
            if n is not None:
                hits = hits.head(n - picked_count)
            if not hits.empty:
                picked.append(hits)
                picked_count += len(hits)
                if select == "unique-drug":
                    seen_drugs.update(primary_drug_names(hits))
            if n is not None and picked_count >= n:
                break
            if scanned >= next_progress_log:
                logger.info("Scanned %s rows, %d%s selected so far...", f"{scanned:,}", picked_count, limit)
                next_progress_log += _PROGRESS_EVERY_ROWS

    logger.info("Scanned %s rows of %s and selected %d.", f"{scanned:,}", path.name, picked_count)
    if not picked:
        return pd.DataFrame(columns=columns)
    return pd.concat(picked)


def _matching_rows(
    chunk: pd.DataFrame, select: str, relations: set[str], seen_drugs: set[str]
) -> pd.DataFrame:
    
    hits = chunk
    if relations:
        hits = hits[hits["relation"].isin(relations)]
    if select != "first":
        hits = hits[involves_drug(hits)]
    if select == "unique-drug":
        names = primary_drug_names(hits)
        hits = hits[~names.isin(seen_drugs) & ~names.duplicated()]
    return hits


def involves_drug(df: pd.DataFrame) -> pd.Series:
    """True for rows where either end of the edge is a drug."""
    return df["x_type"].eq(DRUG_TYPE) | df["y_type"].eq(DRUG_TYPE)


def primary_drug_names(df: pd.DataFrame) -> pd.Series:
    """Lower-cased name of the drug in each row (the x side when both ends are drugs)."""
    names = df["x_name"].where(df["x_type"].eq(DRUG_TYPE), df["y_name"])
    return names.str.strip().str.casefold()


def drug_sides(row: pd.Series) -> list[str]:
    """Which ends of an edge are drugs: [], ["x"], ["y"], or ["x", "y"] for drug_drug."""
    return [side for side in ("x", "y") if row[f"{side}_type"] == DRUG_TYPE]


def _check_columns(df: pd.DataFrame, path: Path) -> None:
    missing = [column for column in REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise ValueError(
            f"{path.name} doesn't look like PrimeKG's kg.csv (missing: {', '.join(missing)})"
        )
