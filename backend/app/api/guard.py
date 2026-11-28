from dataclasses import dataclass

import structlog
from fastapi import HTTPException, status

from app.screening.prompts import PromptPolicy

logger = structlog.get_logger(__name__)


class PromptRefusedError(Exception):
    def __init__(self, reasons: tuple[str, ...]) -> None:
        super().__init__(", ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class PromptGuard:
    policy: PromptPolicy
    max_chars: int

    def ensure_allowed(self, prompt: str, *, workspace_id: str, user_id: str) -> None:
        if len(prompt) > self.max_chars:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"prompts are limited to {self.max_chars} characters",
            )
        verdict = self.policy.check(prompt)
        if verdict.refused:
            logger.warning(
                "prompt.refused",
                workspace_id=workspace_id,
                user_id=user_id,
                reasons=list(verdict.reasons),
                matched=list(verdict.evidence),
            )
            raise PromptRefusedError(verdict.reasons)
