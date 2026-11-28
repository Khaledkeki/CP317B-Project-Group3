"""Simulated card payments with tokenization.

No payment provider is connected. Card details are validated (Luhn check, expiry,
security code) and immediately replaced by a random token: the full card number
and security code are never stored, logged, or sent back to the browser. Only the
token, brand, last four digits, expiry, and cardholder name are kept, so a real
provider (e.g. Stripe or Adyen) can later replace tokenize_card() and the refund
step without changing the rest of the system.

Test cards: any Luhn-valid number works except DECLINED_CARD, which is refused.
"""

from dataclasses import dataclass
from datetime import date
import re
import secrets


class PaymentError(ValueError):
    def __init__(self, errors: dict[str, str]):
        self.errors = errors
        super().__init__(" ".join(errors.values()))


DECLINED_CARD = "4000000000000002"
TEST_CARD = "4242 4242 4242 4242"


@dataclass(frozen=True)
class CardToken:
    token: str
    brand: str
    last4: str
    exp_month: int
    exp_year: int
    cardholder: str


def card_brand(number: str) -> str:
    if number.startswith("4"):
        return "Visa"
    if re.match(r"5[1-5]|2(2[2-9]|[3-6]\d|7[01]|720)", number):
        return "Mastercard"
    if re.match(r"3[47]", number):
        return "American Express"
    return "Card"


def luhn_valid(number: str) -> bool:
    total = 0
    for index, digit in enumerate(reversed(number)):
        value = int(digit)
        if index % 2:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def tokenize_card(cardholder: str, card_number: str, expiry: str, cvc: str, today: date | None = None) -> CardToken:
    """Validate the card form and return a token. Raises PaymentError with field errors."""
    today = today or date.today()
    errors = {}
    cardholder = cardholder.strip()
    if not 2 <= len(cardholder) <= 100 or any(ord(char) < 32 for char in cardholder):
        errors["cardholder"] = "Enter the name shown on the card."
    number = re.sub(r"[\s-]", "", card_number)
    if not re.fullmatch(r"\d{13,19}", number) or not luhn_valid(number):
        errors["card_number"] = "Enter a valid card number."
    match = re.fullmatch(r"\s*(\d{1,2})\s*/\s*(\d{2}|\d{4})\s*", expiry)
    month = year = 0
    if match:
        month, year = int(match.group(1)), int(match.group(2))
        year += 2000 if year < 100 else 0
    if not match or not 1 <= month <= 12:
        errors["expiry"] = "Enter the expiry date as MM/YY."
    elif (year, month) < (today.year, today.month) or year > today.year + 20:
        errors["expiry"] = "This card has expired. Use a different card."
    brand = card_brand(number) if "card_number" not in errors else "Card"
    cvc_length = 4 if brand == "American Express" else 3
    if not re.fullmatch(rf"\d{{{cvc_length}}}", cvc.strip()):
        errors["cvc"] = f"Enter the {cvc_length}-digit security code."
    if errors:
        raise PaymentError(errors)
    if number == DECLINED_CARD:
        raise PaymentError({"card_number": "Your card was declined. Try a different card."})
    return CardToken("tok_" + secrets.token_hex(12), brand, number[-4:], month, year, cardholder)


def record_payment(connection, reservation_id: int, card: CardToken, amount_cents: int, now: str) -> None:
    """Store the tokenized payment inside the caller's booking transaction."""
    connection.execute(
        "INSERT INTO payments (reservation_id, token, card_brand, card_last4, exp_month, exp_year, cardholder, "
        "amount_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (reservation_id, card.token, card.brand, card.last4, card.exp_month, card.exp_year, card.cardholder,
         amount_cents, now))


def refund_payment(connection, reservation_id: int, now: str) -> bool:
    """Refund the booking's payment inside the caller's transaction. True if one was refunded."""
    return connection.execute(
        "UPDATE payments SET status = 'refunded', refunded_at = ? WHERE reservation_id = ? AND status = 'captured'",
        (now, reservation_id)).rowcount == 1


def get_payment(connection, reservation_id: int):
    return connection.execute("SELECT * FROM payments WHERE reservation_id = ?", (reservation_id,)).fetchone()
