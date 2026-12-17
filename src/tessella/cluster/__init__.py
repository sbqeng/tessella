"""Grouping failures: cases with the same signature (the same error in the same code) are one group."""

from tessella.cluster.signature import cluster, signature

__all__ = ["cluster", "signature"]
