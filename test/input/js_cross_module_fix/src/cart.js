// A shopping cart: quantities per product, totals in cents.
const { priceOf } = require('./pricing');
const { TAX_RATE } = require('./config');

class Cart {
  constructor() {
    this.lines = new Map();
  }

  add(sku, qty = 1) {
    this.lines.set(sku, (this.lines.get(sku) || 0) + qty);
    return this;
  }

  // Resolves to { subtotal, tax, total } in whole cents (tax rounded to the nearest cent).
  async totals() {
    let subtotal = 0;
    for (const [sku, qty] of this.lines) {
      subtotal += priceOf(sku) * qty;
    }
    const tax = Math.round(subtotal * TAX_RATE);
    return { subtotal, tax, total: subtotal + tax };
  }
}

module.exports.Cart = Cart;
