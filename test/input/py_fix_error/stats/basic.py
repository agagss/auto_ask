"""Small statistics helpers used by main.py."""


def mean(values):
    """Inputs: values (list[float]). Output: float - the arithmetic mean."""
    if not values:
        raise ValueError("mean requires at least one value")
    return sum(values) / len(values)


def median(values):
    """Inputs: values (list[float]). Output: float - the middle value."""
    if not values:
        raise ValueError("median requires at least one value")

    ordered = sorted(values)
    middle = len(ordered) // 2

    if len(ordered) % 2:
        return ordered[middle]

    return (ordered[middle - 1] + ordered[middle]) / 2




def mode(values):
    """Inputs: values (list). Output: the most common value."""
    counts = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return max(counts, key=counts.get)
