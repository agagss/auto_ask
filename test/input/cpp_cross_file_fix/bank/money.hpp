#pragma once

#include <cstdio>
#include <cstdlib>
#include <string>

// Amounts of money, stored as whole cents.
struct Money {
    long cents = 0;
};

// "$12.05", "-$3.40": dollars with exactly 2 decimals.
inline std::string to_string(Money money) {
    const long absolute_cents = std::labs(money.cents);
    char buffer[32];
    std::snprintf(
        buffer,
        sizeof(buffer),
        "%s$%ld.%02ld",
        money.cents < 0 ? "-" : "",
        absolute_cents / 100,
        absolute_cents % 100
    );
    return buffer;
}
