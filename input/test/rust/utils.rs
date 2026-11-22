pub fn calculate(a: i32, b: i32) -> i32 {
    divide(a, b)
}

fn divide(a: i32, b: i32) -> i32 {
    if b == 0 {
        panic!("Division by zero in utils.rs");
    }

    a / b
}