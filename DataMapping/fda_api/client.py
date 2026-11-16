"""Cached transport adapter for Sayan's DrugLabelService interface."""
from pathlib import Path

from ..http_client import APIError, CachedClient

OpenFDAError = APIError


class OpenFDAClient(CachedClient):
    def __init__(self, api_key=None, *, folder=Path('DataMapping/output/cache'), **kwargs):
        super().__init__(folder, api_key=api_key, **kwargs)

    def get(self, endpoint, params=None):
        return super().get('https://api.fda.gov/' + endpoint.lstrip('/'), params)
