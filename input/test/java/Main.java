public class Main {
    public static void main(String[] args) {
        try {
            double result = Utils.calculate(10, 0);
            System.out.println(result);
        } catch (Exception e) {
            System.err.println(e);
            e.printStackTrace();
        }
    }
}