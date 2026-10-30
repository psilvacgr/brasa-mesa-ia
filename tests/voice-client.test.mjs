import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import ts from 'typescript';
const source = await fs.readFile(new URL('../lib/mesa/voice.ts', import.meta.url), 'utf8');
const code = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText;
const { VoiceClient } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
function fixture(overrides = {}) {
  const actions = [], errors = [], messages = [], states = [], events = [], microphoneStates = [];
  const client = new VoiceClient({ sessionId: 'test-session', onAction: async (name,args) => { actions.push({name,args}); return {message:'ok'}; }, onError: text => errors.push(text), onTranscript: msg => messages.push(msg), onState: state => states.push(state), onMicrophoneState: state => microphoneStates.push(state), onEvent: event => events.push(event), ...overrides });
  return {client,actions,errors,messages,states,events,microphoneStates};
}
function ready(client) {
  const sent = [];
  client.channel = { readyState:'open', send: data => sent.push(JSON.parse(data)), close() {} };
  // These protocol fixtures represent an already-authorized live microphone.
  client.microphoneWanted = true;
  client.setMicrophoneState('on');
  return sent;
}
function done(client, call, status = 'completed', id = 'r1') {
  client.handleEvent({type:'response.function_call_arguments.done',response_id:id,...call}, client.generation);
  client.handleEvent({type:'response.done',response:{id,status,output:[{type:'function_call',...call}]}}, client.generation);
}
function environment({media,fetcher} = {}) {
  const originals = {};
  const track = {stops:0,enabled:true,readyState:'live',getSettings:()=>({deviceId:'configured-microphone'}),stop(){this.stops++;this.readyState='ended'}};
  const stream = { getTracks:()=>[track], getAudioTracks:()=>[track] };
  const peers = [];
  class Peer {
    senders=[]; channel=null; connectionState='new'; closed=false;
    constructor(){ peers.push(this); }
    addTrack(t){const sender={track:t,replacements:[],async replaceTrack(next){this.replacements.push(next);this.track=next}};this.senders.push(sender);return sender;}
    addTransceiver(){return {sender:this.addTrack(null)}}
    getSenders(){return this.senders;}
    getReceivers(){return [];}
    createDataChannel(){this.channel={readyState:'connecting',sent:[],send(data){this.sent.push(JSON.parse(data))},close(){this.readyState='closed'}};return this.channel;}
    async createOffer(){return {type:'offer',sdp:'test-offer'};}
    async setLocalDescription(){}
    async setRemoteDescription(){this.connectionState='connected';this.channel.readyState='open';this.channel.onopen?.();}
    close(){this.closed=true;}
  }
  const audio={play:async()=>{},pause(){},remove(){},setAttribute(){},srcObject:null};
  const globals={window:{isSecureContext:true},navigator:{mediaDevices:{getUserMedia:media??(async()=>stream)}},RTCPeerConnection:Peer,document:{createElement:()=>audio,body:{appendChild(){}}},fetch:fetcher??(async url=>url.startsWith('/api/')?new Response(JSON.stringify({value:'ephemeral-test-token'}),{headers:{'Content-Type':'application/json'}}):new Response('test-answer'))};
  for(const [key,value] of Object.entries(globals)){originals[key]=Object.getOwnPropertyDescriptor(globalThis,key);Object.defineProperty(globalThis,key,{configurable:true,writable:true,value});}
  return {stream,track,peers,audio,restore(){for(const [key,value] of Object.entries(originals)){if(value)Object.defineProperty(globalThis,key,value);else delete globalThis[key];}}};
}

test('does not execute arguments from a cancelled model response', async()=>{
  const f=fixture();const sent=ready(f.client);
  done(f.client,{name:'add_item',call_id:'c1',arguments:'{"product_id":"classic","quantity":1}'},'cancelled');
  await tick();assert.equal(f.actions.length,0);assert.equal(sent.length,0);f.client.stop();
});

test('executes a completed function once and creates one continuation', async()=>{
  const f=fixture();const sent=ready(f.client);
  const call={name:'add_item',call_id:'c1',arguments:'{"product_id":"classic","quantity":1}'};
  f.client.handleEvent({type:'response.function_call_arguments.done',response_id:'r1',...call},0);
  assert.equal(f.actions.length,0);
  done(f.client,call);
  await f.client.toolQueue;
  assert.equal(f.actions.length,1);assert.equal(f.actions[0].args.source,'voice');
  assert.equal(sent.filter(e=>e.type==='conversation.item.create').length,1);
  assert.equal(sent.filter(e=>e.type==='response.create').length,1);f.client.stop();
});

test('review and confirmation cannot both use the same user turn',async()=>{
  const f=fixture();const sent=ready(f.client);
  f.client.latestUserTurn=2;f.client.latestUserText='pode enviar';f.client.reviewedOnTurn=2;
  done(f.client,{name:'confirm_order',call_id:'c2',arguments:'{"revision":1,"confirmed":true}'});
  await f.client.toolQueue;
  assert.equal(f.actions.length,0);
  const output=JSON.parse(sent.find(e=>e.type==='conversation.item.create').item.output);
  assert.match(output.error,/nova confirmação/);f.client.stop();
});

test('new speech invalidates stale confirmation, and typed text is explicit',()=>{
  const f=fixture();const sent=ready(f.client);
  f.client.latestUserText='sim';f.client.latestUserTurn=1;
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'new'},0);
  assert.equal(f.client.latestUserText,'');assert.equal(f.client.latestUserTurn,2);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'old',transcript:'sim'},0);
  assert.equal(f.client.latestUserText,'');
  f.client.handleEvent({type:'input_audio_buffer.speech_stopped'},0);
  f.client.sendText('não envie ainda');
  assert.equal(f.client.latestUserText,'não envie ainda');
  assert.equal(sent.find(e=>e.type==='conversation.item.create').item.content[0].text,'não envie ainda');f.client.stop();
});

test('successful start requests one greeting and stop releases microphone/peer',async()=>{
  const env=environment();const f=fixture();
  try{
    await f.client.start();
    assert.equal(env.peers[0].channel.sent.filter(e=>e.type==='response.create').length,1);
    assert.equal(f.errors.length,0);
    f.client.stop();assert.ok(env.track.stops>0);assert.equal(env.peers[0].closed,true);assert.equal(f.states.at(-1),'idle');
  }finally{f.client.stop();env.restore();}
});

test('stop during permission prompt also stops a late-arriving microphone',async()=>{
  let resolveMedia;const mediaPromise=new Promise(resolve=>{resolveMedia=resolve});
  const env=environment({media:()=>mediaPromise});const f=fixture();
  try{
    const pending=f.client.start();await tick();f.client.stop();await pending;
    resolveMedia(env.stream);await tick();
    assert.ok(env.track.stops>0);assert.equal(env.peers.length,0);assert.equal(f.errors.length,0);
  }finally{f.client.stop();env.restore();}
});

test('missing API configuration rejects startup and releases microphone',async()=>{
  const env=environment({fetcher:async()=>new Response(JSON.stringify({error:'missing',code:'AI_NOT_CONFIGURED'}),{status:503})});const f=fixture();
  try{
    await assert.rejects(f.client.start(),/chave OpenAI/);
    assert.ok(env.track.stops>0);assert.equal(f.errors.length,1);assert.equal(f.states.at(-1),'idle');
  }finally{f.client.stop();env.restore();}
});

const acceptedOrder = (overrides = {}) => ({
  message:'Pedido enviado! Se precisar, aperte o botão para chamar a Bia novamente.',
  order:{id:'order-accepted',number:123,session_id:'test-session',...overrides},
});
function closingFixture(options = {}) {
  const f=fixture(options);const sent=ready(f.client);
  const capture={stops:0,stop(){this.stops++}},playback={stops:0,stop(){this.stops++}};
  const peer={closed:false,getSenders:()=>[{track:capture}],getReceivers:()=>[{track:playback}],close(){this.closed=true}};
  f.client.peer=peer;f.client.microphone={getTracks:()=>[capture]};f.client.setState('listening');
  return {...f,sent,capture,playback,peer};
}
function finalResponse(client,id='farewell') {
  const closing=client.closingOrder;
  client.handleEvent({type:'response.created',response:{id,metadata:{mesa_close_id:closing.nonce}}},client.generation);
  return closing;
}

test('set_drink_options is allowed and forwards structured preparation',async()=>{
  const f=fixture();ready(f.client);
  done(f.client,{name:'set_drink_options',call_id:'drink-1',arguments:'{"line_id":"cola-line","options":["cup","ice"]}'});
  await f.client.toolQueue;
  assert.equal(f.actions.length,1);assert.equal(f.actions[0].name,'set_drink_options');
  assert.deepEqual(f.actions[0].args.options,['cup','ice']);f.client.stop();
});

test('successful UI confirmation stops capture but waits for completed farewell playback',t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=closingFixture();
  f.client.finishOrder(acceptedOrder());
  assert.ok(f.capture.stops>0);assert.equal(f.playback.stops,0);assert.equal(f.peer.closed,false);
  assert.equal(f.sent.filter(e=>e.type==='response.create').length,1);
  const request=f.sent.find(e=>e.type==='response.create');
  assert.equal(request.response.tool_choice,'none');assert.match(request.response.instructions,/123/);
  f.client.finishOrder(acceptedOrder());assert.equal(f.sent.filter(e=>e.type==='response.create').length,1);
  finalResponse(f.client);
  f.client.handleEvent({type:'output_audio_buffer.started',response_id:'farewell'},f.client.generation);
  f.client.handleEvent({type:'response.output_audio_transcript.done',response_id:'farewell',item_id:'bye',transcript:'Seu pedido foi enviado. Se precisar de mim, aperte o botão novamente!'},f.client.generation);
  f.client.handleEvent({type:'response.done',response:{id:'farewell',status:'completed',output:[]}},f.client.generation);
  t.mock.timers.tick(1000);assert.equal(f.peer.closed,false);
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'older-review'},f.client.generation);
  t.mock.timers.tick(1000);assert.equal(f.peer.closed,false);
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'farewell'},f.client.generation);
  t.mock.timers.tick(349);assert.equal(f.peer.closed,false);
  t.mock.timers.tick(1);assert.equal(f.peer.closed,true);assert.ok(f.playback.stops>0);assert.equal(f.states.at(-1),'idle');
});

test('voice confirmation sends its tool result before the single farewell response',async()=>{
  const f=closingFixture({onAction:async()=>acceptedOrder()});
  f.client.latestUserTurn=2;f.client.latestUserText='pode enviar';f.client.latestUserFinal=true;f.client.reviewedOnTurn=1;
  done(f.client,{name:'confirm_order',call_id:'confirm-1',arguments:'{"revision":2,"confirmed":true}'});
  await f.client.toolQueue;
  assert.ok(f.client.closingOrder);assert.equal(f.peer.closed,false);assert.ok(f.capture.stops>0);
  const outputIndex=f.sent.findIndex(e=>e.type==='conversation.item.create');
  const responseIndex=f.sent.findIndex(e=>e.type==='response.create');
  assert.ok(outputIndex>=0&&responseIndex>outputIndex);assert.equal(f.sent.filter(e=>e.type==='response.create').length,1);
  f.client.stop();
});

test('failed confirmation and unrelated actions keep voice open',async()=>{
  for(const action of ['confirm_order','review_order','call_waiter']){
    const f=closingFixture({onAction:async()=>action==='confirm_order'?{error:'Pedido não enviado'}:{message:'ok',call:{id:'call-1'}}});
    f.client.latestUserTurn=2;f.client.latestUserText='sim';f.client.latestUserFinal=true;f.client.reviewedOnTurn=1;
    done(f.client,{name:action,call_id:`${action}-1`,arguments:action==='confirm_order'?'{"revision":2,"confirmed":true}':'{}'});
    await f.client.toolQueue;
    assert.equal(f.client.closingOrder,null);assert.equal(f.capture.stops,0);assert.equal(f.peer.closed,false);
    assert.equal(f.sent.find(e=>e.type==='response.create').response,undefined);f.client.stop();
  }
});

test('closing guard rejects missing, malformed, errored or foreign order results',()=>{
  const f=closingFixture();
  for(const result of [undefined,{},[],{order:true},acceptedOrder({session_id:'another-session'}),acceptedOrder({number:0}),acceptedOrder({id:''}),{...acceptedOrder(),error:'failed'}])f.client.finishOrder(result);
  assert.equal(f.client.closingOrder,null);assert.equal(f.capture.stops,0);assert.equal(f.sent.length,0);f.client.stop();
});

test('missing playback event gets a generous grace after final response completion',t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=closingFixture();f.client.finishOrder(acceptedOrder());finalResponse(f.client);
  f.client.handleEvent({type:'response.output_audio_transcript.done',response_id:'farewell',item_id:'grace',transcript:'Pedido enviado. Obrigada! Aperte o botão se precisar de mim novamente.'},f.client.generation);
  f.client.handleEvent({type:'response.done',response:{id:'farewell',status:'completed',output:[]}},f.client.generation);
  t.mock.timers.tick(5000);assert.equal(f.peer.closed,false);
  t.mock.timers.tick(45000);assert.equal(f.peer.closed,true);assert.equal(f.states.at(-1),'idle');
});

test('playback drained before response.done still waits for response completion',t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=closingFixture();f.client.finishOrder(acceptedOrder());finalResponse(f.client);
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'farewell'},f.client.generation);
  t.mock.timers.tick(1000);assert.equal(f.peer.closed,false);
  f.client.handleEvent({type:'response.done',response:{id:'farewell',status:'completed',output:[]}},f.client.generation);
  t.mock.timers.tick(350);assert.equal(f.peer.closed,true);
});

test('old closing events and delayed fallback cannot stop a newer session',t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=closingFixture();f.client.finishOrder(acceptedOrder());const oldClosing=finalResponse(f.client),oldGeneration=f.client.generation;
  f.client.handleEvent({type:'response.done',response:{id:'farewell',status:'completed',output:[]}},oldGeneration);
  f.client.stop();ready(f.client);f.client.setState('listening');
  const newCapture={stops:0,stop(){this.stops++}};f.client.microphone={getTracks:()=>[newCapture]};
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'farewell'},oldGeneration);
  f.client.scheduleClosingPlayback(oldClosing,1);
  t.mock.timers.tick(61000);assert.equal(newCapture.stops,0);assert.equal(f.client.state,'listening');f.client.stop();
});

test('five-minute session limit does not cut an already-started farewell',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const env=environment();const f=fixture();
  try{
    await f.client.start();
    f.client.handleEvent({type:'response.created',response:{id:'initial-greeting'}},f.client.generation);
    f.client.handleEvent({type:'response.done',response:{id:'initial-greeting',status:'completed',output:[]}},f.client.generation);
    t.mock.timers.tick(299000);
    f.client.finishOrder(acceptedOrder());finalResponse(f.client);
    f.client.handleEvent({type:'output_audio_buffer.started',response_id:'farewell'},f.client.generation);
    f.client.handleEvent({type:'response.done',response:{id:'farewell',status:'completed',output:[]}},f.client.generation);
    t.mock.timers.tick(2000);assert.equal(env.peers[0].closed,false);assert.equal(f.errors.length,0);
    f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'farewell'},f.client.generation);
    t.mock.timers.tick(350);assert.equal(env.peers[0].closed,true);
  }finally{f.client.stop();env.restore();}
});

test('an older untagged response cannot become or close the farewell response',t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=closingFixture();f.client.finishOrder(acceptedOrder());
  const closing=f.client.closingOrder;
  f.client.handleEvent({type:'response.created',response:{id:'old-untagged'}},f.client.generation);
  assert.equal(closing.responseId,null);assert.equal(closing.requestPending,true);
  f.client.handleEvent({type:'response.done',response:{id:'old-untagged',status:'completed',output:[]}},f.client.generation);
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'old-untagged'},f.client.generation);
  t.mock.timers.tick(2000);assert.equal(f.peer.closed,false);assert.equal(closing.done,false);
  finalResponse(f.client,'real-tagged-farewell');
  f.client.handleEvent({type:'output_audio_buffer.started',response_id:'real-tagged-farewell'},f.client.generation);
  f.client.handleEvent({type:'response.done',response:{id:'real-tagged-farewell',status:'completed',output:[]}},f.client.generation);
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'old-untagged'},f.client.generation);
  t.mock.timers.tick(1000);assert.equal(f.peer.closed,false);
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'real-tagged-farewell'},f.client.generation);
  t.mock.timers.tick(350);assert.equal(f.peer.closed,true);
});

test('missing closing metadata uses the absolute grace without trusting unrelated completion',t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=closingFixture();f.client.finishOrder(acceptedOrder());
  f.client.handleEvent({type:'response.created',response:{id:'no-metadata'}},f.client.generation);
  f.client.handleEvent({type:'response.done',response:{id:'no-metadata',status:'completed',output:[]}},f.client.generation);
  f.client.handleEvent({type:'output_audio_buffer.stopped',response_id:'no-metadata'},f.client.generation);
  t.mock.timers.tick(59000);assert.equal(f.peer.closed,false);
  t.mock.timers.tick(1000);assert.equal(f.peer.closed,true);
});

test('streaming ASR keeps one stable user bubble and final replaces partial text',()=>{
  const f=fixture();ready(f.client);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'user-one'},0);
  f.client.handleEvent({type:'input_audio_buffer.committed',item_id:'user-one'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.delta',event_id:'d1',item_id:'user-one',delta:'quero '},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.delta',event_id:'d1',item_id:'user-one',delta:'quero '},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.delta',event_id:'d2',item_id:'user-one',delta:'uma água'},0);
  assert.equal(f.client.latestUserText,'');assert.equal(f.client.latestUserFinal,false);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',event_id:'f1',item_id:'user-one',transcript:'Quero uma água com gás.'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',event_id:'f2',item_id:'user-one',transcript:'Quero uma água com gás.'},0);
  const updates=f.messages.filter(m=>m.role==='user');
  assert.equal(new Set(updates.map(m=>m.id)).size,1);assert.equal(updates[0].text,'');assert.equal(updates[0].final,false);
  assert.equal(updates.at(-1).text,'Quero uma água com gás.');assert.equal(updates.at(-1).final,true);
  assert.equal(updates.filter(m=>m.final).length,1);assert.equal(f.client.latestUserText,'Quero uma água com gás.');f.client.stop();
});

test('out-of-order ASR finals update original turn positions and cannot overwrite the latest turn',()=>{
  const f=fixture();ready(f.client);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'u-first'},0);
  f.client.handleEvent({type:'input_audio_buffer.speech_stopped'},0);
  f.client.handleEvent({type:'response.created',response:{id:'a-first'}},0);
  f.client.handleEvent({type:'response.output_audio_transcript.delta',item_id:'assistant-first',response_id:'a-first',delta:'Pode ser!'},0);
  f.client.handleEvent({type:'response.output_audio_transcript.done',item_id:'assistant-first',response_id:'a-first',transcript:'Pode ser!'},0);
  f.client.handleEvent({type:'response.done',response:{id:'a-first',status:'completed',output:[]}},0);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'u-second'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'u-second',transcript:'Sem gelo, por favor.'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'u-first',transcript:'Sim, um guaraná.'},0);
  assert.equal(f.client.latestUserText,'Sem gelo, por favor.');
  const rows=[...new Map(f.messages.map(m=>[m.id,m])).values()].sort((a,b)=>a.sequence-b.sequence);
  assert.deepEqual(rows.map(m=>m.text),['Sim, um guaraná.','Pode ser!','Sem gelo, por favor.']);
  assert.equal(new Set(rows.map(m=>m.streamId)).size,1);f.client.stop();
});

test('a provisional sim cannot authorize a tool before the final current-turn transcript',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=fixture();ready(f.client);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'approval'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.delta',item_id:'approval',delta:'sim'},0);
  assert.equal(f.client.latestUserText,'');
  const pending=f.client.waitForCurrentTranscript(f.client.latestUserTurn,0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'approval',transcript:'Sim, mas não envie ainda.'},0);
  t.mock.timers.tick(100);
  assert.equal(await pending,'Sim, mas não envie ainda.');assert.equal(f.client.latestUserFinal,true);f.client.stop();
});

test('assistant partials are upserted and late unheard text is discarded after interruption',()=>{
  const f=fixture();ready(f.client);
  f.client.handleEvent({type:'response.created',response:{id:'reply-1'}},0);
  f.client.handleEvent({type:'response.output_audio_transcript.delta',event_id:'ad1',item_id:'answer',response_id:'reply-1',delta:'O seu pedido '},0);
  f.client.handleEvent({type:'output_audio_buffer.started',response_id:'reply-1'},0);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'interrupting-user'},0);
  f.client.handleEvent({type:'response.output_audio_transcript.done',item_id:'answer',response_id:'reply-1',transcript:'O seu pedido está pronto e já está chegando.'},0);
  f.client.handleEvent({type:'response.done',response:{id:'reply-1',status:'cancelled',output:[]}},0);
  const updates=f.messages.filter(m=>m.role==='assistant');
  assert.equal(new Set(updates.map(m=>m.id)).size,1);assert.equal(updates.at(-1).text,'O seu pedido ');
  assert.equal(updates.at(-1).final,true);assert.equal(updates.at(-1).interrupted,true);
  assert.ok(!updates.some(m=>m.text.includes('está chegando')));f.client.stop();
});

test('ASR failure is recoverable and never fabricates an authorization or kills the peer',()=>{
  const f=closingFixture();
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'noisy'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.delta',item_id:'noisy',delta:'sim'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.failed',event_id:'fail-once',item_id:'noisy'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.failed',event_id:'fail-once',item_id:'noisy'},0);
  assert.equal(f.errors.length,0);assert.equal(f.peer.closed,false);assert.equal(f.capture.stops,0);
  assert.equal(f.client.latestUserText,'');assert.equal(f.client.latestUserFinal,false);
  assert.equal(f.messages.at(-1).failed,true);assert.equal(f.messages.at(-1).final,true);
  assert.equal(f.events.filter(e=>e.recoverable).length,1);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'repeat'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'repeat',transcript:'Não envie ainda.'},0);
  assert.equal(f.client.latestUserText,'Não envie ainda.');f.client.stop();
});

test('missing speech-start item id is bound to the committed id without a second bubble',()=>{
  const f=fixture();ready(f.client);
  f.client.handleEvent({type:'input_audio_buffer.speech_started'},0);
  f.client.handleEvent({type:'input_audio_buffer.committed',item_id:'committed-id'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'committed-id',transcript:'Meu nome é Paulo.'},0);
  assert.equal(new Set(f.messages.map(m=>m.id)).size,1);assert.equal(f.client.latestUserText,'Meu nome é Paulo.');
  assert.equal(f.client.latestUserTurn,1);f.client.stop();
});

test('get_order_status is a permitted read and does not trigger order farewell',async()=>{
  const status={orders:[{number:42,status:'preparing'}],checked_at:'2026-10-30T00:00:00Z'};
  const f=closingFixture({onAction:async(name,args)=>({session:{id:'test-session'},order_status:status,message:'Pedido 42 em preparo.'})});
  done(f.client,{name:'get_order_status',call_id:'status-read',arguments:'{"order_number":42}'});
  await f.client.toolQueue;
  const output=JSON.parse(f.sent.find(e=>e.type==='conversation.item.create').item.output);
  assert.deepEqual(output.order_status,status);assert.equal(f.client.closingOrder,null);assert.equal(f.capture.stops,0);f.client.stop();
});

test('human calls share one request_id per user intent but a new turn creates another',async()=>{
  const f=fixture();ready(f.client);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'call-first'},0);
  f.client.handleEvent({type:'input_audio_buffer.speech_stopped'},0);
  done(f.client,{name:'call_waiter',call_id:'human-1',arguments:'{"reason":"Solicitou garçom"}'},'completed','r-human-1');
  await f.client.toolQueue;
  done(f.client,{name:'call_waiter',call_id:'human-duplicate',arguments:'{"reason":"Solicitou garçom"}'},'completed','r-human-duplicate');
  await f.client.toolQueue;
  assert.equal(f.actions[0].args.request_id,f.actions[1].args.request_id);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'call-second'},0);
  f.client.handleEvent({type:'input_audio_buffer.speech_stopped'},0);
  done(f.client,{name:'call_waiter',call_id:'human-again',arguments:'{"reason":"Reforçou solicitação"}'},'completed','r-human-again');
  await f.client.toolQueue;
  assert.notEqual(f.actions[0].args.request_id,f.actions[2].args.request_id);f.client.stop();
});

test('a late valid final in the current turn authorizes confirmation after bounded waiting',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=closingFixture({onAction:async()=>acceptedOrder()});
  f.client.reviewedOnTurn=0;
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'late-valid-confirmation'},0);
  f.client.handleEvent({type:'input_audio_buffer.speech_stopped'},0);
  done(f.client,{name:'confirm_order',call_id:'late-approve',arguments:'{"revision":2,"confirmed":true}'});
  await Promise.resolve();assert.equal(f.client.closingOrder,null);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'late-valid-confirmation',transcript:'Pode enviar o pedido.'},0);
  t.mock.timers.tick(100);await f.client.toolQueue;
  assert.ok(f.client.closingOrder);f.client.stop();
});

test('bounded confirmation wait rejects a stale final after a newer user turn begins',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=fixture();ready(f.client);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'old-approval'},0);
  const waiting=f.client.waitForCurrentTranscript(f.client.latestUserTurn,0);
  f.client.handleEvent({type:'input_audio_buffer.speech_started',item_id:'new-correction'},0);
  f.client.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'old-approval',transcript:'Pode enviar.'},0);
  t.mock.timers.tick(100);assert.equal(await waiting,'');assert.equal(f.client.latestUserText,'');f.client.stop();
});

// Server-side ASR configuration is covered by server/tests against the Python backend.

function newCapture(deviceId = 'configured-microphone') {
  const track = {enabled:true,readyState:'live',stops:0,getSettings:()=>({deviceId}),stop(){this.stops++;this.readyState='ended'}};
  return {track,stream:{getTracks:()=>[track],getAudioTracks:()=>[track]}};
}
const voiceEvent = (client,event) => client.handleEvent(event,client.generation);
function clearAcknowledged(client) { voiceEvent(client,{type:'input_audio_buffer.cleared'}); }
async function resumeMicrophone(client) {
  const pending=client.setMicrophoneEnabled(true);
  clearAcknowledged(client);await tick();
  clearAcknowledged(client);await pending;
}

test('microphone starts off and only reports on after live capture is attached and channel opens',async()=>{
  let calls=0;const capture=newCapture();
  const env=environment({media:async()=>{calls++;return capture.stream}});const f=fixture();
  try {
    assert.equal(f.client.microphoneState,'off');assert.equal(calls,0);
    const started=f.client.toggleMicrophone();
    assert.equal(f.client.microphoneState,'starting');assert.equal(f.microphoneStates.includes('on'),false);
    await started;
    assert.equal(calls,1);assert.equal(f.client.microphoneState,'on');
    assert.equal(env.peers[0].senders[0].track,capture.track);assert.equal(capture.track.enabled,true);
    assert.deepEqual(f.microphoneStates,['starting','on']);
  } finally {f.client.stop();env.restore();}
});

test('mute stops and detaches capture immediately without closing peer or clearing Bia playback',async()=>{
  const env=environment();const f=fixture();
  try {
    await f.client.start();const peer=env.peers[0];
    voiceEvent(f.client,{type:'response.created',response:{id:'valid-answer'}});
    voiceEvent(f.client,{type:'output_audio_buffer.started',response_id:'valid-answer'});
    const before=peer.channel.sent.length;
    const muted=f.client.toggleMicrophone();
    assert.equal(env.track.readyState,'ended');assert.equal(env.track.enabled,false);
    assert.equal(peer.senders[0].track,null);assert.equal(f.client.microphoneState,'off');
    await muted;
    assert.equal(peer.closed,false);assert.equal(f.client.activeResponse,'valid-answer');assert.equal(f.client.outputPlaying,true);
    const sent=peer.channel.sent.slice(before);
    assert.equal(sent.filter(e=>e.type==='input_audio_buffer.clear').length,1);
    assert.equal(sent.find(e=>e.type==='session.update').session.audio.input.turn_detection,null);
    assert.ok(!sent.some(e=>['input_audio_buffer.commit','output_audio_buffer.clear','response.cancel','response.create'].includes(e.type)));
  } finally {f.client.stop();env.restore();}
});

test('unmute clears late RTP before attaching a fresh track and preserves exact configured device and echo constraints',async()=>{
  const captures=[newCapture('usb-selected-by-browser'),newCapture('usb-selected-by-browser')],constraints=[];
  const env=environment({media:async options=>{constraints.push(options);return captures[constraints.length-1].stream}});const f=fixture();
  try {
    await f.client.start();const peer=env.peers[0];
    const serverVad={type:'server_vad',threshold:0.61,prefix_padding_ms:420,silence_duration_ms:1000,create_response:true,interrupt_response:true};
    voiceEvent(f.client,{type:'session.created',session:{audio:{input:{turn_detection:serverVad}}}});
    await f.client.setMicrophoneEnabled(false);
    const pending=f.client.setMicrophoneEnabled(true);await tick();
    assert.equal(constraints.length,1);assert.equal(peer.senders[0].track,null);
    clearAcknowledged(f.client);await tick();
    assert.equal(constraints.length,2);assert.equal(captures[1].track.enabled,false);
    assert.equal(peer.senders[0].track,null);assert.equal(f.client.microphoneState,'starting');
    clearAcknowledged(f.client);await pending;
    assert.equal(peer.senders[0].track,captures[1].track);assert.equal(captures[1].track.enabled,true);
    assert.equal(captures[0].track.readyState,'ended');assert.equal(f.client.microphoneState,'on');
    assert.deepEqual(constraints[1],{audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true,deviceId:{exact:'usb-selected-by-browser'}},video:false});
    assert.deepEqual(peer.channel.sent.filter(e=>e.type==='session.update').at(-1).session.audio.input.turn_detection,serverVad);
    assert.equal(peer.channel.sent.filter(e=>e.type==='input_audio_buffer.clear').length,2);
    assert.equal(peer.channel.sent.filter(e=>e.type==='input_audio_buffer.commit').length,0);
  } finally {f.client.stop();env.restore();}
});

test('second click during permission prompt leaves the connection open with microphone off',async()=>{
  let resolveMedia;const capture=newCapture();
  const env=environment({media:()=>new Promise(resolve=>{resolveMedia=resolve})});const f=fixture();
  try {
    const started=f.client.start();await tick();
    await f.client.toggleMicrophone();assert.equal(f.client.microphoneState,'off');
    resolveMedia(capture.stream);await started;
    assert.equal(capture.track.readyState,'ended');assert.equal(env.peers[0].closed,false);
    assert.equal(env.peers[0].senders[0].track,null);assert.equal(f.client.microphoneState,'off');
    assert.equal(f.microphoneStates.includes('on'),false);assert.equal(f.errors.length,0);
  } finally {f.client.stop();env.restore();}
});

test('rapid off-on-off while permission is pending cannot create duplicate captures or resurrect audio',async()=>{
  let resolveMedia,calls=0;const capture=newCapture();
  const env=environment({media:()=>{calls++;return new Promise(resolve=>{resolveMedia=resolve})}});const f=fixture();
  try {
    const started=f.client.start();await tick();
    await f.client.toggleMicrophone();const resumed=f.client.toggleMicrophone();await f.client.toggleMicrophone();
    resolveMedia(capture.stream);await Promise.all([started,resumed]);
    assert.equal(calls,1);assert.equal(capture.track.readyState,'ended');
    assert.equal(f.client.microphoneState,'off');assert.equal(env.peers[0].closed,false);
    assert.equal(env.peers[0].senders[0].track,null);
  } finally {f.client.stop();env.restore();}
});

test('a rejected capture reports no false success and keeps an established response alive',async()=>{
  let calls=0;const capture=newCapture();
  const env=environment({media:async()=>{if(calls++)throw new DOMException('blocked','NotAllowedError');return capture.stream}});const f=fixture();
  try {
    await f.client.start();voiceEvent(f.client,{type:'response.created',response:{id:'continuing-answer'}});
    voiceEvent(f.client,{type:'output_audio_buffer.started',response_id:'continuing-answer'});
    await f.client.setMicrophoneEnabled(false);clearAcknowledged(f.client);
    await assert.rejects(f.client.setMicrophoneEnabled(true),/Permita o acesso/);
    assert.equal(f.client.microphoneState,'off');assert.equal(env.peers[0].closed,false);
    assert.equal(f.client.outputPlaying,true);assert.equal(f.microphoneStates.filter(s=>s==='on').length,1);
  } finally {f.client.stop();env.restore();}
});

test('mute discards unfinished speech, late commit and transcription without executing a partial order',async()=>{
  const f=fixture();const sent=ready(f.client);
  voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'partial-order'});
  voiceEvent(f.client,{type:'conversation.item.input_audio_transcription.delta',item_id:'partial-order',delta:'quero um'});
  await f.client.setMicrophoneEnabled(false);
  voiceEvent(f.client,{type:'input_audio_buffer.speech_stopped',item_id:'partial-order'});
  voiceEvent(f.client,{type:'input_audio_buffer.committed',item_id:'partial-order'});
  voiceEvent(f.client,{type:'conversation.item.input_audio_transcription.completed',item_id:'partial-order',transcript:'quero um clássico'});
  voiceEvent(f.client,{type:'response.created',response:{id:'partial-response'}});
  done(f.client,{name:'add_item',call_id:'partial-add',arguments:'{"product_id":"classic","quantity":1}'},'completed','partial-response');
  await f.client.toolQueue;
  assert.equal(f.actions.length,0);assert.equal(f.client.latestUserText,'');assert.equal(f.client.latestUserFinal,false);
  assert.equal(sent.filter(e=>e.type==='conversation.item.delete'&&e.item_id==='partial-order').length,1);
  assert.equal(sent.filter(e=>e.type==='input_audio_buffer.commit').length,0);
  const rejectedOutput=sent.find(e=>e.type==='conversation.item.create'&&e.item.call_id==='partial-add');
  assert.match(JSON.parse(rejectedOutput.item.output).error,/Nenhuma ação foi executada/);
  assert.equal(sent.filter(e=>e.type==='response.create').length,0);
  assert.equal(f.messages.at(-1).interrupted,true);assert.ok(!f.messages.some(m=>m.text==='quero um clássico'));
  f.client.stop();
});

test('a commit callback before mute is still discarded unless natural speech-stopped was also received',async()=>{
  for(const stopped of [false,true]) {
    const f=fixture();ready(f.client);
    voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'committed-turn'});
    if(stopped)voiceEvent(f.client,{type:'input_audio_buffer.speech_stopped',item_id:'committed-turn'});
    voiceEvent(f.client,{type:'input_audio_buffer.committed',item_id:'committed-turn'});
    await f.client.setMicrophoneEnabled(false);
    voiceEvent(f.client,{type:'conversation.item.input_audio_transcription.completed',item_id:'committed-turn',transcript:'Quero uma água.'});
    voiceEvent(f.client,{type:'response.created',response:{id:'committed-response'}});
    done(f.client,{name:'add_item',call_id:'committed-add',arguments:'{"product_id":"water","quantity":1}'},'completed','committed-response');
    await f.client.toolQueue;
    assert.equal(f.actions.length,stopped?1:0);assert.equal(f.client.latestUserFinal,stopped);
    f.client.stop();
  }
});

test('muting between response completion and queued action blocks tools from the unfinished audio turn',async()=>{
  const f=fixture();ready(f.client);
  voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'queued-partial'});
  voiceEvent(f.client,{type:'response.created',response:{id:'queued-response'}});
  done(f.client,{name:'add_item',call_id:'queued-add',arguments:'{"product_id":"classic","quantity":1}'},'completed','queued-response');
  await f.client.setMicrophoneEnabled(false);await f.client.toolQueue;
  assert.equal(f.actions.length,0);f.client.stop();
});

test('muting during the confirmation transcript wait cannot turn a late sim into an order',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=fixture();ready(f.client);
  voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'partial-confirm'});
  voiceEvent(f.client,{type:'response.created',response:{id:'confirmation-response'}});
  done(f.client,{name:'confirm_order',call_id:'confirm-after-mute',arguments:'{"revision":2,"confirmed":true}'},'completed','confirmation-response');
  await Promise.resolve();await f.client.setMicrophoneEnabled(false);
  voiceEvent(f.client,{type:'conversation.item.input_audio_transcription.completed',item_id:'partial-confirm',transcript:'Sim, pode enviar.'});
  t.mock.timers.tick(100);await f.client.toolQueue;
  assert.equal(f.actions.length,0);assert.equal(f.client.closingOrder,null);f.client.stop();
});

test('late speech first observed while muted cannot borrow the last valid turn to execute a tool',async()=>{
  const f=fixture();const sent=ready(f.client);
  f.client.latestUserTurn=2;
  await f.client.setMicrophoneEnabled(false);
  voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'late-rtp'});
  voiceEvent(f.client,{type:'input_audio_buffer.committed',item_id:'late-rtp'});
  voiceEvent(f.client,{type:'response.created',response:{id:'late-rtp-response'}});
  done(f.client,{name:'clear_cart',call_id:'late-clear',arguments:'{}'},'completed','late-rtp-response');
  await f.client.toolQueue;
  assert.equal(f.actions.length,0);assert.ok(sent.some(e=>e.type==='response.cancel'&&e.response_id==='late-rtp-response'));
  f.client.stop();
});

test('muting a new partial does not invalidate a previous valid queued action or its continuation',async()=>{
  const f=fixture();const sent=ready(f.client);
  voiceEvent(f.client,{type:'response.created',response:{id:'previous-valid-response'}});
  voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'new-unfinished'});
  done(f.client,{name:'get_order_status',call_id:'valid-status',arguments:'{}'},'completed','previous-valid-response');
  await f.client.setMicrophoneEnabled(false);await f.client.toolQueue;
  assert.equal(f.actions.length,1);assert.equal(f.actions[0].name,'get_order_status');
  assert.equal(sent.filter(e=>e.type==='response.create').length,1);
  voiceEvent(f.client,{type:'response.created',response:{id:'valid-continuation'}});
  assert.ok(!sent.some(e=>e.type==='response.cancel'&&e.response_id==='valid-continuation'));
  f.client.stop();
});

test('cleanup acknowledgement timeout keeps capture off and the connection alive',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const env=environment();const f=fixture();
  try {
    await f.client.start();await f.client.setMicrophoneEnabled(false);
    const resumed=f.client.setMicrophoneEnabled(true);
    await new Promise(setImmediate);t.mock.timers.tick(5000);
    await assert.rejects(resumed,/limpeza do áudio/);
    assert.equal(f.client.microphoneState,'off');assert.equal(env.peers[0].closed,false);
    assert.equal(env.peers[0].senders[0].track,null);
  } finally {f.client.stop();env.restore();}
});

test('reactivation ignores old ASR and captures only from a new track',async()=>{
  const captures=[newCapture(),newCapture()];let index=0;
  const env=environment({media:async()=>captures[index++].stream});const f=fixture();
  try {
    await f.client.start();
    voiceEvent(f.client,{type:'response.created',response:{id:'greeting'}});
    voiceEvent(f.client,{type:'response.done',response:{id:'greeting',status:'completed',output:[]}});
    voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'old-partial'});
    await f.client.setMicrophoneEnabled(false);
    voiceEvent(f.client,{type:'input_audio_buffer.committed',item_id:'old-partial'});
    await resumeMicrophone(f.client);
    voiceEvent(f.client,{type:'input_audio_buffer.speech_started',item_id:'new-complete'});
    voiceEvent(f.client,{type:'conversation.item.input_audio_transcription.completed',item_id:'old-partial',transcript:'sim pode enviar'});
    assert.equal(f.client.latestUserText,'');
    voiceEvent(f.client,{type:'input_audio_buffer.speech_stopped',item_id:'new-complete'});
    voiceEvent(f.client,{type:'input_audio_buffer.committed',item_id:'new-complete'});
    voiceEvent(f.client,{type:'conversation.item.input_audio_transcription.completed',item_id:'new-complete',transcript:'Quero ver o cardápio.'});
    assert.equal(f.client.latestUserText,'Quero ver o cardápio.');
    assert.equal(captures[0].track.readyState,'ended');assert.equal(captures[1].track.enabled,true);
    assert.equal(env.peers[0].senders.length,1);assert.equal(env.peers[0].senders[0].track,captures[1].track);
    assert.ok(!f.messages.some(m=>m.text==='sim pode enviar'));
  } finally {f.client.stop();env.restore();}
});
