"use strict";

const config = require("./config");

function calculateSubtotal(items) {
    return items.reduce((total, item) => {
        return total + item.price * item.quantity;
    }, 0);
}

function calculateTotal(items, taxRate = config.taxRate) {
    return calculateSubtotal(items) * (1 + taxRate);
}

module.exports = {
    calculateSubtotal,
    calculateTotal
};
