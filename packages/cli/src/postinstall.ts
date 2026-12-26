import { spawnSync } from 'node:child_process';
import { lstatSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, isAbsolute, join } from 'node:path';
import { ensureRuntime } from './runtime/install.js';
import { launcherEnvironment } from './runtime/process.js';

const restart = 'Fully quit and reopen Codex to use the updated Browser to MCP servers.';
const fallback =
  'Could not confirm the Codex upgrade. Run browser-to-mcp connect codex --check in the original project folder.';

function notice(message: string): void {
  if (process.env.npm_config_loglevel === 'silent') return;
  const line = 'Browser to MCP — ' + message;
  // npm normally captures successful lifecycle output. Only send fixed, public text.
  if (!process.stderr.isTTY && !process.env.CI) {
    try {
      writeFileSync('/dev/tty', '\n' + line + '\n', { flag: 'r+' });
      return;
    } catch {
      // Headless installs have no controlling terminal.
    }
  }
  console.error(line);
}

function hasConnection(): boolean {
  const prefix = process.env.npm_config_global_prefix || process.env.npm_config_prefix;
  if (!prefix || !isAbsolute(prefix)) return false;
  const root = join(realpathSync(prefix), 'lib/node_modules/browser-to-mcp');
  if (dirname(import.meta.dirname) !== root || lstatSync(root).isSymbolicLink()) return false;
  const home = process.env.CODEX_HOME || join(homedir(), '.codex');
  if (!isAbsolute(home)) return false;
  const config = join(home, 'config.toml');
  const stat = lstatSync(config, { throwIfNoEntry: false });
  if (!stat) return false;
  if (!stat.isFile() || stat.uid !== process.getuid?.() || stat.mode & 0o022) {
    throw new Error('Untrusted profile');
  }
  // Only the engine parses TOML and decides whether a registration is eligible.
  return /^\s*\[mcp_servers\.["']?browser-to-mcp(?:-jobs)?["']?\]/m.test(
    readFileSync(config, 'utf8'),
  );
}

async function upgrade(): Promise<void> {
  if (!hasConnection()) return;
  const executable = await ensureRuntime('engine');
  const env = launcherEnvironment();
  // npm injects package-local binary directories for lifecycle scripts.
  // Resolve Codex from the user's PATH without those temporary entries.
  env.PATH = (env.PATH ?? '')
    .split(':')
    .filter((path) => isAbsolute(path) && !path.endsWith('/node_modules/.bin'))
    .join(':');
  const result = spawnSync(
    join(dirname(executable), 'python'),
    ['-IB', '-m', 'browser_to_mcp.codex_upgrade'],
    { env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
  );
  if (result.status !== 0) return notice(fallback);
  const status = result.stdout.trim();
  if (status === 'migrated') notice('Updated legacy Codex connections. ' + restart);
  if (status === 'current') notice(restart);
}

try {
  await upgrade();
} catch {
  // A failed migration must not cause npm to uninstall the new launcher.
  notice(fallback);
}
