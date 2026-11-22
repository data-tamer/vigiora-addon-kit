#!/bin/sh
# Records what the cloud's TypeScript validator returns for every input its own test suite uses.
# Usage: tools/parity/record.sh <path to vigiora-cloud/packages/addon-manifest> <output dir>
# Does not modify the cloud repository: the vitest config and setup file are written to the output dir.
set -eu
PKG=$(cd "$1" && pwd)
OUT=$(mkdir -p "$2" && cd "$2" && pwd)
rm -f "$OUT/calls.jsonl" "$OUT/units.jsonl"
cat > "$OUT/vitest.record.config.mjs" <<CFG
export default { root: '$PKG', test: { pool: 'forks', poolOptions: { forks: { singleFork: true } }, globals: true, include: ['test/**/*.test.ts'], setupFiles: ['$OUT/record-setup.ts'] } };
CFG
cat > "$OUT/record-setup.ts" <<SETUP
import { appendFileSync } from 'node:fs';
const rec = (kind: string, input: unknown, output: unknown) => appendFileSync('$OUT/units.jsonl', JSON.stringify({ kind, input, output }) + '\n');
const flat = (ps: any[]) => ps.map((p) => [p.path, p.message]);
vi.mock('$PKG/src/validate', async (orig: any) => {
  const m: any = await orig();
  return { ...m, validateAddon: (files: Record<string, Uint8Array>) => {
    const r = m.validateAddon(files);
    appendFileSync('$OUT/calls.jsonl', JSON.stringify({
      files: Object.fromEntries(Object.entries(files).map(([k, v]) => [k, Buffer.from(v).toString('base64')])),
      ok: r.ok, problems: flat(r.problems) }) + '\n');
    return r;
  } };
});
vi.mock('$PKG/src/manifest', async (orig: any) => {
  const m: any = await orig();
  return { ...m, validateManifestObject: (x: unknown) => { const r = m.validateManifestObject(x); rec('manifest', x, flat(r.problems)); return r; } };
});
vi.mock('$PKG/src/compose', async (orig: any) => {
  const m: any = await orig();
  return { ...m,
    composeFacts: (t: string) => { const r = m.composeFacts(t); rec('facts', t, r); return r; },
    checkCompose: (t: string, mf: unknown, p: string, prot?: string[], files?: (path: string) => string | Uint8Array | undefined, sp?: number[]) => {
      const r = m.checkCompose(t, mf, p, prot, files, sp);
      // The Dockerfiles the check could read: for each path the compose file builds from, the text the source gave (or null).
      const df: Record<string, any> = {};
      if (files) for (const x of m.dockerfilePaths(t, p)) { const v: any = files(x); df[x] = v === undefined ? null : typeof v === 'string' ? v : { b64: Buffer.from(v).toString('base64') }; }
      rec('compose', [t, mf, p, prot ?? [], df, sp ?? []], flat(r.problems)); return r; },
    sensitiveSource: (s: string, prot?: string[]) => { const r = m.sensitiveSource(s, prot); rec('sensitive', prot && prot.length ? [s, prot] : s, r); return r; } };
});
vi.mock('$PKG/src/semver', async (orig: any) => {
  const m: any = await orig();
  return { ...m, isSemver: (v: unknown) => { const r = m.isSemver(v); rec('isSemver', v, r); return r; },
    compareSemver: (a: string, b: string) => { const r = m.compareSemver(a, b); rec('compare', [a, b], r); return r; } };
});
SETUP
cd "$PKG" && ./node_modules/.bin/vitest run --config "$OUT/vitest.record.config.mjs"
git -C "$PKG" rev-parse HEAD > "$OUT/commit.txt"
