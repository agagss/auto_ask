"use strict";

const { calculateSubtotal, calculateTotal } = require("./pricing");
const { formatCurrency } = require("./format");

class Cart {
    constructor(items = []) {
        this.items = items.map(item => ({
            ...item,
            quantity: item.quantity === undefined ? 1 : item.quantity
        }));
    }

    add(product, quantity = 1) {
        if (!product || typeof product.price !== "number" || !Number.isFinite(product.price)) {
            throw new TypeError("Product must have a finite numeric price");
        }
        if (!Number.isInteger(quantity) || quantity <= 0) {
            throw new RangeError("Quantity must be a positive integer");
        }

        const existing = this.items.find(item => item.id === product.id);
        if (existing && product.id !== undefined) {
            existing.quantity += quantity;
        } else {
            this.items.push({ ...product, quantity });
        }

        return this;
    }

    remove(productId) {
        const index = this.items.findIndex(item => item.id === productId);
        if (index !== -1) {
            this.items.splice(index, 1);
        }
        return this;
    }

    clear() {
        this.items = [];
        return this;
    }

    subtotal() {
        return calculateSubtotal(this.items);
    }

    total(taxRate) {
        return taxRate === undefined
            ? calculateTotal(this.items)
            : calculateTotal(this.items, taxRate);
    }

    formattedTotal(currency) {
        return formatCurrency(this.total(), currency);
    }
}

module.exports = Cart;
