"""Repeatable sampling for small, independent mask edits."""

import numpy as np


def choose(group, limit, seed):
    """Keep the lowest priorities, assigned by sheet seed and absolute pixel index.

    Sampling from the compressed list of matches shifts later picks every time
    a pixel enters or leaves a class. Permuting the indices themselves keeps
    unchanged pixels in the same order of preference. Return in scan order so
    an unrelated label edit also leaves the training row order stable.
    """
    indices = np.flatnonzero(group)
    if len(indices) <= limit:
        return indices
    # lowbias32 is a permutation of the 32-bit indices in our atlas sizes.
    priority = indices.astype(np.uint32) ^ np.uint32(seed)
    priority ^= priority >> 16
    priority *= np.uint32(0x7FEB352D)
    priority ^= priority >> 15
    priority *= np.uint32(0x846CA68B)
    priority ^= priority >> 16
    return np.sort(indices[np.argpartition(priority, limit)[:limit]])
