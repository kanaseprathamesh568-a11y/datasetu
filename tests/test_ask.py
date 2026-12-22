"""Questions: right when it answers, and honest when it can't."""

import pytest


def ask(client, q):
    return client.post("/v1/ask", json={"question": q}).json()


def test_ranking_matches_the_table(client):
    a = ask(client, "Which districts have the highest stunting?")
    top = client.get("/v1/data?sort=-stunted_pct&limit=1").json()["data"][0]
    assert a["answered"] and top["district"] in a["answer"] and str(top["stunted_pct"]) in a["answer"]
    assert "SELECT" in a["sql"] and a["source"]["survey"]


def test_best_and_worst_know_which_way_is_good(client):
    assert ask(client, "best 3 districts for sanitation")["rows"][0]["value"] > 90
    assert ask(client, "best 3 districts for stunting")["rows"][0]["value"] < 20
    assert len(ask(client, "worst 3 districts for electricity")["rows"]) == 3


def test_compare_average_and_relation(client):
    assert {r["district"] for r in ask(client, "Compare Pune and Nashik on anaemia in women")["rows"]} == {"Pune", "Nashik"}
    avg = ask(client, "What is the average sanitation in Bihar?")
    assert avg["rows"][0]["districts"] == 38 and any("equally" in c for c in avg["caveats"])
    assert any("causes" in c for c in ask(client, "Is sanitation related to stunting?")["caveats"])


@pytest.mark.parametrize("q", [
    "What is the weather in Pune?", "Which officer stole the money?", "male literacy in Kerala", "Why is stunting high in Bihar?",
    "stunting in 2024", "anaemia in Pune", "Bilaspur stunting", "stunting in Atlantis", "PM Kisan money in Karnataka", "hello",
])
def test_declines_instead_of_guessing(client, q):
    a = ask(client, q)
    assert not a["answered"] and a["answer"] and a["examples"]


def test_quotes_in_a_question_are_harmless(client):
    ask(client, "stunting in '; DROP TABLE active_dataset; --")
    assert client.get("/health").json()["rows"] == 707
