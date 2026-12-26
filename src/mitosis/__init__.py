"""MITOSIS: fork a warm Python machine into a parallel map.

One warm machine keeps expensive state in RAM. `Mitosis.forkmap` captures a
Virtax Point, starts clones from it and sends each clone a slice of the work.
Clones inherit the state copy-on-write: no pickle, no reload, no cold start.
"""

from .client import Mitosis, wait_health

__all__ = ["Mitosis", "wait_health"]
__version__ = "0.2.0"
