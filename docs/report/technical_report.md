**Team 19, CSE361 Computer Networks, Fall 2026**


# Reliable job dispatch over UDP

## What happens when a worker or packet disappears?

The hub recorded one result for each of the 1,000 tasks in every run, for a total of 25,000 completions across 25 runs. All runs reported zero wrong sums. A worker crash moved two tasks to other workers in each trial. With 10% network loss, the hub instead suppressed a median of 105 repeated results without moving a single task.

The largest slowdown came from delaying every outbound server packet by 150 ms. Median completion time rose from 1.3782 s to 19.6705 s. The workers spent most of that interval waiting for new work, even though none retried a result.

### Experimental design

We used the recorded RJDAP version 1 experiments from Team 19’s results directory at revision ba1464b. The repository records Ubuntu under WSL2, kernel 6.18.58.1-microsoft-standard-WSL2, Python 3.14.4 and tcpdump on 19 December 2026. The hub and four Python worker processes exchanged UDP on loopback, with the hub at 127.0.0.1 port 5000. This topology isolates local protocol behavior. A physical LAN can introduce additional timing and loss.

Each run uses a seed from 1 through 5. Each queue contains 900 lists of 2 to 20 integers and 100 longer lists of 150 integers, one at every tenth ID. The worker waits 5 ms to model processing and returns the sum. The hub computes the expected sums in advance. Two outstanding tasks per worker allow eight assignments across the pool.

### Five runs per profile

| Profile | Condition applied to the same workload | Median time | Relative to baseline |
| --- | --- | --- | --- |
| Baseline | No added impairment | 1.3782 s | 1.00× |
| Worker crash | Kill worker 1 after 0.8 s | 1.6745 s | 1.21× |
| Network loss | 10% Linux netem loss on lo | 7.3893 s | 5.36× |
| Server delay | 150 ms on outbound UDP from port 5000 | 19.6705 s | 14.27× |
| Application loss | Extra control with 10% sender drops | 6.9451 s | 5.04× |

### How to read the measurements

We calculate one observation per run, sort the five values and report the lowest, third and highest. Each ratio divides a profile median by the baseline median. Ranges describe these five runs only. The GUI’s slower demonstration runs and relay impairments contribute no measurements to the six figures.

_Sources: CSE361 Project Description, pp. 1, 4–5 and 9. README.md, Test status. results/plots/runs.csv and statistics.csv. Each scenario has its own summary.csv and per-run logs._

## Queue completion and baseline order

The hub starts the queue timer once four workers have registered and stops it at the end of the dispatch loop. Registration and the three shutdown rounds lie outside this interval. We use total_completion_time_ms from server_metrics.csv and convert to seconds for Figure 1.

![completion](../../results/plots/graphs/01-completion.png)

### Why the baseline takes about 1.38 seconds

Four workers doing 250 tasks each at 5 ms per task give an idealized compute interval of 1.25 s. The observed median exceeds it by 128.2 ms. Socket processing, logging and scheduling all contribute to elapsed time. The 34.8 ms span between the fastest and slowest baseline is small relative to the 6.0111 s increase in median time under network loss.

### What “sequentially” means for these results

Every baseline recorded 1,000 completed IDs, 1,000 worker computations and zero duplicate receipts. The hub dispatched tasks 1 through 8 before the first reply in every run. In run 1, replies began with IDs 1, 3, 5, 7 and 2. Task 3 arrived at 1797692774.240723 Unix seconds, 4.988 ms before task 2.

A continuous queue with one accepted result per task fits the observations. Strictly ascending completion and a limit of one outstanding task both conflict with the logs. The assignment does not define which interpretation applies. Dispatch overlap alone cannot establish simultaneous CPU execution.

_Evidence: results/baseline/run_1/server_packets.csv, first dispatches and first five TASK_RESULT rows. See baseline/summary.csv and src/rjdap/server.py, lines 317–350._

## How the hub recovered two pending tasks

The crash experiment sent SIGKILL to worker 1 after 0.8 s. The hub checks two independent conditions. If the result timer expires, the hub retries with the same live worker. More than 500 ms without any accepted traffic from a worker makes the hub put its unfinished work back at the front of the queue.

![reassignments](../../results/plots/graphs/02-reassignments.png)

### Run 1, from silence to completion

The hub reported 504 ms of silence. It had sent tasks 427 and 431 to worker 1 three times each, counting the original dispatches. The fourth attempt for each went to a survivor. The following times use the server packet log’s Unix clock.

| Task | First owner | New owner | Fourth dispatch | Result received |
| --- | --- | --- | --- | --- |
| 427 | Worker 1 | Worker 4 | 1797692791.781789 | 1797692791.789655 |
| 431 | Worker 1 | Worker 3 | 1797692791.781647 | 1797692791.789332 |

### Checking the reassignment metric

The implementation increments reassigned_task_count at requeue time. We checked each ID for a subsequent dispatch to another worker. All ten requeues across five runs led to actual transfers. Two tasks moved every time, consistent with two occupied slots at failure. The crash raised the median by 296.3 ms. Other workers could keep computing during the silence interval, so the queue did not incur the full timeout as extra elapsed time.

_Evidence: results/worker_crash/run_1/server.log, run_info.txt and server_packets.csv lines 1340–2260. The counter increments in server.py, check_timeouts._

## Why a repeated result counts once

The 10% loss experiment applied netem to the loopback interface in both directions. Each run still finished with 1,000 distinct results. Workers retried results between 116 and 150 times per run. The hub saw 95 to 125 extra copies. A retry can supply the first delivered copy, so the two counts need not match.

![duplicates](../../results/plots/graphs/03-duplicates.png)

### A missing acknowledgment for task 9

In network loss run 1, the capture contains the same six-byte sum, 879915, twice. Both messages identify worker 1 and attempt 1. The hub’s send log records an ACK that is absent from the trace between them.

| PCAP record | Unix time (s) | Observed action |
| --- | --- | --- |
| 44 | 1797692809.780637 | The hub sends task 9 to worker 1. |
| 63 | 1797692809.791810 | Worker 1 returns 879915. |
| 254 | 1797692810.097779 | Worker 1 repeats the same reply after 305.969 ms. |
| 255 | 1797692810.098120 | The hub acknowledges the repeated result. |

The worker’s first retry interval is 300 ms. Its receive loop checks timers between other events, which allows a slightly longer wait. The second arrival found task 9 in the hub’s result map. The hub sent another ACK and kept one completion. In this run it suppressed 125 repeats. The packet gap is consistent with a lost ACK, although the capture alone cannot prove where it disappeared.

_Evidence: results/severe_loss/run_1/capture.pcap, server_packets.csv lines 45, 65–66 and 269–270, and worker_1_packets.csv lines 20–21 and 96–97._

## Outbound delay kept workers waiting

For each worker we subtract time inside compute() from elapsed time after registration. We average the reporting workers within a run and summarize those five means. The measure includes protocol processing and waiting for shutdown. It does not measure CPU utilization directly.

![idle](../../results/plots/graphs/04-idle.png)

### Why the delay affects new work

The netem filter selects all outbound UDP packets from server port 5000. Dispatches wait in the same queue as acknowledgments. The two slots per worker let the hub issue eight tasks initially. As an approximation, 125 groups of eight with 150 ms delivery delay plus 5 ms of service per group take 19.375 s. This estimate explains the scale of the observed 19.6705 s median. Actual dispatches overlap and workers handle their own tasks serially.

### Why workers stayed alive

In delay run 1, worker 2 sent task 1’s result at 1797692857.453253 and received its ACK at 1797692857.604419. That 151.166 ms interval lies below the worker’s initial 300 ms retry threshold. Worker heartbeats travelled toward the server without the outbound filter. All 20 worker reports across the five runs ended in shutdown, with no result retries.

The delay profile’s median idle time reached 18,329.2 ms, compared with 80.8 ms in the baseline. Its queue times spanned only 23.2 ms. A fixed delay produced more consistent timing here than the random drops in the loss profile.

_Evidence: results/delayed_ack/run_1/run_info.txt, worker_2_packets.csv lines 6 and 10, and worker metrics for runs 1–5. See worker.py, finish, and scripts/netem/apply.sh._

## Packet loss and worker failure are different events

Both the baseline and 10% network loss runs recorded zero changes of worker ownership. The loss runs still caused a median of 244 dispatch retries and 129 result retries per queue. These events measure the cost of keeping the original assignment alive.

![loss vs reassignment](../../results/plots/graphs/05-loss-vs-reassignment.png)

### Why the hub kept the same owners

Any matching packet from a registered endpoint refreshes the hub’s last-seen time. A worker sends a heartbeat about every 100 ms while computing. Even if a dispatch or ACK disappears, another heartbeat or reply can arrive before 500 ms of silence. The hub then retries a late task with the same owner. None of the five loss runs recorded a worker timeout.

### What the two loss settings establish

The five loss runs span 7.1697 to 7.6133 s, a 443.6 ms spread. Which messages disappear matters. Losing a fragment can leave a worker waiting for a fresh dispatch. Losing an ACK can instead trigger a cached reply after the hub has already freed a slot. We observed only two network settings, so the data cannot identify a threshold at which workers start timing out.

### Separate application-level control

The application drop profile discards packets before the socket send. Its median time was 6.9451 s with a 1.0321 s span. Its different loss mechanism and random sequence make it a useful comparison, but the 444.2 ms median gap cannot isolate the cost of netem itself.

_Evidence: results/severe_loss/summary.csv, results/app_loss/summary.csv and results/plots/statistics.csv. The hub checks liveness before retrying a task in server.py, check_timeouts._

## Who completed the work?

For each run we credit the worker that sent the first received result for each task. All measured queues had valid results and no reported wrong values. We exclude later copies. Figure 6 pools 5,000 accepted tasks per profile and shows each worker’s share.

![worker distribution](../../results/plots/graphs/06-worker-distribution.png)

### The crash changes the denominator for idle time

The hub credited worker 1 with 106 results in crash run 1. Each survivor supplied 298, giving 1,000 in total. The three surviving workers’ own reports sum to 894 computations because worker 1 never wrote its final metrics. The empty packet log from that worker cannot reconstruct its idle time. We therefore average three survivors in each crash run and four workers elsewhere.

The failed worker contributed 97 to 115 accepted results across the five runs. The kill time stays fixed while scheduling and work completed before it can vary. Completion times spanned 120.0 ms. The surviving workers absorbed most of the remaining queue in roughly equal shares.

### What pooling can hide

Delay runs each split the work into four groups of 250. Loss runs varied more. In network loss run 2, worker 2 supplied 186 results and worker 1 supplied 291. Pooling makes the shares look closer because a different worker can experience delays in a later run. The per-run table preserves those differences.

_Evidence: results/plots/runs.csv, accepted_worker_1 through accepted_worker_4. Compare results/worker_crash/run_1/server.log with the three surviving worker metrics._

## Reproduction and limits of the evidence

### Rebuild the figures without running the protocol

Use the repository root at revision 7a9d0b8, which includes the plots and unchanged protocol sources from ba1464b. With Python 3.10 or later, choose a new output folder. The first command reads 60 stored inputs. The second displays the task 9 capture excerpt.

```text
python3 analysis/plot_results.py results rebuilt-figures
python3 analysis/decode_pcap.py results/severe_loss/run_1/capture.pcap --task 9
```

Compare the generated runs.csv and statistics.csv with results/plots/. The graphs directory contains the six SVG figures and a combined PDF. The manifest records the inputs. Inputs include each profile’s summary files, per-run hub metrics and server packet logs.

### Repeat measurements on a disposable Linux testbed

Work in a fresh copy because the runner replaces numbered run folders. Use an isolated VM with an unused loopback queue, Python 3, iproute2 and tcpdump. The original team environment is on page 1. The following suite command requests five runs per profile and capture for the first two by default.

```text
sudo env IFACE=lo RUNS=5 bash scripts/run_experiments.sh
```

The runner calls scripts/netem/apply.sh and clear.sh. See Mini-RFC §6 for exact rules. Inspect tc qdisc show dev lo and tc filter show dev lo while impaired. Confirm the 10% loss rule or the 150 ms child queue and UDP source-port filter. Check removal afterward. A runner PASS alone does not verify rule installation. Archive run_info.txt, CSVs, logs and captures before repeating. Task seeds control the inputs. The scripts do not set the kernel loss seed.

### What remains uncertain

**Capture completeness.** Each profile has two PCAPs. The baseline traces contain 911 and 901 distinct result IDs. Application loss traces contain 994 and 997. The other six contain 1,000 each. We use full server logs for counts and captures for specific exchanges. A missing trace record alone cannot locate a drop.

**Correctness boundary.** The first parseable integer for a known task from a registered endpoint wins. The hub records a mismatch yet marks the task done. A late owner can also finish work while its replacement computes. A stronger implementation would reject wrong or unissued replies, check fragment counts across attempts and preserve state across a hub restart.

**Conclusion.** The measured hub completed every queue and counted each task once. Only worker failure changed ownership. Delay dominated elapsed time because it slowed the delivery of fresh work. The measured schedule allows concurrent work. Physical LAN behavior and recovery from dishonest workers remain unverified.

_References: CSE361 Project Description, pp. 1, 4–5 and 8–11. Team 19, RJDAP v1 Mini-RFC §§2–9. Source files: scripts/run_experiment.py, src/rjdap/server.py lines 189–239 and worker.py lines 200–244._
