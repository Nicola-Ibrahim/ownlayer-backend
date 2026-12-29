import pytest

from hub.domain.errors import DomainError
from hub.domain.source_control.source_import_review import select_source_import_paths
from worker.errors import WorkerFailure
from worker.jobs.source_control.contracts import (
    SourceArchiveFile as WorkerSourceArchiveFile,
)
from worker.jobs.source_control.contracts import (
    SourceArchiveInspection as WorkerSourceArchiveInspection,
)
from worker.jobs.source_control.inspection import (
    select_source_import_paths as worker_select_source_import_paths,
)


def test_source_import_selects_only_reviewed_unexcluded_paths():
    paths = select_source_import_paths(
        {
            "main.py": (),
            "secrets.env": ("environment_file",),
            ".github/workflows/deploy.yml": ("ci_workflow",),
        },
        exclude_paths=("secrets.env",),
        approved_warning_paths=(".github/workflows/deploy.yml",),
    )

    assert paths == frozenset({"main.py", ".github/workflows/deploy.yml"})


@pytest.mark.parametrize(
    ("excluded", "approved", "warnings"),
    [
        (("main.py", "main.py"), (), {"main.py": ()}),
        ((), ("main.py", "main.py"), {"main.py": ("ci_workflow",)}),
        (("missing.py",), (), {"main.py": ()}),
        ((), (), {"secrets.env": ("environment_file",)}),
        ((), ("main.py",), {"main.py": ()}),
        (("secrets.env",), ("secrets.env",), {"secrets.env": ("environment_file",)}),
    ],
)
def test_source_import_requires_valid_review_decisions(excluded, approved, warnings):
    with pytest.raises(DomainError) as failure:
        select_source_import_paths(warnings, excluded, approved)

    assert failure.value.code == "source_import_review_required"


def test_source_import_requires_repository_metadata_to_be_excluded():
    with pytest.raises(DomainError) as failure:
        select_source_import_paths(
            {".git/config": ("repository_metadata",), "main.py": ()},
            exclude_paths=(),
            approved_warning_paths=(".git/config",),
        )

    assert failure.value.code == "source_import_metadata_excluded"


def test_worker_preserves_domain_review_failure_code():
    inspection = WorkerSourceArchiveInspection(
        sha256="a" * 64,
        expanded_size_bytes=1,
        files=(
            WorkerSourceArchiveFile(
                path=".git/config",
                size_bytes=1,
                sha256="b" * 64,
                warnings=("repository_metadata",),
            ),
        ),
    )

    with pytest.raises(WorkerFailure) as failure:
        worker_select_source_import_paths(inspection, (), (".git/config",))

    assert failure.value.code == "source_import_metadata_excluded"


@pytest.mark.parametrize(
    ("warnings", "excluded"),
    [({"main.py": ()}, ("main.py",)), ({".developers-hub/source-import.json": ()}, ())],
)
def test_source_import_rejects_empty_or_reserved_published_sets(warnings, excluded):
    with pytest.raises(DomainError) as failure:
        select_source_import_paths(warnings, excluded, ())

    assert failure.value.code == "source_import_review_required"
