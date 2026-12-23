import { constants, copyFileSync, lstatSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { templateDirectory } from '../config/paths.js';

// Only explicitly reviewed examples may enter the distribution.
export const templates = [
  {
    name: 'hn_search',
    description: 'Search Hacker News by query',
    source: 'workflows/hn_search.yaml',
  },
  {
    name: 'wikipedia_search',
    description: 'Look up a Wikipedia article or search results',
    source: 'workflows/wikipedia_search.yaml',
  },
  {
    name: 'books',
    description: 'Collect travel books from Books to Scrape',
    source: 'examples/catalog/books.yaml',
  },
  {
    name: 'laptops',
    description: 'Collect laptop prices and product links',
    source: 'examples/catalog/laptops.yaml',
  },
  {
    name: 'clothing',
    description: 'Collect up to 100 products across pages on Listly',
    source: 'examples/catalog/clothing.yaml',
  },
] as const;

export function listTemplates(): void {
  for (const { name, description } of templates) {
    console.log(`${name.padEnd(20)}${description}`);
  }
  console.log('Run browser-to-mcp templates enable clothing --dry-run to preview activation.');
}

export function selectTemplates(names?: string[]): string[] {
  if (!names) {
    return templates.map(({ name }) => name);
  }

  const selected = new Set(names);
  for (const name of selected) {
    if (!templates.some((template) => template.name === name)) {
      throw new Error(`Unknown template "${name}". Run browser-to-mcp templates.`);
    }
  }
  return [...selected];
}

export function copyTemplates(directory: string, names: string[]): void {
  mkdirSync(directory, { recursive: true });
  if (!lstatSync(directory).isDirectory()) {
    throw new Error('Choose a real directory for starters.');
  }

  for (const name of names) {
    const file = name + '.yaml';
    const destination = join(directory, file);
    try {
      copyFileSync(join(templateDirectory, file), destination, constants.COPYFILE_EXCL);
      console.log(`Created ${destination}`);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') {
        throw error;
      }
      console.log(`Kept existing ${destination}`);
    }
  }
}
