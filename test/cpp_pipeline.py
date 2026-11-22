from test.utils import cli, run_test

OUT_DIR = "output/test/cpp"

DEFAULT_TASK = """
Create a small 2D geometry library in C++17 (standard library only), exactly these files:

  geometry/vec2.hpp    - struct Vec2 { double x, y; } with operator+, operator-, operator* (by
                         a double); inline free functions dot(a, b), cross(a, b) (z of the 3D
                         cross product: a.x*b.y - a.y*b.x) and length(v); header only
  geometry/shape.hpp   - abstract class Shape: virtual double area() const = 0,
                         virtual double perimeter() const = 0, virtual std::string name() const = 0,
                         virtual destructor
  geometry/shapes.hpp  - declares class Circle(Vec2 center, double radius) and
                         class Polygon(std::vector<Vec2> points), both derived from Shape
  geometry/shapes.cpp  - defines them: Polygon area by the shoelace formula (absolute value, so
                         clockwise and counter-clockwise give the same area), perimeter closes the
                         loop; Circle uses pi = std::acos(-1.0); the constructors throw
                         std::invalid_argument for radius <= 0 or fewer than 3 points
  main.cpp             - puts a Circle and a unit square in a std::vector<std::unique_ptr<Shape>>
                         and prints "<name> <area> <perimeter>" per shape with 3 decimals;
                         no input

Add a ### Test case window for geometry/shapes.cpp whose test program checks
(doubles compared with |got - want| < 1e-9):
 1. Polygon({{0,0},{4,0},{4,3}}).area() == 6 and its perimeter() == 12
 2. the same three points in clockwise order also give area 6
 3. Circle({0,0}, 2).area() == 4 * std::acos(-1.0)
 4. Circle({0,0}, 0) and Polygon({{0,0},{1,1}}) throw std::invalid_argument
Add a ### Test case window for geometry/vec2.hpp whose test program checks:
 dot({1,2},{3,4}) == 11, cross({1,0},{0,1}) == 1, length({3,4}) == 5
"""


async def main(bot_name: str, task: str) -> None:
    """
    Inputs: bot_name (str) - "chatgpt" or "claude"; task (str) - the task prompt.
    Output: None. main.cpp -> CppAgent: main.cpp is built with shapes.cpp and run,
    then both test programs are built and must exit with code 0.
    """
    await run_test(bot_name, OUT_DIR, task, title="cpp_pipeline",
                   target_filename="main.cpp", folder_name=f"{OUT_DIR}/geometry",
                   include_source=False, timeout=120)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
