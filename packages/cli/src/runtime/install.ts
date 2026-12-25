import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  engineDirectory,
  enginePaths,
  ensurePrivateDirectory,
  readManifest,
  runtimeHome,
  runtimePaths,
  type RuntimePaths,
} from '../config/paths.js';
import { type BrowserMode, ensureChromium } from './chromium.js';
import { activate, lease, readHistory, ready, snapshot } from './history.js';
import { withSetupLock } from './lock.js';
import { engineEnvironment, runSetup } from './process.js';
import { resolveUv } from './uv.js';

export type SetupMode = 'engine' | BrowserMode;

async function installEngine(paths: RuntimePaths): Promise<void> {
  const uv = await resolveUv(paths.home);
  const env = { ...engineEnvironment(), UV_PROJECT_ENVIRONMENT: paths.environment };
  const options = { cwd: engineDirectory, env };

  console.error('Setting up Python and locked dependencies…');
  // Resolve only the locked wheels. The engine itself was built at pack time.
  runSetup(
    uv,
    [
      'sync',
      '--frozen',
      '--no-install-project',
      '--no-dev',
      '--no-build',
      '--inexact',
      '--no-config',
      '--python',
      '3.11',
      '--quiet',
    ],
    options,
  );
  runSetup(
    uv,
    [
      'pip',
      'install',
      '--python',
      paths.python,
      '--no-deps',
      '--no-config',
      '--no-index',
      '--quiet',
      paths.wheel,
    ],
    options,
  );
  writeFileSync(join(paths.environment, '.browser-to-mcp-managed'), '', { mode: 0o600 });
}

function probe(executable: string): void {
  runSetup(executable, ['--help'], { env: engineEnvironment(), stdio: 'ignore' });
}

export async function ensureRuntime(mode: SetupMode, allowFallback = false): Promise<string> {
  const target = runtimePaths(runtimeHome(), readManifest());
  ensurePrivateDirectory(target.home);
  ensurePrivateDirectory(target.root);

  return withSetupLock(target.root, async () => {
    const installed = readHistory(target.root).filter((item) =>
      ready(join(target.root, item.name)),
    );
    const existing = installed.find((item) => {
      if (!item.name.startsWith(target.id + '-')) return false;
      if (mode !== 'repair') return true;
      try {
        probe(enginePaths(join(target.root, item.name)).executable);
        return true;
      } catch {
        return false;
      }
    });
    const candidate = existing
      ? join(target.root, existing.name)
      : mkdtempSync(target.environment + '-');
    const paths = { ...target, ...enginePaths(candidate) };
    let revision = existing;
    try {
      if (!revision) {
        await installEngine(paths);
        // Never switch a working installation to a half-installed environment.
        probe(paths.executable);
        revision = snapshot(candidate);
      }
      if (mode !== 'engine') ensureChromium(paths, mode);
    } catch (error) {
      // Only discard a fresh, failed Python install. Never remove browser
      // downloads, a previous install, or a directory supplied by the user.
      if (!existing && (!revision || snapshot(candidate).snapshot === revision.snapshot)) {
        rmSync(candidate, { recursive: true, force: true });
      }
      const last = installed[0];
      if (!allowFallback || !last) throw error;
      const previous = join(target.root, last.name);
      console.error(
        'Upgrade setup failed. Using the previous Browser to MCP runtime for this session.',
      );
      process.once('exit', lease(previous, process.pid));
      return enginePaths(previous).executable;
    }
    activate(target.root, revision, installed);
    process.once('exit', lease(candidate, process.pid));
    return paths.executable;
  });
}
