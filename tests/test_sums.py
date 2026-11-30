"""add_up(): dollars added the same way on every supported Python, as Python 3.14's sum() adds them."""

from __future__ import annotations

import random
import sys

import pytest

from agent_tracer.sums import add_up


@pytest.mark.parametrize("values, total", [
    ([0.1] * 10, 1.0),  # Python 3.11's sum() gives 0.9999999999999999
    ([1e100, 1.0, -1e100], 1.0),  # 3.11: 0.0
    ([1e100, 1, -1e100], 1.0),  # an int among floats is compensated too (3.12 and 3.13: 0.0)
    ([0.1, 1, 0.2], 1.3),
    ([], 0),
    ([1, 2, True], 4),
    ([2, 0.5], 2.5),
    ([float("inf"), 1.0], float("inf")),
])
def test_add_up_gives_the_same_on_every_python(values, total):
    got = add_up(values)
    assert got == total and type(got) is type(total)


@pytest.mark.skipif(sys.version_info < (3, 14), reason="sum() adds this way from Python 3.14")
def test_add_up_is_what_sum_gives_on_python_3_14_and_later():
    rng = random.Random(20261130)
    for _ in range(2_000):
        values = [rng.choice([rng.random() * 10 ** rng.randint(-8, 3), rng.randint(0, 9), -rng.random()]) for _ in range(rng.randint(0, 40))]
        assert add_up(values) == sum(values) and type(add_up(values)) is type(sum(values)), values
