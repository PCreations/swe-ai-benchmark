import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: 'cases',
  testMatch: /T\d{3}\.cases\.ts$/,
  fullyParallel: false,
  workers: 1,
  timeout: 45_000,
  reporter: [['json', { outputFile: process.env.ORACLE_REPORT ?? 'report.json' }]],
  use: {
    baseURL: process.env.APP_URL ?? 'http://localhost:3200',
    actionTimeout: 10_000,
    navigationTimeout: 15_000,
    // one browser lives through a whole shard: its GPU process grows without bound under software rendering
    launchOptions: { args: ['--disable-gpu'] },
  },
})
