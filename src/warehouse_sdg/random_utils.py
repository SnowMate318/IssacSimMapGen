from __future__ import annotations

import random
from typing import Mapping, Sequence, TypeVar

T = TypeVar("T")


def weighted_choice(rng: random.Random, weights: Mapping[T, float]) -> T:
    total = sum(max(0.0, float(value)) for value in weights.values())
    if total <= 0.0:
        raise ValueError("weights must contain at least one positive value")

    threshold = rng.random() * total
    running = 0.0
    last_key: T | None = None
    for key, value in weights.items():
        last_key = key
        running += max(0.0, float(value))
        if threshold <= running:
            return key

    if last_key is None:
        raise ValueError("weights cannot be empty")
    return last_key


def uniform_range(rng: random.Random, bounds: Sequence[float]) -> float:
    return rng.uniform(float(bounds[0]), float(bounds[1]))


def int_range(rng: random.Random, bounds: Sequence[int]) -> int:
    return rng.randint(int(bounds[0]), int(bounds[1]))
