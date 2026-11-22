from test.utils import cli, run_test

OUT_DIR = "output/test/java"

DEFAULT_TASK = """
Create a rational-number library in Java 17 (standard library only), package com.demo,
one public type per file under com/demo/:

  Fraction.java       - immutable final class Fraction implements Comparable<Fraction>:
                        constructor (long num, long den) normalises (lowest terms, sign on the
                        numerator, den 0 throws ArithmeticException("zero denominator"));
                        add, sub, mul, div (division by zero throws ArithmeticException),
                        compareTo, equals/hashCode, toString ("3/4", or "2" when den is 1)
  FractionParser.java - static Fraction parse(String s) for "a/b" or "a" (spaces allowed);
                        anything else throws IllegalArgumentException
This is a library: no Main class, no prints.

Add a ### Test case window for com/demo/Fraction.java whose test program checks
(compare toString() results):
 1. new Fraction(2, 4)                                  -> "1/2"
 2. new Fraction(1, 2).add(new Fraction(1, 3))          -> "5/6"
 3. new Fraction(3, 4).sub(new Fraction(3, 4))          -> "0"
 4. new Fraction(2, 3).mul(new Fraction(3, 2))          -> "1"
 5. new Fraction(1, 2).div(new Fraction(1, 4))          -> "2"
 6. new Fraction(1, -2)                                 -> "-1/2"
 7. new Fraction(1, 3).compareTo(new Fraction(2, 6))    -> 0, and the two are equals()
 8. [3/4, 1/2, 5/6] sorted with Collections.sort        -> "[1/2, 3/4, 5/6]"
 9. new Fraction(1, 0) throws ArithmeticException
Add a ### Test case window for com/demo/FractionParser.java whose test program checks:
 1. FractionParser.parse(" 6/8 ")                       -> "3/4"
 2. FractionParser.parse("5")                           -> "5"
 3. FractionParser.parse("x/y") throws IllegalArgumentException
"""


async def main(bot_name: str, task: str) -> None:
    """Inputs: bot_name (str); task (str). Output: None. .java -> JavaAgent."""
    await run_test(bot_name, OUT_DIR, task, title="java_pipeline",
                   target_filename="com/demo/Fraction.java", folder_name=f"{OUT_DIR}/fractions",
                   include_source=False, timeout=120)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
