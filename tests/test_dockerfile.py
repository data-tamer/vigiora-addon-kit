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


def test_refuses_any_byte_that_is_not_printable_ascii_naming_the_line_and_the_byte_and_stops():
    assert check_dockerfile(b"\xef\xbb\xbfFROM scratch\n").problems[0].startswith("Line 1 has a byte that is not ASCII")
    assert "(byte 0xEF)" in check_dockerfile(b"\xef\xbb\xbfFROM scratch\n").problems[0]
    assert "(byte 0xFF)" in check_dockerfile(b"F\xff\xfe").problems[0]
    p = check_dockerfile("FROM scratch\nRUN a b\nRUN --x y <<\n").problems
    assert len(p) == 1 and p[0].startswith("Line 2 has a byte that is not ASCII") and "0xC2" in p[0]
    for t, byte in (("FROM scratch\n\x0bRUN a\n", "0x0B"), ("FROM scratch\n\x0cRUN a\n", "0x0C"), ("FROM scratch\nRUN a\x00\n", "0x00"), ("FROM scratch\nRUN a\x7f\n", "0x7F")):
        p = check_dockerfile(t).problems
        assert len(p) == 1 and f"(byte {byte})" in p[0]
    assert check_dockerfile("FROM scratch\nRUN a\rb\n").problems == ["Line 2 has a carriage return (0x0D) that does not end the line; use LF or CRLF line ends."]
    assert check_dockerfile("FROM scratch\r\nRUN a\r\n").problems == []
    assert len(check_dockerfile("FROM scratch\nRUN a\r").problems) == 1


def test_splits_words_on_space_and_tab_only_and_does_not_hang_on_odd_separators():
    assert check_dockerfile("FROM scratch\nCOPY\t--link\t a b\n").problems == []
    assert len(check_dockerfile("FROM scratch\nCOPY --link --from=x a b\n").problems) == 1


def test_refuses_an_empty_or_comment_line_inside_a_continued_instruction():
    assert check_dockerfile("FROM scratch\nRUN a \\\n\n  b\n").problems
    assert check_dockerfile("FROM scratch\nRUN a \\\n   \n  b\n").problems


@pytest.mark.parametrize("i", [
    "COPY --chown=a:b:c x /x", "COPY --chown=$U x /x", "COPY --chmod=999 x /x", "COPY --chmod=75 x /x", "COPY --from=Alpine x /x", "COPY --from=alpine x /x",
    "COPY --from=3 x /x", "COPY --from=0 x /x --from=0", "COPY --link --link x /x", "HEALTHCHECK --interval=1s CMD true", "HEALTHCHECK --interval=30 CMD true",
    "HEALTHCHECK --retries=0 CMD true", "HEALTHCHECK --retries=11 CMD true", "HEALTHCHECK --retries=03 CMD true", "HEALTHCHECK --start-interval=500ms CMD true", "HEALTHCHECK --timeout=4s CMD true",
])
def test_bad_flag_values(i):
    assert check_dockerfile(f"FROM scratch AS base\n{i}\n").problems


@pytest.mark.parametrize("i", [
    "COPY --chown=1000:1000 x /x", "COPY --chown=app x /x", "COPY --chmod=0755 x /x", "COPY --chmod=644 x /x", "COPY --from=base /a /b", "COPY --from=0 /a /b",
    "HEALTHCHECK --interval=30s --timeout=5s --start-period=1m30s --start-interval=1s --retries=10 CMD true", "HEALTHCHECK --start-interval=1500ms CMD true",
])
def test_good_flag_values(i):
    assert check_dockerfile(f"FROM scratch AS base\nFROM scratch\n{i}\n").problems == []


def test_from_names_an_earlier_stage_never_an_image_or_the_current_stage():
    assert check_dockerfile("FROM scratch AS a\nFROM scratch\nCOPY --from=a /x /x\n").problems == []
    assert len(check_dockerfile("FROM scratch AS a\nCOPY --from=a /x /x\n").problems) == 1
    assert len(check_dockerfile("FROM scratch AS a\nFROM scratch AS b\nCOPY --from=a /x /x\nCOPY --from=b /x /x\n").problems) == 1
    assert check_dockerfile("FROM scratch\nCOPY --from=alpine:3 /x /x\n").problems
    assert len(check_dockerfile("FROM scratch\nCOPY --from=1 /x /x\n").problems) == 1


@pytest.mark.parametrize("i", [
    "COPY $F /x", "COPY a@b /x", "COPY https://x/y /x", "COPY a:b /x", "COPY a\\\\b /x", "COPY //x /x", "COPY repo.git /x", "COPY REPO.GIT /x", "COPY a.git#main /x", "COPY /abs /x",
    "COPY ../x /x", "COPY a/../../x /x", 'ADD ["../x", "/x"]', 'ADD ["a:b", "/x"]', 'ADD ["a"]', "COPY a", "ADD [", "COPY a /x $F",
])
def test_bad_sources(i):
    assert check_dockerfile(f"FROM scratch\n{i}\n").problems


@pytest.mark.parametrize("i", ["COPY a b /x/", "COPY ./a /x", "COPY a/b.txt /x", 'ADD ["a b", "/x"]', "COPY --chown=1:1 a/ /abs/dest"])
def test_good_sources(i):
    assert check_dockerfile(f"FROM scratch\n{i}\n").problems == []


def test_from_sources_may_be_absolute_but_not_variables():
    assert check_dockerfile("FROM scratch AS a\nFROM scratch\nCOPY --from=a /abs /x\n").problems == []
    assert len(check_dockerfile("FROM scratch AS a\nFROM scratch\nCOPY --from=a $X /x\n").problems) == 1


def test_continues_a_line_only_on_exactly_one_trailing_backslash():
    assert check_dockerfile("FROM scratch\nRUN a \\\n  b\n").problems == []
    assert check_dockerfile("FROM scratch\r\nRUN a \\\r\n  b\r\n").problems == []
    assert check_dockerfile("FROM scratch\nRUN a \\\\\n").problems == ["Line 2 ends with 2 backslashes; a line may end with at most one (which continues it on the next line)."]
    assert "ends with 3 backslashes" in check_dockerfile("FROM scratch\nRUN a \\\\\\\n b\n").problems[0]
    assert check_dockerfile("FROM scratch\nRUN a \\ \n b\n").problems
    assert "The last instruction ends with a backslash." in check_dockerfile("FROM scratch\nRUN a \\").problems
    assert check_dockerfile("FROM scratch\nRUN a  \t\n").problems == []


@pytest.mark.parametrize("i", ["ENV A=1", "ENV A=1 B=\"x y\" C='z w' D=x\\ y", "LABEL a.b-c=1", "ARG A", "ARG A=1 B", "ARG _x=1"])
def test_env_label_arg_good_forms(i):
    assert check_dockerfile(f"FROM scratch\n{i}\n").problems == []


@pytest.mark.parametrize("i", ["ENV A 1", "ENV A", "ENV", 'ENV A="x', "ENV A='x", "ENV A=x\\", "LABEL a b", "LABEL =x", "ARG", "ARG 1A", "ARG A-B=1", 'ARG "A', "ARG A B=1 -x"])
def test_env_label_arg_bad_forms(i):
    assert check_dockerfile(f"FROM scratch\n{i}\n").problems


def test_exposes_the_instruction_list():
    c = check_dockerfile("ARG V=1\nFROM scratch AS a\nFROM scratch\nCOPY --from=a --link x /y\nENV A=1 \\\n  B=2\n")
    assert c.problems == []
    assert c.instructions == [
        {"stage": -1, "keyword": "ARG", "flags": [], "args": "V=1"},
        {"stage": 0, "keyword": "FROM", "flags": [], "args": "scratch AS a"},
        {"stage": 1, "keyword": "FROM", "flags": [], "args": "scratch"},
        {"stage": 1, "keyword": "COPY", "flags": ["--from=a", "--link"], "args": "x /y"},
        {"stage": 1, "keyword": "ENV", "flags": [], "args": "A=1 B=2"},
    ]


def test_lists_the_external_base_images():
    c = check_dockerfile(f"FROM {PINNED} AS a\nFROM scratch\nFROM a\nFROM {PINNED}\n")
    assert c.problems == []
    assert c.bases == [PINNED, PINNED]


def test_terminates_on_arbitrary_bytes_and_strings_with_no_exception():
    import random
    import time

    rnd = random.Random(12345)
    frags = ["FROM scratch\n", "RUN ", "--link ", "--from=", "COPY ", "ADD ", "[", '"', "\\\n", "\r\n", "\t", " ", "#", "<<", "--", "=", " ", "\x00", "HEALTHCHECK ", "--retries=", "5s", "$", "@", ":", ".git", "..", "\n"]
    t0 = time.time()
    for _ in range(4000):
        s = "".join(chr(rnd.randrange(0x3000)) if rnd.randrange(8) == 0 else rnd.choice(frags) for _ in range(rnd.randrange(1, 41)))
        check_dockerfile(s)
        check_dockerfile(bytes(rnd.randrange(256) for _ in range(rnd.randrange(200))))
    check_dockerfile("FROM scratch\nADD " + "[" * 100000 + "\n")  # deep nesting must not escape as RecursionError
    assert time.time() - t0 < 10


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
