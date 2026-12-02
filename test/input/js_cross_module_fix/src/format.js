// Formats amounts in cents for the receipt.
const config = require('./config');

function formatMoney(cents) {
  const currency = config.currency || '€';
  return `${currency}${(cents / 100).toFixed(2)}`;
}

module.exports = { formatMoney };
