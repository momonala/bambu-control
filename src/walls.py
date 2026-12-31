"""Finds parts of a model thinner than the nozzle, which print weakly or not at all."""

import io

import numpy as np
import trimesh
from pydantic import BaseModel
from shapely.geometry import Polygon

MITRE = 2
SLACK_MM = 0.01


class ThinRegion(BaseModel):
    lowest: float
    highest: float


def lost_area(outline: Polygon, width: float) -> float:
    """Area that vanishes when everything narrower than `width` is removed."""
    radius = width / 2 - SLACK_MM
    kept = outline.buffer(-radius, join_style=MITRE).buffer(radius, join_style=MITRE)
    pieces = outline.difference(kept)
    smallest = width * width / 2
    return sum(piece.area for piece in getattr(pieces, "geoms", [pieces]) if piece.area > smallest)


def thin_region(mesh: trimesh.Trimesh, width: float, layer_height: float) -> ThinRegion | None:
    bottom, top = mesh.bounds[:, 2]
    thin = []
    for height in np.arange(bottom + layer_height / 2, top, layer_height):
        section = mesh.section(plane_origin=[0, 0, height], plane_normal=[0, 0, 1])
        if section is None:
            continue
        flat, _ = section.to_2D(to_2D=np.eye(4))
        if any(lost_area(outline, width) for outline in flat.polygons_full):
            thin.append(float(height - bottom))
    return ThinRegion(lowest=min(thin), highest=max(thin)) if thin else None


def load_mesh(content: bytes) -> trimesh.Trimesh:
    return trimesh.load(io.BytesIO(content), file_type="3mf", force="mesh")
