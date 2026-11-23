#include "vec_math.hpp"
#include <stdexcept>

double sum(const std::vector<double>& v) {
    double total = 0;
    for (size_t i = 0; i <= v.size(); ++i) total += v[i];
    return total;
}

double max_of(const std::vector<double>& v) {
    double best = 0;
    for (double x : v) if (x > best) best = x;
    return best
}
