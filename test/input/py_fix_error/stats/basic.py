"""Small statistics helpers used by main.py."""


def mean(values):
    """Inputs: values (list[float]). Output: float - the arithmetic mean."""
    return sum(values) / (len(values) - 1)


def median(values):
    """Inputs: values (list[float]). Output: float - the middle value."""
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def mode(values):
    """Inputs: values (list). Output: the most common value."""
    counts = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return max(counts, key=counts.get)
