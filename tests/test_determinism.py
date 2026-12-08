"""Sampling pinning, repeat determinism, and case-ID attribution.

These cover three harness lessons:
1. Pin (and record) sampling temperature — never let a provider silently
   default it (one server defaulted to 0.8 and flipped verdicts).
2. Repeat each case ≥3× and report non-determinism/flakiness as its own
   metric — a verdict-flipping case is a different failure class than a
   consistently wrong answer.
3. Attribute results by case ID captured before the call — never by log
   timing, list position, or file timestamps.
"""

import io
import json
import os
from types import SimpleNamespace

import pytest

from atlas.evaluator.scoring import (
    classify_case_runs, determinism_summary, score_case,
)
from atlas.models import (
    DEFAULT_RETRIES, EvalResult, ModelConfig, ScoreBreakdown, ToolCallResult,
)
from atlas.providers.base import BaseProvider, ChatResponse


# ── 1. Temperature is pinned, validated, and sent by every provider ────

@pytest.mark.parametrize("bad", [None, "0.2", True, -0.1, 2.1])
def test_model_config_rejects_unpinned_or_out_of_range_temperature(bad):
    with pytest.raises(ValueError):
        ModelConfig(id="m", provider="p", temperature=bad)


def test_model_config_accepts_and_coerces_temperature_bounds():
    assert ModelConfig(id="m", provider="p", temperature=0).temperature == 0.0
    assert ModelConfig(id="m", provider="p", temperature=2).temperature == 2.0
    cfg = ModelConfig(id="m", provider="p", temperature=0.7)
    assert cfg.sampling_params()["temperature"] == 0.7


class _FakeResponse:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def _capture_post(monkeypatch, module_path, data):
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["payload"] = kwargs.get("json")
        return _FakeResponse(data)

    monkeypatch.setattr(f"{module_path}.requests.post", fake_post)
    return captured


def test_gemini_provider_pins_temperature(monkeypatch):
    # Regression: Gemini sent no generationConfig at all, so the server
    # silently used its own default temperature.
    from atlas.providers.gemini import GeminiProvider

    captured = _capture_post(monkeypatch, "atlas.providers.gemini", {
        "candidates": [{"content": {"parts": [{"text": "hi"}]}}],
        "usageMetadata": {},
    })
    model = ModelConfig(id="gemini-x", provider="gemini", temperature=0.7)
    GeminiProvider(api_key="k").chat(model, "hello")
    assert captured["payload"]["generationConfig"]["temperature"] == 0.7


def test_ollama_provider_pins_temperature(monkeypatch):
    from atlas.providers.ollama import OllamaProvider

    captured = _capture_post(monkeypatch, "atlas.providers.ollama", {
        "message": {"content": "hi"},
    })
    model = ModelConfig(id="m", provider="ollama", temperature=0.7)
    OllamaProvider().chat(model, "hello")
    assert captured["payload"]["options"]["temperature"] == 0.7


def test_openai_compatible_provider_pins_temperature(monkeypatch):
    from atlas.providers.openai_compatible import OpenAICompatibleProvider

    captured = _capture_post(monkeypatch, "atlas.providers.openai_compatible", {
        "choices": [{"message": {"content": "hi", "tool_calls": []}}],
        "usage": {},
    })
    model = ModelConfig(id="m", provider="openai", temperature=0.7)
    OpenAICompatibleProvider(api_key="k").chat(model, "hello")
    assert captured["payload"]["temperature"] == 0.7


def test_anthropic_provider_pins_temperature(monkeypatch):
    from atlas.providers.anthropic import AnthropicProvider

    captured = _capture_post(monkeypatch, "atlas.providers.anthropic", {
        "content": [{"type": "text", "text": "hi"}],
        "usage": {},
    })
    model = ModelConfig(id="m", provider="anthropic", temperature=0.7)
    AnthropicProvider(api_key="k").chat(model, "hello")
    assert captured["payload"]["temperature"] == 0.7


def test_parsers_default_to_three_repeats():
    from atlas.atlas_cli.parser import build_parser

    run_args = build_parser().parse_args(["run", "-m", "x"])
    assert run_args.retries == DEFAULT_RETRIES == 3
    assert run_args.temp == 0.2

    batch_args = build_parser().parse_args(["batch", "--models", "x"])
    assert batch_args.retries == 3
    assert batch_args.temp == 0.2

    from atlas.atlas_runner.cli import parse_args as legacy_parse_args

    assert legacy_parse_args(["--model", "x"]).retries == 3


# ── 2. Non-determinism is its own metric ────────────────────────────────

def _pass_run(get_case):
    case = get_case("weather-single")
    return score_case(
        case, [ToolCallResult(name="get_weather", arguments={"city": "Tokyo"})], "m",
    )


def _fail_run(get_case):
    case = get_case("weather-single")
    return score_case(
        case, [ToolCallResult(name="calculator", arguments={"expression": "1"})], "m",
    )


def _error_run(case_id="weather-single"):
    return EvalResult(
        case_id, "single_tool", "m", ScoreBreakdown(overall=0.0), notes="ERROR",
    )


def test_classify_stable_pass_and_stable_fail(get_case):
    assert classify_case_runs([_pass_run(get_case)] * 3)["verdict"] == "stable_pass"
    info = classify_case_runs([_fail_run(get_case)] * 3)
    assert info["verdict"] == "stable_fail"
    assert info["passes"] == 0
    assert info["consistency"] == 1.0


def test_classify_flaky_verdict_flip_on_third_repeat(get_case):
    # The failure mode single-pass (and even 2-pass) evals hide: ok, ok, flip.
    runs = [_pass_run(get_case), _pass_run(get_case), _fail_run(get_case)]
    info = classify_case_runs(runs)
    assert info["verdict"] == "flaky"
    assert info["passes"] == 2
    assert info["scored_runs"] == 3


def test_classify_single_run_is_undetermined_not_stable(get_case):
    info = classify_case_runs([_pass_run(get_case)])
    assert info["verdict"] == "undetermined"
    assert info["consistency"] is None


def test_classify_errors_are_not_flakiness(get_case):
    info = classify_case_runs([_error_run(), _pass_run(get_case), _pass_run(get_case)])
    assert info["verdict"] == "stable_pass"
    assert info["error_runs"] == 1

    info = classify_case_runs([_error_run(), _error_run()])
    assert info["verdict"] == "error"


def test_determinism_summary_flaky_rate_uses_eligible_cases_only(get_case):
    per_case = {
        "flaky-case": [_pass_run(get_case), _fail_run(get_case)],
        "single-case": [_pass_run(get_case)],
        "error-case": [_error_run("error-case"), _error_run("error-case")],
    }
    det = determinism_summary(per_case)
    assert det["flaky_cases"] == ["flaky-case"]
    assert det["flaky_rate"] == 1.0  # 1 of 1 case with ≥2 scored runs
    assert det["non_determinism_rate"] == 1.0
    assert det["undetermined"] == 1
    assert det["error"] == 1
    assert det["repeats"] == 2


def test_verdict_stable_but_output_variable(get_case):
    case = get_case("weather-single")
    runs = [
        score_case(case, [ToolCallResult(name="get_weather", arguments={"city": "Tokyo"})], "m"),
        score_case(case, [ToolCallResult(name="get_weather", arguments={"city": "tokyo"})], "m"),
    ]
    info = classify_case_runs(runs)
    assert info["verdict"] == "stable_pass"
    assert info["consistency"] == 0.5


# ── execute_run: recording, flakiness, and attribution end to end ───────

def _run_args(**overrides):
    args = SimpleNamespace(
        model="dummy", provider="dummy", temp=0.7, retries=3,
        suite=None, case="weather-single", category=None, difficulty=None,
        dry_run=False, verbose=False, split=None, language=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


class _ScriptedCaseProvider(BaseProvider):
    """Returns Tokyo (pass) twice, then Berlin (fail) — a third-repeat flip."""

    name = "scripted"

    def __init__(self):
        self.calls = 0

    def chat(self, model, input, tools=None, stream=False):  # pragma: no cover
        raise AssertionError("chat_case is the path under test")

    def chat_case(self, model, case):
        self.calls += 1
        city = "Tokyo" if self.calls < 3 else "Berlin"
        return ChatResponse(
            tool_calls=[{"name": "get_weather", "arguments": {"city": city}}],
        )


def test_execute_run_records_temperature_run_id_and_stability():
    from atlas.atlas_runner.execution import execute_run

    summary, results = execute_run(_run_args())
    assert summary["temperature"] == 0.7
    assert summary["retries"] == summary["repeats"] == 3
    assert summary["run_id"]
    assert summary["started_at"]
    assert summary["sampling"]["temperature"] == 0.7

    assert len(results) == 3
    assert {r.run_index for r in results} == {0, 1, 2}
    assert all(r.temperature == 0.7 for r in results)
    assert all(r.run_id == summary["run_id"] for r in results)
    # Dummy provider never calls the tool: stable_fail, not flaky.
    assert all(r.stability == "stable_fail" for r in results)
    assert summary["determinism"]["per_case"]["weather-single"]["verdict"] == "stable_fail"
    assert summary["flaky_cases"] == []

    first = min(results, key=lambda r: r.run_index)
    assert first.result_key == f"{summary['run_id']}:weather-single:0"


def test_execute_run_detects_third_repeat_flake(monkeypatch):
    from atlas.atlas_runner import execution

    provider = _ScriptedCaseProvider()
    monkeypatch.setattr(execution, "make_provider", lambda *a, **k: provider)

    summary, results = execution.execute_run(_run_args())
    assert [r.passed for r in sorted(results, key=lambda r: r.run_index)] == [True, True, False]
    assert summary["flaky_cases"] == ["weather-single"]
    assert summary["flaky_rate"] == 1.0
    assert all(r.stability == "flaky" for r in results)


def test_execute_run_attributes_by_case_id_despite_provider_mutation(monkeypatch):
    from atlas.atlas_runner import execution

    class MutatingProvider(_ScriptedCaseProvider):
        def chat_case(self, model, case):
            case.id = "mutated-by-provider"
            return ChatResponse(
                tool_calls=[{"name": "get_weather", "arguments": {"city": "Tokyo"}}],
            )

    monkeypatch.setattr(
        execution, "make_provider", lambda *a, **k: MutatingProvider(),
    )
    summary, results = execution.execute_run(_run_args())
    assert {r.case_id for r in results} == {"weather-single"}
    assert list(summary["determinism"]["per_case"]) == ["weather-single"]


def test_json_report_carries_run_identity_and_temperature():
    from atlas.atlas_runner.execution import execute_run
    from atlas.atlas_runner.reporting import format_report_json

    summary, results = execute_run(_run_args())
    report = json.loads(format_report_json(summary, results, "dummy", "dummy"))
    assert report["temperature"] == 0.7
    assert report["repeats"] == 3
    assert report["run_id"] == summary["run_id"]
    row = report["results"][0]
    assert row["case_id"] == "weather-single"
    assert row["temperature"] == 0.7
    assert row["run_id"] == summary["run_id"]
    assert row["result_key"].endswith(":weather-single:0")
    assert row["stability"] == "stable_fail"


def test_text_report_shows_determinism_section(monkeypatch, capsys):
    from atlas.atlas_runner import execution
    from atlas.atlas_runner.reporting import format_report_text

    monkeypatch.setattr(
        execution, "make_provider", lambda *a, **k: _ScriptedCaseProvider(),
    )
    summary, results = execution.execute_run(_run_args())

    text = format_report_text(summary, results, "scripted")
    assert "Determinism" in text
    assert "weather-single" in text  # flaky case listed by ID
    assert "flaky" in text.lower()


# ── diff / history / batch surfaces ─────────────────────────────────────

def test_diff_warns_when_temperatures_differ_and_marks_flaky():
    from atlas.atlas_cli.reports import _render_diff

    def report(temp, passed, overall, stability=None):
        row = {
            "case_id": "weather-single", "passed": passed,
            "scores": {"overall": overall},
        }
        if stability:
            row["stability"] = stability
        return {"summary": {"model": "m", "temperature": temp, "overall": overall},
                "results": [row]}

    out = io.StringIO()
    _render_diff(
        report(0.2, True, 0.9), report(0.8, False, 0.1, stability="flaky"),
        "a.json", "b.json", out,
    )
    text = out.getvalue()
    assert "temperature differs" in text
    assert "flaky in B" in text


def test_history_orders_by_recorded_started_at_not_mtime(tmp_path, capsys):
    from atlas.atlas_cli.reports import _history

    def write(name, started_at, mtime):
        path = tmp_path / name
        path.write_text(json.dumps({
            "summary": {
                "model": "m", "overall": 0.5, "passed": 1, "count": 2,
                "started_at": started_at, "temperature": 0.2,
            },
            "results": [],
        }))
        os.utime(path, (mtime, mtime))

    # old.json has the *newer* file mtime but the *older* recorded start.
    write("old.json", "2026-01-01T10:00:00+00:00", mtime=2_000_000_000)
    write("new.json", "2026-01-02T10:00:00+00:00", mtime=1_000_000_000)

    assert _history(SimpleNamespace(dir=str(tmp_path), model=None, limit=20)) == 0
    out = capsys.readouterr().out
    assert out.index("new.json") < out.index("old.json")
    assert "2026-01-02" in out
    assert "0.2" in out  # recorded temperature column


def test_batch_leaderboard_carries_temperature_and_flaky_rate():
    from atlas.atlas_runner.batch import build_leaderboard, format_batch_markdown

    report = build_leaderboard([{
        "model": "m", "provider": "ollama", "error": None,
        "summary": {
            "count": 4, "passed": 3, "failed": 1, "overall": 0.75,
            "temperature": 0.2, "repeats": 3, "flaky_rate": 0.25,
        },
    }])
    entry = report["leaderboard"][0]
    assert entry["temperature"] == 0.2
    assert entry["repeats"] == 3
    assert entry["flaky_rate"] == 0.25
    markdown = format_batch_markdown(report)
    assert "Flaky" in markdown and "25%" in markdown and "0.2" in markdown
