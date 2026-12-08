// LANES_ENABLED = false: the Activity panel has no tab bar and no lanes.
import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import ActivityPanel from '../ActivityPanel';
import { resetUserStore, useUser } from '../store';

vi.mock('./index', async (orig) => ({ ...(await orig<typeof import('./index')>()), LANES_ENABLED: false }));

it('hides the Lanes tab when the feature is switched off', () => {
  sessionStorage.setItem('chorus.user.activityTab', 'lanes');
  resetUserStore('c1');
  useUser.setState({ activityOpen: true, trace: 'test_parallel' });
  render(<ActivityPanel />);
  expect(screen.getByTestId('activity-panel').className).toContain('w-[320px]');
  expect(screen.queryByTestId('activity-tabs')).toBeNull();
  expect(screen.queryByTestId('lanes')).toBeNull();
  expect(screen.getByTestId('activity-empty')).toBeTruthy();
});
