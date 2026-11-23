// Shop settings. TAX_RATE is a fraction (0.2 = 20 %).
const { formatMoney } = require('./format');

const config = {
  currency: '€',
  TAX_RATE: 0.2,
  // Shown on the receipt, e.g. "free delivery over €20.00".
  deliveryNote: () => `free delivery over ${formatMoney(2000)}`,
};

module.exports = config;
