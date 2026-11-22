"""The shared compose cases (format 2): the same file the server's Go validator and the cloud's TypeScript package run.

For each case: merge `manifest` into `base_manifest` (JSON merge: objects merge, null removes the key, anything
else replaces), check `compose` as the file at `compose_path` with `protected` as the server-protected host
paths, and compare the set of problem paths with `problems` (empty: accepted). The wording may differ.
"""
import copy
import json
from pathlib import Path

import pytest

from vigiora_addon.validate import check_compose, dockerfile_paths, validate_manifest_object

FILE = json.loads((Path(__file__).parent / "compose-cases.json").read_text(encoding="utf-8"))
CASES = FILE["cases"]

#: Cases whose verdict needs the paths only a server knows (its data and recordings folders).
SERVER_ONLY = ["recordings even privileged", "server data even privileged", "server data in capitals"]


def merge_json(base: dict, frag: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in frag.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict):
            out[k] = merge_json(out.get(k) if isinstance(out.get(k), dict) else {}, v)
        else:
            out[k] = v
    return out


def paths(case: dict, protected: list[str]) -> list[str]:
    manifest = merge_json(FILE["base_manifest"], case.get("manifest") or {})
    dockerfile = case.get("dockerfile", FILE["default_dockerfile"])
    wanted = set(dockerfile_paths(case["compose"], FILE["compose_path"]))
    problems, _ = check_compose(
        case["compose"], manifest, FILE["compose_path"], protected, lambda p: dockerfile if p in wanted else None
    )
    return sorted({p.path for p in problems})


def test_file_is_the_format_and_size_this_test_expects():
    assert FILE["format"] == 2
    assert FILE["compose_path"] == "compose.yaml"
    assert len(CASES) == 245
    assert len({c["name"] for c in CASES}) == 245


def test_base_manifest_is_a_valid_manifest():
    problems, manifest = validate_manifest_object(FILE["base_manifest"])
    assert problems == [] and manifest is not None


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_case(case):
    assert paths(case, FILE["protected"]) == sorted(case["problems"])


def test_only_the_server_only_cases_change_when_the_server_paths_are_not_known():
    changed = sorted(c["name"] for c in CASES if paths(c, []) != paths(c, FILE["protected"]))
    assert changed == SERVER_ONLY


def test_every_problem_is_a_sentence_that_starts_with_a_capital():
    for c in CASES:
        manifest = merge_json(FILE["base_manifest"], c.get("manifest") or {})
        wanted = set(dockerfile_paths(c["compose"], FILE["compose_path"]))
        df = c.get("dockerfile", FILE["default_dockerfile"])
        for p in check_compose(c["compose"], manifest, FILE["compose_path"], FILE["protected"], lambda x: df if x in wanted else None)[0]:
            assert p.message[:1].isupper(), (c["name"], p.message)
