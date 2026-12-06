# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Command alias for the text retrieval CLI; forwards to TextRetrieval.engine.
# Output: Same as the engine: index files and search results.
"""Compatibility command for components using the original text CLI."""

from TextRetrieval.engine import main


if __name__ == '__main__':
    raise SystemExit(main())
