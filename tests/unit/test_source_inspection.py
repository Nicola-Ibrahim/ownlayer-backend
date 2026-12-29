import asyncio
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from hub.domain.delivery.source_revision import SourceRevision
from worker.jobs.source_control.inspection import inspect_source_archive
from worker.providers.github.archive import ZipSourceArchiveInspector


def _archive(files: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as source:
        for path, content in files.items():
            source.writestr(f"repository-root/{path}", content)
    return output.getvalue()


def test_source_inspection_returns_bounded_fastapi_summary_without_source_contents():
    result = asyncio.run(
        inspect_source_archive(
            ZipSourceArchiveInspector(),
            _archive(
                {
                    "Dockerfile": b"FROM python:3.12-slim\n",
                    "pyproject.toml": (
                        b"[project]\nname='api'\ndependencies=['fastapi>=0.1', 'uvicorn']\n"
                    ),
                    ".github/workflows/test.yml": b"name: test\n",
                    "deployment/compose.yaml": b"services: {}\n",
                    "main.py": b"raise RuntimeError('this code is only inspected')\n",
                    ".env": b"PRIVATE=not-returned\n",
                }
            ),
            SourceRevision("a" * 40),
        )
    )

    assert result.source_revision.commit_sha == "a" * 40
    assert result.application_type == "fastapi"
    assert result.detected_frameworks == ("fastapi",)
    assert result.dockerfile_paths == ("Dockerfile",)
    assert result.ci_workflow_paths == (".github/workflows/test.yml",)
    assert result.deployment_configuration_paths == ("deployment/compose.yaml",)
    assert "environment_file" in result.warnings


def test_source_inspection_marks_multiple_application_types_ambiguous():
    result = asyncio.run(
        inspect_source_archive(
            ZipSourceArchiveInspector(),
            _archive({"requirements.txt": b"fastapi>=0.1\ndjango>=5\n", "main.py": b""}),
            SourceRevision("b" * 40),
        )
    )

    assert result.application_type == "ambiguous"
    assert result.detected_frameworks == ("django", "fastapi")


def test_source_inspection_detects_a_uniquely_imported_fastapi_application():
    result = asyncio.run(
        inspect_source_archive(
            ZipSourceArchiveInspector(),
            _archive(
                {
                    "requirements.txt": b"fastapi>=0.1\n",
                    "main.py": b"from fastapi import FastAPI as Api\napp = Api()\n",
                }
            ),
            SourceRevision("c" * 40),
        )
    )

    assert result.application_module == "main:app"
    assert result.dependency_manifest_path == "requirements.txt"


def test_source_inspection_requires_explicit_choices_when_detection_is_ambiguous():
    archive = _archive(
        {
            "requirements.txt": b"fastapi>=0.1\n",
            "pyproject.toml": b"[project]\nname='api'\ndependencies=['fastapi>=0.1']\n",
            "main.py": b"from fastapi import FastAPI\napp = FastAPI()\n",
            "application.py": b"from fastapi import FastAPI\napp = FastAPI()\n",
        }
    )

    ambiguous = asyncio.run(
        inspect_source_archive(ZipSourceArchiveInspector(), archive, SourceRevision("d" * 40))
    )
    explicit = asyncio.run(
        inspect_source_archive(
            ZipSourceArchiveInspector(),
            archive,
            SourceRevision("d" * 40),
            requested_application_module="main:app",
            requested_dependency_manifest_path="requirements.txt",
        )
    )

    assert ambiguous.application_module is None
    assert ambiguous.dependency_manifest_path is None
    assert explicit.application_module == "main:app"
    assert explicit.dependency_manifest_path == "requirements.txt"


def test_source_inspection_does_not_infer_a_fastapi_entrypoint_without_imports():
    result = asyncio.run(
        inspect_source_archive(
            ZipSourceArchiveInspector(),
            _archive({"requirements.txt": b"fastapi>=0.1\n", "main.py": b"app = FastAPI()\n"}),
            SourceRevision("e" * 40),
        )
    )

    assert result.application_module is None
