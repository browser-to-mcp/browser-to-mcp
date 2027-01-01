// Tool names, workflow data and extracted text must stay inert, including URLs.
export function add(parent, tag, text = '', className = '') {
  const el = document.createElement(tag);
  el.className = className;
  el.textContent = text;
  parent.append(el);
  return el;
}

const icons = {
  grid: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  layers: 'M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5',
  check: 'M9 4H5v17h14V4h-4 M9 2h6v5H9z M8.5 14l2.5 2.5 5-5',
  clock: 'M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9 M12 7v5l3.4 2',
  code: 'M7 7l-5 5 5 5 M17 7l5 5-5 5 M14 4l-4 16',
  plus: 'M12 4v16 M4 12h16',
  play: 'M6 4l13 8-13 8z',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6',
  box: 'M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10 M8 4l9 5'
};

export function icon(parent, name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  const path = document.createElementNS(ns, 'path');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'icon');
  path.setAttribute('d', icons[name]);
  svg.append(path);
  parent.prepend(svg);
}

export function disclosure(parent, title, value) {
  const details = add(parent, 'details');
  add(details, 'summary', title);
  add(details, 'pre', JSON.stringify(value, null, 2));
  return details;
}

// Keep the JSON editor as the source of truth. Editing one field must never
// reset an optional value, add omitted defaults or discard unknown JSON keys.
export function inputFields(parent, editor, inputs, categories = [], endpointLabels = []) {
  parent.replaceChildren();
  const controls = new Map();
  const defaults = Object.create(null);
  for (const [name, spec] of Object.entries(inputs)) {
    const label = add(parent, 'label', name);
    add(label, 'small', spec.type + (spec.required ? ' · required' : ' · optional'));
    const boolean = spec.type === 'boolean';
    const array = spec.type === 'array';
    // Both reviewed listing modes bind exactly one public string input.
    const choices = spec.page_choices || endpointLabels;
    const control = add(label, boolean || array || choices.length ? 'select' : 'input');
    control.setAttribute('aria-label', name);
    control.required = spec.required;
    if (array) {
      control.multiple = true;
      control.size = Math.min(categories.length, 6);
      for (const name of categories) control.add(new Option(name, name));
    } else if (choices.length) {
      control.add(new Option('Choose a reviewed value', ''));
      for (const choice of choices) control.add(new Option(choice, choice));
    } else if (boolean) {
      if (!spec.required) control.add(new Option('Use default', ''));
      for (const value of ['true', 'false']) control.add(new Option(value, value));
    } else {
      control.type = spec.type === 'string' ? 'text' : 'number';
      if (spec.type === 'number') control.step = 'any';
      control.placeholder = spec.required ? 'Enter a value' : 'Use default';
      if (spec.min_length) control.minLength = spec.min_length;
    }
    if (spec.description) add(label, 'span', spec.description, 'hint');
    if (spec.required) defaults[name] = array ? [] : spec.type === 'string' ? '' : boolean ? false : 0;
    controls.set(name, control);
    control.addEventListener('input', () => {
      const values = JSON.parse(editor.value);
      if (control.value === '' && (!spec.required || control.type === 'number')) {
        delete values[name];
      } else {
        values[name] = array ? Array.from(control.selectedOptions, option => option.value) :
          boolean ? control.value === 'true' :
          spec.type === 'string' ? control.value : control.valueAsNumber;
      }
      editor.value = JSON.stringify(values, null, 2);
    });
  }
  if (!controls.size) add(parent, 'p', 'This tool takes no inputs.');
  editor.value = JSON.stringify(defaults, null, 2);
  editor.oninput = () => {
    let values;
    try {
      values = JSON.parse(editor.value);
    } catch {
      // Leave partial edits alone until the JSON is complete.
    }
    const valid = values && typeof values === 'object' && !Array.isArray(values);
    editor.setCustomValidity(valid ? '' : 'Enter a JSON object with the input values.');
    for (const [key, control] of controls) {
      control.disabled = !valid;
      const value = valid && Object.hasOwn(values, key) ? values[key] : '';
      if (control.multiple) {
        for (const option of control.options) {
          option.selected = Array.isArray(value) && value.includes(option.value);
        }
      } else if (control.tagName === 'SELECT' && inputs[key].type === 'string') {
        control.value = typeof value === 'string' ? value : '';
      } else {
        control.value = value;
      }
    }
  };
  editor.oninput();
}

export function operationInfo(op, tools) {
  const result = op.result;
  const publication = result?.publication;
  const tool = tools.find(t => t.id === publication?.tool_id);
  const label = {evaluate: 'Evaluation', preview: 'Draft preview', run: 'Tool run'}[op.kind];
  const name = tool?.display_name || result?.review?.tool?.display_name || label;
  const reports = Object.values(result?.verification || {});
  const partial = reports.length ? reports.some(r => r.request_satisfied === false) :
    Object.values(result?.outputs || {}).some(value => isPaging(value) && !value.complete);
  let state = op.state;
  if (result?.status === 'failed' || result?.report?.eligible === false) state = 'failed';
  else if (partial) state = 'partial';
  const meta = [];
  if (publication) meta.push('v' + publication.version);
  if (result?.review) meta.push('Evaluation');
  if (Number.isFinite(result?.duration_seconds)) meta.push(result.duration_seconds.toFixed(2) + ' s');
  return {name, state, meta: meta.join(' · ')};
}

const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const readable = key => key.replaceAll('_', ' ');
const columnName = key => key === 'price_text' ? 'Price' : readable(key).replace(/\burl\b/g, 'URL');
const isPaging = value => record(value) && Number.isInteger(value.pages_read) &&
  typeof value.complete === 'boolean' && typeof value.stop_reason === 'string';

function records(parent, rows) {
  if (!rows.length) {
    add(parent, 'p', 'No matching records.');
    return;
  }
  const columns = [...new Set(rows.flatMap(row => Object.keys(row)))];
  const scroll = add(parent, 'div', '', 'table-scroll');
  const table = add(scroll, 'table');
  const header = table.createTHead().insertRow();
  for (const key of columns) add(header, 'th', columnName(key)).scope = 'col';
  const body = table.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const key of columns) {
      const value = Object.hasOwn(row, key) ? row[key] : null;
      const cell = tr.insertCell();
      cell.dataset.label = columnName(key);
      cell.textContent = value ?? '—';
    }
  }
}

export function renderFrames(parent, frames) {
  if (!frames?.length) return;
  const blocked = frames.some(frame => frame.action === 'blocked');
  const panel = add(parent, 'details');
  const prefix = frames.some(frame => frame.coverage === 'prefix');
  const read = frames.some(frame => frame.action === 'read');
  panel.open = blocked;
  let summary = 'Embedded content skipped · Main page only';
  if (read) summary = 'Reviewed embedded content read';
  if (blocked) summary = 'Embedded content · Coverage unverified';
  if (prefix) summary = 'Embedded content blocked · Earlier rows only';
  add(panel, 'summary', summary);
  for (const frame of frames) {
    const line = [frame.stage, frame.relationship, frame.host, frame.action];
    if (frame.trigger) line.push(readable(frame.trigger));
    add(panel, 'p', line.filter(Boolean).join(' · '));
  }
  if (prefix) add(panel, 'p', 'Only rows above the blocked frame could be verified.');
  else if (blocked) add(panel, 'p', 'Check the reviewed frame or use a page with the full listing.');
}

export function renderVerification(parent, reports) {
  for (const [key, report] of Object.entries(reports || {})) {
    const preview = report.stage === 'preview';
    const feedOrder = report.evidence === 'feed_order';
    const count = report.requested_count;
    const scope = count == null ? String(report.returned) : report.returned + ' of ' + count;
    const details = [readable(key)];
    const failedPreview = preview && report.evidence === 'unknown';
    if (failedPreview)
      details.push('Preview only', 'Coverage unverified', readable(report.stop_reason));
    else if (preview) details.push('Preview only', scope + ' checked');
    else if (feedOrder) details.push(scope + ' returned', 'Feed order only', 'Partial coverage');
    else if (report.request_satisfied == null) details.push('Coverage unverified');
    else details.push(scope + ' returned', report.request_satisfied ?
      'Requested scope verified' : 'Requested scope not reached');
    if (report.inspected != null) details.push(report.inspected + ' inspected');
    if (report.unique_records != null) {
      const unit = report.scope === 'feed' ?
        (report.unique_records === 1 ? ' distinct title' : ' distinct titles') : ' unique';
      details.push(report.unique_records + unit);
    }
    if (report.valid_matches != null && report.valid_matches !== report.inspected)
      details.push(report.valid_matches + ' matching');
    if (report.conflicts) details.push('Conflicting records');
    if (report.source_exhausted === true) details.push('Source exhausted');
    if (!preview && !feedOrder) details.push(readable(report.stop_reason));
    details.push(readable(report.method), report.duration_seconds.toFixed(2) + ' s');
    const verified = preview ? !failedPreview : report.request_satisfied;
    add(parent, 'p', details.join(' · '), verified ? 'summary' : 'warning');
    renderFrames(parent, report.frames);
  }
}

export function renderRecovery(parent, recovery) {
  if (!recovery) return;
  const steps = recovery.strategies.map(readable).join(' → ');
  const left = recovery.remaining;
  const budget = [Math.floor(left.wall_seconds) + ' s'];
  if (left.browser_actions != null) budget.push(left.browser_actions + ' browser actions');
  add(parent, 'p', [readable(recovery.original_failure), steps, readable(recovery.outcome),
    budget.join(', ') + ' left'].join(' · '), 'summary');
}

export function renderResult(parent, op) {
  const result = op.result;
  if (op.error) add(parent, 'p', op.error, 'warning');
  if (!result) return;
  if (result.status === 'failed') {
    add(parent, 'p', [result.category, result.path, result.message].filter(Boolean).join(' · '),
      'warning');
  }
  for (const attempt of result.attempts || []) {
    const method = attempt.method === 'http' ? 'HTTP' : 'Playwright';
    const outcome = attempt.method === result.final_method ? 'Result returned' :
      [readable(attempt.outcome), attempt.path].filter(Boolean).join(' · ');
    add(parent, 'p', [method, outcome, attempt.duration_seconds.toFixed(2) + ' s'].join(' · '),
      'summary');
  }
  renderRecovery(parent, result.recovery);
  renderVerification(parent, result.verification);
  if (result.report) {
    if (result.report.verification_scope === 'feed_order')
      add(parent, 'p', 'Checks cover titles in feed order only. Coverage is partial.', 'warning');
    add(parent, 'p', result.report.eligible ? 'Evaluation passed. Review before publishing.' :
      'Evaluation did not pass. Check the results before trying again.');
  }
  if (result.trace_error) add(parent, 'p', 'Trace unavailable. See technical details.', 'warning');
  const outputs = Object.entries(result.outputs || {});
  const fields = [];
  for (const [key, value] of outputs) {
    if (isPaging(value)) {
      const pages = value.pages_read + (value.pages_read === 1 ? ' page' : ' pages');
      const reason = value.stop_reason === 'end' ? 'End of results' : readable(value.stop_reason);
      const partial = !value.complete && !result.verification;
      add(parent, 'p', pages + ' read · ' + (partial ? 'Partial results · ' : '') + reason,
        partial ? 'warning' : 'summary');
    } else if (Array.isArray(value) && value.every(record)) {
      add(parent, 'h4', readable(key) + ' (' + value.length + ')');
      records(parent, value);
    } else if (record(value)) {
      add(parent, 'h4', readable(key));
      records(parent, [value]);
    } else {
      fields.push([key, value]);
    }
  }
  if (fields.length) records(parent, [Object.fromEntries(fields)]);
}
