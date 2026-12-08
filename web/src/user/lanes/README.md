# Lanes

A live timeline in the Activity panel: one bar per main agent, coloured by what it is doing.

- `fold.ts`: pure fold of the event stream into lanes, plus selectors. `store.ts`: its own small
  store, fed by the chat store's generic `onEvents` tap. `Lanes.tsx` + `lanes.css`: the view.
- To switch it off: set `LANES_ENABLED = false` in `index.ts` (the tab disappears).
- To remove it: delete this directory, then delete the lines marked `// lanes` in
  `../ActivityPanel.tsx` (the import, the `useLanesTab` and `lanes` lines, the two JSX lines for the
  tab bar and the view, and put the `<aside>` width and the Agents `<div>` class back to plain strings).
- `onEvents` in `../store.ts` is generic and harmless to keep; remove it too if nothing else uses it.
