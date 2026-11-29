"use strict";

const config = require("./config");

function formatCurrency(amount, currency = config.currency) {
    return new Intl.NumberFormat(config.locale, {
        style: "currency",
        currency
    }).format(amount);
}

module.exports = { formatCurrency };
