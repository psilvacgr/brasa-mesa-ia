import {cp, mkdir, rm, copyFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {build} from 'vite';
const root = new URL('../', import.meta.url);
// The same public UI is used by the server and the loopback Raspberry client.
await build({configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url))});
const target = new URL('raspberry/web/', root);
await rm(target, {recursive:true, force:true});
await mkdir(target, {recursive:true});
await cp(new URL('dist/', root), target, {recursive:true});
// Definitions belong only on the central backend, never in the Raspberry installer.
for (const file of ['personality.json', 'catalog.json', 'drink-options.json']) {
  await copyFile(new URL(`lib/mesa/${file}`,root),new URL(`server/${file==='drink-options.json'?'drink_options.json':file}`,root));
}
