import { loadPyodide } from 'https://cdn.jsdelivr.net/pyodide/v314.0.8/full/pyodide.mjs';

const $ = id => document.getElementById(id);
const form = $('form');
const { samples, model, assessed_on } = await (await fetch('samples.json')).json();
const OWN = 'No AI runs on this page, so your message goes to a person without a score.';
const FIELDS = ['first_name', 'last_name', 'email', 'company', 'message'];
let page, state;

const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(child => child != null));
  return node;
};
const clock = value => new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const FIT = { high: 'a good fit', medium: 'a possible fit', low: 'a poor fit', unknown: 'unclear' };
const INTENT = { explicit_request: 'asks for the service', expansion: 'is growing, but asks for nothing', none: 'asks for nothing', unknown: 'gives no clear request' };

function fill() {
  const sample = samples[$('sample').value];
  for (const name of FIELDS) form.elements[name].value = sample?.[name] ?? '';
  $('sample-note').textContent = sample ? `Carries ${model}'s real answer, saved on ${assessed_on}.` : OWN;
}

function quoted(text, quotes) {
  const node = el('blockquote');
  const hits = quotes.map(quote => [text.indexOf(quote), quote.length]).filter(([at]) => at >= 0).sort((a, b) => a[0] - b[0]);
  let from = 0;
  for (const [at, length] of hits) {
    if (at < from) continue;
    node.append(text.slice(from, at), el('mark', {}, text.slice(at, at + length)));
    from = at + length;
  }
  node.append(text.slice(from));
  return node;
}

function drawReview() {
  const since = lead => lead.unread ? lead.sources.at(-lead.unread).observed_at : lead.created_at;
  const waiting = state.leads.filter(lead => lead.stage === 'pending_review' || lead.unread).sort((a, b) => since(a).localeCompare(since(b)));
  if (!waiting.length) return $('review').replaceChildren(el('p', { className: 'empty' }, 'Nobody is waiting. Send a lead from the contact form.'));
  const lead = waiting[0], check = lead.assessment, known = lead.stage !== 'pending_review', fresh = lead.unread || lead.sources.length;
  const messages = list => list.map(source => quoted(source.text, known ? [] : check.evidence.map(item => item.quote)));
  const note = el('textarea', { rows: 2, value: 'Call them back this week.', maxLength: 500 });
  const decide = decision => act('decide', lead.email, decision, note.value.trim() || 'No note.');
  $('review').replaceChildren(el('div', { className: 'stack' },
    waiting.length > 1 ? el('p', { className: 'fine' }, `${waiting.length} waiting. This one came first.`) : null,
    el('p', { className: 'who' }, `${lead.first_name} ${lead.last_name}, ${lead.company}`, el('small', {}, lead.email)),
    lead.unread ? el('p', {}, `You ${known ? 'approved' : 'rejected'} this person before. This is a new message.`) : null,
    ...messages(lead.sources.slice(-fresh)),
    fresh < lead.sources.length ? el('details', {}, el('summary', {}, 'Earlier messages'), ...messages(lead.sources.slice(0, -fresh))) : null,
    known ? null : lead.assessment_failed ? el('p', {}, check.summary)
      : el('p', {}, `The AI says this is ${FIT[check.fit]} and that the sender ${INTENT[check.intent]}. ${check.evidence.length ? 'It has to quote its reason, highlighted above.' : 'It quoted nothing.'}`),
    el('label', {}, 'Note for the follow-up task', note),
    el('div', { className: 'actions' }, el('button', { type: 'button', onclick: () => decide('approve') }, 'Approve'),
      el('button', { type: 'button', className: 'quiet', onclick: () => decide('reject') }, 'Reject'))));
}

function drawCrm() {
  if (!state.contacts.length) return $('crm').replaceChildren(el('p', { className: 'empty' }, state.crm === 'down' ? 'The CRM is off. It holds nothing yet.' : 'Empty. A contact appears here after a person approves a lead.'));
  $('crm').replaceChildren(el('div', { className: 'stack' }, ...state.contacts.toReversed().map(contact => {
    const has = contact.properties, tasks = state.tasks.filter(task => task.contact_ids.includes(contact.id));
    return el('div', { className: 'record' }, el('p', { className: 'who' }, `${has.firstname} ${has.lastname}, ${has.company}`, el('small', {}, has.email)),
      el('dl', {}, el('dt', {}, 'Contact'), el('dd', {}, contact.id), el('dt', {}, 'Fit'), el('dd', {}, has.automation_fit),
        ...(tasks.length ? tasks : [null]).flatMap(task => [el('dt', {}, 'Task'), el('dd', {}, task ? `${task.id}: ${task.properties.hs_task_body}` : 'Not here yet')])));
  })));
}

function drawQueue() {
  const rows = state.operations.toReversed().map(step => {
    const lead = state.leads.find(one => one.email === step.email);
    const status = { pending: 'Waiting for the step before it', done: `Saved as ${step.result?.id}`, uncertain: 'Sent, but no reply came back', cancelled: 'Cancelled',
      failed: `Not delivered. Next try at ${step.retry_at ? clock(step.retry_at) : 'the next run'}` }[step.status];
    const cell = el('td', { className: step.status === 'uncertain' ? 'bad' : '' }, status);
    if (step.status === 'uncertain') cell.append(el('div', { className: 'actions' },
      el('button', { type: 'button', onclick: () => act('reconcile', step.key, true) }, 'It is in the CRM'),
      el('button', { type: 'button', className: 'quiet', onclick: () => act('reconcile', step.key, false) }, 'It is missing, send again')));
    return el('tr', {}, el('td', {}, `${step.kind === 'contact' ? 'Contact' : 'Task'} for ${lead.first_name} ${lead.last_name}`), cell, el('td', {}, step.attempts === 1 ? '1 try' : `${step.attempts} tries`));
  });
  $('queue').replaceChildren(rows.length ? el('table', {}, el('thead', {}, el('tr', {}, ...['What', 'Status', 'Tries'].map(name => el('th', { scope: 'col' }, name)))), el('tbody', {}, ...rows))
    : el('p', { className: 'empty' }, 'Nothing to deliver yet.'));
  $('retry').disabled = !state.operations.some(step => step.status === 'failed');
}

const seen = [];
function drawLog() {
  while (seen.length < state.log.length) seen.push(new Date());
  $('log').replaceChildren(...(state.log.length ? state.log.map((entry, i) => el('li', {}, el('time', {}, seen[i].toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })),
    el('span', { className: entry.kind === 'bad' ? 'bad' : '' }, entry.text),
    entry.calls.length ? el('span', { className: 'calls' }, 'Calls to the CRM: ' + entry.calls.map(call => `${call.method} ${call.path.replace('/crm/objects/2026-09', '')} (${call.status})`).join(', ')) : null)).reverse()
    : [el('li', {}, el('time', {}), el('span', { className: 'empty' }, 'Nothing yet.'))]));
}

function drawBreakers() {
  const on = { ai: state.ai, crm: state.crm !== 'down', reply: state.crm !== 'drop-tasks' };
  for (const [name, value] of Object.entries(on)) {
    $('breaker-' + name).setAttribute('aria-checked', value);
    $('breaker-' + name).querySelector('.state').textContent = value ? 'On' : 'Off';
  }
  $('breaker-reply').disabled = !on.crm;
  $('wire-ai').classList.toggle('cut', !on.ai);
  $('wire-crm').classList.toggle('cut', !on.crm || !on.reply);
}

function draw(json) {
  const next = JSON.parse(json), before = state;
  state = next;
  const same = key => before && JSON.stringify(before[key]) === JSON.stringify(next[key]);
  if (!same('leads')) drawReview();
  if (!same('contacts') || !same('tasks') || !same('crm')) drawCrm();
  if (!same('operations') || !same('leads')) drawQueue();
  if (!same('log')) drawLog();
  drawBreakers();
}

const act = (name, ...args) => draw(page[name](...args));

samples.forEach((sample, i) => $('sample').append(el('option', { value: i }, sample.label)));
$('sample').append(el('option', { value: 'own' }, 'Write my own'));
$('sample').onchange = fill;
form.elements.message.oninput = () => { $('sample-note').textContent = OWN; };
fill();
form.onsubmit = event => {
  event.preventDefault();
  act('send', JSON.stringify(Object.fromEntries(new FormData(form))));
};
for (const name of ['ai', 'crm', 'reply']) $('breaker-' + name).onclick = event => act('breaker', name, event.currentTarget.getAttribute('aria-checked') !== 'true');
$('retry').onclick = () => act('run', false);
$('reset').onclick = () => { seen.length = 0; act('reset'); };

try {
  const python = await loadPyodide();
  await Promise.all(['engine.py', 'providers.py', 'fake_hubspot.py', 'page.py', 'samples.json'].map(async name => {
    const file = await fetch(name);
    if (!file.ok) throw new Error(`${name} did not load`);
    python.FS.writeFile(name, await file.text());
  }));
  page = python.pyimport('page');
  act('state');
  document.querySelectorAll('#form button, .breaker, #reset').forEach(button => { button.disabled = false; });
  $('desk').setAttribute('aria-busy', 'false');
  $('status').textContent = 'Ready. Press Send lead to start.';
  setInterval(() => act('run', true), 10000);
} catch (error) {
  console.error(error);
  $('status').textContent = "The demo didn't start. It needs a recent browser and a connection to cdn.jsdelivr.net. Reload to try again.";
}
