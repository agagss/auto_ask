#include "bank/ledger.hpp"

bool Ledger::transfer(Account& from, Account& to, Money amount) {
    const bool ok = from.withdraw(amount);
    if (ok) {
        to.deposit(amount);
    }

    log_.push_back(
        from.id() + " -> " + to.id() + " " + to_string(amount) +
        (ok ? " ok" : " refused")
    );
    return ok;
}

const std::vector<std::string>& Ledger::log() const {
    return log_;
}
