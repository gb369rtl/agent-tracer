"""Adding up dollars the same way on every Python.

The built-in sum() changed between versions: Python 3.11 adds floats one after another, 3.12
adds them with Neumaier's compensated summation, and 3.14 compensates ints mixed in with them
too. A run's cost, a customer's total or a share could then differ in its last bit from one
Python to another, and from the in-browser viewer (web/traces.js). add_up() is sum() as Python
3.14 and later compute it, on every version this library supports.
"""

from __future__ import annotations

import math
from collections.abc import Iterable


def add_up(values: Iterable[float]) -> float:
    """sum(values), as Python 3.14+ computes it: ints added exactly until the first float, then Neumaier's
    compensated sum, the compensation added at the end if it is finite. An empty or all-int input gives an int."""
    exact = 0
    items = iter(values)
    for x in items:
        if isinstance(x, int):  # bools too, as sum() counts them
            exact += x
            continue
        total, c = exact + x, 0.0  # sum() moves from its int path to its float path here
        for y in items:
            y = float(y)
            t = total + y
            c += (total - t) + y if abs(total) >= abs(y) else (y - t) + total
            total = t
        return total + c if c and math.isfinite(c) else total
    return exact
