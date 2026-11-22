# What the validator mirrors

`vigiora_addon.validate` is a Python port of the Vigiora cloud's TypeScript package `packages/addon-manifest` (repository `vigiora-cloud`).

**Mirrors commit `baff61c0f0a13b9dd6d8a1ed614216c82f29d0a8`** of that repository. The package itself last changed in `6f12a4c024b971fe750048312810db7ab01ed9af`. The JSON Schema in `src/vigiora_addon/schema/manifest.schema.json` is a copy of the cloud's, from the same commit. The rules are those of `add-on-manifest-v1.md`, including the rules added after the security review.

## How agreement is tested

`tools/parity/record.sh` runs the cloud package's own test suite (vitest) with a recorder in front of the validator, and writes every input with the answer the TypeScript code gave. `tools/parity/build_corpus.py` turns that into `tests/parity/corpus.json.gz`. `tests/test_validator_parity.py` runs each input through the Python port and compares paths and messages. The recorder does not change the cloud repository.

Recorded at the commit above: 290 repositories (file sets), 33 manifests, 15 compose facts, 3 host paths, 43 semantic version cases. All 384 agree.

`tools/parity/validate_dir.mts` runs the TypeScript validator on a directory, so you can compare the two on your own repository:

```sh
cd <vigiora-cloud checkout>
node_modules/.bin/tsx <this repo>/tools/parity/validate_dir.mts packages/addon-manifest/src/index.ts <your add-on dir>
```

To refresh after the cloud changes:

```sh
tools/parity/record.sh <vigiora-cloud>/packages/addon-manifest /tmp/rec
python tools/parity/build_corpus.py /tmp/rec tests/parity/corpus.json.gz
pytest tests/test_validator_parity.py
```

Then update the commit above.

## Known differences

- **YAML syntax errors.** The two YAML libraries word them differently, and the TypeScript one can report several errors for one mistake. The Python port reports one. The parity test compares only that a file "is not valid YAML".
- **YAML dialect.** PyYAML reads YAML 1.1; the cloud reads 1.2. The port loads with 1.2 rules for booleans, numbers and dates (so `yes` is text, not true), refuses duplicate keys, and refuses several documents in one file, like the cloud.
- **Markdown.** The cloud parses Markdown with a full CommonMark parser. The port uses a small scanner for images: inline and reference images, skipping code blocks and code spans, honouring escapes. It agrees on every recorded case. A very unusual Markdown construct could differ.
- **Web addresses.** The cloud checks `author.url` and `homepage` with the browser URL parser. The port uses a stricter-or-equal check (https scheme, a host, no spaces, no user name or password, at most 300 characters).

## Not mirrored

- Rules 3 and 4 of the spec (the id belongs to your account, the version is higher than your last approved one) need the registry. `vigiora-addon validate` says so.
- Reserved ids are checked by the cloud's registry, not by the package. The command line tool prints a warning for them.
- The reviewer's page, the review states, and who may approve what.
