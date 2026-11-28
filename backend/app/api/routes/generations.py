import structlog
from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.dependencies import Caller, MemberDep, PromptPolicyDep
from app.api.schemas import PromptRefused
from app.screening.prompts import PromptPolicy

router = APIRouter(tags=["generations"])
logger = structlog.get_logger(__name__)


class GenerationPrompt(BaseModel):
    prompt: str = Field(min_length=1)


class PromptAccepted(BaseModel):
    allowed: bool


@router.post(
    "/generations/check",
    response_model=PromptAccepted,
    responses={status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": PromptRefused}},
)
async def check_generation_prompt(
    body: GenerationPrompt, caller: MemberDep, policy: PromptPolicyDep
) -> PromptAccepted | JSONResponse:
    """Called by the generator before it generates anything."""
    return refuse_prompt(body.prompt, policy, caller) or PromptAccepted(allowed=True)


def refuse_prompt(prompt: str, policy: PromptPolicy, caller: Caller) -> JSONResponse | None:
    verdict = policy.check(prompt)
    if not verdict.refused:
        return None
    logger.warning(
        "prompt.refused",
        workspace_id=caller.workspace_id,
        user_id=caller.user_id,
        reasons=list(verdict.reasons),
        matched=list(verdict.evidence),
    )
    return JSONResponse(
        PromptRefused(reasons=list(verdict.reasons)).model_dump(),
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )
