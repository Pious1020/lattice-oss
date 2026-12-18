import cadquery as cq
import math


def build(params):
    result = cq.Workplane("XY").circle(20.0).circle(2.5).extrude(3.0)
    for blade_index in range(12):
        root_radius = 5.0
        tip_radius = 19.0
        half_thickness = 0.8
        base_angle = blade_index * math.tau / 12.0
        centers = []
        for sample_index in range(16):
            radius = root_radius + (tip_radius - root_radius) * sample_index / 15.0
            angle = base_angle + math.tan(math.radians(25.0)) * math.log(
                radius / root_radius
            )
            centers.append((radius * math.cos(angle), radius * math.sin(angle)))

        left = []
        right = []
        for sample_index, center in enumerate(centers):
            x_value, y_value = center
            previous = centers[max(0, sample_index - 1)]
            following = centers[min(len(centers) - 1, sample_index + 1)]
            delta_x = following[0] - previous[0]
            delta_y = following[1] - previous[1]
            length = math.hypot(delta_x, delta_y)
            normal_x = -delta_y / length
            normal_y = delta_x / length
            left.append(
                (
                    x_value + half_thickness * normal_x,
                    y_value + half_thickness * normal_y,
                )
            )
            right.append(
                (
                    x_value - half_thickness * normal_x,
                    y_value - half_thickness * normal_y,
                )
            )

        blade = (
            cq.Workplane("XY")
            .polyline(left + list(reversed(right)))
            .close()
            .extrude(6.0)
            .translate((0.0, 0.0, 3.0))
        )
        result = result.union(blade)
    return result.clean()
