"""Ensure sandbox root is importable for `from src...` inside isolated temp directories."""
import sys
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
