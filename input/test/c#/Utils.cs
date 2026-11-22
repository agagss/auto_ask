namespace MyProject;

public static class Utils
{
    public static double Calculate(double a, double b)
    {
        return Divide(a, b);
    }

    private static double Divide(double a, double b)
    {
        if (b == 0)
        {
            throw new DivideByZeroException("Division by zero in Utils.cs");
        }

        return a / b;
    }
}