import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: { include: ['src/**/*.spec.ts', 'web/src/**/*.spec.tsx'], environment: 'node' },
})
