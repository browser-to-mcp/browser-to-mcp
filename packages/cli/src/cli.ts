import { enableTemplate } from './commands/enable.js';
import { init } from './commands/init.js';
import { listTemplates } from './commands/templates.js';
import { readManifest } from './config/paths.js';
import { ensureRuntime, type SetupMode } from './runtime/install.js';
import { runEngine } from './runtime/process.js';

const browserCommands = new Set(['ui', 'replay', 'server', 'author', 'evaluate']);

function connectsLibrary(args: string[]): boolean {
  const jobsOnly =
    args.includes('--only=jobs') ||
    args.some((arg, index) => arg === '--only' && args[index + 1] === 'jobs');
  return args.includes('codex') && !jobsOnly && !args.includes('--dry-run');
}

export function setupMode(command: string, args: string[]): SetupMode {
  if (args.includes('--help') || args.includes('-h')) {
    return 'engine';
  }

  switch (command) {
    case 'record':
      return 'full-browser';
    case 'discover':
      return args.includes('--browser-channel=chromium') ||
        args.some((arg, index) => arg === '--browser-channel' && args[index + 1] === 'chromium')
        ? 'full-browser'
        : 'browser';
    case 'connect':
      return connectsLibrary(args) ? 'browser' : 'engine';
    case 'library':
      return args.includes('server') || (args.includes('enable') && !args.includes('--dry-run'))
        ? 'browser'
        : 'engine';
    case 'jobs':
      return args.includes('worker') ? 'browser' : 'engine';
    default:
      return browserCommands.has(command) ? 'browser' : 'engine';
  }
}

function showHelp(): void {
  console.log(`Browser to MCP ${readManifest().version}

Usage: browser-to-mcp <command> [options]

  init                Prepare the runtime and copy workflows to ./starters
  templates           List the bundled read-only workflows
  templates enable    Test and activate a reviewed catalog in the local library
  doctor              Check sandboxed Chromium without visiting a website
  connect codex       Connect this project's build jobs and published tools
  ui                  Start the private local dashboard

Workflows: validate, dry-run, replay, server, discover, record, author
Management: jobs, evaluate, check-evaluation, library

Run browser-to-mcp <command> --help for details.
First use downloads dependencies. Only automate permitted public pages.`);
}

export async function run(argv: string[]): Promise<void> {
  const [command, ...args] = argv;
  switch (command) {
    case undefined:
    case '--help':
    case '-h':
      return showHelp();
    case '--version':
    case '-v':
      return console.log(readManifest().version);
    case 'templates':
      if (args[0] === 'enable') {
        return enableTemplate(args.slice(1));
      }
      if (args.some((arg) => !['--help', '-h'].includes(arg))) {
        throw new Error('Usage: browser-to-mcp templates [enable NAME]');
      }
      return listTemplates();
    case 'init':
      return init(args);
    default: {
      const executable = await ensureRuntime(setupMode(command, args));
      return runEngine(executable, argv);
    }
  }
}
