"""Sayan's openFDA helpers and service schema, with a cached transport adapter.

    client.py       HTTP, API key, retries, rate limiting (shared by all endpoints)
    drug_labels.py  /drug/label lookups and turning a label into CSV columns
"""

from .client import OpenFDAClient, OpenFDAError
from .drug_labels import RESULT_COLUMNS, DrugLabelService, LabelLookupResult

__all__ = [
    "RESULT_COLUMNS",
    "DrugLabelService",
    "LabelLookupResult",
    "OpenFDAClient",
    "OpenFDAError",
]
