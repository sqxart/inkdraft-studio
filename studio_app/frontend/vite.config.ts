import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import ts from 'typescript'

const runtimeEnv = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env
const inProcessTs = runtimeEnv?.VITE_INPROCESS_TS === '1'

export default defineConfig(({ command }) => ({
  // 常规环境使用标准 Vite + React 生产压缩构建；受限沙箱可设 VITE_INPROCESS_TS=1 单进程编译。
  plugins: inProcessTs && command === 'build'
    ? [{
        name: 'studio-typescript-inprocess',
        enforce: 'pre',
        transform(code: string, id: string) {
          if (id.includes('/node_modules/') && code.includes('process.env.NODE_ENV')) {
            return { code: code.replaceAll('process.env.NODE_ENV', '"production"'), map: null }
          }
          if (!/\.tsx?$/.test(id)) return
          const result = ts.transpileModule(code, {
            fileName: id,
            compilerOptions: {
              target: ts.ScriptTarget.ES2022,
              module: ts.ModuleKind.ESNext,
              jsx: ts.JsxEmit.ReactJSX,
            },
          })
          return { code: result.outputText, map: null }
        },
      }]
    : [react()],
  esbuild: inProcessTs && command === 'build' ? false : undefined,
  resolve: { preserveSymlinks: true },
  build: {
    target: 'esnext',
    minify: inProcessTs ? false : 'esbuild',
    cssMinify: inProcessTs ? false : true,
  },
  server: { port: 5173, strictPort: true, proxy: { '/api': 'http://127.0.0.1:8775' } },
}))
