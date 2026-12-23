import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';

const root = resolve(import.meta.dirname, '../../..');
const { name, version } = JSON.parse(readFileSync(join(root, 'packages/cli/package.json')));
const archive = join(root, `${name}-${version}.tgz`);
const integrity =
  'sha512-' + createHash('sha512').update(readFileSync(archive)).digest('base64');

// npm can acknowledge publication before the version appears in public metadata.
async function readRelease() {
  const deadline = Date.now() + 5 * 60_000;
  while (Date.now() < deadline) {
    const response = await fetch(`https://registry.npmjs.org/${name}`, {
      headers: { 'Cache-Control': 'no-cache' },
      signal: AbortSignal.timeout(30_000),
    });
    if (response.ok) {
      const registry = await response.json();
      if (registry.versions?.[version]) return registry;
    } else if (response.status !== 404) {
      throw new Error(`Registry lookup failed for ${name}: HTTP ${response.status}`);
    }
    console.log(`Waiting for the registry to list ${name}@${version}…`);
    await wait(10_000);
  }
  throw new Error('Version still unavailable. Recheck npm before attempting another publish.');
}

const registry = await readRelease();
if (registry.versions[version].dist.integrity !== integrity) {
  throw new Error(`The public release of ${name}@${version} differs from ${archive}`);
}

const tags = Object.entries(registry['dist-tags'])
  .filter(([, target]) => target === version)
  .map(([tag]) => tag);
console.log(`Verified ${name}@${version} (${tags.join(', ') || 'untagged'})`);
console.log(`Git tag: npm-v${version}\nIntegrity: ${integrity}`);
