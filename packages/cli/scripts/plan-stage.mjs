import { execFileSync } from 'node:child_process';
import { appendFileSync, readFileSync } from 'node:fs';
import { affectsPackage, checksPassed, nextAlpha } from './release-plan.mjs';

const { GITHUB_OUTPUT, GITHUB_REPOSITORY, GITHUB_SHA } = process.env;
const { name, version } = JSON.parse(readFileSync('packages/cli/package.json'));
const run = (command, ...args) => execFileSync(command, args, { encoding: 'utf8' }).trim();
const git = (...args) => run('git', ...args);

function skip(reason) {
  console.log(reason);
  process.exit(0);
}

if (!GITHUB_OUTPUT || git('rev-parse', 'HEAD') !== GITHUB_SHA) {
  throw new Error('Expected a GitHub Actions checkout at the tested revision.');
}
const api = `repos/${GITHUB_REPOSITORY}`;
const head = run('gh', 'api', `${api}/commits/main`, '--jq', '.sha');
if (head !== GITHUB_SHA) skip('A newer push is already on main.');
const runs = JSON.parse(
  run('gh', 'api', `${api}/actions/runs?head_sha=${head}&event=push&per_page=100`),
);
if (!checksPassed(runs.workflow_runs, head)) skip('Waiting for all three main workflows.');

const tags = git('tag', '--list', 'npm-v*', '--sort=-version:refname')
  .split('\n')
  .filter(Boolean);
const previous = tags[0];
if (previous) {
  const paths = git('diff', '--no-renames', '--name-only', previous, 'HEAD').split('\n');
  if (!affectsPackage(paths)) skip('No package changes since ' + previous);
}

const response = await fetch(`https://registry.npmjs.org/${name}`, {
  signal: AbortSignal.timeout(30_000),
});
if (!response.ok) throw new Error(`npm registry returned HTTP ${response.status}`);
const next = nextAlpha(
  version,
  await response.json(),
  tags.map((tag) => tag.slice(5)),
);
console.log(`Next candidate: ${name}@${next}`);
appendFileSync(GITHUB_OUTPUT, `version=${next}\n`);
