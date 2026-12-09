"""Minimal URL slug helper (intentionally buggy for the cascade demo)."""


def slugify(text: str) -> str:
    """Convert text into a lowercase, hyphen-separated URL slug."""
    # Intentional bug: leaves uppercase, punctuation, repeated spaces, and edge hyphens.
    return text.replace(" ", "-")
