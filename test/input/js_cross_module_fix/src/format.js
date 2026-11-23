// Formats amounts in cents for the receipt.
const { currency } = require('./config');

function formatMoney(cents) {
  return `${currency}${(cents / 100).toFixed(2)}`;
}

module.exports = { formatMoney };
