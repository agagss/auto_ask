#include <iostream>
#include "bank/account.hpp"
#include "bank/ledger.hpp"

int main() {
    Account alice("alice", Money{10000});   // $100.00
    Account bob("bob", Money{505});         // $5.05
    Ledger ledger;
    ledger.transfer(alice, bob, Money{2550});
    ledger.transfer(bob, alice, Money{100000});
    for (const auto& line : ledger.log()) std::cout << line << "\n";
    std::cout << alice.id() << " " << to_string(alice.balance()) << "\n";
    std::cout << bob.id() << " " << to_string(bob.balance()) << "\n";
    return 0;
}
