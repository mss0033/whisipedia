#!/usr/bin/env node
// Bundle budget + offline guarantee checks for navigator/dist (the rules: bundle-rules.mjs).
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { checkBundle, report } from './bundle-rules.mjs';

const DIST = new URL('../dist/', import.meta.url).pathname;

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

let paths;
try {
  paths = walk(DIST);
} catch {
  console.error('dist/ not found: run `npm run build` first.');
  process.exit(1);
}

const result = checkBundle(
  paths.map((p) => ({ rel: relative(DIST, p).split(sep).join('/'), buf: readFileSync(p) })),
  { whole: true },
);
console.log(report(result));
if (result.errors.length) {
  console.error(`\nBundle check FAILED:\n- ${result.errors.join('\n- ')}`);
  process.exit(1);
}
console.log('\nBundle check passed: within budget, no remote references, CSP-clean HTML.');
