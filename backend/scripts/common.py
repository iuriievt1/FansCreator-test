import argparse

from app.enums import UNFINISHED_JOB_STATES, Role
from app.seed import SEED_WORKSPACES

API_URL = "http://api:8000"
PROVIDER_URL = "http://mock-provider:8001"
POLL_SECONDS = 0.5
UNFINISHED = frozenset(state.value for state in UNFINISHED_JOB_STATES)

VERIFIED_WORKSPACE = next(workspace.id for workspace in SEED_WORKSPACES if workspace.verified)
UNVERIFIED_WORKSPACE = next(workspace.id for workspace in SEED_WORKSPACES if not workspace.verified)
MEMBER_HEADERS = {
    workspace.id: {
        "X-User-Id": next(user for user, role in workspace.members if role is Role.MEMBER),
        "X-Workspace-Id": workspace.id,
    }
    for workspace in SEED_WORKSPACES
}


def add_service_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--api-url", default=API_URL)
    parser.add_argument("--provider-url", default=PROVIDER_URL)
