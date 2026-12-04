from dataclasses import dataclass

from .errors import ContextBudgetExceeded
from .models import ContextBudget, ContextRequest


def guarded_input_tokens(estimated_tokens: int) -> int:
    """Cover up to 30% relative underestimation at budget checks.

    The previous 404-request replay observed a maximum underestimate of 28.90%.
    Keep the estimator, output reserve and model window margin independent.
    """
    return (10 * estimated_tokens + 6) // 7


@dataclass(frozen=True, slots=True)
class BudgetPolicy:
    unknown_context_window: int = 16384
    safety_margin_ratio: float = 0.05
    soft_ratio: float = 0.80
    target_ratio: float = 0.65
    recent_ratio: float = 0.50

    def __post_init__(self) -> None:
        if (self.unknown_context_window <= 0 or not 0 <= self.safety_margin_ratio < 1
                or not 0 < self.recent_ratio < 1 or not 0 < self.target_ratio < self.soft_ratio < 1):
            raise ValueError("Invalid context budget policy")

    def resolve(self, request: ContextRequest) -> tuple[ContextBudget, tuple[str, ...]]:
        window = request.context_window if request.context_window is not None else self.unknown_context_window
        warnings = () if request.context_window is not None else ("Using the configured fallback context window",)
        margin = int(window * self.safety_margin_ratio)
        available = window - request.max_output_tokens - margin
        if request.max_output_tokens <= 0 or available <= 0:
            raise ContextBudgetExceeded("The context window cannot accommodate the output reserve and safety margin")
        return ContextBudget(
            window, request.max_output_tokens, margin, available,
            max(1, int(available * self.soft_ratio)), max(1, int(available * self.target_ratio)),
        ), warnings
