from design_state import InputArtifact, parse_entity


def test_input_artifact_round_trip():
    artifact = InputArtifact(
        id="inp-board-outline",
        kind="board_outline",
        path="inputs/board.csv",
        sha256="a" * 64,
        provenance={"source": "customer"},
    )

    assert parse_entity(artifact.model_dump()) == artifact
