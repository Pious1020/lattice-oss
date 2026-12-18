"""Tests for common packages extra modules (runlogging, version, hashutil)."""

from __future__ import annotations

import hashlib
import logging
import subprocess
from pathlib import Path
from unittest.mock import patch

from common.hashutil import sha256_file
from common.runlogging import get_run_logger
from common.version import ENGINE_VERSION, engine_version


def test_logger_idempotency(tmp_path: Path) -> None:
    # Set up first run dir
    run_dir_a = tmp_path / "run_a"
    logger_name = "test_lattice_logger"

    logger = get_run_logger(run_dir_a, name=logger_name)
    assert isinstance(logger, logging.Logger)
    assert logger.propagate is False

    # Check that it has exactly one FileHandler pointing to the correct file
    file_handlers = [h for h in logger.handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers) == 1
    handler = file_handlers[0]
    expected_path_a = (run_dir_a / "run.log").resolve()
    assert Path(handler.baseFilename).resolve() == expected_path_a

    # Log a message and check file content
    test_msg_1 = "first message to run_a"
    logger.info(test_msg_1)
    # Flush handler to make sure it's written
    handler.flush()
    log_content_a = expected_path_a.read_text()
    assert log_content_a.strip() == test_msg_1

    # Call get_run_logger again with the same directory and name
    logger2 = get_run_logger(run_dir_a, name=logger_name)
    assert logger2 is logger
    file_handlers2 = [h for h in logger.handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers2) == 1

    # Log another message and check file content
    test_msg_2 = "second message to run_a"
    logger.info(test_msg_2)
    handler.flush()
    log_content_a = expected_path_a.read_text()
    assert test_msg_1 in log_content_a
    assert test_msg_2 in log_content_a

    # Now call get_run_logger with a different run directory
    run_dir_b = tmp_path / "run_b"
    logger3 = get_run_logger(run_dir_b, name=logger_name)
    assert logger3 is logger

    # The file handler should now be updated to point to run_b
    file_handlers3 = [h for h in logger.handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers3) == 1
    handler3 = file_handlers3[0]
    expected_path_b = (run_dir_b / "run.log").resolve()
    assert Path(handler3.baseFilename).resolve() == expected_path_b

    # Log a message and check it writes to run_b and not run_a anymore
    test_msg_3 = "message to run_b"
    logger.info(test_msg_3)
    handler3.flush()
    log_content_b = expected_path_b.read_text()
    assert log_content_b.strip() == test_msg_3


def test_version_basic() -> None:
    assert ENGINE_VERSION == "0.2.0"
    v = engine_version()
    assert isinstance(v, str)
    assert len(v) > 0


def test_version_fallback() -> None:
    # Mock subprocess.run to simulate a failure/timeout to check fallback to ENGINE_VERSION
    with patch("subprocess.run") as mock_run:
        mock_run.side_effect = subprocess.TimeoutExpired(cmd=["git"], timeout=0.5)
        assert engine_version() == ENGINE_VERSION

    with patch("subprocess.run") as mock_run:
        mock_run.side_effect = FileNotFoundError()
        assert engine_version() == ENGINE_VERSION


def test_hashutil(tmp_path: Path) -> None:
    test_file = tmp_path / "data.txt"
    content = b"hello lattice mechanics 123!"
    test_file.write_bytes(content)

    # Compute expected hash using direct hashlib
    expected_full = hashlib.sha256(content).hexdigest()

    # Match full digest
    assert sha256_file(test_file, prefix_len=None) == expected_full

    # Match default prefix length 16
    assert sha256_file(test_file) == expected_full[:16]

    # Match custom prefix length
    assert sha256_file(test_file, prefix_len=8) == expected_full[:8]
    assert sha256_file(test_file, prefix_len=32) == expected_full[:32]
