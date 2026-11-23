"""Counts words in a text file: python wordfreq.py <file>."""
import sys


def count_words(text):
    """Inputs: text (str). Output: dict[str, int] - word -> count."""
    counts = {}
    for word in text.split():
        counts[word] = counts.get(word, 0) + 1
    return counts


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as f:
        for word, n in sorted(count_words(f.read()).items(), key=lambda kv: -kv[1])[:5]:
            print(n, word)
