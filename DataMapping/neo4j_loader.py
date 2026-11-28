"""Stable command for importing unified mapping outputs into Neo4j.

Implementation lives in graph/; this entry point also supports direct execution.
"""
from pathlib import Path
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = 'DataMapping'

from .graph.loader import main


if __name__ == '__main__':
    sys.exit(main())
