#include "bank/account.hpp"

Account::Account(std::string id, Money opening) : id_(std::move(id)), balance_(opening) {}

const std::string& Account::id() const { return id_; }

Money Account::balance() const { return balance_; }

void Account::deposit(Money amount) { balance_.cents += amount.cents; }

void Account::withdraw(Money amount) {
    balance_.cents -= amount.cents;
}
