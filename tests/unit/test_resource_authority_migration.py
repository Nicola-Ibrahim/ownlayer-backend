import importlib.util
from pathlib import Path
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from ownlayer_contracts.resources import RESOURCE_OPERATION_TOPIC, resource_operation


class Rows:
    def __init__(self, values):
        self._values = values

    def __iter__(self):
        return iter(self._values)


class Connection:
    def __init__(self, operations):
        self.operations = operations
        self.inserted = []

    def execute(self, statement):
        if statement.is_select:
            return Rows(self.operations)
        parameters = statement.compile(dialect=postgresql.dialect()).params
        self.inserted.append(parameters)
        return None


def load_migration():
    path = (
        Path(__file__).resolve().parents[2]
        / "backend/migrations"
        / "versions"
        / "20261231_resource_execution_authority.py"
    )
    spec = importlib.util.spec_from_file_location("resource_authority_migration", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_backend_authority_migration_rearms_each_active_operation(monkeypatch) -> None:
    operation_id, second_operation_id = uuid4(), uuid4()
    connection = Connection(((operation_id, 2), (second_operation_id, 4)))
    migration = load_migration()
    monkeypatch.setattr(migration.op, "get_bind", lambda: connection)

    migration.upgrade()

    assert len(connection.inserted) == 2
    expected_messages = (
        resource_operation(operation_id, 2),
        resource_operation(second_operation_id, 4),
    )
    for parameters, message in zip(connection.inserted, expected_messages, strict=True):
        assert parameters["id"] == message.message_id
        assert parameters["topic"] == RESOURCE_OPERATION_TOPIC
        assert parameters["payload"] == dict(message.payload)
