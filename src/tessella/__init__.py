"""Tessella: a local quality investigator for test engineers.

Every failed test in a report, and every finding from an API or security scanner, becomes a
Case. Each run takes the cases through the same steps: read the reports, group failures that
are the same problem, recall what the team already decided, gather evidence, ask a model for
a verdict that cites that evidence, and draft a ticket for a person to review.
"""

__version__ = "0.1.0"
