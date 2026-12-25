import { createHash, randomUUID } from 'node:crypto';
import {
  accessSync,
  constants,
  existsSync,
  lstatSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { basename, dirname, join } from 'node:path';
import { enginePaths } from '../config/paths.js';
import { running } from './lock.js';

const managed = '.browser-to-mcp-managed';
const namePattern = /^[\w.-]+-(linux|darwin)-(arm64|x64)-[a-f0-9]{16}-[a-zA-Z0-9]{6}$/;

export interface Revision {
  name: string;
  snapshot: string;
}

export function readHistory(root: string): Revision[] {
  const file = join(root, 'history.json');
  if (!existsSync(file)) return [];
  const list = JSON.parse(readFileSync(file, 'utf8'));
  if (
    !Array.isArray(list) ||
    !list.every(
      (entry) =>
        typeof entry?.name === 'string' &&
        namePattern.test(entry.name) &&
        typeof entry.snapshot === 'string' &&
        /^[a-f0-9]{64}$/.test(entry.snapshot),
    ) ||
    new Set(list.map((entry) => entry.name)).size !== list.length
  ) {
    throw new Error('Invalid managed runtime history. No copies were removed.');
  }
  return list;
}

export function ready(directory: string): boolean {
  const { executable, python } = enginePaths(directory);
  try {
    if (
      !lstatSync(directory).isDirectory() ||
      !lstatSync(join(directory, 'bin')).isDirectory()
    ) {
      return false;
    }
    accessSync(executable, constants.X_OK);
    accessSync(python, constants.X_OK);
    return lstatSync(join(directory, managed)).isFile() && lstatSync(executable).isFile();
  } catch {
    return false;
  }
}

// A version string or our legacy marker alone is never proof of ownership.
// Record the installed layout without following symlinks. Extra files, changed
// files and in-environment browser caches make a copy ineligible for removal.
export function snapshot(directory: string): Revision {
  const hash = createHash('sha256');
  function visit(path: string): void {
    const stat = lstatSync(path, { bigint: true });
    hash.update(
      JSON.stringify([
        path,
        String(stat.ino),
        String(stat.mode),
        ...(stat.isDirectory() ? [] : [String(stat.size), String(stat.mtimeNs)]),
      ]),
    );
    if (!stat.isDirectory()) return;
    for (const name of readdirSync(path).sort()) {
      const child = join(path, name);
      if (path === directory && /^\.browser-[0-9a-f]{64}(-full)?$/.test(name)) {
        const stamp = lstatSync(child);
        if (stamp.isFile() && stamp.size === 0) continue;
      }
      visit(child);
    }
  }
  visit(directory);
  return { name: basename(directory), snapshot: hash.digest('hex') };
}

// Track both the launcher and its Python child so a killed launcher cannot
// leave a live server unprotected. A dead process's lease expires on cleanup.
export function lease(directory: string, pid: number): () => void {
  const path = join(dirname(directory), `.use-${basename(directory)}-${pid}-${randomUUID()}`);
  writeFileSync(path, '', { mode: 0o600, flag: 'wx' });
  return () => rmSync(path, { force: true });
}

function inUse(root: string, name: string): boolean {
  const prefix = '.use-' + name + '-';
  for (const file of readdirSync(root)) {
    if (!file.startsWith(prefix)) continue;
    const owner = /^(\d+)-[0-9a-f-]{36}$/.exec(file.slice(prefix.length));
    if (!owner || running(Number(owner[1]))) return true;
    const path = join(root, file);
    const stamp = lstatSync(path);
    if (stamp.isFile() && stamp.size === 0) rmSync(path, { force: true });
  }
  return false;
}

function save(root: string, history: Revision[]): void {
  const temp = join(root, '.history-' + randomUUID());
  writeFileSync(temp, JSON.stringify(history), { flag: 'wx', mode: 0o600 });
  renameSync(temp, join(root, 'history.json'));
}

export function activate(root: string, current: Revision, history: Revision[]): void {
  const ordered = [current, ...history.filter((item) => item.name !== current.name)];
  // Commit the new working version before considering any cleanup. Always
  // keep the immediately previous version for rollback.
  if (history[0]?.name !== current.name) save(root, ordered);
  if (ordered.length <= 2) return;
  const keep = ordered.slice(0, 2);
  for (const item of ordered.slice(2)) {
    const directory = join(root, item.name);
    try {
      if (inUse(root, item.name)) {
        keep.push(item);
      } else if (ready(directory) && snapshot(directory).snapshot === item.snapshot) {
        rmSync(directory, { recursive: true });
      }
    } catch {
      // A busy, missing or externally modified cache must never block startup.
      keep.push(item);
    }
  }
  if (keep.length !== ordered.length) save(root, keep);
}
