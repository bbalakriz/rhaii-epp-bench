# Plain backend (round-robin vLLM) — gpt-oss-20b on 3x L4 (recovered from summary CSV)

Sweep: constant rate 0.5->8.0 rps, 180s/level, max_concurrency 128, variable-length summarization docs (1536+/-1024 in / 192+/-128 out), seed 42.
Caveat: node network was unstable during this window (same instability corrupted transfer streams) — see errored counts.

| level | ok/err | TTFT mean | p50 | p95 | p99 | TPOT mean | TPOT p95 | ITL mean | E2E mean | E2E p95 |
|---|---|---|---|---|---|---|---|---|---|---|
| constant@0.50 | 72/13 | 349 | 190 | 648 | 1194 | 21.3 | 28.7 | 19.7 | 4.51 | 7.63 |
| constant@1.00 | 139/30 | 400 | 259 | 720 | 814 | 26.4 | 35.2 | 24.2 | 4.46 | 9.60 |
| constant@2.00 | 280/56 | 443 | 290 | 873 | 1124 | 37.5 | 49.6 | 35.1 | 6.37 | 13.11 |
| constant@3.00 | 406/90 | 505 | 331 | 968 | 1242 | 48.9 | 62.8 | 46.2 | 8.46 | 17.77 |
| constant@4.00 | 539/115 | 643 | 397 | 1389 | 1913 | 65.0 | 86.5 | 61.5 | 10.75 | 22.76 |
| constant@6.00 | 772/175 | 920 | 524 | 1972 | 2510 | 98.1 | 124.0 | 93.3 | 16.81 | 34.73 |
| constant@8.00 | 828/182 | 1090 | 663 | 2228 | 2830 | 110.8 | 139.4 | 104.8 | 18.21 | 35.89 |

Percentiles from guidellm Percentiles ladder [0.1,1,5,10,25,50,75,90,95,99,99.9] (verified against guidellm 0.8.1 source, schemas/base/statistics.py).
Note: CSV Median column and ladder p50 disagree on this dataset (e.g. level0: 305 vs 190ms) — treat p50 with care; tail percentiles are consistent.

The llmd (gateway/EPP) phase of this cycle produced no surviving artifacts — its results sidecar had exited before copying and the bench pods were removed. llmd numbers must come from a rerun.

Full 405-column summary: plain-gpt-oss-20b-g6-xlarge.csv (md5-verified copy).
