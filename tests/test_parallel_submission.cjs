// Real widget script with a mocked MCP host; no providers, uploads or network.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '..', 'web', 'widget.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const clone = value => JSON.parse(JSON.stringify(value));
const job = id => ({ status: 'ready', job_id: id, title: '影片 ' + id, duration_seconds: 60, segments: [0, 1].map(i => ({ filename: 'segment_00' + i + '.mp4', url: 'https://media.example/' + id + '/' + i, start_seconds: i * 30, end_seconds: (i + 1) * 30 })) });
const analysis = (id, review = false) => ({ status: review ? 'partial' : 'complete', job_id: id, source_size_bytes: 8, source_sha256: 'a'.repeat(64),
  transcript: { segments: [{ start: 35, end: 38, text: 'source speech <script>not code</script>' }, { text: 'unknown time' }] },
  timeline: [{ timestamp: 2, type: 'visual', data: { visual_summary: 'source frame', visible_text: ['source text'], confidence: 0.9 } }],
  quality: { status: review ? 'needs_review' : 'evidence_available', reasons: review ? ['ASR 未完成'] : [], limitation: '僅抽樣，不保證語意正確。' } });
const drive = id => ({ status: 'drive_ready', job_id: id, files: job(id).segments.map((s, i) => ({ file_name: s.filename, file_id: id + '-file-' + i, size_bytes: 8, url: 'https://drive.google.com/file/d/test/view' })) });
const pending = (id = 'operation-1', operation = 'analyze', status = 'queued') => ({ status, operation_id: id, operation, job_id: 'first', progress: { stage: 'queued', current: 0, total: 2, message: '等待開始' }, retry_after_seconds: 2 });
const completed = (result, kind = 'analysis', id = 'operation-1') => ({ status: 'completed', operation_id: id, operation: kind === 'analysis' ? 'analyze' : kind === 'prepared' ? 'prepare' : 'drive', job_id: result.job_id, result_kind: kind, result });
class Element {
  constructor(tag = 'div') { this.tagName = tag.toUpperCase(); this.children = []; this.listeners = {}; this.attributes = {}; this.hidden = false; this.disabled = false; this.value = ''; this.textContent = ''; this.currentTime = 0; }
  append(...items) { this.children.push(...items); } replaceChildren(...items) { this.children = [...items]; }
  addEventListener(event, listener) { this.listeners[event] = listener; }
  setAttribute(name, value) { this.attributes[name] = String(value); } getAttribute(name) { return this.attributes[name] ?? null; } removeAttribute(name) { delete this.attributes[name]; }
  set src(value) { this.attributes.src = value; } get src() { return this.attributes.src; }
  focus() { this.focused = true; } load() { this.loads = (this.loads || 0) + 1; } fire(event) { return this.listeners[event]?.({ target: this }); }
}
function harness({ output = job('first'), saved = {}, snapshot, respond, bridge = true, persistence = true, sendError, messageResult = {} } = {}) {
  const elements = new Map(), listeners = {}, calls = [], prompts = [], states = [], timers = new Map(), methods = [], fallbackCalls = [];
  let timerId = 0;
  for (const match of html.matchAll(/<([\w-]+)\b([^>]*?)\bid="([^"]+)"([^>]*?)>/g)) {
    const element = new Element(match[1]); element.hidden = /\bhidden\b/.test(match[2] + match[4]); element.disabled = /\bdisabled\b/.test(match[2] + match[4]); elements.set(match[3], element);
  }
  elements.get('filter').value = 'all';
  const notify = payload => listeners.message?.({ source: parent, data: { jsonrpc: '2.0', ...payload } });
  const notifyTool = payload => notify({ method: 'ui/notifications/tool-result', params: { structuredContent: payload } });
  async function callTool(name, args) {
    calls.push({ name, args: clone(args) });
    const payload = respond ? await respond(name, args, calls.length) : name === 'get_prepared_video' ? (snapshot || { prepared: job(args.job_id), analysis: null })
      : name === 'analyze_prepared_video' ? pending() : name === 'get_video_job' ? completed(analysis('first'))
      : name === 'upload_prepared_video_to_drive' ? completed(drive(args.job_id), 'drive', 'drive-1')
      : name === 'cancel_video_job' ? { ...pending(args.operation_id), status: 'cancelled' } : pending('operation-resumed');
    notifyTool(payload);
    return { structuredContent: payload };
  }
  async function send(prompt) { prompts.push(prompt); if (sendError) throw new Error(sendError); return messageResult; }
  const parent = { postMessage(message) {
    methods.push(message.method); if (message.id === undefined) return;
    Promise.resolve().then(async () => {
      try {
        if (!bridge) throw Object.assign(new Error('Unsupported bridge'), { code: -32601 });
        if (message.method === 'ui/initialize') { assert.equal(message.params.appInfo?.name, 'video-timeline-pipeline'); assert.equal(message.params.protocolVersion, '2026-01-26'); assert.equal(typeof message.params.appCapabilities, 'object'); }
        if (message.method === 'ui/message') { assert.equal(message.params.role, 'user'); assert(Array.isArray(message.params.content)); }
        const result = message.method === 'tools/call' ? await callTool(message.params.name, message.params.arguments) : message.method === 'ui/message' ? await send(message.params.content[0].text) : {};
        notify({ id: message.id, result });
      } catch (error) { notify({ id: message.id, error: { message: error.message, code: error.code } }); }
    });
  } };
  const openai = { toolOutput: output, widgetState: clone(saved), ...(persistence ? { setWidgetState(state) { this.widgetState = clone(state); states.push(clone(state)); } } : {}),
    callTool(name, args) { fallbackCalls.push(name); return callTool(name, args); }, sendFollowUpMessage({ prompt }) { fallbackCalls.push('message'); return send(prompt); } };
  const context = vm.createContext({ URL, window: { openai, parent, addEventListener(name, listener) { listeners[name] = listener; } },
    document: { getElementById(id) { assert(elements.has(id), 'Missing HTML id: ' + id); return elements.get(id); }, createElement(tag) { return new Element(tag); } },
    setTimeout(callback, ms) { const id = ++timerId; timers.set(id, { callback, ms }); return id; }, clearTimeout(id) { timers.delete(id); }, fetch() { throw new Error('Must use MCP'); } });
  vm.runInContext(script, context, { filename: 'widget.html' });
  return { elements, calls, prompts, states, openai, fallbackCalls, methods, notifyTool, context,
    async flush() { for (let i = 0; i < 10; i++) await new Promise(resolve => setImmediate(resolve)); },
    async click(id) { const element = elements.get(id); assert(!element.disabled, id + ' is disabled'); await element.fire('click'); await this.flush(); },
    async poll() { const next = [...timers.entries()].find(([, timer]) => timer.ms <= 10000); assert(next, 'No poll timer'); timers.delete(next[0]); next[1].callback(); await this.flush(); } };
}
let count = 0;
async function test(name, run) { await run(); console.log('ok ' + (++count) + ' - ' + name); }
(async () => {
  await test('blocked Drive acknowledgement cannot prevent analysis submission', async () => {
    let releaseDrive;
    const h = harness({ output: { ...pending('prepare-1', 'prepare'), job_id: undefined }, respond(name) {
      if (name === 'get_video_job') return completed(job('first'), 'prepared', 'prepare-1');
      if (name === 'get_prepared_video') return { prepared: job('first'), analysis: null, drive_configured: true };
      if (name === 'upload_prepared_video_to_drive') return new Promise(resolve => { releaseDrive = resolve; });
      if (name === 'analyze_prepared_video') return pending('analysis-1', 'analyze');
      throw new Error('Unexpected ' + name);
    } });
    await h.flush(); await h.poll(); await h.flush();
    try {
      assert.equal(typeof releaseDrive, 'function');
      assert.deepEqual(h.calls.map(call => call.name), ['get_video_job', 'get_prepared_video', 'upload_prepared_video_to_drive', 'analyze_prepared_video']);
      assert.equal(h.calls[3].args.background, true); assert.equal(h.prompts.length, 0);
    } finally { releaseDrive?.(pending('drive-1', 'drive')); await h.flush(); }
  });
  await test('Drive handoff is available while analysis acknowledgement remains blocked', async () => {
    let releaseAnalysis;
    const h = harness({ output: { ...pending('prepare-1', 'prepare'), job_id: undefined }, respond(name) {
      if (name === 'get_video_job') return completed(job('first'), 'prepared', 'prepare-1');
      if (name === 'get_prepared_video') return { prepared: job('first'), analysis: null, drive_configured: true };
      if (name === 'upload_prepared_video_to_drive') return completed(drive('first'), 'drive', 'drive-1');
      if (name === 'analyze_prepared_video') return new Promise(resolve => { releaseAnalysis = resolve; });
      throw new Error('Unexpected ' + name);
    } });
    await h.flush(); await h.poll(); await h.flush();
    try {
      assert.equal(typeof releaseAnalysis, 'function');
      assert.equal(h.elements.get('drive-handoff').hidden, false);
      assert.equal(h.elements.get('copy-handoff').disabled, false);
      assert.equal(h.elements.get('findings').hidden, true);
      assert(!h.elements.get('drive-prompt').value.includes('source speech'));
      assert.equal(h.prompts.length, 0);
    } finally { releaseAnalysis?.(pending('analysis-1', 'analyze')); await h.flush(); }
  });
  // The model's turn usually ends before the widget's analysis finishes; without a
  // follow-up ChatGPT never reads the visual timeline (job 6b0f4d853a79, 2026-11-29).
  const autoStartFlow = (result, prepared = job('first')) => ({ output: { ...pending('prepare-1', 'prepare'), job_id: undefined }, respond(name, args) {
    if (name === 'get_video_job') return args.operation_id === 'prepare-1' ? completed(prepared, 'prepared', 'prepare-1') : completed(result, 'analysis', 'analysis-1');
    if (name === 'get_prepared_video') return { prepared, analysis: null, drive_configured: false };
    if (name === 'analyze_prepared_video') return pending('analysis-1', 'analyze');
    throw new Error('Unexpected ' + name);
  } });
  await test('auto-started analysis completion sends one summary request', async () => {
    const h = harness(autoStartFlow(analysis('first')));
    await h.flush(); await h.poll(); await h.flush();
    assert.deepEqual(h.calls.map(call => call.name), ['get_video_job', 'get_prepared_video', 'analyze_prepared_video']);
    assert.equal(h.prompts.length, 0, 'no request before the analysis completes');
    await h.poll(); await h.flush();
    assert.equal(h.prompts.length, 1);
    assert(h.prompts[0].includes('job_id=first') && h.prompts[0].includes('get_prepared_video'));
    assert.equal(h.elements.get('ask').disabled, true, 'the manual button must not resend');
  });
  // A partial result still carried 135 transcript lines (job d9dbf3913875, 2026-12-01);
  // waiting for a click left ChatGPT summarising from the post title.
  await test('partial auto-started analysis with evidence sends one summary request', async () => {
    const h = harness(autoStartFlow(analysis('first', true)));
    await h.flush(); await h.poll(); await h.flush(); await h.poll(); await h.flush();
    assert.equal(h.prompts.length, 1);
  });
  await test('partial analysis without any evidence waits for the user', async () => {
    const h = harness(autoStartFlow({ ...analysis('first', true), transcript: { segments: [] }, timeline: [] }));
    await h.flush(); await h.poll(); await h.flush(); await h.poll(); await h.flush();
    assert.equal(h.prompts.length, 0);
    assert.equal(h.elements.get('ask').disabled, false);
  });
  // ChatGPT remounted the widget ~30 s after it started the analysis (job ca55839c57da,
  // 2026-12-01); the new instance polled to completion but had no auto-start memory.
  await test('a remounted widget that watches the analysis finish sends one summary request', async () => {
    const h = harness({ output: job('first'), saved: { privateContent: { jobId: 'first', operationId: 'analysis-1' } }, respond(name) {
      if (name === 'get_prepared_video') return { prepared: job('first'), analysis: null, drive_configured: false, active_operation: pending('analysis-1', 'analyze', 'running') };
      if (name === 'get_video_job') return completed(analysis('first'), 'analysis', 'analysis-1');
      throw new Error('Unexpected ' + name);
    } });
    await h.flush();
    assert.equal(h.prompts.length, 0, 'no request while the analysis is still running');
    await h.poll(); await h.flush();
    assert.equal(h.prompts.length, 1);
    assert.equal(h.elements.get('ask').disabled, true, 'the manual button must not resend');
  });
  await test('a remounted widget never resends a receipt saved by the earlier instance', async () => {
    const h = harness({ output: job('first'), saved: { privateContent: { jobId: 'first', operationId: 'analysis-1', followUps: { ['first:' + 'a'.repeat(64)]: 'sent' } } }, respond(name) {
      if (name === 'get_prepared_video') return { prepared: job('first'), analysis: null, drive_configured: false, active_operation: pending('analysis-1', 'analyze', 'running') };
      if (name === 'get_video_job') return completed(analysis('first'), 'analysis', 'analysis-1');
      throw new Error('Unexpected ' + name);
    } });
    await h.flush(); await h.poll(); await h.flush();
    assert.equal(h.prompts.length, 0);
  });
  await test('a manual retry after a partial hand-over waits for the user and is not blocked by the partial receipt', async () => {
    // The cache signature does not change on retry; the partial receipt must not disable the complete result's button.
    let analyses = 0;
    const h = harness({ output: { ...pending('prepare-1', 'prepare'), job_id: undefined }, respond(name, args) {
      if (name === 'get_video_job') return args.operation_id === 'prepare-1' ? completed(job('first'), 'prepared', 'prepare-1')
        : args.operation_id === 'analysis-1' ? completed(analysis('first', true), 'analysis', 'analysis-1') : completed(analysis('first'), 'analysis', 'analysis-2');
      if (name === 'get_prepared_video') return { prepared: job('first'), analysis: null, drive_configured: false };
      if (name === 'analyze_prepared_video') return pending('analysis-' + (++analyses), 'analyze');
      throw new Error('Unexpected ' + name);
    } });
    await h.flush(); await h.poll(); await h.flush(); await h.poll(); await h.flush();
    assert.equal(h.prompts.length, 1, 'the partial auto-start hands its evidence over once');
    await h.click('analyze'); await h.poll(); await h.flush();
    assert.equal(analyses, 2, 'the manual retry must reach the server');
    assert.equal(h.prompts.length, 1, 'a manual retry never sends on its own');
    assert.equal(h.elements.get('ask').disabled, false, 'the user can hand over the complete result');
    await h.click('ask'); assert.equal(h.prompts.length, 2);
  });
  await test('a manual resume after a failed auto-start never sends on its own', async () => {
    // Review finding: resume_video_job returns a new operation id that must count as manual too.
    const h = harness({ output: { ...pending('prepare-1', 'prepare'), job_id: undefined }, respond(name, args) {
      if (name === 'get_video_job') return args.operation_id === 'prepare-1' ? completed(job('first'), 'prepared', 'prepare-1')
        : args.operation_id === 'analysis-1' ? { ...pending('analysis-1', 'analyze'), status: 'failed', error: 'boom' } : completed(analysis('first'), 'analysis', 'analysis-2');
      if (name === 'get_prepared_video') return { prepared: job('first'), analysis: null, drive_configured: false };
      if (name === 'analyze_prepared_video') return pending('analysis-1', 'analyze');
      if (name === 'resume_video_job') return pending('analysis-2', 'analyze');
      throw new Error('Unexpected ' + name);
    } });
    await h.flush(); await h.poll(); await h.flush(); await h.poll(); await h.flush();
    await h.click('resume'); await h.poll(); await h.flush();
    assert(h.calls.some(call => call.name === 'resume_video_job'), 'the resume must reach the server');
    assert.equal(h.elements.get('findings').hidden, false, 'the resumed analysis completed');
    assert.equal(h.prompts.length, 0);
  });
  await test('restored analysis never sends a request on its own', async () => {
    const h = harness({ output: job('first'), snapshot: { prepared: job('first'), analysis: analysis('first'), drive_configured: false, latest_operation: completed(analysis('first'), 'analysis', 'analysis-1') } });
    await h.flush();
    assert.equal(h.prompts.length, 0);
  });
  console.log('PASS: ' + count + ' inert submission controls; actual queue worker timing belongs to separate owned-process tests.');
})().catch(error => { console.error(error); process.exitCode = 1; });
