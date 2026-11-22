public class Utils {
    public static double calculate(double a, double b) {
        return divide(a, b);
    }

    private static double divide(double a, double b) {
        if (b == 0) {
            throw new ArithmeticException("Division by zero in Utils.java");
        }

        return a / b;
    }
}