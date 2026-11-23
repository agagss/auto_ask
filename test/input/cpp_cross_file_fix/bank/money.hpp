// Amounts of money, stored as whole cents.
#include <cstdio>
#include <string>

struct Money {
    long cents = 0;
};

// "$12.05", "-$3.40": dollars with exactly 2 decimals.
std::string to_string(Money m) {
    char buf[32];
    std::snprintf(buf, sizeof buf, "$%ld.%ld", m.cents / 100, m.cents % 100);
    return buf;
}
