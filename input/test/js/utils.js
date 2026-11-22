export function calculate(a, b) {
    return divide(a, b);
}

function divide(a, b) {
    if (b === 0) {
        throw new Error("Division by zero");
    }

    return a / b;
}