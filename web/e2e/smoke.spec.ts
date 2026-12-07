// Smoke test of the chat view against the server in mock mode (see `make e2e`); no API key needed.
import { expect, test } from '@playwright/test';

test('the chat view loads at /', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByTestId('user-view')).toBeVisible();
  await expect(page.getByRole('heading', { level: 1 })).toContainText('trading-desk');
  const activity = page.getByTestId('activity-button');
  await expect(activity).toBeVisible();
  await expect(activity).toHaveAttribute('aria-pressed', 'false');
  await activity.click();
  await expect(page.getByTestId('activity-panel')).toBeVisible();
});
