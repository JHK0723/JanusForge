"""Curated runtime image allow-list for the Docker sandbox."""

from __future__ import annotations

CURATED_IMAGES: frozenset[str] = frozenset(
    {
        "janusforge/python-cpu:3.12",
        "janusforge/python-gpu:3.12",
        "python:3.12-slim",
    }
)


def validate_image(image: str, allowed_images: frozenset[str] = CURATED_IMAGES) -> str:
    """Validate that the requested container image is in the curated allow-list."""
    cleaned = image.strip()
    if not cleaned or cleaned not in allowed_images:
        raise ValueError(f"Image {image!r} is not in the curated sandbox allow-list")
    return cleaned
