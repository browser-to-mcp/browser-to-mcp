// Only the public workflow contract and an offline suggestion enter this editor.
// A preview, previous run or saved trace must never supply the expected values.
import {add} from './views.js';

function field(parent, label, options, lines) {
  const row = add(parent, 'label', label);
  const control = add(row, options ? 'select' : lines ? 'textarea' : 'input');
  if (options) {
    control.setAttribute('aria-label', label);
    control.add(new Option('Choose…', ''));
    for (const [value, text] of Object.entries(options)) control.add(new Option(text, value));
  }
  if (lines) control.rows = lines;
  return control;
}

function typedValue(text, spec) {
  if (!text.trim()) throw Error('Fill in each value.');
  if (spec.nullable && text === 'null') return null;
  if (spec.type === 'string') return text;
  if (spec.type === 'array') return text.split('\n');
  if (spec.type === 'boolean') {
    if (text === 'true' || text === 'false') return text === 'true';
    throw Error('Use true or false.');
  }
  const number = Number(text);
  if (!Number.isFinite(number) || (spec.type === 'integer' && !Number.isSafeInteger(number)))
    throw Error('Enter a valid ' + spec.type + '.');
  return number;
}

// A row copied from a spreadsheet has tabs between cells. Never trim values,
// guess types from their contents or discard malformed rows.
export function expectedRows(text, spec) {
  const columns = Object.entries(spec.items.properties);
  const rows = text.replace(/\r\n?/g, '\n').replace(/\n$/, '').split('\n');
  if (rows.length > spec.max_items) throw Error('The limit is ' + spec.max_items + ' rows.');
  return rows.map((row, i) => {
    const cells = row.split('\t');
    if (cells.length !== columns.length)
      throw Error('Row ' + (i + 1) + ' needs ' + columns.length + ' cells separated by tabs.');
    return Object.fromEntries(columns.map(([key, def], j) => [key, typedValue(cells[j], def)]));
  });
}

function scalar(parent, name, spec, initial) {
  const options = spec.type === 'boolean' ?
    {true: 'True', false: 'False', ...(spec.nullable ? {null: 'Missing'} : {})} : null;
  const input = field(parent, name, options, spec.type === 'array' ? 3 : 0);
  input.value = Array.isArray(initial) ? initial.join('\n') : initial ?? '';
  if (!options) input.placeholder = spec.type === 'array' ? 'One item per line' :
    spec.type + (spec.nullable ? ' or null' : '');
  if (spec.required === false) {
    if (options) input.options[0].text = 'Use default';
    else input.placeholder += ' · leave blank for default';
  }
  return () => spec.required === false && input.value === '' ? undefined :
    typedValue(input.value, spec);
}

function group(parent, fields, make) {
  const readers = Object.entries(fields).map(([key, spec]) => [key, make(parent, key, spec)]);
  return () => Object.fromEntries(readers.map(([key, read]) => [key, read()]));
}

function output(parent, name, spec) {
  if (spec.type === 'object')
    return group(parent, spec.properties, (el, key, def) => scalar(el, name + '.' + key, def));
  if (spec.type !== 'array') return scalar(parent, name, spec);
  const rows = field(parent, name + ' rows', null, 4);
  const columns = Object.entries(spec.items.properties);
  rows.placeholder = columns.map(([key]) => key).join('\t');
  add(parent, 'p', 'Paste spreadsheet rows without headers, one line per row. Column order is ' +
    columns.map(([key, def]) => key + (def.nullable ? ' (or null)' : '')).join(' · ') + '.', 'hint');
  const empty = spec.allow_empty && field(parent, 'Expect an empty list for ' + name);
  if (empty) empty.type = 'checkbox';
  return () => {
    rows.disabled = !!empty?.checked;
    return rows.disabled ? [] : expectedRows(rows.value, spec);
  };
}

function caseEditor(parent, item, workflow, index) {
  const panel = add(parent, 'details', '', 'plan-case');
  panel.open = !index;
  const title = add(panel, 'summary', (index + 1) + '. ' + item.id.replaceAll('_', ' '));
  const progress = add(title, 'span', '', 'badge');
  add(panel, 'p', item.goal);
  const invalid = item.covers.includes('invalid_input');
  // The generator supplies one deliberately wrong type. Lock just that value.
  // Other slots may still need valid answers from the reviewer.
  const inputs = group(panel, workflow.inputs, (el, key, spec) => {
    const value = item.inputs[key];
    if (invalid && value !== null && typeof value === 'object') {
      add(el, 'pre', key + ' (intentionally invalid) = ' + JSON.stringify(value));
      return () => value;
    }
    return scalar(el, 'Input · ' + key, spec, value);
  });

  const sample = add(panel, 'div');
  const fixture = field(sample, 'Offline HTML for this check (optional)', null, 3);
  const feed = workflow.permissions.feed_only && field(sample, 'Offline feed (JSON)', null, 3);
  const canSimulate = item.covers.some(tag => ['zero_results', 'changed_page'].includes(tag)) &&
    !workflow.steps.some(step => step.record?.details) && !workflow.permissions.frame_reads?.length;
  const kind = field(panel, 'Expected outcome', {
    ...(!invalid && {outputs: 'Return these values'}),
    ...(!item.covers.includes('demonstration') && {error: 'Stop with this error'})
  });
  const values = add(panel, 'div');
  const outputs = group(values, workflow.outputs, output);
  const refusal = add(panel, 'div', '', 'grid');
  const category = field(refusal, 'Error type', {
    input: 'Invalid input', permission: 'Access denied', assertion: 'Result check', runtime: 'Runtime'
  });
  const path = field(refusal, 'Error path');
  path.placeholder = invalid ? 'inputs' : 'outputs.result.title';
  const note = add(panel, 'p', '', 'hint');

  return mode => {
    sample.hidden = mode !== 'mixed' || !canSimulate;
    refusal.hidden = kind.value !== 'error';
    values.hidden = kind.value !== 'outputs';
    const answer = {...item, expected: null};
    try {
      answer.inputs = inputs();
      if (!sample.hidden && (fixture.value || feed?.value)) {
        if (!fixture.value.trim()) throw Error('Add the page HTML for this offline test.');
        answer.fixture_html = fixture.value;
        if (feed) {
          try { answer.fixture_feed = JSON.parse(feed.value); }
          catch { throw Error('Enter the matching offline feed as JSON.'); }
        }
      }
      if (kind.value === 'outputs') {
        answer.expected = {outcome: 'outputs', outputs: outputs()};
      } else if (kind.value === 'error') {
        if (!category.value || !path.value.trim()) throw Error('Choose an error and enter its exact path.');
        answer.expected = {outcome: 'error', category: category.value, path: path.value.trim()};
      }
      note.textContent = '';
    } catch (error) {
      note.textContent = error.message;
    }
    progress.textContent = answer.expected ? 'Filled in' : 'Needs an answer';
    progress.className = answer.expected ? 'badge completed' : 'badge';
    return answer;
  };
}

export function guideAnswers(parent, suggestion, workflow, update) {
  parent.replaceChildren();
  const request = field(parent, 'Original request');
  const source = field(parent, 'Where did you verify the answers?');
  const multipleDocuments = workflow.steps.some(step => step.record?.details) ||
    workflow.permissions.frame_reads?.length;
  const mode = field(parent, 'Test environment', {
    controlled: 'A test site I control', live: 'An approved live site',
    ...(!multipleDocuments && {mixed: 'An approved site and offline samples'})
  });
  if (multipleDocuments) add(parent, 'p',
    'This tool opens detail or embedded pages. A single HTML sample cannot test those pages. ' +
    'Use a controlled or permitted live test with independent answers for every document.', 'hint');
  add(parent, 'p', 'Checks without offline samples can visit the reviewed website. Use public values only.');
  const cases = suggestion.cases.map((item, i) => caseEditor(parent, item, workflow, i));
  function refresh() {
    update({
      ...suggestion,
      requirements_source: request.value.trim(),
      expectations_source: source.value.trim(),
      mode: mode.value || null,
      cases: cases.map(read => read(mode.value))
    });
  }
  parent.oninput = refresh;
  refresh();
}
