# SPDX-License-Identifier: MIT
# Copyright (c) 2021 Yifu Zhang
# Adapted ByteTrack matching: normalized continuous boxes + SciPy solver.
import numpy as np
from scipy.optimize import linear_sum_assignment


def iou_distance(atracks, btracks):
    a = np.asarray([item.tlbr for item in atracks], dtype=float).reshape(-1, 4)
    b = np.asarray([item.tlbr for item in btracks], dtype=float).reshape(-1, 4)
    if not len(a) or not len(b):
        return np.ones((len(a), len(b)))
    left = np.maximum(a[:, None, :2], b[None, :, :2])
    right = np.minimum(a[:, None, 2:], b[None, :, 2:])
    intersection = np.prod(np.maximum(0.0, right - left), axis=2)
    area_a = np.prod(np.maximum(0.0, a[:, 2:] - a[:, :2]), axis=1)
    area_b = np.prod(np.maximum(0.0, b[:, 2:] - b[:, :2]), axis=1)
    union = area_a[:, None] + area_b[None, :] - intersection
    return 1.0 - intersection / np.maximum(union, 1e-12)


def fuse_score(cost_matrix, detections):
    return 1.0 - (1.0 - cost_matrix) * np.asarray([item.score for item in detections])[None, :]


def linear_assignment(cost_matrix, thresh):
    n, m = cost_matrix.shape
    if not n or not m:
        return np.empty((0, 2), dtype=int), tuple(range(n)), tuple(range(m))
    # Dummy unmatched assignments cost half the threshold on each side, same
    # cutoff semantics as lapjv(cost_limit=thresh). Never post-filter a forced
    # complete assignment, which can discard a valid lower-cost partial match.
    size = n + m
    cost = np.full((size, size), thresh + 1.0)
    cost[:n, :m] = cost_matrix
    cost[:n, m:] = thresh / 2
    cost[n:, :m] = thresh / 2
    cost[n:, m:] = 0.0
    rows, cols = linear_sum_assignment(cost)
    matches = [(int(a), int(b)) for a, b in zip(rows, cols, strict=True) if a < n and b < m and cost_matrix[a, b] <= thresh]
    used_a, used_b = {a for a, _ in matches}, {b for _, b in matches}
    return np.asarray(matches, dtype=int).reshape(-1, 2), tuple(i for i in range(n) if i not in used_a), tuple(i for i in range(m) if i not in used_b)
