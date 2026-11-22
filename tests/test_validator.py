"""Rules the Python port must keep that the recorded cloud suite does not exercise: the YAML dialect, in particular."""
from vigiora_addon.validate import (compose_path_of, image_info, is_spec_path, markdown_images, resolve_image_path,
                                    validate_addon, validate_manifest_object)
from vigiora_addon.validate.manifest import parse_and_validate_manifest

GOOD = """manifest: 1
id: demo-addon
name: Demo Add-on
summary: A demonstration add-on for tests.
version: 1.0.0
author: {name: Ada}
licence: MIT
categories: [other]
vigiora: {min_version: 1.7.0, addon_api: 1}
hardware: {}
run: {kind: compose, compose: compose.yaml, source: build, privileged: false, network: outbound}
permissions: {scopes: [events:write]}
price: {model: free}
"""


def problems(text):
    return [p.path for p in parse_and_validate_manifest(text)[0]]


def test_a_minimal_manifest_is_valid():
    assert problems(GOOD) == []


def test_yaml_is_read_as_1_2_like_the_cloud_does():
    # In YAML 1.1 `yes` is a boolean; the cloud reads it as text, so this must be refused as it is there.
    assert problems(GOOD.replace("privileged: false", "privileged: yes")) == ["run.privileged"]
    assert problems(GOOD.replace("privileged: false", "privileged: on")) == ["run.privileged"]
    # a date-looking version is text in YAML 1.2, so it is not a semantic version either way
    assert problems(GOOD.replace("version: 1.0.0", "version: 2026-11-22")) == ["version"]
    # 0777 is a plain decimal in 1.2
    assert problems(GOOD.replace("categories: [other]", "categories: [other]\nlanguages: [en]").replace("run: {", "run: {ports: [0777], ")) == []


def test_duplicate_keys_and_several_documents_are_refused():
    assert problems(GOOD + "id: other\n") == ["vigiora-addon.yaml"]
    assert problems(GOOD + "---\nid: x\n") == ["vigiora-addon.yaml"]
    assert problems("") == ["manifest"]


def test_booleans_are_not_numbers():
    assert problems(GOOD.replace("addon_api: 1", "addon_api: true")) == ["vigiora.addon_api"]
    assert problems(GOOD.replace("hardware: {}", "hardware: {cpu_min_cores: true}")) == ["hardware.cpu_min_cores"]


def test_unknown_keys_are_errors_at_every_level():
    assert problems(GOOD + "extra: 1\n") == ["extra"]
    assert problems(GOOD.replace("price: {model: free}", "price: {model: free, tip: 1}")) == ["price.tip"]


def test_compose_path_of_falls_back_to_the_default():
    assert compose_path_of(GOOD) == "compose.yaml"
    assert compose_path_of(GOOD.replace("compose: compose.yaml", "compose: deploy/stack.yml")) == "deploy/stack.yml"
    assert compose_path_of("not: [valid") == "compose.yaml"


def test_is_spec_path():
    assert is_spec_path("docs/how-to.md") and is_spec_path("images/Shot.JPEG") and is_spec_path("deploy/x.yml", "deploy/x.yml")
    assert not is_spec_path("src/app.py") and not is_spec_path("images/a/b.png")


def test_image_references_in_markdown():
    md = """![a](images/one.png)  ![b][ref]  ![c](https://example.com/x.png)
[ref]: images/Two.PNG
```
![in a code block](images/nope.png)
```
`![in a span](images/nope2.png)` and \\![escaped](images/nope3.png)
![spaced](<images/with space.png> "title")
"""
    got = [(r.url, r.path) for r in markdown_images("README.md", md)]
    assert got == [("images/one.png", "images/one.png"), ("images/Two.PNG", "images/two.png"),
                   ("https://example.com/x.png", None), ("images/with space.png", "images/with space.png")]


def test_resolve_image_path():
    assert resolve_image_path("docs/how-to.md", "../images/a.png") == "images/a.png"
    assert resolve_image_path("docs/how-to.md", "images/a.png") is None
    assert resolve_image_path("README.md", "../images/a.png") is None
    assert resolve_image_path("README.md", "images/%zz.png") is None
    assert resolve_image_path("README.md", "images/a%20b.png?raw=1#x") == "images/a b.png"


def test_image_info_rejects_junk():
    assert image_info(b"") is None and image_info(b"GIF89a" + b"0" * 40) is None


def test_missing_files_are_all_reported():
    r = validate_addon({})
    assert not r.ok and [p.path for p in r.problems] == ["vigiora-addon.yaml", "README.md", "docs/how-to.md", "LICENSE", "images/icon.png"]


def test_manifest_object_must_be_a_mapping():
    assert [p.path for p in validate_manifest_object([1])[0]] == ["manifest"]
