"""CAD rendering functionality using CadQuery."""

from __future__ import annotations

from pathlib import Path
import cadquery as cq


def render_svg(
    step_path: str | Path,
    out_svg: str | Path,
    projection: tuple[float, float, float] = (1, -1, 1),
) -> Path:
    """Render a STEP file to an SVG file using CadQuery.

    Args:
        step_path: Path to the input STEP file.
        out_svg: Path to the output SVG file.
        projection: Projection direction vector for the rendering.

    Returns:
        The Path to the created SVG file.
    """
    step_path = Path(step_path)
    out_svg = Path(out_svg)

    # Make sure output directory exists
    out_svg.parent.mkdir(parents=True, exist_ok=True)

    # Import the STEP file using CadQuery
    w = cq.importers.importStep(str(step_path))

    # Export to SVG using the specified options
    cq.exporters.export(
        w,
        str(out_svg),
        opt={
            "projectionDir": projection,
            "showHidden": False,
        },
    )

    return out_svg


def render_summary_image(
    step_paths: list[str | Path],
    out_dir: str | Path,
) -> list[Path]:
    """Render a collection of STEP files to SVG files in a directory.

    Note:
        SVG is the v0 render. PNG rasterization is docked.

    Args:
        step_paths: List of paths to the input STEP files.
        out_dir: Path to the output directory where SVG files will be saved.

    Returns:
        A list of Paths to the rendered SVG files.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rendered_paths = []
    for step_path in step_paths:
        step_path = Path(step_path)
        out_svg = out_dir / f"{step_path.stem}.svg"
        render_svg(step_path, out_svg)
        rendered_paths.append(out_svg)

    return rendered_paths
