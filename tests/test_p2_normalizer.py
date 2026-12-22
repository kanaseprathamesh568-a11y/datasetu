"""Numbers, dates and whole tables."""

from pathlib import Path

import pyarrow as pa
import pytest

from datasetu.normalizer import normalize, parse_date, parse_indian_number
from datasetu.sniffer import sniff, sniff_bytes


@pytest.mark.parametrize("text, value", [
    ("2.5 Lakhs", 250000.0), ("1 Lakh", 100000.0), ("12 Crores", 120000000.0), ("1.5 Cr", 15000000.0),
    ("50 Thousands", 50000.0), ("12,34,567", 1234567), ("1,45.20*", 145.20), ("₹ 50,000", 50000),
    ("Rs. 1,25,000", 125000), ("INR 10 Crores", 100000000.0), ("(1,234)", -1234), ("-2.5 Lakhs", -250000.0),
    ("19,60,000/-", 1960000), ("२,०००/-", 2000), ("१,४५०", 1450), ("12.5%", 12.5), ("0", 0),
])
def test_numbers(text, value):
    assert parse_indian_number(text) == value


@pytest.mark.parametrize("text", ["NA", "N.A.", "-", "--", "Nil", "", "random text", "nan", "inf", "5e3", "12/04/2024", "2019-20", None])
def test_not_numbers(text):
    assert parse_indian_number(text) is None


def test_brackets_in_a_percentage_mean_small_sample_not_negative():
    table, report = normalize(sniff_bytes(b"state,stunted (%),balance\nGoa,(21.5),(300)\nGoa,20.1,400\n").table)
    assert table["stunted (%)"].to_pylist() == [21.5, 20.1]
    assert table["balance"].to_pylist() == [-300, 400]
    assert "small sample" in report.columns_converted["stunted (%)"].note


@pytest.mark.parametrize("text", ["12/04/2024", "12-04-2024", "12.04.24", "12-Apr-2024", "2024-04-12"])
def test_dates_are_day_first(text):
    assert parse_date(text) == "2024-04-12"


def test_mixed_date_order_is_left_alone():
    table, report = normalize(sniff_bytes(b"id,report date\n1,04/25/2024\n2,03/04/2024\n").table)
    assert table["report date"].to_pylist() == ["04/25/2024", "03/04/2024"]
    assert any("day-first and month-first" in n for n in report.notes)


def test_unreadable_cells_are_reported_by_row():
    rows = "\n".join(["amount,x", *[f"{i},a" for i in range(9)], "see note,a"])
    table, report = normalize(sniff_bytes(rows.encode()).table)
    assert table["amount"][9].as_py() is None
    assert report.columns_converted["amount"].unreadable == [{"row": 10, "value": "see note"}]


def test_text_with_a_few_numbers_stays_text():
    table, report = normalize(pa.table({"remarks on work": ["good", "bad", "123", "fine", "ok"]}))
    assert pa.types.is_string(table["remarks on work"].type)
    assert not report.columns_converted


def test_codes_keep_their_leading_zeros():
    table, _ = normalize(sniff_bytes(b"pin code,x\n011001,1\n011002,2\n").table)
    assert table["pin code"].to_pylist() == ["011001", "011002"]


def test_messy_file_end_to_end():
    s = sniff(Path("tests/fixtures/made_up/scheme_spend_messy.csv"))
    table, report = normalize(s.table, encoding=s.encoding)
    d = report.district_stats
    assert len(table) == report.total_rows == d.total_districts == 310
    assert d.safe_matches + d.needs_review + d.rejected == 310
    assert d.safe_matches > 200 and d.rejected > 0
    for row in table.to_pylist():
        assert (row["lgd_verdict"] == "matched") == (row["lgd_district_code"] is not None)
        assert row["lgd_reason"]
