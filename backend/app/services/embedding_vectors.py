"""Shared protocol/disk/scoring validation; no dimension truncation."""
import math


def embedding_batch_limit(dimensions):
    # Reserve JSON metadata and 32 bytes per ordinary float64 representation.
    # Keep legal high-dimensional batches below the 4MiB response envelope.
    return min(64, (4 * 1024 * 1024 - 65536) // (dimensions * 32 + 256))


def valid_vector(value, dimensions):
    if (not isinstance(value, list) or len(value) != dimensions or not value or
            any(type(item) not in (int, float) or not math.isfinite(item) for item in value)):
        raise ValueError('invalid embedding vector')
    norm = math.hypot(*value)
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError('invalid embedding norm')
    return [float(item) for item in value]


def normalized(value, dimensions):
    vector = valid_vector(value, dimensions)
    norm = math.hypot(*vector)
    return [item / norm for item in vector]
