# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Command alias used by LLMReport `prepare` to load the mapped graph into Neo4j; forwards to DataMapping.graph.loader.
# Output: Same as the loader: prints counts and writes Neo4j nodes and relationships.
"""Compatibility command for the existing LLMReport preparation workflow."""

from DataMapping.graph.loader import main


if __name__ == '__main__':
    raise SystemExit(main())
