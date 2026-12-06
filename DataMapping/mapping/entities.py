# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Forwards EntityMapper and load_aliases from DataMapping.main, the entity-linking step LLMReport calls.
# Output: Nothing; it only re-exports names.
"""Keep the teammate-facing entity API backed by the current implementation."""

from DataMapping.main import EntityMapper, load_aliases

__all__ = ['EntityMapper', 'load_aliases']
