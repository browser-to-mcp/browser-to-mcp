import {add, disclosure} from './views.js';

function fact(list, label, text) {
  add(list, 'dt', label);
  add(list, 'dd', text);
}

export function renderContract(parent, review) {
  const {workflow, tool, version, repair} = review;
  const box = add(parent, 'article');
  const header = add(box, 'div', '', 'heading');
  add(header, 'h3', '1. Review ' + tool.name + ' · v' + version.version);
  add(header, 'span', version.state, 'badge ' + version.state);
  add(box, 'p', workflow.description);
  const list = add(box, 'dl', '', 'facts');
  const {permissions} = workflow;
  fact(list, 'Allowed websites', permissions.allowed_domains.join(', '));
  if (permissions.resource_hosts?.length) {
    fact(list, 'Extra requests', permissions.resource_hosts.map(r =>
      r.resource_type + ' from ' + r.host).join(', '));
  }
  if (permissions.frame_reads?.length)
    fact(list, 'Embedded pages', permissions.frame_reads.map(r => r.url).join(', '));
  fact(list, 'Inputs', Object.keys(workflow.inputs).join(', ') || 'None');
  if (workflow.http?.listing_only) {
    fact(list, 'Anonymous GET', workflow.http.url);
    const choices = workflow.http.choices;
    if (choices) fact(list, 'Reviewed choices', Object.keys(choices).join(', '));
    const mapping = workflow.http.projection;
    if (mapping) {
      fact(list, 'JSON columns', Object.entries(mapping.columns)
        .map(([field, path]) => field + ' from ' + path).join(', '));
      fact(list, 'Duplicates', mapping.duplicates + (mapping.unique_by ? ' by ' + mapping.unique_by : ''));
    }
    disclosure(box, 'Review every endpoint binding and row check', workflow.http);
  }
  const outputs = Object.entries(workflow.outputs).map(([name, spec]) => {
    const fields = spec.items?.properties || spec.properties;
    return name + (spec.max_items ? ' (up to ' + spec.max_items + ' rows)' : '') +
      (fields ? ' · ' + Object.keys(fields).join(', ') : '');
  });
  fact(list, 'Returns', outputs.join('\n'));
  for (const step of workflow.steps) {
    const details = step.record?.details;
    if (step.paging) fact(list, 'Page limit', step.paging.max_pages);
    if (details) fact(list, 'Detail pages', 'Up to ' + details.max_visits + ' visits to ' + details.path);
  }
  if (permissions.static_only || workflow.steps.some(step => step.record?.details?.static_listing))
    add(box, 'p', 'HTML only. Site scripts are off for the listing.');
  if (review.read_profile) {
    add(box, 'h4', 'Reviewed public listing requests');
    for (const resource of review.read_profile.resources) add(box, 'p', resource);
    if (review.feed_notice) add(box, 'p', review.feed_notice, 'warning');
    if (review.evaluation_scope) add(box, 'p', review.evaluation_scope);
  }
  if (workflow.http) disclosure(box, workflow.http.listing_only ?
    'One public HTTPS listing request, no browser' : 'Public GET before browser replay', workflow.http);
  if (repair && version.state === 'draft')
    add(box, 'p', 'This repair keeps the published tool active. Use library repair test to check the original answers and the changed layout.');
  if (tool.live && tool.live !== version.version)
    add(box, 'p', 'Version ' + tool.live + ' stays active until you explicitly switch versions.');
  disclosure(box, 'Full contract, actions and permissions', workflow);
  disclosure(box, 'Complete review and saved evidence', review);
}

export function renderChecks(parent, review) {
  parent.replaceChildren();
  if (!review.evidence) return false;
  const box = add(parent, 'article');
  add(box, 'h3', '2. Test results');
  let report, plan;
  try {
    report = JSON.parse(review.evidence['report.json']);
    plan = JSON.parse(review.evidence['plan.json']);
    if (report.candidate_sha256 !== review.version.sha || !Array.isArray(report.observations) ||
        !report.observations.length || !Array.isArray(report.blockers) || !plan?.cases?.length)
      throw Error();
  } catch {
    add(box, 'p', 'This evidence is missing, damaged or for a different version. Recheck the draft.', 'warning');
    return false;
  }
  const passed = report.observations.filter(o => o.status === 'passed').length;
  const eligible = report.eligible === true && !report.blockers.length;
  add(box, 'p', passed + ' of ' + report.observations.length + ' checks passed · ' + report.mode +
    ' · ' + report.seconds.toFixed(2) + ' s', eligible ? 'summary' : 'warning');
  if (report.verification_scope === 'feed_order')
    add(box, 'p', 'Only title order in the feed was tested. Coverage is partial.', 'warning');
  const facts = add(box, 'dl', '', 'facts');
  fact(facts, 'Request', plan.requirements_source);
  fact(facts, 'Answer source', plan.expectations_source);
  for (const reason of report.blockers) add(box, 'p', reason, 'warning');
  for (const observation of report.observations) {
    const line = add(box, 'details', '', 'plan-case');
    line.open = observation.status !== 'passed';
    const title = add(line, 'summary', observation.case_id.replaceAll('_', ' '));
    add(title, 'span', observation.status, 'badge ' +
      (observation.status === 'passed' ? 'completed' : 'failed'));
    add(line, 'p', observation.reason);
    const item = plan.cases.find(c => c.id === observation.case_id);
    if (item) disclosure(line, 'Inputs and expected answer', item);
  }
  disclosure(box, 'Full independent test plan', plan);
  return eligible;
}

// Give immediate feedback for the common mistakes. The evaluator is still
// authoritative and checks the full plan, version and evidence on the server.
export function planStatus(editor, sha) {
  if (!editor.value.trim()) return 'Suggest checks or supply your own test plan first.';
  let plan;
  try { plan = JSON.parse(editor.value); }
  catch { return 'The test plan is incomplete. Check the JSON before continuing.'; }
  if (!plan || !Array.isArray(plan.cases) || !plan.cases.length) return 'Add test cases to the plan.';
  if (plan.proposed_for && plan.proposed_for.candidate_sha256 !== sha)
    return 'This plan belongs to a different draft. Load the correct plan or start again.';
  const missing = plan.cases.filter(c => !c?.expected).length;
  if (missing) return (plan.cases.length - missing) + ' of ' + plan.cases.length +
    ' answers entered. Complete the remaining checks.';
  if (!plan.mode || !plan.requirements_source || !plan.expectations_source)
    return 'Enter the request, independent answer source and test environment.';
  const samples = plan.cases.filter(c => c.fixture_html != null).length;
  if (plan.mode === 'mixed' && (!samples || samples === plan.cases.length))
    return 'A mixed plan needs both a real page and an offline sample.';
  if (samples && plan.mode !== 'mixed') return 'Select mixed mode to use offline samples.';
  return '';
}
