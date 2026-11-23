#include <iostream>
#include "vec_math.hpp"

int main() {
    std::vector<double> v{-3.0, -1.5, -7.0};
    std::cout << "sum: " << sum(v) << "\n";
    std::cout << "max: " << max_of(v) << "\n";
    return 0;
}
