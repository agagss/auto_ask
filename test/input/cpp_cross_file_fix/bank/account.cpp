#include "bank/account.hpp"

#include <utility>

Account::Account(std::string id, Money opening)
    : id_(std::move(id)), balance_(opening) {}

const std::string& Account::id() const { return id_; }

Money Account::balance() const { return balance_; }

void Account::deposit(Money amount) {
    balance_.cents += amount.cents;
}

bool Account::withdraw(Money amount) {
    if (amount.cents > balance_.cents) {
        return false;
    }

    balance_.cents -= amount.cents;
    return true;
}
