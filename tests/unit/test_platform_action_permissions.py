"""Hub messages declare stable actions; facts contain trusted primitives only."""

from uuid import uuid4

from backend_core.authorization.enforcement import authorization_action_for
from hub.application.projects.get_project import GetProjectQuery
from hub.application.projects.list_projects import ListProjectsQuery
from hub.authorization import authorization_facts


def test_authorization_action_is_declared_on_the_message() -> None:
    query = GetProjectQuery(project_id=uuid4())
    assert authorization_action_for(query) == "projects.get"


def test_facts_use_only_authenticated_subject_and_current_membership() -> None:
    actor_id, project_id = uuid4(), uuid4()
    query = GetProjectQuery(project_id=project_id)
    facts = authorization_facts(
        query,
        actor_id=actor_id,
        project_id=project_id,
        role="developer",
    )
    assert facts.subject_id == actor_id
    assert facts.project_id == project_id
    assert facts.role == "developer"
    assert facts.action == "projects.get"
    assert not hasattr(facts, "scopes")


def test_project_listing_has_no_synthetic_membership_facts() -> None:
    actor_id = uuid4()
    facts = authorization_facts(
        ListProjectsQuery(),
        actor_id=actor_id,
        project_id=None,
        role=None,
    )
    assert facts.resource_kind == "project"
    assert facts.project_id is None
    assert facts.subject_id == actor_id
