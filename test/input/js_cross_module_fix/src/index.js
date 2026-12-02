// Prints a receipt: node src/index.js
const { Cart } = require('./cart');
const { formatMoney } = require('./format');
const config = require('./config');

async function main() {
  const cart = new Cart().add('apple', 3).add('bread').add('milk', 2);
  const t = await cart.totals();
  console.log(`subtotal ${formatMoney(t.subtotal)}`);
  console.log(`tax      ${formatMoney(t.tax)}`);
  console.log(`total    ${formatMoney(t.total)}`);
  console.log(config.deliveryNote());
}

main().catch((err) => { console.error(err.message); process.exitCode = 1; });
