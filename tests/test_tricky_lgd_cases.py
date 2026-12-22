"""District matching. The rule under test: one clear answer, or none."""

from collections import Counter

import pytest

from datasetu.normalizer import MATCHED, REJECTED, REVIEW, LGDGazetteer, normalize, normalize_text
from datasetu.sniffer import sniff

gaz = LGDGazetteer.load()


def test_directory_is_sound():
    codes = Counter(d["district_code"] for d in gaz.districts)
    assert len(codes) == len(gaz.districts) == 783
    assert len({(d["latitude"], d["longitude"]) for d in gaz.districts}) == 783
    assert all(6 < d["latitude"] < 38 and 68 < d["longitude"] < 98 for d in gaz.districts)


def test_no_name_points_at_two_districts_in_one_state():
    owners = {}
    for d in gaz.districts:
        for name in [d["canonical_name"], *d["aliases"]]:
            k = (d["state_code"], normalize_text(name))
            assert owners.setdefault(k, d["district_code"]) == d["district_code"], k


@pytest.mark.parametrize("name, state, code, current", [
    ("Pune", "Maharashtra", 490, "Pune"), ("Poona", "MH", 490, "Pune"), ("Belgaum", "Karnataka", 527, "Belagavi"),
    ("Bijapur", "Karnataka", 530, "Vijayapura"), ("Bijapur", "Chhattisgarh", 636, "Bijapur"),
    ("Bangalore (U)", "KA", 525, "Bengaluru Urban"), ("Gurgaon", "Haryana", 62, "Gurugram"),
    ("Calcutta", "West Bengal", 315, "Kolkata"), ("Simla", "Himachal Pradesh", 23, "Shimla"),
    ("Bilaspur", "HP", 15, "Bilaspur"), ("Bilaspur", "CG", 375, "Bilaspur"), ("Khandwa (East Nimar)", "MP", 405, "East Nimar"),
    ("Dist. Pune", None, 490, "Pune"), ("  PUNE  ", None, 490, "Pune"),
])
def test_clear_matches(name, state, code, current):
    m = gaz.resolve(name, state)
    assert (m.verdict, m.district_code, m.canonical_name) == (MATCHED, code, current)
    assert not m.needs_review


@pytest.mark.parametrize("name, state, candidates", [
    ("Bilaspur", None, {15, 375}),
    ("Bijapur", None, {530, 636}),          # one state's current name is another's older name
    ("Aurangabad", None, {189, 469}),
    ("Bilaspur", "All India", {15, 375}),
    ("Kanpur", "Uttar Pradesh", {156, 157}),
    ("Pune", "Karnataka", {490}),           # right name, wrong state
])
def test_unclear_names_go_to_review(name, state, candidates):
    m = gaz.resolve(name, state)
    assert m.verdict == REVIEW
    assert m.district_code is None and m.canonical_name is None
    assert {c["district_code"] for c in m.candidates} == candidates


def test_compass_words_are_never_smoothed_over():
    m = gaz.resolve("South East Garo Hills", "Meghalaya")
    assert m.verdict == REVIEW


def test_misspelling_needs_a_state():
    assert gaz.resolve("Banglore Urban", "Karnataka").district_code == 525
    assert gaz.resolve("Banglore Urban").verdict == REVIEW


@pytest.mark.parametrize("name", ["Total", "Grand Total", "All India", "", "NA", "District of Nowhere 999"])
def test_things_that_are_not_districts(name):
    m = gaz.resolve(name, "Karnataka")
    assert m.verdict == REJECTED and m.district_code is None and m.review_reason


def test_real_survey_file():
    table, report = normalize(sniff("datasetu/data/nfhs5_districts.csv").table)
    d = report.district_stats
    assert (d.total_districts, d.safe_matches, d.needs_review, d.rejected) == (707, 705, 2, 0)
    codes = [c for c in table["lgd_district_code"].to_pylist() if c]
    assert len(codes) == len(set(codes))  # no two rows claim the same district
