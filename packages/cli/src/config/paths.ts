import { createHash } from 'node:crypto';
import { lstatSync, mkdirSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { isAbsolute, join, resolve } from 'node:path';

const dist = resolve(import.meta.dirname, '..');

export const launcher = join(dist, 'index.js');
export const engineDirectory = join(dist, 'engine');
export const templateDirectory = join(dist, 'templates');

export function runtimeHome(): string {
  const override = process.env.BROWSER_TO_MCP_HOME;
  if (!override) {
    return join(homedir(), '.browser-to-mcp');
  }

  if (!isAbsolute(override)) {
    throw new Error('BROWSER_TO_MCP_HOME must be an absolute path.');
  }

  return override;
}

// This directory holds executables that MCP clients will launch directly.
export function ensurePrivateDirectory(directory: string): void {
  mkdirSync(directory, { recursive: true, mode: 0o700 });

  const stat = lstatSync(directory);
  if (!stat.isDirectory()) {
    throw new Error(`Expected a directory, not a file or symlink: ${directory}`);
  }

  const ownedByUser = stat.uid === process.getuid?.();
  const privateToOwner = (stat.mode & 0o077) === 0;
  if (!ownedByUser || !privateToOwner) {
    throw new Error(`Use a directory owned by you with mode 0700: ${directory}`);
  }
}

interface EngineManifest {
  version: string;
  revision: string;
  wheel: string;
  catalogs: Record<string, { workflow: string; plan: string }>;
}

export function readManifest(): EngineManifest {
  return JSON.parse(readFileSync(join(engineDirectory, 'manifest.json'), 'utf8'));
}

export function runtimePaths(home: string, manifest: EngineManifest) {
  const id = [manifest.version, process.platform, process.arch, manifest.revision].join('-');
  // Two npm prefixes using the same home must never prune each other's engines.
  const owner = createHash('sha256').update(launcher).digest('hex').slice(0, 24);
  const root = join(home, 'managed-' + owner);
  return {
    home,
    root,
    id,
    wheel: join(engineDirectory, manifest.wheel),
    ...enginePaths(join(root, id)),
  };
}

export function enginePaths(environment: string) {
  return {
    environment,
    python: join(environment, 'bin', 'python'),
    executable: join(environment, 'bin', 'browser-to-mcp'),
  };
}

export type RuntimePaths = ReturnType<typeof runtimePaths>;
