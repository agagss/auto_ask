import { calculate } from "./utils.js";

function main() {
    const result = calculate(10, 0);
    console.log(result);
}

try {
    main();
} catch (error) {
    console.error(error.stack);
}