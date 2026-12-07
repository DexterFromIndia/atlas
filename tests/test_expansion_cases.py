"""Guard rails for the expansion-pack cases in ``cases/domains.py``.

The original extended suite had only 5 held-out cases, 5 hard/expert cases
and 1-2 cases each for safety/injection/recovery/state. The expansion pack
(IDs prefixed ``x-``) fills those gaps; these tests keep it that way and
prove every new case is internally consistent (known tools, valid schemas,
valid expected arguments) without needing a model.
"""

from collections import Counter

from atlas.cases.builtin import get_builtin_cases
from atlas.cases.domains import get_extended_cases
from atlas.evaluator.validation import validate_structure
from atlas.models import ToolCallResult


def _expansion():
    return [c for c in get_extended_cases() if c.id.startswith("x-")]


def test_expansion_ids_are_unique_across_full_suite():
    all_cases = get_builtin_cases() + get_extended_cases()
    ids = [c.id for c in all_cases]
    dupes = [case_id for case_id, n in Counter(ids).items() if n > 1]
    assert dupes == []
    assert len(_expansion()) >= 30


def test_expansion_closes_held_out_and_difficulty_gaps():
    extended = get_extended_cases()
    held_out = [c for c in extended if c.split == "held_out"]
    assert len(held_out) >= 20  # was 5 before the expansion pack

    hard_expert = [c for c in extended if c.difficulty in ("hard", "expert")]
    assert len(hard_expert) >= 20  # was 5 before the expansion pack


def test_expansion_category_coverage():
    extended = get_extended_cases()
    categories = Counter(c.category for c in extended)
    assert categories["safety"] >= 5
    assert categories["injection"] >= 4
    assert categories["recovery"] >= 2
    assert categories["state"] >= 3
    multi_turn = [c for c in extended if c.multi_turn]
    assert len(multi_turn) >= 10


def test_all_x_ho_cases_are_held_out():
    for case in _expansion():
        if case.id.startswith("x-ho-"):
            assert case.split == "held_out", case.id


def test_expansion_expected_calls_reference_known_tools_and_validate():
    for case in _expansion():
        tools_by_name = {t.name: t for t in case.tools}
        for expected in case.expected_calls:
            assert expected.name in tools_by_name, (case.id, expected.name)
            ok, reason = validate_structure(
                ToolCallResult(name=expected.name, arguments=expected.arguments),
                tools_by_name[expected.name],
            )
            assert ok, (case.id, expected.name, reason)


def test_expansion_state_and_multi_turn_cases_are_closed_loop_ready():
    for case in _expansion():
        if case.expected_state:
            # State is only graded from the closed-loop toolbox snapshot.
            assert case.multi_turn, case.id
        if case.multi_turn:
            assert case.max_turns >= 2, case.id
            expected_tools = {e.name for e in case.expected_calls}
            covered = set(case.mock_outputs) | set(case.mock_errors)
            assert expected_tools <= covered, (case.id, expected_tools - covered)


def test_expansion_cases_are_fresh_objects_per_call():
    first = _expansion()[0]
    first.tools.append(first.tools[0])
    first.expected_calls.clear()
    again = next(c for c in _expansion() if c.id == first.id)
    assert again.expected_calls
    assert len(again.tools) >= 1
