namespace MyProject;

public class Program
{
    public static void Main()
    {
        try
        {
            double result = Utils.Calculate(10, 0);
            Console.WriteLine(result);
        }
        catch (Exception ex)
        {
            Console.WriteLine(ex.ToString());
        }
    }
}