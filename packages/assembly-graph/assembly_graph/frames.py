"""Frame tree: resolve any frame's pose in world coordinates."""

from __future__ import annotations

from design_state import Entity, Frame, Transform

from .transform import Pose


class FrameTree:
    def __init__(self, entities: list[Entity]):
        self.frames: dict[str, Frame] = {e.id: e for e in entities if isinstance(e, Frame)}
        self.transforms: dict[str, Transform] = {
            e.id: e for e in entities if isinstance(e, Transform)
        }

    def pose_in_world(self, frame_id: str) -> Pose:
        pose = Pose()
        seen: set[str] = set()
        cur: str | None = frame_id
        while cur is not None:
            if cur in seen:
                raise ValueError(f"frame cycle at {cur}")
            seen.add(cur)
            frame = self.frames.get(cur)
            if frame is None:
                raise KeyError(f"unknown frame {cur}")
            if frame.transform_to_parent:
                xf = self.transforms[frame.transform_to_parent]
                local = Pose(t=xf.translation_mm, q=xf.rotation_quat)
                pose = local.compose(pose)
            cur = frame.parent
        return pose

    def point_in_world(self, frame_id: str, p: tuple[float, float, float]) -> tuple[float, float, float]:
        return self.pose_in_world(frame_id).apply(p)
