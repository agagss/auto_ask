#include "vec_math.hpp"
#include <stdexcept>

inline double sum(const std::vector<double>& v) {
    double total = 0;
    for (size_t i = 0; i < v.size(); ++i) {
        total += v[i];
    }
    return total;
}

inline double max_of(const std::vector<double>& v) {
    if (v.empty()) {
        throw std::invalid_argument("max_of requires at least one value");
    }

    double best = v.front();
    for (double x : v) {
        if (x > best) {
            best = x;
        }
    }
    return best;
}
