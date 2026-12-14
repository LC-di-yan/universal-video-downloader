import { defineConfig } from '@playwright/test'

const python = (process.env.TEST_PYTHON || 'python').replace(/\\/g, '/')
const executablePath = process.env.TEST_CHROMIUM_PATH || undefined

export default defineConfig({
  testDir: './tests/browser',
  workers: 1,
  retries: 0,
  timeout: 40000,
  use: { baseURL: 'http://127.0.0.1:5179', launchOptions: { executablePath }, trace: 'retain-on-failure' },
  webServer: [
    {
      command: '"' + python + '" -B tests/browser_fixture.py',
      cwd: '../backend', url: 'http://127.0.0.1:8190/api/ready', timeout: 20000,
    },
    {
      command: 'npm run preview -- --port 5179 --strictPort',
      url: 'http://127.0.0.1:5179/', timeout: 20000,
      env: { VIDEO_API_TARGET: 'http://127.0.0.1:8190' },
    },
  ],
})
