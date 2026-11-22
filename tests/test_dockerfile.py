import pytest

from vigiora_addon.cli import main
from vigiora_addon.validate import DOCKERFILE_MAX_BYTES, check_dockerfile, dockerfile_paths, load_dir, validate_addon

D = "a" * 64
PINNED = f"python:3.12-slim-bookworm@sha256:{D}"


def test_accepts_a_pinned_base_stages_scratch_tmpfs_mounts_and_heredoc_text():
    f = f"ARG BASE={PINNED}\nFROM ${{BASE}} AS build\nRUN --mount=type=tmpfs,target=/t --network=none <<EOF\nFROM ubuntu\nEOF\nFROM scratch\nCOPY --from=build /app /app\n"
    assert check_dockerfile(f).problems == []


def test_names_the_line_of_each_problem():
    assert check_dockerfile("FROM scratch\nFROM alpine:3\n").problems == [
        "Line 2: the base image alpine:3 is not pinned by digest (@sha256:...). Pin it: docker buildx imagetools inspect alpine:3"
    ]


def test_refuses_run_flags_other_than_tmpfs_and_network_none_or_default():
    for run in ("--mount=type=cache,target=/c x", "--mount=target=/c x", "--network=host x", "--security=insecure x"):
        assert len(check_dockerfile(f"FROM scratch\nRUN {run}\n").problems) == 1, run


def test_reports_the_build_arguments_a_from_line_reads():
    assert check_dockerfile(f"ARG BASE={PINNED}\nFROM ${{BASE}}\n").from_args == ["BASE"]


def test_refuses_an_empty_file_and_one_that_is_too_large():
    assert check_dockerfile("# nothing\n").problems == ["The Dockerfile has no FROM line."]
    assert check_dockerfile("x" * (DOCKERFILE_MAX_BYTES + 1)).problems == ["The Dockerfile is larger than 256 KB."]


def test_dockerfile_paths():
    c = lambda b: f"services:\n  a:\n    build: {b}\n  b:\n    image: x\n"  # noqa: E731
    assert dockerfile_paths(c("."), "compose.yaml") == ["Dockerfile"]
    assert dockerfile_paths("services:\n  a:\n    build:\n      context: ./src\n      dockerfile: docker/Dockerfile.gpu\n", "compose.yaml") == ["src/docker/Dockerfile.gpu"]
    assert dockerfile_paths(c("."), "deploy/compose.yaml") == ["deploy/Dockerfile"]
    assert dockerfile_paths(c("../.."), "compose.yaml") == []
    assert dockerfile_paths(c("/etc"), "compose.yaml") == []
    assert dockerfile_paths("services: [", "compose.yaml") == []


@pytest.fixture
def new_addon(tmp_path):
    dst = tmp_path / "plate-counter"
    assert main(["new", str(dst)]) == 0
    return dst


def test_load_dir_reads_the_dockerfiles_a_build_names_and_no_other_file(new_addon):
    (new_addon / "Dockerfile.other").write_text("FROM scratch\n")
    files = load_dir(new_addon)
    assert "Dockerfile" in files and "Dockerfile.other" not in files and "src/plate_counter/__main__.py" not in files
    assert validate_addon(files).ok
