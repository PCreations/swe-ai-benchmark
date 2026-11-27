import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// L'application est servie sous /app/ par le même serveur que l'API.
export default defineConfig({ base: '/app/', plugins: [react()], build: { outDir: 'dist', emptyOutDir: true } })
