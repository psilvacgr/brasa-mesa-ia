import {defineConfig, type Plugin} from 'vite';
import react from '@vitejs/plugin-react';
import {readFileSync, realpathSync, statSync} from 'node:fs';
import {resolve, sep} from 'node:path';
import {fileURLToPath, URL} from 'node:url';

function reviewedPublicAssets(): Plugin {
  const root = realpathSync(fileURLToPath(new URL('.', import.meta.url)));
  return {
    name: 'reviewed-public-assets',
    apply: 'build',
    generateBundle() {
      // Vite's dependency report covers JavaScript modules. The compiled stylesheet also contains Tailwind CSS.
      this.emitFile({type: 'asset', fileName: 'TAILWIND-LICENSE.txt', source: readFileSync(resolve(root, 'node_modules/tailwindcss/LICENSE'))});
      const files = readFileSync(resolve(root, 'scripts/release-files.txt'), 'utf8').split(/\r?\n/);
      for (const relative of files.filter(name => name === 'LICENSE' || name.startsWith('public/'))) {
        const filename = resolve(root, relative);
        const isLicense = relative === 'LICENSE';
        if ((!isLicense && !filename.startsWith(resolve(root, 'public') + sep)) ||
            realpathSync(filename) !== filename || !statSync(filename).isFile()) {
          throw new Error('Arquivo público inválido no manifesto de distribuição.');
        }
        const fileName = isLicense ? 'LICENSE.txt' : relative.slice('public/'.length);
        this.emitFile({type: 'asset', fileName, source: readFileSync(filename)});
      }
    },
  };
}

export default defineConfig({
  root: fileURLToPath(new URL('./web', import.meta.url)),
  publicDir: fileURLToPath(new URL('./public', import.meta.url)),
  plugins: [react(), reviewedPublicAssets()],
  resolve: {alias: {'@': fileURLToPath(new URL('.', import.meta.url))}},
  server: {allowedHosts: ['terminal.local', 'localhost'], proxy: {'/api': {target: 'http://127.0.0.1:8080', changeOrigin: false}}},
  build: {outDir: fileURLToPath(new URL('./dist', import.meta.url)), emptyOutDir: true, manifest: true, license: {fileName: 'THIRD-PARTY-NOTICES.md'}, copyPublicDir: false, target: 'es2022', sourcemap: false},
});
