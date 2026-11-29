#pragma once
#include <string>
#include <vector>
#include "bank/money.hpp"
#include "bank/account.hpp"

// Moves money between accounts and keeps a log line per transfer.
class Ledger {
public:
    // Moves amount from `from` to `to`; returns false and changes nothing when `from`
    // has too little. Every call adds one line to log(): "A -> B $1.00 ok" / "... refused".
    bool transfer(Account& from, Account& to, Money amount);
    const std::vector<std::string>& log() const;
private:
    std::vector<std::string> log_;
};
