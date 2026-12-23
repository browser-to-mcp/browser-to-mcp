import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  chmodSync,
  copyFileSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { basename, join, resolve } from 'node:path';

const cli = resolve(import.meta.dirname, '..');
const root = resolve(cli, '../..');
const dist = join(cli, 'dist');
const { version, homepage } = JSON.parse(readFileSync(join(cli, 'package.json'), 'utf8'));

rmSync(dist, { recursive: true, force: true });
execFileSync('tsc', ['--project', cli], { stdio: 'inherit' });
chmodSync(join(dist, 'index.js'), 0o755);

const { engineDirectory, templateDirectory, runtimeHome, ensurePrivateDirectory } =
  await import('../dist/config/paths.js');
const { resolveUv } = await import('../dist/runtime/uv.js');
const { templates } = await import('../dist/commands/templates.js');

// Bundle only independently reviewed plans. Never ship saved traces or approvals.
const reviewedCatalogs = {
  books: 'shared-books-2026-11-01',
  clothing: 'shared-clothing-2026-11-02',
  laptops: 'shared-laptops-2026-11-01',
};

function bundleTemplates() {
  const catalogs = {};
  mkdirSync(templateDirectory);
  for (const { name, source } of templates) {
    const workflow = readFileSync(join(root, source));
    writeFileSync(join(templateDirectory, name + '.yaml'), workflow);

    const review = reviewedCatalogs[name];
    if (!review) {
      continue;
    }
    const directory = join(root, 'tests/fixtures/catalogs', review);
    const reviewed = readFileSync(join(directory, 'evaluation/draft.candidate'));
    const plan = readFileSync(join(directory, 'plan.json'));
    const pin = readFileSync(join(directory, 'plan.sha256'), 'utf8').trim();
    const digest = (data) => 'sha256:' + createHash('sha256').update(data).digest('hex');

    if (!workflow.equals(reviewed) || digest(plan) !== pin) {
      throw new Error(
        `Review changes to the ${name} workflow or its test plan before packaging.`,
      );
    }
    catalogs[name] = { workflow: digest(workflow), plan: pin };
    writeFileSync(join(templateDirectory, name + '.json'), plan);
  }
  return catalogs;
}

async function buildEngine(catalogs) {
  const home = runtimeHome();
  ensurePrivateDirectory(home);
  const uv = await resolveUv(home);

  mkdirSync(engineDirectory);
  execFileSync(
    uv,
    ['build', '--wheel', '--no-create-gitignore', '--out-dir', engineDirectory, '--quiet'],
    {
      cwd: root,
      stdio: ['ignore', 2, 2],
    },
  );

  const wheel = readdirSync(engineDirectory).find((name) => name.endsWith('.whl'));
  if (!wheel) {
    throw new Error('The engine build produced no wheel.');
  }

  for (const file of ['pyproject.toml', 'uv.lock', 'scripts/check_chromium_sandbox.py']) {
    copyFileSync(join(root, file), join(engineDirectory, basename(file)));
  }

  // Compute once at build time so every cold start need only read the manifest.
  const hash = createHash('sha256');
  for (const file of [wheel, 'uv.lock', 'pyproject.toml']) {
    hash.update(readFileSync(join(engineDirectory, file)));
  }
  const revision = hash.digest('hex').slice(0, 16);
  writeFileSync(
    join(engineDirectory, 'manifest.json'),
    JSON.stringify({ version, revision, wheel, catalogs }),
  );
}

await buildEngine(bundleTemplates());

copyFileSync(join(root, 'LICENSE'), join(cli, 'LICENSE'));

// The npm page and installed package don't contain the repository's docs or examples.
const repository = homepage.split('#')[0];
const readme = readFileSync(join(root, 'README.md'), 'utf8');
const packageReadme = readme.replace(
  /(\]\(|href=")([\w.-][^\s)"]*)/g,
  (match, prefix, path) => {
    if (path.includes(':')) return match;
    return `${prefix}${repository}/blob/main/${path}`;
  },
);
writeFileSync(join(cli, 'README.md'), packageReadme);
