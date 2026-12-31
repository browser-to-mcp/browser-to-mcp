// Verify what a new user actually receives. No global install or lifecycle scripts.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { verifyDownload } from './release-plan.mjs';

const root = resolve(import.meta.dirname, '../../..');
const [version, ...extra] = process.argv.slice(2);
if (extra.length || !/^\d+\.\d+\.\d+-alpha\.\d+$/.test(version ?? '')) {
  throw new Error('Usage: npm run verify:latest -- <expected-alpha-version>');
}
const tag = 'npm-v' + version;
const subject = execFileSync(
  'git',
  ['for-each-ref', '--format=%(objecttype) %(contents:subject)', 'refs/tags/' + tag],
  {
    cwd: root,
    encoding: 'utf8',
  },
).trim();
if (!subject.startsWith('tag '))
  throw new Error('Fetch the annotated staging tag ' + tag + ' first.');

const dir = mkdtempSync(join(tmpdir(), 'btm-release-'));
try {
  const run = (exe, ...args) =>
    execFileSync(exe, args, {
      cwd: dir,
      encoding: 'utf8',
      timeout: 90000,
      env: {
        ...process.env,
        npm_config_cache: join(dir, 'cache'),
        npm_config_ignore_scripts: 'true',
      },
    }).trim();
  const [metadata] = JSON.parse(
    run(
      'npm',
      'pack',
      'browser-to-mcp@latest',
      '--registry=https://registry.npmjs.org',
      '--ignore-scripts',
      '--prefer-online',
      '--json',
    ),
  );
  if (metadata.version !== version) {
    throw new Error(
      `Expected npm latest ${version}, received ${metadata.version}. Check staging before publishing again.`,
    );
  }
  const archive = join(dir, 'browser-to-mcp-' + version + '.tgz');
  verifyDownload(version, subject, metadata, readFileSync(archive));
  run(
    'npm',
    'install',
    '--prefix',
    dir,
    '--offline',
    '--ignore-scripts',
    '--no-audit',
    '--no-fund',
    '--no-save',
    archive,
  );
  const cli = join(dir, 'node_modules/.bin/browser-to-mcp');
  if (run(cli, '--version') !== version) throw new Error('Installed CLI version differs.');
  const templates = run(cli, 'templates');
  for (const name of ['hn_search', 'wikipedia_search', 'books', 'laptops', 'clothing']) {
    if (!templates.split('\n').some((line) => line.split(/\s+/)[0] === name)) {
      throw new Error('Missing starter: ' + name);
    }
  }
  console.log(
    `Verified browser-to-mcp@${version} (latest), ${tag}, clean CLI install and five starter names.\n${metadata.integrity}`,
  );
} finally {
  rmSync(dir, { recursive: true, force: true });
}
