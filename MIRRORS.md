# What the validator mirrors

`vigiora_addon.validate` is a Python port of the Vigiora cloud's TypeScript package `packages/addon-manifest` (repository `vigiora-cloud`).

**Mirrors commit `4e0bf1991488291a7d022c4343122f16b68d948a`** of that repository (branch `feat/addon-compose-allowlist`; the package last changed in that commit). The JSON Schema in `src/vigiora_addon/schema/manifest.schema.json` is a copy of the cloud's; it did not change in that commit (the last commit that changed it is `6f12a4c024b971fe750048312810db7ab01ed9af`). The rules are those of `add-on-manifest-v1.md` plus the compose rules (see below). If that branch is squashed or rebased when it is merged, update the hash above to the merged commit and run the refresh below again.

## The compose rules

The compose check is an **allow-list**: a service key, a value form or a mount source that is not listed is refused. The rules are written down in the Vigiora Server repository (`docs/addons/compose-rules.md`) and have three implementations that must agree: the server's (Go), the cloud's (TypeScript) and this one. They are held together by 155 shared cases in `tests/compose-cases.json` (a copy of the server's `testdata/compose-cases.json`, format 1). Each case gives a manifest fragment, a compose file and the paths of the problems expected; `tests/test_compose_cases.py` runs them all. The cloud copy of the file is `packages/addon-manifest/test/fixtures/compose-cases.json`; the three copies must be identical.

Three of the cases (`recordings even privileged`, `server data even privileged`, `server data in capitals`) can only be judged with the host paths a server adds (its data and recordings folders, listed under `protected` in the file). `check_compose` takes them as an optional argument; the kit and the cloud leave them out, so those cases show as accepted without them, and the tests say so.

## How agreement is tested

`tools/parity/record.sh` runs the cloud package's own test suite (vitest) with a recorder in front of the validator, and writes every input with the answer the TypeScript code gave. `tools/parity/build_corpus.py` turns that into `tests/parity/corpus.json.gz`. `tests/test_validator_parity.py` runs each input through the Python port and compares paths and messages. The recorder does not change the cloud repository.

Recorded at the commit above: 304 repositories (file sets), 34 manifests, 498 compose checks (every input of the cloud's compose tests, with the manifest, the path and the server paths, including the 155 shared cases), 16 compose facts, 3 host paths, 43 semantic version cases. All 898 agree, with the same problem messages in the same order.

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
- **Text details.** Trimming and lower-casing use each language's own definition of white space and case, which differ for a few unusual characters (for example a zero-width no-break space around a value). Mapping keys that are not text (`1:`, `true:`) are read as their text, as the cloud does. A differential run of 2,116 hand-made compose files (odd ports, mounts, networks, builds, non-text values) gave identical problems and messages in both.
- **Web addresses.** The cloud checks `author.url` and `homepage` with the browser URL parser. The port uses a stricter-or-equal check (https scheme, a host, no spaces, no user name or password, at most 300 characters).

## Not mirrored

- Rules 3 and 4 of the spec (the id belongs to your account, the version is higher than your last approved one) need the registry. `vigiora-addon validate` says so.
- Reserved ids are checked by the cloud's registry, not by the package. The command line tool prints a warning for them.
- The reviewer's page, the review states, and who may approve what.
