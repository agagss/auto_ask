// Unit prices in cents, read from data/prices.json.
const fs = require('fs/promises');
const path = require('path');

const FILE = path.join(__dirname, '..', 'data', 'prices.json');

async function priceOf(sku) {
  const prices = JSON.parse(await fs.readFile(FILE, 'utf8'));
  if (!(sku in prices)) throw new Error(`unknown product: ${sku}`);
  return prices[sku];
}

module.exports = { priceOf };
