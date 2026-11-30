"""Shared code of the verify and publish sub-actions; standard library only."""


class ReleaseError(Exception):
    """A release could not establish its evidence, or a write it needs was refused."""
