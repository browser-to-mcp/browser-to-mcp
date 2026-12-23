import { join } from 'node:path';
import { parseArgs } from 'node:util';
import { readManifest, templateDirectory } from '../config/paths.js';
import { ensureRuntime } from '../runtime/install.js';
import { runEngine } from '../runtime/process.js';
import { selectTemplates } from './templates.js';

const usage = `Usage: browser-to-mcp templates enable NAME [--dry-run | --approve] [--library-directory PATH]

Review a bundled catalog, run its independent checks and publish locally.
Supported catalogs: books, clothing, laptops.
  --dry-run    Show the exact files, domains and checks without browsing.
  --approve    Approve the reviewed package files if the checks pass.
In a terminal, omit both options to review and confirm interactively.`;

export async function enableTemplate(args: string[]): Promise<void> {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: {
      'dry-run': { type: 'boolean' },
      'library-directory': { type: 'string', default: '.browser-to-mcp-library' },
      approve: { type: 'boolean' },
      help: { type: 'boolean', short: 'h' },
    },
  });
  if (values.help) {
    return console.log(usage);
  }

  const [name] = positionals;
  const preview = values['dry-run'];
  if (!name || positionals.length !== 1 || (preview && values.approve)) {
    throw new Error(usage);
  }

  selectTemplates([name]);
  const pins = readManifest().catalogs[name];
  if (!pins) {
    throw new Error(`${name} has no bundled test plan. Use dry-run or replay on its YAML.`);
  }

  // Only package assets are eligible. Editable copies in ./starters are never read here.
  const command = [
    'library',
    '--directory',
    values['library-directory'],
    'enable',
    join(templateDirectory, name + '.yaml'),
    join(templateDirectory, name + '.json'),
    '--candidate-sha256',
    pins.workflow,
    '--suite-sha256',
    pins.plan,
  ];
  if (preview) {
    command.push('--dry-run');
  }
  if (values.approve) {
    command.push('--approve');
  }

  const interactive = Boolean(process.stdin.isTTY);
  const mode = preview || (!interactive && !values.approve) ? 'engine' : 'browser';
  runEngine(await ensureRuntime(mode), command);
}
