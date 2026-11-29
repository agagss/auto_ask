"""Prints mean, median and mode of numbers given on the command line."""

import sys

from stats.basic import mean, median, mode

def main(argv):
    """Print statistics for command-line numbers; show usage when none are supplied."""
    if not argv:
        print("Usage: python main.py <number> [<number> ...]")
        return 0

    try:
        numbers = [float(argument) for argument in argv]
    except ValueError:
        print("Error: all arguments must be numbers.", file=sys.stderr)
        return 2

    print(f"mean:   {mean(numbers)}")
    print(f"median: {median(numbers)}")
    print(f"mode:   {mode(numbers)}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
