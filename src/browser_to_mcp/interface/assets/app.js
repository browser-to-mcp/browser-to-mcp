import {add, icon, disclosure, inputFields, operationInfo, renderResult, renderFrames, renderRecovery, renderVerification} from './views.js';

for (const el of document.querySelectorAll('[data-icon]')) icon(el, el.dataset.icon);
const $ = selector => document.querySelector(selector);
let token = location.hash.slice(1) || sessionStorage.getItem('local-token') || '';
if (token) sessionStorage.setItem('local-token', token);
history.replaceState(null, '', location.pathname);
const importTargets = new Map();
let snapshot, review, runSelection, lastState = '',
  polling = false;
let runFormRequest = 0;
const message = (text, error = false) => {
  $('#message').textContent = text;
  $('#message').classList.toggle('error', error);
};
async function api(operation, args = {}) {
  const response = await fetch('/api', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: 'Bearer ' + token
    },
    body: JSON.stringify({
      operation,
      arguments: args
    })
  });
  const value = await response.json();
  if (!response.ok) throw Error(value.error || 'Operation refused.');
  return value;
}
const show = name => {
  if (name !== 'execute') runFormRequest++;
  window.scrollTo(0, 0);
  for (const section of document.querySelectorAll('main > section')) section.hidden = section
    .id !== name;
  for (const button of document.querySelectorAll('[data-view]')) {
    if (button.dataset.view === (name === 'execute' ? 'tools' : name)) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
};

function button(text, action, parent) {
  const el = document.createElement('button');
  el.type = 'button';
  el.textContent = text;
  el.addEventListener('click', () => safely(action));
  parent.append(el);
  return el;
}

function pre(value, parent) {
  const el = document.createElement('pre');
  el.textContent = JSON.stringify(value, null, 2);
  parent.append(el);
}

function card(title, parent) {
  const el = document.createElement('article');
  const heading = document.createElement('h3');
  heading.textContent = title;
  el.append(heading);
  parent.append(el);
  return el;
}
function showBlockedResources(el, job) {
  if (job.error) add(el, 'p', job.error.message, 'error');
  if (job.read_profile) {
    add(el, 'p', 'Reviewed listing · ' + job.read_profile.key.split('@')[0]);
    for (const resource of job.read_profile.resources) add(el, 'div', resource);
  }
  if (!job.blocked_resources?.length) return;
  const panel = document.createElement('details');
  panel.open = job.state === 'failed';
  add(panel, 'summary', 'Blocked resources (' + job.blocked_resources.length + ')');
  el.append(panel);
  const retry = !job.read_profile && !job.retrieval?.static_only &&
    ['task_missing_data', 'listing_not_ready', 'preview_failed'].includes(job.error?.code);
  add(panel, 'p', 'Stylesheets affect appearance. Scripts and data requests may load listings. A blocked request alone cannot prove it was needed.');
  for (const resource of job.blocked_resources) {
    const {host, resource_type: type, method} = resource;
    const fingerprint = resource.script_url_sha256?.slice(0, 12);
    const line = add(panel, 'div', method + ' · ' + type + ' · ' + host + ' ');
    if (fingerprint) add(line, 'code', fingerprint + ' ');
    if (method !== 'GET') {
      add(line, 'strong', 'Unavailable under the read-only policy');
    } else if (retry) {
      button('Review ' + type + ' from ' + host, async () => {
        const args = {job_id: job.id, revision: job.revision, resource};
        const info = await api('review-resource', args);
        const existing = info.resource_hosts.map(r => r.resource_type + ' from ' + r.host);
        const prompt = [
          'Retry ' + info.host + ' with the connected assistant?',
          'Allow ' + type + ' GET requests from ' + host + ' for this new build and its draft.',
          fingerprint ? 'Only the observed script URL (' + fingerprint + ') can run on the page.' : '',
          'Page hosts stay unchanged at ' + info.allowed_domains.join(', ') + '.',
          existing.length ? 'Existing resource approvals include ' + existing.join(', ') + '.' : '',
          'Cancel keeps this request blocked.'
        ].filter(Boolean).join('\n');
        if (!window.confirm(prompt)) return;
        const next = await api('retry-resource', {...args, approve: true, request_key: crypto.randomUUID()});
        message('Started a new build ' + next.id);
        await poll();
      }, line);
    }
  }
}

async function safely(action) {
  try {
    await action();
  } catch (error) {
    message(error.message, true);
  }
}
async function loadReview(tool, version) {
  const next = await api('review', {
    tool_id: tool,
    version
  });
  if (review?.tool.id !== tool || review?.version.version !== version) {
    $('#suite').value = '';
    $('#plan-help').hidden = true;
  }
  review = next;
  $('#review-tool').value = tool;
  $('#review-version').value = version;
  $('#review-approved').checked = false;
  $('#plan-approved').checked = false;
  $('#review-data').replaceChildren();
  if (review.workflow?.permissions?.static_only) {
    add($('#review-data'), 'p', 'HTML only. This tool reads one page with site scripts and external resources turned off.');
  }
  if (review.read_profile) {
    add($('#review-data'), 'h3', 'Reviewed public listing requests');
    if (review.feed_notice) add($('#review-data'), 'p', review.feed_notice);
    if (review.evaluation_scope) add($('#review-data'), 'p', review.evaluation_scope);
    for (const resource of review.read_profile.resources) add($('#review-data'), 'p', resource);
  }
  if (review.workflow?.http) {
    add($('#review-data'), 'h3', review.workflow.http.listing_only ?
      'One public HTTPS listing request, no browser' : 'Public GET before browser replay');
    pre(review.workflow.http, $('#review-data'));
  }
  if (review.repair && review.version.state === 'draft') {
    add($('#review-data'), 'p', 'This repair keeps the published tool active. Use library repair test to check the original answers and the changed layout.');
  }
  pre(review, $('#review-data'));
  $('#evaluate-version').disabled = !!review.repair || review.version.state !== 'draft';
  $('#suggest-tests').disabled = !!review.repair || review.version.state !== 'draft' || !!$('#suite').value.trim();
  $('#publish-form button').disabled = !['tested', 'published'].includes(review.version.state);
  if (review.approval && review.tool.live !== version) button('Restore this approved version',
    async () => {
      await api('rollback', {
        tool_id: tool,
        version,
        revision: review.tool.revision,
        candidate_sha256: review.version.sha
      });
      message('Approved version restored. Restart external servers to adopt it.');
      show('tools');
    }, $('#review-data'));
  show('review');
}
async function openTool(tool) {
  const request = ++runFormRequest;
  const r = await api('review', {tool_id: tool.id, version: tool.live});
  if (request !== runFormRequest) return;
  runSelection = {
    tool_id: r.tool.id,
    version: r.version.version,
    candidate_sha256: r.version.sha
  };
  $('#run-title').textContent = tool.display_name;
  $('#run-description').textContent = r.workflow.description;
  $('#run-version').textContent = tool.name + ' · v' + r.version.version +
    (r.workflow.http?.listing_only ? ' · HTTPS listing only' :
      r.workflow.http ? ' · HTTP first, Playwright fallback' : '');
  const categories = r.workflow.steps.at(-1)?.for_each?.scope.categories;
  inputFields($('#run-fields'), $('#run-inputs'), r.workflow.inputs, categories);
  $('#run-input-schema').textContent = JSON.stringify(r.workflow.inputs, null, 2);
  $('#run-form details').open = false;
  message('');
  show('execute');
  $('#run-form').querySelector('input, select, textarea').focus({preventScroll: true});
}

function filterTools() {
  const term = $('#search').value.trim().toLowerCase();
  const status = $('#visibility').value;
  const cards = [...document.querySelectorAll('#tool-list article')];
  for (const el of cards) {
    el.hidden = !el.dataset.search.includes(term) ||
      (status !== 'all' && el.dataset.status !== status);
  }
  $('#no-match').hidden = !cards.length || cards.some(el => !el.hidden);
}

function showTools(tools) {
  const parent = $('#tool-list');
  parent.replaceChildren();
  $('#filters').hidden = !tools.length;
  if (!tools.length) {
    const empty = add(parent, 'div', '', 'empty');
    icon(empty, 'box');
    add(empty, 'h3', 'Create your first tool');
    add(empty, 'p', 'Connect an assistant, then describe a read-only task on a public page.');
    button('Connect an assistant', () => show('setup'), empty);
    button('Create a task', () => show('new'), empty).className = 'primary';
  }
  for (const tool of tools) {
    const live = tool.live !== null;
    const el = add(parent, 'article', '', 'tool');
    el.dataset.key = tool.id;
    el.dataset.search = (tool.display_name + ' ' + tool.name).toLowerCase();
    el.dataset.status = live ? 'live' : 'offline';
    const header = add(el, 'div', '', 'tool-row');
    icon(add(header, 'span', '', 'symbol'), 'box');
    const info = add(header, 'div', '', 'info');
    const title = add(info, 'div', '', 'heading');
    add(title, 'h3', tool.display_name);
    add(title, 'span', live ? 'Published' : 'Unpublished', live ? 'badge completed' : 'badge');
    const version = live ? 'v' + tool.live + (tool.live < tool.latest ?
      ' · latest v' + tool.latest : '') : 'v' + tool.latest;
    add(info, 'code', tool.name + ' · ' + version);
    const actions = add(header, 'div', '', 'actions');
    button('Review latest', () => loadReview(tool.id, tool.latest), actions);
    if (live) {
      const run = button('Run tool', () => openTool(tool), actions);
      run.className = 'primary';
      icon(run, 'play');
    }
    const details = add(el, 'details');
    add(details, 'summary', 'Manage versions');
    add(details, 'p', 'Tool ID · ' + tool.id, 'hint');
    const history = add(details, 'div');
    button('Version history', async () => {
      const events = await api('history', {tool_id: tool.id});
      history.replaceChildren();
      const versions = new Set(events.map(e => e.version).filter(Boolean));
      for (const v of versions) button('Review version ' + v, () => loadReview(tool.id, v), history);
      pre(events, history);
    }, details);
    if (live) button('Retire', async () => {
      if (!confirm('Retire ' + tool.display_name + ' from the library?')) return;
      await api('retire', {tool_id: tool.id, revision: tool.revision});
      message('Retired. Restart external library servers to apply the change.');
      await poll();
    }, details).className = 'danger';
  }
  filterTools();
}

const runningTools = new Map();

function showRuns(operations, tools) {
  const list = $('#run-list');
  const active = new Set([...list.querySelectorAll('details[open]')].map(el =>
    el.closest('article').dataset.key));
  list.replaceChildren();
  $('#recent').hidden = !operations.length;
  $('#activity').replaceChildren();
  if (!operations.length) add(list, 'p', 'Your first run or evaluation will appear here.', 'empty');
  for (const [i, op] of operations.entries()) {
    const info = operationInfo(op, tools);
    const {state, meta} = info;
    const name = runningTools.get(op.id) || info.name;
    if (i === 0) $('#run-status').textContent = name + ' · ' + state;
    if (!['queued', 'running'].includes(state)) runningTools.delete(op.id);
    const el = add(list, 'article', '', 'result');
    el.dataset.key = op.id;
    const heading = add(el, 'div', '', 'heading');
    add(heading, 'h3', name);
    add(heading, 'span', state, 'badge ' + state);
    add(heading, 'span', meta, 'meta');
    if (op.result?.outputs) {
      const copy = button('Copy JSON', async () => {
        await navigator.clipboard.writeText(JSON.stringify(op.result.outputs, null, 2));
        copy.textContent = 'Copied';
        setTimeout(() => { copy.textContent = 'Copy JSON'; }, 1800);
      }, heading);
      copy.className = 'copy';
    }
    if (i < 3) {
      const item = button('', () => {
        show('runs');
        el.scrollIntoView({block: 'start'});
      }, $('#activity'));
      add(item, 'strong', name);
      add(item, 'span', meta, 'meta');
      add(item, 'span', state, 'badge ' + state);
    }
    renderResult(el, op);
    disclosure(el, 'Technical details', op).open = active.has(op.id);
    if (['queued', 'running'].includes(op.state)) button('Cancel operation', async () => {
      await api('cancel-operation', {operation_id: op.id});
      message('Cancellation requested.');
    }, el);
    if (op.result?.review) button('Review tested version', () => loadReview(
      op.result.review.tool.id, op.result.review.version.version), el);
  }
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    const previous = snapshot;
    snapshot = await api('status');
    const state = JSON.stringify(snapshot);
    if (state === lastState) return;
    lastState = state;
    $('#worker').textContent = snapshot.worker_ready ? 'Worker ready' : 'Worker unavailable';
    $('#worker').classList.toggle('ready', snapshot.worker_ready);
    const focusKey = document.activeElement?.closest('article')?.dataset.key;
    const focusText = document.activeElement?.textContent;
    const toolsChanged = JSON.stringify(snapshot.tools) !== JSON.stringify(previous?.tools);
    if (toolsChanged) showTools(snapshot.tools);
    if (toolsChanged || JSON.stringify(snapshot.operations) !== JSON.stringify(previous?.operations)) {
      showRuns(snapshot.operations, snapshot.tools);
    }
    $('#job-list').replaceChildren();
    if (!snapshot.jobs.length) add($('#job-list'), 'p', 'Start a new task to see its progress here.', 'empty');
    for (const job of snapshot.jobs) {
      const el = card(job.id + ' · ' + job.state, $('#job-list'));
      el.dataset.key = job.id;
      renderRecovery(el, job.recovery);
      renderVerification(el, job.report?.verification);
      renderFrames(el, job.frames);
      showBlockedResources(el, job);
      disclosure(el, 'Job details', job);
      if (job.question) {
        const question = document.createElement('p');
        question.textContent = job.question.prompt;
        el.append(question);
        for (const choice of job.question.choices) button(choice, async () => {
          await api('answer', {
            job_id: job.id,
            question_id: job.question.id,
            revision: job.revision,
            value: choice
          });
          message('Answer saved.');
        }, el);
        if (job.question.kind === 'draft_proposal') {
          const hint = document.createElement('p');
          hint.textContent =
            'Waiting for your connected assistant to supply a proposal through MCP. No worker model call is required. See MCP setup.';
          el.append(hint);
          button('Inspect assistant context', async () => pre(await api('context', {
            job_id: job.id
          }), el), el);
        }
      }
      if (!['failed', 'cancelled', 'completed'].includes(job.state)) button('Cancel build',
        async () => {
          await api('cancel', {
            job_id: job.id
          });
          message('Cancellation requested.');
        }, el);
      if (['ready_for_review', 'completed'].includes(job.state)) {
        button('Inspect draft & schemas', async () => {
          const draft = await api('draft', {
            job_id: job.id
          });
          const parent = $('#draft-view');
          parent.replaceChildren();
          pre(draft, parent);
          const form = document.createElement('form');
          const label = document.createElement('label');
          label.textContent = 'Preview inputs (JSON)';
          const input = document.createElement('textarea');
          input.rows = 5;
          input.value = '{}';
          label.append(input);
          form.append(label);
          const submit = document.createElement('button');
          submit.textContent = 'Run this draft preview';
          form.append(submit);
          parent.append(form);
          form.addEventListener('submit', event => {
            event.preventDefault();
            safely(async () => {
              await api('preview', {
                job_id: job.id,
                candidate_sha256: draft.candidate_sha256,
                inputs: JSON.parse(input.value),
                request_key: crypto.randomUUID()
              });
              show('runs');
              message(
                'Draft preview started. This does not publish or independently test it.'
              );
            });
          });
        }, el);
      }
      if (job.state === 'completed') {
        const label = document.createElement('label');
        label.textContent = 'Save draft to';
        const target = document.createElement('select');
        target.setAttribute('aria-label', 'Save draft to');
        const fresh = document.createElement('option');
        fresh.value = '';
        fresh.textContent = 'New tool';
        target.append(fresh);
        for (const tool of snapshot.tools) {
          const option = document.createElement('option');
          option.value = tool.id;
          option.textContent = 'New version of ' + tool.name;
          target.append(option);
        }
        target.value = importTargets.get(job.id) || '';
        target.addEventListener('change', () => importTargets.set(job.id, target.value));
        label.append(target);
        el.append(label);
        button('Keep in library for independent tests', async () => {
          const r = await api('import', {
            job_id: job.id,
            ...(target.value ? {
              tool_id: target.value
            } : {})
          });
          await loadReview(r.tool.id, r.version.version);
          message('Imported as a draft. Tests and approval are still required.');
        }, el);
      }
      if (['failed', 'cancelled'].includes(job.state)) button('Correct & start a new task',
        () => {
          show('new');
          $('#task-form input').focus();
          message(
            'Correct the task fields and explicitly start a new attempt. The old attempt is preserved.'
          );
        }, el);
    }
    if (focusKey) {
      const article = [...document.querySelectorAll('article')].find(el => el.dataset.key ===
        focusKey);
      const target = article && [...article.querySelectorAll('button')].find(el => el
        .textContent === focusText);
      target?.focus({
        preventScroll: true
      });
    }
    const config = { mcpServers: snapshot.mcp_servers };
    $('#mcp-config').textContent = JSON.stringify(config, null, 2);
  } catch (error) {
    message(error.message, true);
  } finally {
    polling = false;
  }
}

function row(kind) {
  const el = document.createElement('div');
  el.className = 'row';
  for (const [field, title] of [
      ['name', 'Name'],
      ['description', 'Description'], ...(kind === 'input' ? [
        ['example', 'Example value']
      ] : [
        ['link_path_prefix', 'Link path prefix (optional)']
      ])
    ]) {
    const label = document.createElement('label');
    label.textContent = title;
    const input = document.createElement('input');
    input.dataset.field = field;
    input.required = field !== 'link_path_prefix';
    label.append(input);
    el.append(label);
  }
  const label = document.createElement('label');
  label.textContent = 'Type';
  const select = document.createElement('select');
  select.dataset.field = 'type';
  select.setAttribute('aria-label', 'Type');
  for (const type of ['string', 'integer', 'number', 'boolean']) {
    const option = document.createElement('option');
    option.textContent = type;
    select.append(option);
  }
  label.append(select);
  el.append(label);
  button('Remove', () => el.remove(), el);
  $(kind === 'input' ? '#input-rows' : '#field-rows').append(el);
}

function rows(selector, example) {
  const result = {};
  for (const el of document.querySelectorAll(selector + ' .row')) {
    const value = {};
    for (const input of el.querySelectorAll('[data-field]')) value[input.dataset.field] = input
      .value;
    if (Object.hasOwn(result, value.name)) throw Error('Field names must be unique.');
    const name = value.name;
    delete value.name;
    if (!value.link_path_prefix) delete value.link_path_prefix;
    if (example && value.type !== 'string') value.example = JSON.parse(value.example);
    result[name] = value;
  }
  return result;
}
for (const el of document.querySelectorAll('[data-view]')) {
  el.addEventListener('click', () => {
    message('');
    show(el.dataset.view);
  });
}
$('#search').addEventListener('input', filterTools);
$('#visibility').addEventListener('change', filterTools);
$('#back').addEventListener('click', () => show('tools'));
$('#all-runs').addEventListener('click', () => show('runs'));
$('#add-input').addEventListener('click', () => row('input'));
$('#add-field').addEventListener('click', () => row('field'));
row('field');
const feedOnly = $('#task-form [name=feed_only]');
const pageOptions = $('#page-options');
function updateReadMode() {
  pageOptions.disabled = feedOnly.checked;
  pageOptions.hidden = feedOnly.checked;
  $('#feed-hint').hidden = !feedOnly.checked;
}
feedOnly.addEventListener('change', updateReadMode);
updateReadMode();
const maxItems = $('#task-form [name=max_items]');
const maxPages = $('#task-form [name=max_pages]');
let userSetMaxItems = false;
maxItems.addEventListener('input', () => { userSetMaxItems = true; });
maxPages.addEventListener('input', () => {
  const singlePage = maxPages.valueAsNumber === 1;
  maxItems.max = singlePage ? '500' : '100';
  // Keep explicit choices. The form flags a value outside the new range.
  if (!userSetMaxItems) maxItems.value = singlePage ? '500' : '50';
});
$('#task-form').addEventListener('submit', event => {
  event.preventDefault();
  safely(async () => {
    const f = new FormData(event.target);
    const mode = feedOnly.checked ? 'client' : f.get('generation');
    const options = feedOnly.checked ? {
      feed_only: true,
      shape: 'array',
      inputs: {},
      fields: {title: {description: 'Listing title'}}
    } : {
      inputs: rows('#input-rows', true),
      fields: rows('#field-rows', false),
      shape: f.get('shape') || null,
      unique_by: f.get('unique_by') || null,
      max_items: Number(f.get('max_items')),
      max_pages: Number(f.get('max_pages')),
      allow_empty: f.has('allow_empty')
    };
    const task = {
      name: f.get('name'),
      start_url: f.get('start_url'),
      description: f.get('description'),
      allowed_domains: f.get('domains').split(',').map(s => s.trim()).filter(Boolean),
      ...options
    };
    if (f.has('caller_page_limit')) task.max_pages_input = 'max_pages';
    const budgets = {};
    for (const key of ['browser_actions', 'model_requests', 'tokens', 'cost_microusd'])
      budgets[key] = Number(f.get(key));
    if (mode === 'provider' && !snapshot?.provider_ready) throw Error(
      'Provider mode is not configured in the trusted worker environment. Restart after configuring it, or use your connected assistant.'
    );
    const start = $('#start-task');
    start.disabled = true;
    try {
      const job = await api('start', {
        task,
        generation: mode,
        budgets,
        request_key: crypto.randomUUID()
      });
      show('jobs');
      message('Build started: ' + job.id);
      await poll();
    } finally {
      start.disabled = false;
    }
  });
});
$('#review-form').addEventListener('submit', event => {
  event.preventDefault();
  safely(() => loadReview($('#review-tool').value, Number($('#review-version').value)));
});
$('#suite').addEventListener('input', () => {
  $('#plan-approved').checked = false;
  $('#suggest-tests').disabled = review?.version.state !== 'draft' || !!$('#suite').value.trim();
});
$('#suggest-tests').addEventListener('click', () => safely(async () => {
  const current = review;
  if (!current || $('#suite').value.trim()) return;
  const suggestion = await api('suggest-tests', {
    tool_id: current.tool.id,
    version: current.version.version,
    candidate_sha256: current.version.sha
  });
  if (current !== review || $('#suite').value.trim()) return;
  $('#suite').value = JSON.stringify(suggestion, null, 2);
  $('#plan-approved').checked = false;
  $('#suggest-tests').disabled = true;
  $('#plan-help').hidden = false;
  $('#plan-help').textContent = suggestion.cases.length +
    ' suggested cases. Choose controlled, live or mixed mode. Add the original request, inputs, expected answers and their independent source. No website was opened.';
}));
$('#evaluation-form').addEventListener('submit', event => {
  event.preventDefault();
  safely(async () => {
    if (!review) throw Error('Load a version to review first.');
    const result = await api('evaluate', {
      tool_id: review.tool.id,
      version: review.version.version,
      suite: JSON.parse($('#suite').value),
      approved_plan: $('#plan-approved').checked,
      request_key: crypto.randomUUID()
    });
    message('Tests started: ' + result.operation_id);
    show('runs');
  });
});
$('#publish-form').addEventListener('submit', event => {
  event.preventDefault();
  safely(async () => {
    if (!review) throw Error('Load the complete current review first.');
    await api('publish', {
      tool_id: review.tool.id,
      version: review.version.version,
      revision: review.tool.revision,
      candidate_sha256: review.version.sha,
      approve: $('#review-approved').checked
    });
    message('Published. Restart external library servers to adopt this version.');
    show('tools');
    await poll();
  });
});
$('#run-form').addEventListener('submit', event => {
  event.preventDefault();
  safely(async () => {
    const submit = $('#run-form .primary');
    submit.disabled = true;
    try {
      const run = await api('run', {
        ...runSelection,
        inputs: JSON.parse($('#run-inputs').value),
        request_key: crypto.randomUUID()
      });
      runningTools.set(run.operation_id, $('#run-title').textContent);
      message('');
      show('runs');
      await poll();
    } finally {
      submit.disabled = false;
    }
  });
});
$('#copy-config').addEventListener('click', () => safely(async () => {
  await navigator.clipboard.writeText($('#mcp-config').textContent);
  message('MCP configuration copied.');
}));
show('tools');
void poll();
setInterval(poll, 2000);
