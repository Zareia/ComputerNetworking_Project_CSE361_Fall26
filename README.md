# RJDAP — Reliable Job Dispatch & Aggregation Protocol

CSE361 Computer Networks, Fall 2026 — Project 2 (Distributed Fleet Defense)

The Command Hub distributes stateless sums over UDP to four workers. It accepts
one reply per task ID during a run and acknowledges repeated replies without
increasing the completion count. The stored baseline uses concurrent dispatch.
The [technical report](docs/report/technical_report.md) explains the observed
result order and the limits of this guarantee.

## Phase 3 documents

| Document | Contents | Files |
|---|---|---|
| Final Mini-RFC | Six pages with nine sections, state diagrams and a decoded packet trace | [PDF](docs/rfc/RJDAP-Mini-RFC.pdf) or [Markdown](docs/rfc/mini_rfc.md) |
| Technical report | Eight pages covering 25 runs and six plots | [PDF](docs/report/RJDAP-Technical-Report.pdf) or [Markdown](docs/report/technical_report.md) |
| Presentation | Ten slides with speaker notes in the PowerPoint edition | [PowerPoint](docs/slides/RJDAP-Presentation.pptx) or [PDF](docs/slides/RJDAP-Presentation.pdf) |

The [four-page core specification](docs/rfc/RJDAP-Core.pdf) follows the Project 2
limit on assignment page 5. The six-page Phase 3 edition follows page 9 and adds
two appendices to the same core.

## Live GUI and report figures

From the repository root on macOS or Linux, use Python 3.10+ to start the dashboard.

```sh
python3 -I -B -S gui/live.py --loopback-only
```

Choose **Run scenario** to start the server and all four workers, or **Start server** followed by **Start workers**.
Omit `--loopback-only` for the [multi-device LAN setup](gui/README.md).
Live runs use real UDP with a relay and write separate records to `gui/runs/`.
The loss and delay controls use application-level impairments. The original Linux netem experiments remain separate.

[Six figures (PDF)](results/plots/graphs/Team19-graphs.pdf) · [Source data, individual figures and reproduction](results/plots/README.md)

## Team

| Name | Student ID |
|------|------------|
| _name_ | _id_ |
| _name_ | _id_ |
| _name_ | _id_ |

Demo video links are in [README.txt](README.txt) (required by the LMS submission).

## Protocol summary

| Item | Value |
|------|-------|
| Transport | UDP only, server port 5000 |
| Header fields (required) | `Task_ID`, `Worker_ID`, `Attempt_Num`, `Payload_Checksum` |
| Message types | `WORKER_JOIN`, `JOIN_ACK`, `HEARTBEAT`, `TASK_DISPATCH`, `TASK_RESULT`, `ACK_RESULT`, `SHUTDOWN` |
| Max payload per packet | 512 bytes (task data larger than that is fragmented) |
| Worker pool / task queue | 4 workers, 1,000 tasks |
| Heartbeat / worker timeout | every 100 ms / 0.5 s of silence → tasks reassigned |
| Task re-send timeout | adaptive RTO = srtt + 4·rttvar, between 200 ms and 2 s |
| Result retransmission | 300 ms, doubling, at most 5 retries |

### Header (16 bytes, `struct` format `!BBIHHHI`)

| Offset | Field | Size | Description |
|--------|-------|------|-------------|
| 0 | `Version` | 1 B | protocol version (1) |
| 1 | `Msg_Type` | 1 B | 0 = WORKER_JOIN, 1 = JOIN_ACK, 2 = HEARTBEAT, 3 = TASK_DISPATCH, 4 = TASK_RESULT, 5 = ACK_RESULT, 6 = SHUTDOWN |
| 2 | `Task_ID` | 4 B | task identifier (0 when not task-related) |
| 6 | `Worker_ID` | 2 B | worker identifier (1–65535) |
| 8 | `Attempt_Num` | 2 B | how many times the server has sent this task |
| 10 | `Payload_Length` | 2 B | payload size in bytes (≤ 512) |
| 12 | `Payload_Checksum` | 4 B | CRC32 of the payload |

`TASK_DISPATCH` payloads start with a 2-byte fragment prefix (index, count).
Full specification: [docs/rfc/mini_rfc.md](docs/rfc/mini_rfc.md)

## Repository layout

```
src/rjdap/              protocol.py (header, encode/decode, fragmentation)
                        server.py, worker.py, logger.py (CSV packet logs + metrics)
                        test_protocol.py (encode/decode round-trip test)
scripts/run_experiment.py   runs one scenario N times and collects all evidence
scripts/run_baseline.sh     baseline scenario (5 runs)
scripts/run_experiments.sh  every scenario (5 runs each, needs sudo)
scripts/netem/              apply.sh / clear.sh — add and remove tc netem impairments
scripts/capture_pcap.sh     manual tcpdump capture
results/<scenario>/         evidence per scenario (see "Where the results are")
analysis/decode_pcap.py     prints RJDAP headers from a pcap
analysis/plot_results.py    builds report figures and the historical replay
results/plots/              report figures, statistics and replay of 25 stored runs
gui/                        live UDP dashboard and launcher
docs/                       proposal, Mini-RFC, report, slides, diagrams
```

## 1. Install (WSL2 Ubuntu)

Only the Python standard library is used. You need Python 3, `tc` (package `iproute2`)
and `tcpdump`:

```bash
sudo apt update
sudo apt install -y python3 iproute2 tcpdump
```

Open the project folder in WSL. Windows drives are under `/mnt/c`:

```bash
cd /mnt/c/Users/<you>/Documents/ASUENG/Fall26/compnet/ComputerNetworking_Project_CSE361_Fall26
```

## 2. Run it by hand (5 terminals)

```bash
cd src/rjdap
python3 server.py --tasks 1000            # terminal 1: waits for 4 workers
python3 worker.py 1                       # terminal 2
python3 worker.py 2                       # terminal 3
python3 worker.py 3                       # terminal 4
python3 worker.py 4                       # terminal 5
```

The server starts dispatching once 4 workers have joined. It prints the metrics when
all tasks are done, then sends `SHUTDOWN`, and the workers exit. Logs go to the current
folder unless you pass `--out <folder>`.

To see a crash by hand, press `Ctrl+C` in worker 1's terminal while it runs. The server
prints `Worker 1 timed out ... reassigning N task(s)` and finishes with workers 2–4.

Useful options: `server.py --tasks N --min-workers N --seed N`, and
`worker.py <id> --compute-ms 5`. Both take `--drop-rate 0.1`, which emulates 10% loss
inside the program and is for testing only.

Quick protocol test: `python3 test_protocol.py`

## 3. Run the test scenarios (automated)

From the repository root:

```bash
python3 scripts/run_experiment.py baseline          # 5 runs, no root needed
python3 scripts/run_experiment.py worker_crash      # kills worker 1 after 0.8 s
python3 scripts/run_experiment.py app_loss          # 10% loss emulated in the programs
sudo python3 scripts/run_experiment.py severe_loss  # tc netem loss 10%
sudo python3 scripts/run_experiment.py delayed_ack  # tc netem delay 150ms, server → workers
sudo ./scripts/run_experiments.sh                   # everything above
```

Options: `--runs 5 --tasks 1000 --seed 1 --iface lo --pcap-runs 2`. When the script
runs as root and `tcpdump` is installed, it captures a pcap for the first 2 runs. It
always removes netem when it finishes, even after an error.

Each run prints `PASS` or `FAIL` from automatic acceptance checks:

| Scenario | Impairment | Acceptance criteria checked |
|----------|------------|-----------------------------|
| baseline | none | 1000/1000 tasks, 0 wrong results, exactly 1000 executions, clean exit |
| worker_crash | `SIGKILL` worker 1 during execution | worker timed out, ≥1 task reassigned, 1000/1000 tasks, workers 2–4 exit cleanly |
| severe_loss | `netem loss 10%` | 1000/1000 tasks, duplicate suppression triggered, 0 wrong results |
| delayed_ack | `netem delay 150ms` on server outbound | 1000/1000 tasks, workers exit cleanly (bounded retries) |
| app_loss | `--drop-rate 0.1` (no root) | same as severe_loss |

## 4. netem by hand

All processes run on one machine and talk over loopback, so the interface is **`lo`**.
To run across machines, use the interface that carries the traffic. List the
interfaces with `ip -br link`; in WSL2 the external one is usually `eth0`.

```bash
# Severe Loss
sudo tc qdisc add dev lo root netem loss 10%

# Delayed ACKs: delay only packets sent FROM the server (UDP source port 5000)
sudo tc qdisc add dev lo root handle 1: prio
sudo tc qdisc add dev lo parent 1:3 handle 30: netem delay 150ms
sudo tc filter add dev lo parent 1:0 protocol ip u32 match ip protocol 17 0xff match ip sport 5000 0xffff flowid 1:3

# Check / remove
tc qdisc show dev lo
sudo tc qdisc del dev lo root
```

The same commands are in `scripts/netem/apply.sh <iface> loss10|delay150` and
`scripts/netem/clear.sh <iface>`.

## 5. Where the results are

```
results/<scenario>/summary.csv          one row per run: PASS/FAIL + all metrics
results/<scenario>/summary_stats.csv    min / median / max over the runs
results/<scenario>/run_N/
    run_info.txt                        what was done, when, exit codes, result
    server.log, worker_<id>.log         console output
    server_packets.csv                  every packet sent/received (timestamp, type, task, attempt…)
    worker_<id>_packets.csv
    server_metrics.csv                  total_completion_time_ms, reassigned_task_count, duplicate_results_dropped, …
    worker_<id>_metrics.csv             worker_idle_time_ms, result_retransmissions, …
    capture.pcap                        (runs 1–2, when run as root with tcpdump)
```

Open a pcap with Wireshark using the filter `udp.port == 5000`.

## Metrics

| Metric | Where | Description |
|--------|-------|-------------|
| `total_completion_time_ms` | server | first dispatch → last result accepted |
| `reassigned_task_count` | server | tasks taken from a timed-out worker and re-queued |
| `duplicate_results_dropped` | server | results that arrived again and were re-ACKed, not counted |
| `worker_idle_time_ms` | worker | time after registering not spent computing |
| `dispatch_retransmissions` | server | tasks re-sent because no result arrived within RTO |
| `result_retransmissions` | worker | results re-sent because no ACK arrived in time |

## Test status

Run on 2026-12-19 with `sudo ./scripts/run_experiments.sh` in WSL2 Ubuntu
(kernel 6.18.58.1-microsoft-standard-WSL2, Python 3.14.4, tcpdump), 5 runs each,
1,000 tasks, 4 workers, interface `lo`:

| Scenario | Result | Completion time (median) | Notes |
|---|---|---|---|
| baseline | **PASS 5/5** | 1.38 s | 0 duplicates, 0 retransmissions, 1000 executions |
| worker_crash | **PASS 5/5** | 1.67 s | worker 1 detected after ~0.50 s, 2 tasks reassigned |
| severe_loss (netem 10%) | **PASS 5/5** | 7.39 s | 95–125 duplicate results dropped, 0 wrong |
| delayed_ack (netem 150 ms) | **PASS 5/5** | 19.67 s | 0 result retransmissions, workers exit cleanly |
| app_loss (extra) | **PASS 5/5** | 6.95 s | 95–116 duplicate results dropped |

PCAPs: `results/<scenario>/run_1/capture.pcap` and `run_2/capture.pcap`. To print the
RJDAP headers from a pcap without Wireshark:

```bash
python3 analysis/decode_pcap.py results/severe_loss/run_1/capture.pcap --task 9
```

## Demo commands

```bash
sudo ./scripts/run_experiments.sh                       # re-run everything (~4 min)
python3 scripts/run_experiment.py worker_crash --runs 1 --pcap-runs 0  # quick run (overwrites run_1 logs)
cat results/worker_crash/run_1/server.log                # see the timeout + reassignment
python3 analysis/decode_pcap.py results/severe_loss/run_1/capture.pcap --task 9
```
