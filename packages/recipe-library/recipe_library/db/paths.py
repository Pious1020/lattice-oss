"""One canonical local database path shared by ingestion and retrieval."""

from pathlib import Path


DEFAULT_DATABASE_PATH = Path(__file__).with_name("recipes.db")


__all__ = ["DEFAULT_DATABASE_PATH"]
