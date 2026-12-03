# What the validator mirrors

`vigiora_addon.validate` is a Python port of the Vigiora cloud's TypeScript package `packages/addon-manifest` (repository `vigiora-cloud`).

**Mirrors commit `a276bc5095c400db7022f5bca0fde83baa1933ce`** of that repository (branch `feat/addon-compose-allowlist`; the package last changed in that commit). The JSON Schema in `src/vigiora_addon/schema/manifest.schema.json` is a copy of the cloud's; it did not change in that commit (the last commit that changed it is `6f12a4c024b971fe750048312810db7ab01ed9af`). The rules are those of `add-on-manifest-v1.md` plus the compose rules (see below). If that branch is squashed or rebased when it is merged, update the hash above to the merged commit and run the refresh below again.

## The compose rules

The compose check is an **allow-list**: a service key, a value form or a mount source that is not listed is refused. The rules are written down in the Vigiora Server repository (`docs/addons/compose-rules.md`) and have three implementations that must agree: the server's (Go), the cloud's (TypeScript) and this one. They are held together by 430 shared cases in `tests/compose-cases.json` (a copy of the server's `testdata/compose-cases.json`, format 2). Each case gives a manifest fragment, a compose file, optionally the text of the Dockerfile (the file has a `default_dockerfile` for the others) and the paths of the problems expected; `tests/test_compose_cases.py` runs them all. The cloud copy of the file is `packages/addon-manifest/test/fixtures/compose-cases.json`; the three copies must be identical.

Three of the cases (`recordings even privileged`, `server data even privileged`, `server data in capitals`) can only be judged with the host paths a server adds (its data and recordings folders, listed under `protected` in the file). `check_compose` takes them as an optional argument, and a `files` function that reads the Dockerfiles of build services (`dockerfile_paths` says which); the kit and the cloud leave them out, so those cases show as accepted without them, and the tests say so.

## How agreement is tested

`tools/parity/record.sh` runs the cloud package's own test suite (vitest) with a recorder in front of the validator, and writes every input with the answer the TypeScript code gave. `tools/parity/build_corpus.py` turns that into `tests/parity/corpus.json.gz`. `tests/test_validator_parity.py` runs each input through the Python port and compares paths and messages. The recorder does not change the cloud repository.

Recorded at the commit above: 310 repositories (file sets), 34 manifests, 1,061 compose checks (every input of the cloud's compose tests, with the manifest, the path, the server paths, the Dockerfile texts the check could read and the server ports, including the 430 shared cases), 16 compose facts, 3 host paths and 43 semantic version cases: 1,467 inputs in all. All agree, with the same problem messages in the same order.

`tools/parity/validate_dir.mts` runs the TypeScript validator on a directory, so you can compare the two on your own repository:

```sh
cd <vigiora-cloud checkout>
node_modules/.bin/tsx <this repo>/tools/parity/validate_dir.mts packages/addon-manifest/src/index.ts <your add-on dir>   # also reads the Dockerfiles of a build add-on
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
- **Text details.** Trimming and lower-casing use each language's own definition of case, which differ for a few unusual characters in values (for example a zero-width no-break space around a value). Mapping keys that are not text (`1:`, `true:`) are read as their text, as the cloud does. A differential run gave identical problems and messages in the TypeScript and Python ports: 6,986 hand-made compose files (odd ports, mounts and modes, networks, builds, environments, labels, names, durations, tmpfs options, non-text values, with Dockerfiles), 30,000 generated Dockerfiles built to be tricky and another 30,000 aimed at line endings (0 to 5 trailing backslashes, blanks before and after them, CRLF, continuation lines with comments) and at ENV, LABEL and ARG quoting (unclosed and nested quotes, escaped quotes, the old `ENV name value` form, bare words); the first 30,000 include (every kind of byte outside printable ASCII, quoted and unquoted `<<` markers, directives in odd case and spacing, continuation lines with empty or comment lines, quoted, repeated and valued flags, `--chown`, `--chmod`, `--from` and HEALTHCHECK values at their edges, COPY and ADD sources with `$`, `@`, `:`, `\\`, `//`, `.git`, `..` and absolute paths, list-form ADD and COPY down to 100,000 nested brackets, CRLF and bare CR) and every code point from U+0000 to U+02FF in four positions (3,088 files). For every Dockerfile in those runs the instruction list (`DockerfileCheck.instructions`: stage, keyword, flags, folded arguments) is compared as well, 63,088 files: identical in TypeScript, Python and Go. The same inputs also ran through the server's Go checker (built from its sources at the commit the cases were taken from): on the Dockerfiles it gives the same sentences, in the same order, in all three; on the compose files it agrees on every problem path (YAML error wording and a few path details differ, as before).
- **Dockerfile words.** The Dockerfile must be printable ASCII (checked first, one problem, then stop), so words are split on space and tab only in all three and no Unicode white-space question remains. The earlier Go hang on flags separated by a no-break space is fixed in Go; the guard in this port (each round takes one word off the front) stays and there are termination tests on arbitrary bytes.
- **ONBUILD in base images is not part of the shared cases.** The cloud's review reads each base image's config from its registry; the server asks its Docker. This kit does it with the local Docker when there is one (`docker image inspect`, the platform of this machine; `--pull-bases` allows pulling), because `docker buildx imagetools inspect --raw` lists the platforms of an image but cannot read a config blob. Without Docker `vigiora-addon validate` prints "not checked here: base images' ONBUILD".
- **Web addresses.** The cloud checks `author.url` and `homepage` with the browser URL parser. The port uses a stricter-or-equal check (https scheme, a host, no spaces, no user name or password, at most 300 characters).

- **The `robot:control` scope (kit 0.3.0).** Vigiora Server adds it for add-ons that control a Vigiora Robot (API 1.135.0). The kit accepts it before the recorded cloud validator does, so the parity test removes it from the "Use one of" list of scopes before comparing. Record the corpus again once the cloud has it, and drop that line.

## Not mirrored

- Rules 3 and 4 of the spec (the id belongs to your account, the version is higher than your last approved one) need the registry. `vigiora-addon validate` says so.
- Reserved ids are checked by the cloud's registry, not by the package. The command line tool prints a warning for them.
- The reviewer's page, the review states, and who may approve what.
