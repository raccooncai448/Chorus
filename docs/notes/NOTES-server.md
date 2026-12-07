# NOTES-server: choices made where the spec was open (API, player, CLI, traces)

Each line is a decision plus its reason, for folding into WRITEUP.md.

## ScenarioPlayer (src/chorus/player.py; also importable as chorus.scenarios.ScenarioPlayer)
- **Lives in its own module.** It imports the engine, and `scenarios.py` is imported by parts of the engine; `chorus.scenarios.ScenarioPlayer` resolves lazily so the layout in spec 7 still holds.
- **`speed` divides message times and mock step durations, not the scripted router latency.** The spec lists only the first two. The stale race in `worked_example` and `stale_race` is a 0.1 s window on each side of the submission; divided by 16 it is 6 ms and real-clock timer jitter closed it in 4 of 12 runs. With the latency left at its scripted 0.2 s the refusal showed in 12 of 12 runs at 8x and at 16x.
- **A `live_after` trigger that can no longer fire is sent at quiescence.** If the model takes another path (for example it answers without the tool call a trigger waits for), the chat goes quiet with messages still pending. The player then sends the earliest pending one at once instead of hanging; the run still ends in `run_finished(quiescent)`.
- **Time cap.** A run that has not reached quiescence after the simulator's cap (scaled by speed) plus 30 s (mock) or 300 s (live) is closed with `run_finished(reason='time_cap')`.
- **`live.router: oracle` turns the rules off for that chat** and uses the scenario labels, with the LLM classifier as the fallback for typed, unlabelled messages. Agents stay real.
- **A live run with no LiveKit uses scripted brains and oracle labels.** This is what the `live_after` unit test runs: live timing, no network.
- **Multi-chat scenarios** create one chat per `chats:` entry; the API returns the first chat's id.
- **A mock scenario chat keeps the heuristic as the oracle's fallback**, so a message typed into a scenario run is classified (`method: heuristic`) and answered with the default script.

## API (src/chorus/api)
- **Validation errors are 400 with a string `detail`**, not FastAPI's 422 with a list, because the spec says errors are `{detail: string}`.
- **Live requests when live is unavailable are 409** with the probe's reason in `detail`. A scenario with `live_ok: false` run live is 400.
- **`GET /api/config` has one extra field, `live_detail`** (the probe result in words).
- **WebSocket ping.** Two layers: uvicorn's protocol ping every 15 s, and an application frame `{"type":"ping","t":...}` after 15 s without an event (it has no `eid`, which the web client already skips). The second works through proxies and in tests.
- **No gaps or duplicates on (re)connect**: the socket subscribes and reads the backlog with no await between the two, so each event is in exactly one of them.
- **Unknown chat on the WebSocket**: accepted, then closed with code 4404.
- **`eid` in the message response** is the eid of that message's `message_logged` event.
- **Kill returns 404** when the chat or a running agent of that id does not exist.
- **The model probe blocks startup** (two small calls, bounded by its own timeout) so `/api/config` is right from the first request. `chorus serve --mock` (used by `make e2e`) skips it.
- **Baselines are computed in the lifespan before the server accepts requests** (32 simulator runs, well under a second), so `/api/scenarios` never shows nulls for a scenario that has an answerable request. `cancel_midflight` has no answer, so its medians are null.
- **The fresh database is made in the lifespan** (the file is removed unless `--recover`), so it also holds under `--reload`.
- **Recovery (`--recover`)** restores each chat with factories chosen by the mode it started in. A recovered scenario chat has lost its player and bindings: it continues with the heuristic and default scripts, and gets no `run_finished`.
- **Static files**: `web/dist` is served at `/` when it exists (or `--static DIR`), unknown paths fall back to `index.html`, unknown `/api/*` paths are a JSON 404.
- **Traces** are read from `traces/` on each request (cached by mtime); `name` is the file stem, split at the last dot into scenario and tag.

## CLI and Makefile
- **`chorus record`** runs on a fresh in-memory engine (it never touches `data/chorus.db`), serialises each event as it is committed, writes the file, then runs the checker; exit status 1 on a violation or a run that did not end quiescent. It accepts the scenario as a positional or `--scenario`. `--tag` defaults to the mode, or `serial` with `--serial`.
- **`make record SERIAL=1 TAG=serial`** is how `burst.serial` was made; `SPEED=n` is passed through.
- **`make e2e`** picks a free port (override with `E2E_PORT`), starts `chorus serve --mock` with its own database `data/e2e.db`, waits for `/api/config`, runs Playwright with `CHORUS_BASE_URL`, and stops the server on exit. The server log is `data/e2e-server.log`.
- **`chorus serve`** has two extra flags: `--mock` and `--db PATH`.

## Recorded traces
- No scenario file needed tuning: with the shipped `live:` settings (TOOL_LATENCY_SCALE 2.0, SUBMIT_DELAY_S 1.5) two consecutive live runs of `worked_example` lasted 55.3 s and 55.2 s and both showed the fold (version 1 to 4 mid-work), the refusal (stamp 4, version 8) and the correction (stamp 10). The first is the committed trace.
- The refusal is not left to chance in live runs: the amendment is sent on `answer_drafted`, the submit delay holds the answer for 1.5 s, and the barrier makes the gate wait until that amendment is classified.

## Frontend changes made during integration
- `Transport.tsx`: a range input snaps to its 0.01 step, so pressing End stopped up to 10 ms before the end of a real trace and hid the last events (the correction at 29.905 s). Within one step of the end now means the end.
- `MetricsBar.tsx`: the simulated serial and concurrent medians are divided by the speed of a mock run, so they are on the same clock as the measured median beside them.
