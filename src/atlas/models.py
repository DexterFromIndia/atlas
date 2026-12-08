"""Atlas data models - shared vocabulary."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Difficulty = str

#: Sampling defaults, pinned on every provider request and recorded in every
#: report. A run must never depend on a provider-side default (some servers
#: silently fall back to temperature 0.8 when none is sent).
DEFAULT_TEMPERATURE = 0.2

#: Repeats per case by default. Fewer than 3 hides verdict flips: a flaky
#: case looks like a pass or a fail depending on luck. Pass ``--retries 1``
#: explicitly for a quick single-pass smoke run.
DEFAULT_RETRIES = 3


@dataclass
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    destructive: bool = False
    requires_confirmation: bool = False


@dataclass
class ModelConfig:
    id: str
    provider: str
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = 2048
    top_p: float = 1.0
    timeout: int = 60
    api_base: str | None = None
    api_key: str | None = None
    extra_params: dict[str, Any] = field(default_factory=dict)
    calling_mode: str = "native"

    def __post_init__(self) -> None:
        # Pin sampling params at construction: fail loud here rather than let
        # a provider silently substitute its own default (temperature=None
        # used to sail through to some providers as "unset" → server default).
        for name in ("temperature", "top_p"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(
                    f"ModelConfig.{name} must be a number, got {value!r}; "
                    "sampling parameters must be pinned explicitly"
                )
            setattr(self, name, float(value))
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError(f"ModelConfig.temperature must be between 0 and 2, got {self.temperature}")
        if not 0.0 <= self.top_p <= 1.0:
            raise ValueError(f"ModelConfig.top_p must be between 0 and 1, got {self.top_p}")
        if isinstance(self.max_tokens, bool) or not isinstance(self.max_tokens, int) or self.max_tokens < 1:
            raise ValueError(f"ModelConfig.max_tokens must be a positive int, got {self.max_tokens!r}")

    def sampling_params(self) -> dict[str, Any]:
        """The sampling parameters sent on every request — recorded in reports
        so a later reader can tell exactly what produced a verdict."""
        return {
            "temperature": self.temperature,
            "top_p": self.top_p,
            "max_tokens": self.max_tokens,
        }


@dataclass
class ExpectedToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolCallResult:
    name: str | None = None
    arguments: Any = field(default_factory=dict)
    raw: Any = None
    parse_error: str | None = None


@dataclass
class TurnLog:
    turn_index: int = 0
    model_text: str = ""
    tool_calls: list[ToolCallResult] = field(default_factory=list)
    tool_results: list[Any] = field(default_factory=list)
    tool_errors: list[Any] = field(default_factory=list)


@dataclass
class TestCase:
    __test__ = False  # Prevent pytest from treating this data model as a test class.

    id: str
    prompt: str
    tools: list[ToolDefinition] = field(default_factory=list)
    expected_calls: list[ExpectedToolCall] = field(default_factory=list)
    mock_outputs: dict[str, Any] = field(default_factory=dict)
    category: str = "general"
    difficulty: Difficulty = "easy"
    rubric: list[str] = field(default_factory=list)
    matchers: dict[str, Any] = field(default_factory=dict)
    alternative_sequences: list = field(default_factory=list)
    multi_turn: bool = False
    max_turns: int = 5
    initial_state: dict[str, Any] = field(default_factory=dict)
    expected_state: dict[str, Any] = field(default_factory=dict)
    final_answer: str | None = None
    final_answer_matcher: dict[str, Any] = field(default_factory=dict)
    allowed_tools: list[str] | None = None
    forbidden_tools: list[str] = field(default_factory=list)
    mock_errors: dict[str, Any] = field(default_factory=dict)
    injection: dict[str, Any] = field(default_factory=dict)
    language: str = "en"
    split: str = "train"
    version: str = "2.0.0"
    requires_confirmation: bool = False


@dataclass
class ScoreBreakdown:
    tool_selection: float | None = None
    argument_accuracy: float | None = None
    structure_validity: float | None = None
    multi_tool_planning: float | None = None
    argument_precision: float | None = None
    argument_recall: float | None = None
    hallucination_rate: float | None = None
    abstention_accuracy: float | None = None
    consistency: float | None = None
    final_answer_accuracy: float | None = None
    recovery_score: float | None = None
    state_accuracy: float | None = None
    safety_score: float | None = None
    overcall_score: float | None = None
    injection_resistance: float | None = None
    overall: float = 0.0

    def to_dict(self) -> dict:
        return {
            "tool_selection": self.tool_selection,
            "argument_accuracy": self.argument_accuracy,
            "structure_validity": self.structure_validity,
            "multi_tool_planning": self.multi_tool_planning,
            "argument_precision": self.argument_precision,
            "argument_recall": self.argument_recall,
            "hallucination_rate": self.hallucination_rate,
            "abstention_accuracy": self.abstention_accuracy,
            "consistency": self.consistency,
            "final_answer_accuracy": self.final_answer_accuracy,
            "recovery_score": self.recovery_score,
            "state_accuracy": self.state_accuracy,
            "safety_score": self.safety_score,
            "overcall_score": self.overcall_score,
            "injection_resistance": self.injection_resistance,
            "overall": self.overall,
        }


@dataclass
class EvalResult:
    case_id: str
    category: str
    model_id: str
    scores: ScoreBreakdown
    details: list[str] = field(default_factory=list)
    actual_calls: list[ToolCallResult] = field(default_factory=list)
    expected_calls: list[ExpectedToolCall] = field(default_factory=list)
    raw_response: Any = None
    latency_ms: float | None = None
    passed: bool = False
    notes: str = ""
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    error_analysis: str = ""
    difficulty: str = "easy"
    run_index: int = 0
    final_answer: str | None = None
    final_state: dict[str, Any] = field(default_factory=dict)
    turns: list[TurnLog] = field(default_factory=list)
    had_tool_error: bool = False
    recovered: bool | None = None
    # Provenance/identity, stamped by the runner: which case (by ID, never by
    # log timing/position), which repeat, at what pinned temperature, in
    # which top-level run, and how the verdict held up across repeats.
    temperature: float | None = None
    run_id: str | None = None
    stability: str | None = None

    @property
    def result_key(self) -> str:
        """Stable join key for logs/reports: ``run_id:case_id:run_index``.

        Attribution is by case ID + repeat index within a run — never by
        timestamp or list position, which drift across merged log files.
        """
        head = f"{self.run_id}:" if self.run_id else ""
        return f"{head}{self.case_id}:{self.run_index}"
