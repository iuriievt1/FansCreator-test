from fastapi import APIRouter

from app.api.dependencies import MemberDep, PromptGuardDep
from app.api.schemas import PROMPT_REFUSED_RESPONSE, GenerationPrompt, PromptAllowed

router = APIRouter(tags=["generations"])


@router.post(
    "/generations/check",
    response_model=PromptAllowed,
    responses=PROMPT_REFUSED_RESPONSE,
)
async def check_generation_prompt(
    body: GenerationPrompt, caller: MemberDep, prompt_guard: PromptGuardDep
) -> PromptAllowed:
    prompt_guard.ensure_allowed(
        body.prompt, workspace_id=caller.workspace_id, user_id=caller.user_id
    )
    return PromptAllowed(allowed=True)
