// The live "Lanes" view. Everything for it lives in this directory; the only code outside
// is the tab in ../ActivityPanel.tsx (marked `// lanes`). See README.md for how to remove it.
import { useCallback, useEffect, useState } from 'react';
import { startLanes } from './store';

/** Set to false to hide the Lanes tab (the Activity panel is then exactly as it was). */
export const LANES_ENABLED = true;

export type PanelTab = 'agents' | 'lanes';
/** Width of the Activity panel while the Lanes tab is shown (narrower when the thread pane is open beside it). */
export const lanesPanelWidth = (threadOpen: boolean): string => (threadOpen ? 'w-[min(520px,36vw)]' : 'w-[min(760px,55vw)]');
const TAB_KEY = 'chorus.user.activityTab';

const saved = (): PanelTab => {
  try {
    return sessionStorage.getItem(TAB_KEY) === 'lanes' ? 'lanes' : 'agents';
  } catch {
    return 'agents';
  }
};

/** The panel's tab: the user's last choice (sessionStorage), except that a trace opens on Lanes. */
export function useLanesTab(trace: string | null): [PanelTab, (t: PanelTab) => void] {
  const [tab, setTab] = useState<PanelTab>(() => (trace !== null ? 'lanes' : saved()));
  useEffect(() => setTab(trace !== null ? 'lanes' : saved()), [trace]);
  const choose = useCallback((t: PanelTab) => {
    setTab(t);
    try {
      sessionStorage.setItem(TAB_KEY, t);
    } catch {
      /* storage unavailable: the choice lasts until reload */
    }
  }, []);
  return [LANES_ENABLED ? tab : 'agents', choose];
}

if (LANES_ENABLED) startLanes();

export { default as LanesView, LanesTabs } from './Lanes';
