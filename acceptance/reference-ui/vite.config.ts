import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The application is served under /app/ by the same server as the API.
export default defineConfig({ base: '/app/', plugins: [react()], build: { outDir: 'dist', emptyOutDir: true } })
