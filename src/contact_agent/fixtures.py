"""The synthetic loan accounts every run starts from (fixtures/accounts.yaml).

The file holds each customer's verification answers in clear, because the scenarios
have to be able to say them. Only the keyed digest is ever written to a table.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from contact_tools.handlers import kba_digest
from contact_tools.records import Account

REPO_ROOT = Path(__file__).resolve().parents[2]
ACCOUNTS_FILE = REPO_ROOT / "fixtures" / "accounts.yaml"
SCENARIOS_DIR = REPO_ROOT / "scenarios"
# The servicing platform's business date for local runs. Terraform pins the same value
# on the tool functions (infra/envs/local), so payment-date rules are reproducible.
BUSINESS_DATE = "2026-11-02"


@dataclass(frozen=True)
class AccountFixture:
    account_id: str
    first_name: str
    ssn_last4: str
    date_of_birth: str
    phone_last4: str
    principal_balance_cents: int
    payoff_amount_cents: int
    payoff_good_through: str
    next_due_date: str
    next_payment_cents: int
    past_due_cents: int = 0
    autopay: bool = False
    product: str = "personal_loan"

    def to_account(self, pepper: bytes) -> Account:
        return Account(
            account_id=self.account_id,
            first_name=self.first_name,
            kba_digest=kba_digest(pepper, self.account_id, self.ssn_last4, self.date_of_birth),
            phone_last4=self.phone_last4,
            product=self.product,
            principal_balance_cents=self.principal_balance_cents,
            payoff_amount_cents=self.payoff_amount_cents,
            payoff_good_through=self.payoff_good_through,
            next_due_date=self.next_due_date,
            next_payment_cents=self.next_payment_cents,
            past_due_cents=self.past_due_cents,
            autopay=self.autopay,
            version=1,
        )


def load_account_fixtures(path: Path = ACCOUNTS_FILE) -> list[AccountFixture]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [AccountFixture(**{key: value for key, value in entry.items() if key != "note"}) for entry in raw]
