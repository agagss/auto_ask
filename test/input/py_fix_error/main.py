"""Prints mean, median and mode of numbers given on the command line."""
import sys

from stats.basic import mean, median, mode


def main(argv):
    """Inputs: argv (list[str]) - numbers. Output: None; prints the results."""
    numbers = [float(a) for a in argv]
    print(f"mean:   {mean(numbers)}")
    print(f"median: {median(numbers)}")
    print(f"mode:   {mode(numbers)}")


if __name__ == "__main__":
    main(sys.argv[1:])
