import { expect, test } from '@playwright/test'

test('the three applications are reachable', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('link', { name: 'Back-office' }).click()
  await expect(page.getByRole('heading', { name: 'Back-office' })).toBeVisible()
})

test('the clock can be moved in test mode', async ({ request }) => {
  const moved = await request.post('/api/__test/clock', { data: { now: '2030-01-15T09:00:00.000Z' } })
  expect((await moved.json()).now).toBe('2030-01-15T09:00:00.000Z')
})
