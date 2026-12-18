import math

def check_pattern_separation(points_a, points_b, min_dist_mm, id_a, id_b) -> list[dict]:
    conflicts = []
    for i, p_a in enumerate(points_a):
        for j, p_b in enumerate(points_b):
            dist = math.hypot(p_a[0] - p_b[0], p_a[1] - p_b[1])
            if dist < min_dist_mm:
                conflicts.append({
                    'a': id_a,
                    'b': id_b,
                    'pair': [i, j],
                    'dist_mm': float(dist)
                })
    return conflicts
