from shared.infra.persistence.hub.resources.models import (
    IdempotencyRecordRow,
    ResourceOperationRow,
    ResourceRow,
)


def test_resource_environment_foreign_key_is_scoped_to_its_project() -> None:
    constraint = next(
        constraint
        for constraint in ResourceRow.__table__.constraints
        if constraint.name == "fk_resource_project_environment"
    )

    assert tuple(column.name for column in constraint.columns) == ("project_id", "environment_id")
    assert tuple(element.target_fullname for element in constraint.elements) == (
        "project_environments.project_id",
        "project_environments.id",
    )


def test_idempotency_references_are_tied_to_the_same_resource_and_project() -> None:
    operation_key = next(
        constraint
        for constraint in ResourceOperationRow.__table__.constraints
        if constraint.name == "uq_operation_resource_id"
    )
    project_resource = next(
        constraint
        for constraint in IdempotencyRecordRow.__table__.constraints
        if constraint.name == "fk_idempotency_project_resource"
    )
    resource_operation = next(
        constraint
        for constraint in IdempotencyRecordRow.__table__.constraints
        if constraint.name == "fk_idempotency_resource_operation"
    )

    assert tuple(column.name for column in operation_key.columns) == ("resource_id", "id")
    assert tuple(column.name for column in project_resource.columns) == (
        "project_id",
        "resource_id",
    )
    assert tuple(column.name for column in resource_operation.columns) == (
        "resource_id",
        "operation_id",
    )
