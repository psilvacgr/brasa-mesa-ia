import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import ts from 'typescript';

// Exercise the browser adapter without a microphone, network, or API key.
const source = await fs.readFile(new URL('../lib/mesa/voice.ts', import.meta.url), 'utf8');
const code = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const { VoiceClient } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);

const steps = [
  { product_id: 'classic', view: 'photo', ingredient_index: null, narration: 'Este é o nosso Brasa Classic.' },
  { product_id: 'classic', view: 'layers', ingredient_index: 0, narration: 'Primeiro, o pão macio.' },
  { product_id: 'classic', view: 'layers', ingredient_index: 1, narration: 'Agora, o queijo derretido.' },
];
const result = () => ({ presentation: { id: 'p1', steps: structuredClone(steps) } });

function fixture(onAction = async () => result()) {
  const actions = [], errors = [], messages = [], states = [], frames = [], sent = [];
  const client = new VoiceClient({
    sessionId: 'presentation-test',
    onAction: async (name, args) => { actions.push({ name, args }); return onAction(name, args); },
    onError: text => errors.push(text),
    onTranscript: message => messages.push(message),
    onState: state => states.push(state),
    onPresentation: frame => frames.push(frame === null ? null : structuredClone(frame)),
  });
  client.channel = { readyState: 'open', send: data => sent.push(JSON.parse(data)), close() {} };
  client.microphoneWanted = true;
  client.setMicrophoneState('on');
  client.setState('listening');
  return { client, actions, errors, messages, states, frames, sent };
}

function event(f, value, generation = f.client.generation) {
  f.client.handleEvent(value, generation);
}

function completedTool(f, name = 'present_products', args = { product_ids: ['classic'] }, id = 'tool-response', status = 'completed') {
  const call = { name, call_id: `${id}-call`, arguments: JSON.stringify(args) };
  event(f, { type: 'response.created', response: { id } });
  event(f, { type: 'response.function_call_arguments.done', response_id: id, ...call });
  event(f, { type: 'response.done', response: { id, status, output: [{ type: 'function_call', ...call }] } });
}

async function prepare(f) {
  completedTool(f);
  await f.client.toolQueue;
  return presentationRequests(f)[0];
}

const presentationRequests = f => f.sent.filter(e => e.type === 'response.create' && e.response?.metadata?.mesa_presentation_id);
const visibleFrames = f => f.frames.filter(frame => frame !== null);
const visualFields = frame => frame && ({ product_id: frame.product_id, view: frame.view, ingredient_index: frame.ingredient_index });

test('microphone mute preserves the product presentation and its spoken response',async()=>{
  const f=fixture();const request=await prepare(f);
  event(f,{type:'response.created',response:{id:'presentation-playing',metadata:request.response.metadata}});
  event(f,{type:'output_audio_buffer.started',response_id:'presentation-playing'});
  const run=f.client.presentation;
  await f.client.setMicrophoneEnabled(false);
  assert.equal(f.client.microphoneState,'off');assert.equal(f.client.presentation,run);
  assert.equal(f.client.outputPlaying,true);assert.equal(f.client.activeResponse,'presentation-playing');
  assert.deepEqual(visibleFrames(f).map(visualFields),[visualFields(steps[0])]);
  assert.ok(!f.sent.some(e=>e.type==='output_audio_buffer.clear'||e.type==='response.cancel'));
  event(f,{type:'response.done',response:{id:'presentation-playing',status:'completed',output:[]}});
  event(f,{type:'output_audio_buffer.stopped',response_id:'presentation-playing'});
  assert.equal(presentationRequests(f).length,2);assert.equal(f.client.presentation.index,1);
  f.client.stop();
});

function bind(f, request, id = 'segment-0', generation = f.client.generation) {
  assert.ok(request, 'a controlled presentation response must have been requested');
  event(f, { type: 'response.created', response: { id, metadata: request.response.metadata } }, generation);
  return id;
}

function start(f, id) {
  event(f, { type: 'output_audio_buffer.started', response_id: id });
}

function finish(f, id, order = 'done-first') {
  const done = { type: 'response.done', response: { id, status: 'completed', output: [] } };
  const drained = { type: 'output_audio_buffer.stopped', response_id: id };
  for (const value of order === 'done-first' ? [done, drained] : [drained, done]) event(f, value);
}

test('presentation tool output precedes a tagged audio response with tools disabled', async t => {
  const f = fixture(); t.after(() => f.client.stop());
  const request = await prepare(f);
  assert.deepEqual(f.actions, [{ name: 'present_products', args: { product_ids: ['classic'], source: 'voice' } }]);
  const outputIndex = f.sent.findIndex(e => e.type === 'conversation.item.create' && e.item.type === 'function_call_output');
  assert.ok(outputIndex >= 0);
  assert.deepEqual(JSON.parse(f.sent[outputIndex].item.output), { presentation: { id: 'p1', step_count: steps.length } });
  assert.ok(f.sent.indexOf(request) > outputIndex);
  assert.equal(presentationRequests(f).length, 1);
  assert.equal(request.response.tool_choice, 'none');
  assert.deepEqual(request.response.output_modalities, ['audio']);
  assert.equal(request.response.metadata.mesa_presentation_step, '0');
  assert.equal(typeof request.response.metadata.mesa_presentation_id, 'string');
  assert.ok(request.response.metadata.mesa_presentation_id.length > 0);
  assert.ok(request.response.instructions.includes(steps[0].narration));
  assert.equal(visibleFrames(f).length, 0);
});

test('only playback start for the correctly tagged response exposes a presentation frame', async t => {
  const f = fixture(); t.after(() => f.client.stop());
  const request = await prepare(f);
  const id = bind(f, request);
  assert.equal(visibleFrames(f).length, 0);
  start(f, 'unrelated');
  assert.equal(visibleFrames(f).length, 0);
  start(f, id);
  assert.deepEqual(visualFields(visibleFrames(f).at(-1)), visualFields(steps[0]));
  assert.equal(f.client.state, 'speaking');
});

function ingredientPlan(counts) {
  return counts.flatMap((count, product) => {
    const product_id = `prato-${product}`;
    return [
      { product_id, view: 'photo', ingredient_index: null, narration: `Prato ${product}.` },
      ...Array.from({ length: count }, (_, ingredient_index) => ({
        product_id, view: 'layers', ingredient_index, narration: `Ingrediente ${ingredient_index}.`,
      })),
    ];
  });
}

test('the largest catalog presentation plays all 810 segments with a bounded tool receipt', async t => {
  const frames = ingredientPlan(Array(10).fill(80));
  const message = frames.map(frame => frame.narration).join(' ');
  const f = fixture(async () => ({ session: { cart: [] }, message, presentation: { id: 'menu', steps: frames } }));
  t.after(() => f.client.stop());
  completedTool(f, 'present_products', { product_ids: frames.filter(frame => frame.view === 'photo').map(frame => frame.product_id), mode: 'ingredients' });
  await f.client.toolQueue;
  const output = f.sent.find(e => e.item?.type === 'function_call_output').item.output;
  assert.deepEqual(JSON.parse(output), { presentation: { id: 'menu', step_count: 810 } });
  for (const [index, frame] of frames.entries()) {
    const request = f.sent.at(-1);
    assert.equal(request.response.metadata.mesa_presentation_step, String(index));
    const id = bind(f, request, `seg-${index}`);
    start(f, id);
    assert.deepEqual(f.frames.at(-1), frame);
    finish(f, id);
  }
  assert.equal(f.frames.at(-1), null);
  assert.equal(f.client.state, 'listening');
});

test('a photo description with 1000 Unicode characters is valid', async t => {
  const frame = { ...steps[0], narration: `Prato. ${'🍲'.repeat(1000)}. R$ 10,00.` };
  const f = fixture(async () => ({ presentation: { id: 'menu', steps: [frame] } }));
  t.after(() => f.client.stop());
  const request = await prepare(f);
  assert.ok(request.response.instructions.includes(frame.narration));
});

test('batched tool calls share a bounded queue and keep the accepted steps on overflow', async t => {
  const plans = [ingredientPlan(Array(9).fill(80)), ingredientPlan([80]), ingredientPlan([0])];
  const f = fixture(async () => ({ presentation: { id: 'menu', steps: plans.shift() } }));
  t.after(() => f.client.stop());
  const calls = plans.map((_, index) => ({ type: 'function_call', call_id: String(index), name: 'present_products', arguments: '{}' }));
  event(f, { type: 'response.created', response: { id: 'batch' } });
  event(f, { type: 'response.done', response: { id: 'batch', status: 'completed', output: calls } });
  await f.client.toolQueue;
  const outputs = f.sent.filter(e => e.item?.type === 'function_call_output').map(e => JSON.parse(e.item.output));
  assert.equal(outputs[0].presentation.step_count, 729);
  assert.equal(outputs[1].presentation.step_count, 81);
  assert.match(outputs[2].error, /menos produtos/);
  assert.equal(f.client.presentation.plan.steps.length, 810);
  assert.equal(presentationRequests(f).length, 1);
});

test('invalid plans and server errors stay visible to the tool without starting narration', async t => {
  const invalidPlans = [
    ingredientPlan([81]), ingredientPlan(Array(11).fill(0)),
    [...ingredientPlan(Array(10).fill(80)), steps[0]], [{ ...steps[0], narration: 'x'.repeat(1201) }],
  ];
  for (const invalid of invalidPlans) {
    const f = fixture(async () => ({ presentation: { id: 'bad', steps: invalid } }));
    t.after(() => f.client.stop());
    await prepare(f);
    assert.equal(presentationRequests(f).length, 0);
    assert.match(JSON.parse(f.sent.find(e => e.item?.type === 'function_call_output').item.output).error, /apresentação válida/);
  }
  const error = { error: 'Produto indisponível.' };
  const f = fixture(async () => error);
  t.after(() => f.client.stop());
  await prepare(f);
  assert.equal(presentationRequests(f).length, 0);
  assert.deepEqual(JSON.parse(f.sent.find(e => e.item?.type === 'function_call_output').item.output), error);
});

test('missing or mismatched presentation metadata cannot bind a response to a frame', async t => {
  for (const mismatch of ['missing', 'nonce', 'step']) {
    const f = fixture(); t.after(() => f.client.stop());
    const request = await prepare(f);
    const metadata = mismatch === 'missing' ? undefined : {
      ...request.response.metadata,
      ...(mismatch === 'nonce' ? { mesa_presentation_id: 'obsolete' } : { mesa_presentation_step: '1' }),
    };
    event(f, { type: 'response.created', response: { id: `unrelated-${mismatch}`, metadata } });
    start(f, `unrelated-${mismatch}`);
    assert.equal(visibleFrames(f).length, 0, mismatch);
  }
});

test('transcript and response completion cannot advance the picture before playback drains', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const f = fixture(); t.after(() => f.client.stop());
  const request = await prepare(f), id = bind(f, request);
  start(f, id);
  event(f, { type: 'response.output_audio_transcript.delta', response_id: id, item_id: 'segment-item', delta: 'Primeiro, pão e queijo.' });
  event(f, { type: 'response.output_audio_transcript.done', response_id: id, item_id: 'segment-item', transcript: 'Primeiro, pão e queijo.' });
  event(f, { type: 'response.done', response: { id, status: 'completed', output: [] } });
  t.mock.timers.tick(1000);
  assert.equal(presentationRequests(f).length, 1);
  assert.equal(visibleFrames(f).length, 1);
  assert.deepEqual(visualFields(visibleFrames(f)[0]), visualFields(steps[0]));
  assert.equal(f.client.state, 'speaking');
  event(f, { type: 'output_audio_buffer.stopped', response_id: 'another-response' });
  t.mock.timers.tick(1000);
  assert.equal(presentationRequests(f).length, 1);
  event(f, { type: 'output_audio_buffer.stopped', response_id: id });
  t.mock.timers.tick(1000);
  assert.equal(presentationRequests(f).length, 2);
  assert.equal(presentationRequests(f)[1].response.metadata.mesa_presentation_step, '1');
  assert.equal(visibleFrames(f).length, 1, 'next frame must wait for its own playback start');
});

test('playback drain arriving before response completion waits for the matching completion', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const f = fixture(); t.after(() => f.client.stop());
  const request = await prepare(f), id = bind(f, request);
  start(f, id);
  event(f, { type: 'output_audio_buffer.stopped', response_id: id });
  t.mock.timers.tick(1000);
  assert.equal(presentationRequests(f).length, 1);
  event(f, { type: 'response.done', response: { id: 'unrelated', status: 'completed', output: [] } });
  t.mock.timers.tick(1000);
  assert.equal(presentationRequests(f).length, 1);
  event(f, { type: 'response.done', response: { id, status: 'completed', output: [] } });
  t.mock.timers.tick(1000);
  assert.equal(presentationRequests(f).length, 2);
});

test('all frames follow their own audio segments and the final drain returns to listening without another reply', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const f = fixture(); t.after(() => f.client.stop());
  await prepare(f);
  for (let index = 0; index < steps.length; index += 1) {
    const request = presentationRequests(f)[index];
    assert.equal(request.response.metadata.mesa_presentation_step, String(index));
    assert.ok(request.response.instructions.includes(steps[index].narration));
    const id = bind(f, request, `segment-${index}`);
    start(f, id);
    assert.deepEqual(visualFields(visibleFrames(f).at(-1)), visualFields(steps[index]));
    finish(f, id, index % 2 ? 'drained-first' : 'done-first');
    t.mock.timers.tick(1000);
  }
  assert.deepEqual(visibleFrames(f).map(visualFields), steps.map(visualFields));
  assert.equal(f.frames.at(-1), null);
  assert.equal(f.client.state, 'listening');
  assert.equal(f.sent.filter(e => e.type === 'response.create').length, steps.length);
  t.mock.timers.tick(60_000);
  assert.equal(f.sent.filter(e => e.type === 'response.create').length, steps.length);
  assert.equal(f.client.state, 'listening');
});

test('duplicate completion and drain events cannot skip a presentation segment', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const f = fixture(); t.after(() => f.client.stop());
  const request = await prepare(f), id = bind(f, request);
  start(f, id); finish(f, id); t.mock.timers.tick(1000);
  finish(f, id); t.mock.timers.tick(1000);
  assert.equal(presentationRequests(f).length, 2);
  assert.equal(presentationRequests(f)[1].response.metadata.mesa_presentation_step, '1');
  assert.equal(visibleFrames(f).length, 1);
});

const interruptions = {
  'new user speech': f => event(f, { type: 'input_audio_buffer.speech_started', item_id: 'new-user-turn' }),
  'typed user text': f => f.client.sendText('Agora quero falar de outro produto.'),
  'manual stop': f => f.client.stop(),
  'cleared audio buffer': f => event(f, { type: 'output_audio_buffer.cleared', response_id: 'segment-0' }),
  'cancelled response': f => event(f, { type: 'response.done', response: { id: 'segment-0', status: 'cancelled', output: [] } }),
  'failed response': f => event(f, { type: 'response.done', response: { id: 'segment-0', status: 'failed', output: [] } }),
  'server error': f => event(f, { type: 'error', error: { code: 'server_error', message: 'test error' } }),
};

for (const [reason, interrupt] of Object.entries(interruptions)) {
  test(`${reason} invalidates queued frames and late events cannot revive them`, async t => {
    t.mock.timers.enable({ apis: ['setTimeout'] });
    const f = fixture(); t.after(() => f.client.stop());
    const request = await prepare(f), id = bind(f, request), generation = f.client.generation;
    start(f, id);
    assert.equal(visibleFrames(f).length, 1);
    interrupt(f);
    assert.equal(f.frames.at(-1), null);
    const frameCount = visibleFrames(f).length;
    for (const late of [
      { type: 'response.created', response: { id, metadata: request.response.metadata } },
      { type: 'output_audio_buffer.started', response_id: id },
      { type: 'response.output_audio_transcript.done', response_id: id, item_id: 'late-item', transcript: 'E agora o queijo.' },
      { type: 'response.done', response: { id, status: 'completed', output: [] } },
      { type: 'output_audio_buffer.stopped', response_id: id },
    ]) event(f, late, generation);
    t.mock.timers.tick(60_000);
    assert.equal(visibleFrames(f).length, frameCount);
    assert.equal(f.frames.at(-1), null);
    assert.equal(presentationRequests(f).length, 1);
  });
}

for (const [reason, interrupt] of [
  ['typed interruption', f => f.client.sendText('Quanto custa?')],
  ['cleared playback', f => event(f, { type: 'output_audio_buffer.cleared', response_id: 'segment-0' })],
]) {
  test(`${reason} preserves the partial transcript when a late final contains unheard words`, async t => {
    const f = fixture(); t.after(() => f.client.stop());
    const request = await prepare(f), id = bind(f, request);
    start(f, id);
    event(f, { type: 'response.output_audio_transcript.delta', response_id: id, item_id: 'interrupted-segment', delta: 'Brasa' });
    interrupt(f);
    event(f, { type: 'response.done', response: { id, status: 'cancelled', output: [] } });
    event(f, {
      type: 'response.output_audio_transcript.done', response_id: id, item_id: 'interrupted-segment',
      transcript: 'Brasa Clássico com queijo, cebola e tomate.',
    });
    const updates = f.messages.filter(message => message.role === 'assistant');
    assert.equal(new Set(updates.map(message => message.id)).size, 1);
    assert.equal(updates.at(-1).text, 'Brasa');
    assert.equal(updates.at(-1).final, true);
    assert.equal(updates.at(-1).interrupted, true);
    assert.ok(!updates.some(message => message.text.includes('queijo, cebola e tomate')));
    assert.equal(f.frames.at(-1), null);
    assert.equal(presentationRequests(f).length, 1);
  });
}

test('interruption before response.created also rejects the late tagged response', async t => {
  const f = fixture(); t.after(() => f.client.stop());
  const request = await prepare(f);
  event(f, { type: 'input_audio_buffer.speech_started', item_id: 'interrupt-before-created' });
  const id = bind(f, request, 'late-bound-segment');
  assert.ok(f.sent.some(e => e.type === 'response.cancel' && e.response_id === id), 'late response for the cancelled nonce must be cancelled at the server');
  start(f, id); finish(f, id);
  assert.equal(visibleFrames(f).length, 0);
  assert.equal(presentationRequests(f).length, 1);
});

test('typed interruption before response.created waits for cancelled response completion before continuing the new question', async t => {
  const f = fixture(); t.after(() => f.client.stop());
  const request = await prepare(f);
  const replies = () => f.sent.filter(e => e.type === 'response.create');
  f.client.sendText('Qual bebida combina com esse lanche?');
  assert.equal(replies().length, 1, 'the first presentation response is still awaiting creation');
  const id = bind(f, request, 'late-created-before-new-question');
  assert.ok(f.sent.some(e => e.type === 'response.cancel' && e.response_id === id));
  assert.equal(replies().length, 1, 'do not race response.create against the response being cancelled');
  assert.equal(visibleFrames(f).length, 0);
  event(f, { type: 'response.done', response: { id, status: 'cancelled', output: [] } });
  assert.equal(replies().length, 2, 'the new question resumes after cancellation is acknowledged');
  assert.equal(replies()[1].response, undefined, 'resume normal conversation instead of the cancelled presentation');
  const userMessage = f.sent.find(e => e.type === 'conversation.item.create' && e.item.role === 'user');
  assert.equal(userMessage.item.content[0].text, 'Qual bebida combina com esse lanche?');
  assert.equal(presentationRequests(f).length, 1);
  assert.equal(visibleFrames(f).length, 0);
});

test('presentation tool result arriving after a newer user turn never starts the stale sequence', async t => {
  let resolveAction;
  const deferred = new Promise(resolve => { resolveAction = resolve; });
  const f = fixture(() => deferred); t.after(() => f.client.stop());
  completedTool(f);
  await Promise.resolve();
  assert.equal(f.actions.length, 1, 'the tool request must already be in flight');
  event(f, { type: 'input_audio_buffer.speech_started', item_id: 'newer-user-turn' });
  resolveAction(result());
  await f.client.toolQueue;
  assert.equal(presentationRequests(f).length, 0);
  assert.equal(visibleFrames(f).length, 0);
});

test('a cancelled tool response cannot execute present_products', async t => {
  const f = fixture(); t.after(() => f.client.stop());
  completedTool(f, 'present_products', { product_ids: ['classic'] }, 'cancelled-tool', 'cancelled');
  await f.client.toolQueue;
  assert.equal(f.actions.length, 0);
  assert.equal(f.sent.filter(e => e.type === 'response.create').length, 0);
  assert.equal(visibleFrames(f).length, 0);
});

test('show_product keeps the normal tool continuation without starting narration segments', async t => {
  const f = fixture(async () => ({ message: 'Produto exibido.', product: { id: 'classic' } }));
  t.after(() => f.client.stop());
  completedTool(f, 'show_product', { product_id: 'classic' }, 'show-product');
  await f.client.toolQueue;
  assert.deepEqual(f.actions, [{ name: 'show_product', args: { product_id: 'classic', source: 'voice' } }]);
  assert.equal(presentationRequests(f).length, 0);
  const replies = f.sent.filter(e => e.type === 'response.create');
  assert.equal(replies.length, 1);
  assert.equal(replies[0].response, undefined);
  assert.equal(visibleFrames(f).length, 0);
});

test('set_removed_ingredients remains an allowed voice action', async t => {
  const f = fixture(async () => ({ message: 'Ingredientes atualizados.' }));
  t.after(() => f.client.stop());
  completedTool(f, 'set_removed_ingredients', { line_id: 'classic-line', removed_ingredients: ['onion'] }, 'remove-onion');
  await f.client.toolQueue;
  assert.deepEqual(f.actions, [{ name: 'set_removed_ingredients', args: { line_id: 'classic-line', removed_ingredients: ['onion'], source: 'voice' } }]);
  const output = f.sent.find(e => e.type === 'conversation.item.create' && e.item.type === 'function_call_output');
  assert.equal(JSON.parse(output.item.output).error, undefined);
  assert.equal(presentationRequests(f).length, 0);
});

test('a fresh nonce isolates a replacement presentation even when the backend id is reused', async t => {
  const f = fixture(); t.after(() => f.client.stop());
  const first = await prepare(f), oldId = bind(f, first, 'old-segment');
  start(f, oldId);
  event(f, { type: 'input_audio_buffer.speech_started', item_id: 'replacement-request' });
  event(f, { type: 'input_audio_buffer.speech_stopped', item_id: 'replacement-request' });
  event(f, { type: 'response.done', response: { id: oldId, status: 'cancelled', output: [] } });
  event(f, { type: 'output_audio_buffer.cleared', response_id: oldId });
  completedTool(f, 'present_products', { product_ids: ['classic'] }, 'replacement-tool');
  await f.client.toolQueue;
  const replacement = presentationRequests(f).at(-1);
  assert.notEqual(replacement.response.metadata.mesa_presentation_id, first.response.metadata.mesa_presentation_id);
  const priorFrames = visibleFrames(f).length;
  event(f, { type: 'response.created', response: { id: oldId, metadata: first.response.metadata } });
  start(f, oldId);
  assert.equal(visibleFrames(f).length, priorFrames);
  const newId = bind(f, replacement, 'replacement-segment');
  start(f, newId);
  assert.equal(visibleFrames(f).length, priorFrames + 1);
  assert.deepEqual(visualFields(visibleFrames(f).at(-1)), visualFields(steps[0]));
});
