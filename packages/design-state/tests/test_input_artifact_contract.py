import pytest
from pydantic import ValidationError

from design_state import InputArtifact, parse_entity


def test_input_artifact_provenance_and_hash():
    # Test valid configuration
    valid_sha256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    artifact = InputArtifact(
        id="inp-drawing-001",
        kind="reference_step",
        path="inputs/bracket.step",
        sha256=valid_sha256,
        provenance={"source": "customer", "author": "Alice"},
    )

    # Verify attributes
    assert artifact.sha256 == valid_sha256
    assert artifact.provenance == {"source": "customer", "author": "Alice"}

    # Test round trip parsing
    dumped = artifact.model_dump()
    parsed = parse_entity(dumped)
    assert parsed == artifact


def test_input_artifact_requires_hash_and_provenance():
    with pytest.raises(ValidationError):
        InputArtifact(
            id="inp-drawing-002",
            kind="reference_step",
            path="inputs/part.step",
        )


def test_input_artifact_sha256_validation():
    # Must be 64 characters
    with pytest.raises(ValidationError) as exc_info:
        InputArtifact(
            id="inp-drawing-003",
            kind="reference_step",
            path="inputs/part.step",
            sha256="abc123",
            provenance={"source": "customer"},
        )
    assert "sha256 must be a 64-character hexadecimal string" in str(exc_info.value)

    # Must be hexadecimal only
    invalid_hex = "g3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    with pytest.raises(ValidationError) as exc_info:
        InputArtifact(
            id="inp-drawing-004",
            kind="reference_step",
            path="inputs/part.step",
            sha256=invalid_hex,
            provenance={"source": "customer"},
        )
    assert "sha256 must be a 64-character hexadecimal string" in str(exc_info.value)


def test_input_artifact_sha256_case_normalization():
    uppercase_sha = "E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855"
    artifact = InputArtifact(
        id="inp-drawing-005",
        kind=" REFERENCE_STEP ",
        path="inputs/part.step",
        sha256=uppercase_sha,
        provenance={"source": "customer"},
    )
    assert artifact.kind == "reference_step"
    assert artifact.sha256 == uppercase_sha.lower()


@pytest.mark.parametrize(
    ("kind", "path"),
    [
        ("board_outline", "inputs/board.step"),
        ("reference_step", "inputs/board.csv"),
        ("pdf", "inputs/drawing.pdf"),
    ],
)
def test_input_artifact_rejects_noncanonical_kind_suffix_bindings(kind, path):
    with pytest.raises(ValidationError):
        InputArtifact(
            id="inp-invalid-binding",
            kind=kind,
            path=path,
            sha256="a" * 64,
            provenance={"source": "customer"},
        )


def test_input_artifact_rejects_blank_provenance_source():
    with pytest.raises(ValidationError, match="provenance.source"):
        InputArtifact(
            id="inp-blank-source",
            kind="board_outline",
            path="inputs/board.csv",
            sha256="a" * 64,
            provenance={"source": "  "},
        )
