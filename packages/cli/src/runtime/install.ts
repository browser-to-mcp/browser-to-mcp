import { createHash } from 'node:crypto';
import { existsSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  engineDirectory,
  ensurePrivateDirectory,
  readManifest,
  runtimeHome,
  runtimePaths,
  type RuntimePaths,
} from '../config/paths.js';
import { engineEnvironment, runSetup } from './process.js';
import { resolveUv } from './uv.js';

export type SetupMode = 'engine' | 'browser' | 'repair';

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
}

function installBrowser(paths: RuntimePaths, repair: boolean): void {
  const env = engineEnvironment();
  const location = env.PLAYWRIGHT_BROWSERS_PATH || 'default';
  const key = createHash('sha256').update(location).digest('hex');
  const stamp = join(paths.environment, '.browser-' + key);

  if (!repair && existsSync(stamp)) {
    return;
  }

  // A failed repair must invalidate a previous check for this location.
  rmSync(stamp, { force: true });
  console.error('Installing and checking sandboxed Chromium…');
  runSetup(paths.python, ['-I', '-m', 'playwright', 'install', 'chromium'], { env });
  runSetup(paths.python, ['-I', join(engineDirectory, 'check_chromium_sandbox.py')], { env });
  writeFileSync(stamp, '', { mode: 0o600 });
}

export async function ensureRuntime(mode: SetupMode): Promise<string> {
  const paths = runtimePaths(runtimeHome(), readManifest());
  ensurePrivateDirectory(paths.home);

  if (mode === 'repair' || !existsSync(paths.executable) || !existsSync(paths.python)) {
    await installEngine(paths);
  }

  if (mode !== 'engine') {
    installBrowser(paths, mode === 'repair');
  }
  return paths.executable;
}
