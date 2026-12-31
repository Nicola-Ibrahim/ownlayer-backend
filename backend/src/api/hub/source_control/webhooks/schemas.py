"""GitHub webhook payload models."""

from pydantic import BaseModel, ConfigDict, Field


class GitHubWebhookPullRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    number: int = Field(gt=0)


class GitHubWebhookRepository(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    id: int = Field(gt=0)


class GitHubPullRequestWebhook(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    action: str
    repository: GitHubWebhookRepository
    pull_request: GitHubWebhookPullRequest
