import { createHash } from 'node:crypto';

// Only a passing push for the exact revision being built is eligible.
export function checksPassed(runs, sha) {
  return ['test.yml', 'lint.yml', 'workflow-contract.yml'].every((file) => {
    const matching = runs.filter(
      (run) =>
        run.head_branch === 'main' &&
        run.head_sha === sha &&
        run.event === 'push' &&
        run.path === `.github/workflows/${file}`,
    );
    const latest = matching.sort((a, b) => b.id - a.id)[0];
    return latest?.conclusion === 'success' && latest.status === 'completed';
  });
}

// A release tag reserves its number even while the package is pending or rejected.
// Keep the checked-in version as the minimum. Never cross into stable automatically.
export function nextAlpha(minimum, registry, tags) {
  const series = /^(\d+\.\d+\.\d+-alpha\.)(\d+)$/.exec(minimum);
  if (!series) throw new Error('Automatic staging requires an alpha version.');
  const prefix = series[1];
  if (!registry['dist-tags'].latest.startsWith(prefix)) {
    throw new Error('The latest npm release changed series. Review the release channel.');
  }

  let next = Number(series[2]);
  for (const version of [...Object.keys(registry.versions), ...tags]) {
    if (!version.startsWith(prefix)) continue;
    const suffix = version.slice(prefix.length);
    if (/^\d+$/.test(suffix)) next = Math.max(next, Number(suffix) + 1);
  }
  if (!Number.isSafeInteger(next)) throw new Error('Invalid alpha release number.');
  return prefix + next;
}

export function affectsPackage(paths) {
  return paths.some(
    (path) =>
      path.startsWith('src/browser_to_mcp/') ||
      path.startsWith('packages/cli/src/') ||
      path.startsWith('tests/fixtures/catalogs/shared-') ||
      /^examples\/catalog\/(books|clothing|laptops)\.yaml$/.test(path) ||
      /^workflows\/(hn_search|wikipedia_search)\.yaml$/.test(path) ||
      [
        'packages/cli/package.json',
        'packages/cli/tsconfig.json',
        'packages/cli/scripts/build.mjs',
        'package-lock.json',
        'pyproject.toml',
        'uv.lock',
        'scripts/check_chromium_sandbox.py',
        'LICENSE',
      ].includes(path),
  );
}

// CI records the checksum of the exact archive before npm approval. A reserved
// tag alone says nothing about what the public latest channel now contains.
export function verifyDownload(version, subject, metadata, archive) {
  const integrity = 'sha512-' + createHash('sha512').update(archive).digest('base64');
  if (
    metadata.name !== 'browser-to-mcp' ||
    metadata.version !== version ||
    metadata.integrity !== integrity ||
    subject !== `tag Staged browser-to-mcp@${version} with integrity ${integrity}`
  ) {
    throw new Error('The downloaded package, registry metadata and staging tag must agree.');
  }
}
