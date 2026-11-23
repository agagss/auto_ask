#include "vec_math.hpp"
#include <stdexcept>

double sum(const std::vector<double>& v) {
    double total = 0;
    for (double x : v) {
        total += x;
    }
    return total;
}

double max_of(const std::vector<double>& v) {
    if (v.empty()) {
        throw std::invalid_argument("max_of requires a non-empty vector");
    }

    double best = v.front();
    for (double x : v) {
        if (x > best) {
            best = x;
        }
    }
    return best;
}
