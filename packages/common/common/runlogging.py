"""Idempotent logging setup for runs."""

from __future__ import annotations

import logging
from pathlib import Path


def get_run_logger(run_dir: str | Path, name: str = "lattice") -> logging.Logger:
    """Get a run-specific logger.

    Writes plain lines to <run_dir>/run.log. This is idempotent: multiple calls
    with the same run_dir and name will reuse the existing FileHandler without
    duplicating it, and will remove handlers pointing to other files on the same logger.
    """
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    log_file = (run_dir / "run.log").resolve()

    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # Find if we already have the correct FileHandler, and collect others to remove.
    has_target_handler = False
    handlers_to_remove = []

    for h in list(logger.handlers):
        if isinstance(h, logging.FileHandler):
            if Path(h.baseFilename).resolve() == log_file:
                has_target_handler = True
            else:
                handlers_to_remove.append(h)

    for h in handlers_to_remove:
        h.close()
        logger.removeHandler(h)

    if not has_target_handler:
        handler = logging.FileHandler(log_file)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)

    return logger
