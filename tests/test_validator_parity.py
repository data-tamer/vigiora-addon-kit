"""The Python checks must agree with the cloud's TypeScript validator on every input of its own test suite.

tests/parity/corpus.json.gz is produced by tools/parity/record.sh: it runs the cloud package's vitest suite and
records each input with the validator's answer. Here every recorded input goes through the Python port and the
answers must be the same (paths and messages), except for the wording of a YAML syntax error, which comes from
two different YAML libraries.
"""
import base64
import gzip
import json
from pathlib import Path

import pytest

from vigiora_addon.validate import (
    check_compose, compare_semver, compose_facts, is_semver, sensitive_source, validate_addon, validate_manifest_object,
)

CORPUS = json.loads(gzip.decompress((Path(__file__).parent / "parity" / "corpus.json.gz").read_bytes()))
BLOBS = {h: base64.b64decode(b) for h, b in CORPUS["blobs"].items()}


def norm(pair):
    path, msg = pair
    # robot:control (kit 0.3.0) is ahead of the recorded cloud validator: see MIRRORS.md, known differences.
    msg = msg.replace("iot:write, robot:control.", "iot:write.")
    if "is not valid YAML" in msg:
        msg = msg.split(" (line")[0].split(":")[0]  # the parser's own wording differs between libraries
    return [path, msg]


def normall(pairs):
    """Normalised problems; the YAML libraries report a different number of syntax errors, so those count once."""
    out = []
    for pair in pairs:
        n = norm(pair)
        if "is not valid YAML" in n[1] and n in out:
            continue
        out.append(n)
    return out


def test_corpus_is_the_expected_size():
    assert CORPUS["source"]["repository"] == "vigiora-cloud"
    assert len(CORPUS["repos"]) >= 250
    assert len(CORPUS["units"]["compose"]) >= 300  # at least the shared compose cases


@pytest.mark.parametrize("i", range(len(CORPUS["repos"])))
def test_repository(i):
    case = CORPUS["repos"][i]
    files = {p: BLOBS[h] for p, h in case["files"].items()}
    r = validate_addon(files)
    assert normall([[p.path, p.message] for p in r.problems]) == normall(case["problems"])
    assert r.ok == case["ok"]


@pytest.mark.parametrize("i", range(len(CORPUS["units"]["manifest"])))
def test_manifest_object(i):
    case = CORPUS["units"]["manifest"][i]
    problems, _ = validate_manifest_object(case["input"])
    assert normall([[p.path, p.message] for p in problems]) == normall(case["output"])


@pytest.mark.parametrize("case", CORPUS["units"]["facts"])
def test_compose_facts(case):
    f = compose_facts(case["input"])
    want = case["output"]
    assert (f.images, f.build_services, f.privileged, f.host_network, f.extras, f.absolute_mounts, f.gpu) == (
        want["images"], want["buildServices"], want["privileged"], want["hostNetwork"], want["extras"],
        want["absoluteMounts"], want["gpu"])


@pytest.mark.parametrize("i", range(len(CORPUS["units"]["compose"])))
def test_check_compose(i):
    case = CORPUS["units"]["compose"][i]
    text, manifest, compose_path, protected, dockerfiles, server_ports = case["input"]
    files = {p: (base64.b64decode(v["b64"]) if isinstance(v, dict) else v) for p, v in dockerfiles.items()}
    problems, _ = check_compose(text, manifest, compose_path, protected, files.get, server_ports)
    assert normall([[p.path, p.message] for p in problems]) == normall(case["output"])


@pytest.mark.parametrize("case", CORPUS["units"]["sensitive"])
def test_sensitive_source(case):
    source, protected = (case["input"], []) if isinstance(case["input"], str) else case["input"]
    assert sensitive_source(source, protected) == case["output"]


@pytest.mark.parametrize("case", CORPUS["units"]["isSemver"])
def test_is_semver(case):
    assert is_semver(case["input"]) == case["output"]


@pytest.mark.parametrize("case", CORPUS["units"]["compare"])
def test_compare_semver(case):
    assert compare_semver(*case["input"]) == case["output"]
