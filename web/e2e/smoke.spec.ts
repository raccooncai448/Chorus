// End-to-end smoke test (SPEC 8.7). `make e2e` builds the web app and starts the
// server in mock mode on :8000 before running this; set CHORUS_BASE_URL to point
// it elsewhere.
import { expect, test, type Page } from '@playwright/test';

const SCENARIO = 'worked_example';
const TRACE = 'worked_example.mock';

async function expectFinishedRun(page: Page) {
  // Replies live in threads under their root message: three threads holding five replies
  // (four from Chorus, plus Carol's "include ETH too", a reply to Alice's message).
  const toggles = page.getByTestId('thread-toggle');
  await expect(toggles).toHaveCount(3);
  await expect
    .poll(async () => (await toggles.evaluateAll((els) => els.map((el) => Number(el.getAttribute('data-count'))))).reduce((a, b) => a + b, 0))
    .toBe(5);
  const all = page.getByTestId('threads-toggle-all');
  if ((await all.getAttribute('data-open')) === null) {
    // collapsed: only the six top-level messages are rows in the main chat
    await expect(page.getByTestId('msg-human')).toHaveCount(6);
    await expect(page.getByTestId('msg-agent')).toHaveCount(0);
    await all.click();
  }
  await expect(page.getByTestId('msg-human')).toHaveCount(7);
  await expect(page.getByTestId('msg-agent')).toHaveCount(4);
  await expect(page.getByTestId('mark-stale')).toHaveCount(1);
  await expect(page.getByTestId('correction-badge')).toHaveCount(1);
}

test('worked_example: mock run from the UI, then the recorded trace in replay', async ({ page }) => {
  await page.goto('/');

  // ---- empty state ----
  await expect(page.getByTestId('chat-empty')).toContainText('Pick a scenario and press Run, or type a message');
  await expect(page.getByTestId('mode-badge')).toHaveAttribute('data-mode', 'MOCK');

  // ---- run worked_example in mock mode at speed 8 ----
  const scenario = page.getByTestId('scenario-select');
  await expect(scenario.locator(`option[value="${SCENARIO}"]`)).toBeAttached();
  await scenario.selectOption(SCENARIO);
  await page.getByTestId('mode-select').selectOption('mock');
  await page.getByTestId('speed-select').selectOption('8');
  await expect(page.getByTestId('serial-checkbox')).not.toBeChecked();
  await page.getByTestId('run-button').click();
  await expect(page.getByTestId('metrics-bar')).toHaveCount(0);

  await expect(page.getByTestId('run-status')).toHaveAttribute('data-status', 'finished', { timeout: 30_000 });
  // threads start collapsed: no reply, from Chorus or a person, is a row in the main chat
  await expect(page.getByTestId('msg-agent')).toHaveCount(0);
  await expect(page.getByTestId('msg-human')).toHaveCount(6);

  await expectFinishedRun(page);
  // exactly one stale refusal, and it is on R1's row
  await expect(page.getByTestId('timeline-row-R1').getByTestId('mark-stale')).toHaveCount(1);
  // the refusal banner is gone once R1 was answered
  await expect(page.getByTestId('stale-banner')).toHaveCount(0);

  // the board row for R1 shows equal version and posted values
  const r1 = page.getByTestId('board-row-R1');
  const version = await r1.getByTestId('board-version').getAttribute('data-value');
  const posted = await r1.getByTestId('board-posted').getAttribute('data-value');
  expect(version).toBeTruthy();
  expect(posted).toBe(version);
  expect((await r1.getByTestId('board-posted').innerText()).trim()).toBe((await r1.getByTestId('board-version').innerText()).trim());
  await expect(r1.getByTestId('owes-reply')).toHaveCount(0);

  // ---- replay the recorded trace ----
  await page.getByTestId('tab-replay').click();
  await expect(page.getByTestId('mode-badge')).toHaveAttribute('data-mode', 'REPLAY');
  const traces = page.getByTestId('trace-select');
  await expect(traces.locator(`option[value="${TRACE}"]`)).toBeAttached();
  await traces.selectOption(TRACE);
  const scrubber = page.getByTestId('scrubber');
  await expect(scrubber).toBeEnabled();

  // scrub to the end: the same counts as the run
  await scrubber.focus();
  await scrubber.press('End');
  await expectFinishedRun(page);
  const rr1 = page.getByTestId('board-row-R1');
  expect(await rr1.getByTestId('board-posted').getAttribute('data-value')).toBe(await rr1.getByTestId('board-version').getAttribute('data-value'));

  // scrub to the start: an empty chat
  await scrubber.press('Home');
  await expect(page.getByTestId('msg-human')).toHaveCount(0);
  await expect(page.getByTestId('msg-agent')).toHaveCount(0);
  await expect(page.getByTestId('mark-stale')).toHaveCount(0);
  await expect(page.getByTestId('chat-empty')).toBeVisible();

  // and back to the end again
  await scrubber.press('End');
  await expectFinishedRun(page);
});
