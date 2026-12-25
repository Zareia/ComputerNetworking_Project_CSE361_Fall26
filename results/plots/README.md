# RJDAP measurement figures

[Download the six-page PDF](graphs/Team19-graphs.pdf) or open [RJDAP.html](RJDAP.html) locally to replay the 25 recorded runs, compare profiles and inspect the graphs. From the live dashboard, select **Replay & compare** or **Report graphs**.

| Figure | Report use | Files |
|---|---|---|
| 1. Completion time | Compare each scenario with baseline | [PNG](graphs/01-completion.png) · [SVG](graphs/01-completion.svg) |
| 2. Tasks reassigned | Explain recovery after Worker 1 stops | [PNG](graphs/02-reassignments.png) · [SVG](graphs/02-reassignments.svg) |
| 3. Duplicate results dropped | Distinguish repeated receipts from completed work | [PNG](graphs/03-duplicates.png) · [SVG](graphs/03-duplicates.svg) |
| 4. Worker idle time | Compare worker utilization across profiles | [PNG](graphs/04-idle.png) · [SVG](graphs/04-idle.svg) |
| 5. Network loss vs. reassignment | Compare the two measured loss settings | [PNG](graphs/05-loss-vs-reassignment.png) · [SVG](graphs/05-loss-vs-reassignment.svg) |
| 6. Distribution of accepted results | Show how the surviving workers divide the queue | [PNG](graphs/06-worker-distribution.png) · [SVG](graphs/06-worker-distribution.svg) |

## Evidence and interpretation

These figures use Team 19's recorded measurements at revision `ba1464b8736cca8ec4498bd1aa4c20edcacb2573`. They exclude new GUI demo runs. Each profile has five runs of 1,000 tasks. [runs.csv](runs.csv) lists the individual measurements. [statistics.csv](statistics.csv) gives minima, medians and maxima. [sources.json](sources.json) records the input filenames and digests.

- Baseline median completion time was 1,378.2 ms. Worker failure raised it to 1,674.5 ms, with two reassignments per run.
- At the recorded 10% network loss setting, median completion time rose to 7,389.3 ms and the median number of duplicate replies dropped was 105. Both measured network loss settings had zero reassignments. Two settings cannot establish a trend beyond those observations.
- The 150 ms outbound delay profile had the longest median completion time at 19,670.5 ms. Application-level loss is a separate, additional profile.
- A killed worker has no final idle-time report, so the crash mean covers three surviving workers. Server packet logs still show results accepted before the crash. Completion counts alone do not establish serial execution.

## Reproduce

Run from the repository root with Python 3.10+ and a new destination directory.

```sh
python3 -I -B -S analysis/plot_results.py results rebuilt-figures
```

The script reads existing CSV files and writes the PDF, SVGs, tables, manifest and offline replay. The PNGs are high-resolution exports for inserting in a document. They are separate from the standard-library build. Use `--graphs-only` to omit the HTML. A local results directory is labeled as local records. A GitHub snapshot ZIP supplied as the first argument uses the archive's commit identifier.
