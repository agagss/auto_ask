#pragma once
#include <string>
#include "bank/money.hpp"

// A bank account that can never go below zero.
class Account {
public:
    Account(std::string id, Money opening);
    const std::string& id() const;
    Money balance() const;
    void deposit(Money amount);
    // Takes amount out; returns false (and changes nothing) when the balance is too low.
    bool withdraw(Money amount);
private:
    std::string id_;
    Money balance_;
};
