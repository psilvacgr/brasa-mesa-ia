import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import ts from 'typescript';
const source=await fs.readFile(new URL('../lib/mesa/order-status.ts',import.meta.url),'utf8');
const code=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText;
const {mergeOrderStatus}=await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
const at='2026-10-30T10:00:00Z',later='2026-10-30T10:00:05Z';
const order=(id,number,status='received',updated_at=at)=>({id,number,status,updated_at});
test('a late empty read does not hide a newly confirmed order or roll back freshness',()=>{
 const current={orders:[order('new',2)],checked_at:later};
 assert.deepEqual(mergeOrderStatus(current,{orders:[],checked_at:at}),current);
});
test('a late kitchen response cannot regress a ready or delivered order',()=>{
 const current={orders:[order('one',1,'ready',later)],checked_at:later};
 const merged=mergeOrderStatus(current,{orders:[order('one',1,'preparing',at)],checked_at:later});
 assert.equal(merged.orders[0].status,'ready');
 const delivered=mergeOrderStatus(merged,{orders:[order('one',1,'delivered',later)],checked_at:later});
 assert.equal(mergeOrderStatus(delivered,current).orders[0].status,'delivered');
});
test('a query for one number preserves other known orders and sorts newest first',()=>{
 const current={orders:[order('new',2)],checked_at:at};
 const merged=mergeOrderStatus(current,{orders:[order('old',1,'delivered')],checked_at:later});
 assert.deepEqual(merged.orders.map(order=>order.number),[2,1]);assert.equal(merged.checked_at,later);
});
