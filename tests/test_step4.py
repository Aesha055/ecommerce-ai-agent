import asyncio

import pytest

from faq import FAQS, answer_faq
from test_step1 import settings, client, login
from test_step2 import mcp_server, tool_call


@pytest.mark.parametrize("query,topic", [
    ("return", "return"),
    (" RETURNS!  ", "return"),
    ("What is the return policy?", "return"),
    ("Returning a product", "return"),
    ("cancellation", "cancel"),
    ("CANCELLATIONS?", "cancel"),
    ("How can I cancel an order?", "cancel"),
    ("cancelled order policy", "cancel"),
    ("canceled order", "cancel"),
    ("shipping", "shipping"),
    ("What is your delivery policy?", "shipping"),
    ("Payment methods", "payment"),
    ("PAYMENTS", "payment"),
])
def test_faq_variants(query, topic):
    assert answer_faq(query) == {"status": "success", "answer": FAQS[topic]}


@pytest.mark.parametrize("query", ["", "   ", "unknown", "appointments", "repayment", "turnover", "uncancelled"])
def test_unknown_faq_has_honest_fallback(query):
    assert answer_faq(query) == {"status": "error", "answer": "Sorry, I don't have info on that topic."}


def test_more_than_one_topic():
    assert answer_faq("Returns and cancellations") == {
        "status": "success", "answer": FAQS["return"] + " " + FAQS["cancel"]
    }


def test_real_mcp_faq(client, mcp_server):
    headers = login(client)

    async def run():
        for query, topic in [("returns", "return"), ("CANCELLATION!", "cancel")]:
            actual = await tool_call(mcp_server, headers, "get_faq", {"topic": query})
            assert actual == {"status": "success", "answer": FAQS[topic]}
    asyncio.run(run())
