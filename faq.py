import re


FAQS = {
    "shipping": "Free shipping above ₹999. Delivery in 3-5 days.",
    "return": "Return within 30 days. Items must be unused.",
    "payment": "We accept UPI, cards, net banking, and COD.",
    "cancel": "Cancel within 24 hours of placing the order.",
}

# Different words for the same topic map to the same policy.
ALIASES = {
    "shipping": {"shipping", "shipment", "shipments", "delivery", "deliveries"},
    "return": {"return", "returns", "returning", "returned"},
    "payment": {"payment", "payments", "pay", "paying"},
    "cancel": {"cancel", "cancels", "cancellation", "cancellations", "cancelled",
               "canceled", "cancelling", "canceling"},
}


def answer_faq(topic: str) -> dict:
    # Match whole words after normalizing case, punctuation and whitespace.
    words = set(re.findall(r"\b[a-z]+\b", topic.casefold()))
    answers = [FAQS[key] for key, aliases in ALIASES.items() if words & aliases]
    if not answers:
        return {"status": "error", "answer": "Sorry, I don't have info on that topic."}
    return {"status": "success", "answer": " ".join(answers)}
