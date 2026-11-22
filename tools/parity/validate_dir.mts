// Runs the cloud's TypeScript validator on a repository directory.
// Usage (from the cloud repo's root, where tsx is installed):
//   node_modules/.bin/tsx <this file>.mts <path to packages/addon-manifest/src/index.ts> <repository dir>
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { pathToFileURL } from 'node:url';

const [srcIndex, dir] = process.argv.slice(2);
const { validateAddon, composePathOf, isSpecPath } = await import(pathToFileURL(srcIndex!).href);

const all: string[] = [];
const walk = (d: string) => {
  for (const name of readdirSync(d)) {
    if (name === '.git') continue;
    const p = join(d, name);
    if (statSync(p).isDirectory()) walk(p);
    else all.push(relative(dir!, p).split('\\').join('/'));
  }
};
walk(dir!);
const manifestPath = join(dir!, 'vigiora-addon.yaml');
const composePath = composePathOf(readFileSync(manifestPath, 'utf8'));
const files: Record<string, Uint8Array> = {};
for (const rel of all) if (isSpecPath(rel, composePath)) files[rel] = new Uint8Array(readFileSync(join(dir!, rel)));

const r = validateAddon(files);
console.log(JSON.stringify({ ok: r.ok, files: Object.keys(files).sort(), problems: r.problems }, null, 2));
process.exit(r.ok ? 0 : 1);
