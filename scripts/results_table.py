"""Print the README results table from real simulator runs: `uv run python scripts/results_table.py`."""
from chorus.scenarios import load_all
from chorus.sim import metrics


def f(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.2f}"


print("| Scenario | Requests | Serial median first reply (s) | Concurrent median (s) | Speed-up | Stale refused | Corrections |")
print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
for sc in sorted(load_all(), key=lambda s: s.name):
    serial, conc = metrics.baselines(sc)
    s, c = serial.median_first_reply_s, conc.median_first_reply_s
    sp = f"{s / c:.1f}x" if s and c else "n/a"
    print(f"| {sc.name} | {conc.requests} | {f(s)} | {f(c)} | {sp} | {conc.stale_verdicts} | {conc.corrections} |")
