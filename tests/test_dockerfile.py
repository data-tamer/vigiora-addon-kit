import pytest

from vigiora_addon.cli import main
from vigiora_addon.validate import DOCKERFILE_MAX_BYTES, check_dockerfile, dockerfile_paths, load_dir, validate_addon

D = "a" * 64
PINNED = f"python:3.12-slim-bookworm@sha256:{D}"


def test_accepts_a_pinned_base_stages_scratch_local_copies_and_plain_run():
    f = f"ARG V=1\nFROM {PINNED} AS build\nRUN pip install x \\\n  && true\nFROM scratch\nCOPY --from=build --chown=1:1 /app /app\nADD a.tar /a\n"
    assert check_dockerfile(f).problems == []


def test_names_the_line_of_each_problem():
    assert check_dockerfile("FROM scratch\nFROM alpine:3\n").problems == [
        "Line 2: the base image alpine:3 is not pinned by digest (@sha256:...). Pin it: docker buildx imagetools inspect alpine:3"
    ]


@pytest.mark.parametrize("f", [
    "FROM scratch\nRUN --network=none x\n",
    "FROM scratch\nRUN --mount=type=tmpfs,target=/t x\n",
    'FROM scratch\nRUN echo "<<X"\n',
    "# syntax=docker/dockerfile:1\nFROM scratch\n",
    "#  SYNTAX  =  x\nFROM scratch\n",
    "\ufeffFROM scratch\n",
    "ARG B=x\nFROM $B\n",
    "FROM scratch\nONBUILD RUN x\n",
    "FROM scratch\nADD https://example.com/x /x\n",
    "FROM scratch\nRUN a \\\n# c\n  b\n",
    "FROM scratch\nRUN a \\ \n  b\n",
    "FROM scratch\nRUN a\rb\n",
])
def test_refuses_what_is_outside_the_subset(f):
    assert check_dockerfile(f).problems, f


def test_a_directive_looking_comment_after_the_first_instruction_is_a_comment():
    assert check_dockerfile("FROM scratch\n# syntax=x\nRUN true\n").problems == []


def test_checks_bytes_as_utf8_without_dropping_a_byte_order_mark():
    assert "byte order mark" in check_dockerfile(b"\xef\xbb\xbfFROM scratch\n").problems[0]
    assert check_dockerfile(b"F\xff\xfe").problems == ["The Dockerfile is not UTF-8 text."]


def test_does_not_hang_on_flags_separated_by_a_no_break_space():
    assert check_dockerfile("FROM scratch\nCOPY --link\u00a0--from=x a b\n").problems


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
