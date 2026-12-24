from datetime import date

from hypothesis import given, settings
from hypothesis import strategies as st

from app.extraction.evidence import validate_candidate_proposal
from app.extraction.normalizer import parse_due_date
from app.extraction.rules import extract_with_rules


@settings(max_examples=80, deadline=None)
@given(text=st.text(min_size=1, max_size=400))
def test_rules_extraction_always_returns_valid_unicode_spans(text: str) -> None:
    ref = date(2026, 12, 21)
    result = extract_with_rules(text, ref)
    assert 0.0 <= result.coverage_ratio <= 1.0
    for candidate in result.candidates:
        assert 0 <= candidate.span_start < candidate.span_end <= len(text)
        validated, _ = validate_candidate_proposal(candidate, text, ref)
        if validated is not None:
            for field in validated.fields.values():
                if field.value_status != "unknown":
                    assert field.span_start is not None and field.span_end is not None
                    assert 0 <= field.span_start < field.span_end <= len(text)
                    assert text[field.span_start : field.span_end] == field.raw_value


@settings(max_examples=50, deadline=None)
@given(
    prefix=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters=".!?\n"),
        min_size=0,
        max_size=30,
    ),
    name=st.sampled_from(["Priya", "Ram", "Elena", "Kenji"]),
    item=st.sampled_from(["the roadmap", "the café draft", "the résumé", "the Q4 spec"]),
    day=st.integers(min_value=1, max_value=28),
)
def test_unicode_prefix_preserves_exact_evidence_spans(
    prefix: str,
    name: str,
    item: str,
    day: int,
) -> None:
    note = f"{prefix}\nI promised {name} {item} by {day} December."
    ref = date(2026, 12, 1)
    res = extract_with_rules(note, ref)
    assert len(res.candidates) == 1
    cand = res.candidates[0]
    assert note[cand.fields["recipient"].span_start : cand.fields["recipient"].span_end] == name
    assert note[cand.fields["item"].span_start : cand.fields["item"].span_end] == item
    due = cand.fields["due_date"]
    assert due.normalized_value == f"2026-12-{day:02d}"
    assert note[due.span_start : due.span_end] == f"{day} December"


@settings(max_examples=60, deadline=None)
@given(d=st.dates(min_value=date(2020, 1, 1), max_value=date(2035, 12, 31)))
def test_iso_date_roundtrip(d: date) -> None:
    parsed = parse_due_date(d.isoformat(), date(2026, 12, 21))
    assert parsed.status == "resolved"
    assert parsed.value == d
