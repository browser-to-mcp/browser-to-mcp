import { parseArgs } from 'node:util';
import { ensureRuntime } from '../runtime/install.js';
import { copyTemplates, selectTemplates } from './templates.js';

export async function init(args: string[]): Promise<void> {
  const { values } = parseArgs({
    args,
    options: {
      directory: { type: 'string', default: 'starters' },
      template: { type: 'string', multiple: true },
      help: { type: 'boolean', short: 'h' },
    },
  });

  if (values.help) {
    console.log(`Usage: browser-to-mcp init [--template NAME] [--directory PATH]

Install or repair the runtime and copy all starters to ./starters.
Repeat --template to select several. Existing files are kept.
Use browser-to-mcp templates to list available names.`);
    return;
  }

  if (!values.directory.trim()) {
    throw new Error('Choose a directory for the starters.');
  }

  const names = selectTemplates(values.template);
  await ensureRuntime('repair');
  copyTemplates(values.directory, names);
  console.log('Review each YAML before replay. No templates were published.');
  console.log('Next, run browser-to-mcp templates enable --help or browser-to-mcp ui.');
}
