# RJDAP Mini-RFC (Phase 2 draft)

Reliable Job Dispatch & Aggregation Protocol, version 1. CSE361 Fall 2026, Project 2.

## 1. Introduction

RJDAP carries small, stateless compute tasks from one server (the Command Hub) to a pool
of workers over UDP and collects their results. UDP gives no delivery guarantee, so RJDAP
adds its own registration, liveness detection (heartbeats), retransmission, task
reassignment and duplicate suppression. Assumptions: at most 512 bytes of application
payload per packet, at least 4 workers, at least 1,000 tasks, and a lossy or delayed
network (up to 10% loss, 150 ms delay in our tests).

What RJDAP guarantees is **exactly-once result acceptance**: the server counts each
task's result once, however many copies arrive. It does **not** guarantee exactly-once
*execution*. A task can be computed twice if it is reassigned from a worker that was
declared dead but had already computed it (see §8).

## 2. Protocol Architecture

Entities: one server (UDP port 5000) and N workers (ephemeral UDP ports). Workers are
identified by `Worker_ID` (1–65535). The task in our tests is "sum a list of integers",
with a configurable simulated compute time (`--compute-ms`, 5 ms by default).

Server-side task state machine:

```
queued --dispatch--> assigned --first TASK_RESULT--> done
   ^                    |
   +-- owner timed out -+        (no result within RTO: re-send to the same owner)
```

Worker state machine: `JOINING` (WORKER_JOIN every 0.5 s) → `WORKING` (heartbeats every
100 ms; compute tasks; retransmit unacknowledged results) → `EXIT` (after SHUTDOWN, or
5 s of server silence).

## 3. Message Formats

Fixed 16-byte header, network byte order, `struct.pack("!BBIHHHI", ...)`:

| Offset | Field | Bits | Description |
|---|---|---|---|
| 0 | `Version` | 8 | protocol version, currently 1 |
| 1 | `Msg_Type` | 8 | 0 WORKER_JOIN, 1 JOIN_ACK, 2 HEARTBEAT, 3 TASK_DISPATCH, 4 TASK_RESULT, 5 ACK_RESULT, 6 SHUTDOWN |
| 2 | `Task_ID` | 32 | task identifier (0 when not task related) |
| 6 | `Worker_ID` | 16 | worker identifier |
| 8 | `Attempt_Num` | 16 | how many times the server has sent this task (1 = first send) |
| 10 | `Payload_Length` | 16 | payload size in bytes, ≤ 512 |
| 12 | `Payload_Checksum` | 32 | CRC32 (`zlib.crc32`) of the payload |

A receiver drops a packet that is shorter than the header, has the wrong version, an
unknown type, a length mismatch, a length above 512, or a checksum mismatch.

Payloads: `TASK_DISPATCH` = 2-byte fragment prefix + task data (§5.5). The task data is
ASCII integers separated by commas, e.g. `40,27`. `TASK_RESULT` = the result as ASCII
decimal. `ACK_RESULT` echoes the `Task_ID` and `Attempt_Num` of the result it acknowledges.
The other types have an empty payload.

## 4. Communication Procedures

**Session start / registration**
1. Worker → `WORKER_JOIN(worker_id)`. It repeats every 0.5 s, up to 10 times, until it
   hears back.
2. Server records `{address, last_seen, alive, tasks}` → `JOIN_ACK`. A repeated JOIN only
   refreshes the address and `last_seen`.
3. If the JOIN_ACK is lost but a `TASK_DISPATCH` arrives, the worker treats that as
   registered. The dropped task is re-sent by the server's RTO.
4. The server starts dispatching once `--min-workers` (4) workers are registered.

**Normal task exchange** (each worker holds at most 2 tasks at a time)
1. Server → `TASK_DISPATCH(task_id, worker_id, attempt=1)`, as one or more fragments.
2. Worker reassembles the fragments, computes, and sends `TASK_RESULT(task_id, attempt)`.
3. Server stores the result, frees the slot and sends `ACK_RESULT(task_id)`. The free slot
   is refilled from the queue at once.

**Heartbeats.** A worker thread sends `HEARTBEAT` every 100 ms. The server does not reply.
Any packet from a worker (heartbeat or result) updates its `last_seen`.

**Error recovery.**
- *Lost dispatch or lost result:* no result within RTO → the server re-sends the task to
  the same worker with `Attempt_Num + 1`.
- *Worker already computed that task:* it re-sends its stored result instead of
  computing again.
- *Lost ACK:* the worker re-sends the result (§5.1). The server sees a duplicate, sends
  the ACK again and does not count the result.
- *Malformed packets:* dropped and counted (`malformed_packets`).

**Timeout and reassignment.** If a worker is silent for 0.5 s, the server marks it dead
and puts its unfinished tasks at the *front* of the queue (`reassigned_task_count += 1`
each). Alive workers then receive them with a higher `Attempt_Num`. If a "dead" worker
speaks again, it is marked alive. A late result from it is still accepted if the task is
not done yet.

**Shutdown.** When every task has a result, the server sends `SHUTDOWN` to each worker
3 times, 50 ms apart, writes its metrics and exits. A worker exits on `SHUTDOWN`, or
after 5 s with no packet from the server (covers a lost SHUTDOWN or a dead server).

## 5. Reliability & Performance Features

**5.1 Result retransmission (worker).** Each sent result waits in `pending` until its
ACK arrives. The retransmission timeout starts at 300 ms and doubles after each retry
(300, 600, 1200, 2400, 4800 ms). After 5 retries the worker gives up on that result. The
server is not stuck, because its own RTO re-sends the task. The retry limit bounds
retransmission under 150 ms delayed ACKs. A late or duplicate ACK for a task that is no
longer pending is ignored (`stale_acks_ignored`).

**5.2 Dispatch timeout (server), adaptive.** Each RTT sample is the time from the first
dispatch to a task's owner until its result arrives (dispatch → compute → result). Karn's
rule applies: there is no sample if the task was re-sent. As in TCP (RFC 6298):

```
srtt   = 7/8·srtt + 1/8·sample          (first sample: srtt = sample, rttvar = sample/2)
rttvar = 3/4·rttvar + 1/4·|srtt − sample|
RTO    = min(2.0 s, max(0.2 s, srtt + 4·rttvar))      (0.5 s before the first sample)
```

The 200 ms floor is the example window from the project specification. On loopback the
samples are about 5–15 ms. With the 150 ms dispatch delay they are about 157 ms (delay +
compute), still below the floor. So in every run the RTO ended at 200 ms, and the delay
test re-sent no task.

**5.3 Failure detection.** Heartbeats every 100 ms with a 0.5 s worker timeout means five
heartbeats in a row must be lost before a live worker is wrongly declared dead. At 10%
independent loss that is 0.1⁵ = 10⁻⁵ per window. The task RTO (≥ 0.2 s) is shorter than
the worker timeout, so a lost packet causes a cheap re-send, not a reassignment.

**5.4 Duplicate suppression.** The server keeps `results[task_id]`. The first
`TASK_RESULT` for a task is accepted (and checked against the expected sum,
`wrong_results`). Any later copy, from a retransmission or from a second worker after a
reassignment, increments `duplicate_results_dropped` and is re-ACKed, never counted. On
the worker side, a `computed[task_id]` cache keeps a re-sent task from being executed
twice *on the same worker*.

**5.5 Fragmentation.** Task data can exceed one packet. `make_dispatch_packets()` splits
it into 510-byte chunks. Each `TASK_DISPATCH` payload is `[frag_index (1 B), frag_count
(1 B), chunk]`, so each payload is ≤ 512 bytes (up to 255 fragments per task). The
worker buffers fragments by `Task_ID` and computes only when all `frag_count` pieces
have arrived. A missing fragment means no result, so the server's RTO re-sends all
fragments. In the tests, every 10th task holds 150 numbers (about 880 bytes), which
makes 2 fragments.

**5.6 Performance.** Each worker holds 2 tasks at once, so it never waits a full round
trip between tasks (lower `worker_idle_time_ms`, which matters at 150 ms delay). The
server polls its socket every 20 ms and checks timers in the same single-threaded loop,
so there are no locks on server state.

## 6. Experimental Evaluation Plan

Topology: server + 4 workers on one Linux host (WSL2 Ubuntu, kernel 6.18), talking over
the loopback interface `lo`, 1,000 tasks, `--compute-ms 5`. Each scenario runs 5 times
with seeds 1–5 (the seed fixes the task contents). We report min/median/max.
`scripts/run_experiment.py <scenario>` starts everything, applies and removes netem,
captures a pcap on runs 1–2 (`tcpdump -i lo udp port 5000`), checks the acceptance
criteria and writes `results/<scenario>/`.

| Scenario | Impairment / action | Acceptance check (automated) |
|---|---|---|
| baseline | none | 1000/1000 done, 0 wrong results, workers executed exactly 1000 tasks, clean exit |
| worker_crash | `SIGKILL` worker 1 0.8 s after start | worker timed out, `reassigned_task_count ≥ 1`, 1000/1000 done, workers 2–4 exit cleanly |
| severe_loss | `tc qdisc add dev lo root netem loss 10%` | 1000/1000 done, `duplicate_results_dropped ≥ 1`, 0 wrong results, clean exit |
| delayed_ack | delay 150 ms on packets *from* the server only (below) | 1000/1000 done, workers exit cleanly (bounded retries), 0 wrong results |
| app_loss (extra) | 10% drop of outgoing packets inside the programs (`--drop-rate 0.1`) | same as severe_loss; runs without root |

Delay on server outbound only (u32 filter on UDP source port 5000):

```
tc qdisc add dev lo root handle 1: prio
tc qdisc add dev lo parent 1:3 handle 30: netem delay 150ms
tc filter add dev lo parent 1:0 protocol ip u32 match ip protocol 17 0xff match ip sport 5000 0xffff flowid 1:3
tc qdisc del dev lo root          # remove any impairment
```

Metrics: `total_completion_time_ms` (first dispatch → last result accepted, server
clock), `reassigned_task_count`, `duplicate_results_dropped`, `worker_idle_time_ms`
(worker lifetime after registration minus time spent computing). Supporting counters:
`dispatch_retransmissions`, `result_retransmissions`, `duplicate_dispatches`,
`results_given_up`. All raw values come from the CSVs the programs write.

**Results (executed 2026-12-19 with `sudo ./scripts/run_experiments.sh`, 5 runs each,
pcap for runs 1–2):**

| Scenario | Status | Completion time ms (min / median / max) | Other (min / median / max) |
|---|---|---|---|
| baseline | PASS 5/5 | 1355 / 1378 / 1389 | 0 duplicates, 0 retransmissions, exactly 1000 executions; idle ≈ 81 ms/worker |
| worker_crash | PASS 5/5 | 1631 / 1675 / 1751 | worker 1 timed out after ~0.50 s; 2 tasks reassigned per run |
| severe_loss | PASS 5/5 | 7170 / 7389 / 7613 | duplicate results dropped 95 / 105 / 125; task re-sends 236 / 244 / 254; 0 wrong |
| delayed_ack | PASS 5/5 | 19658 / 19671 / 19681 | 0 result retransmissions, 0 given up; idle ≈ 18.3 s/worker |
| app_loss | PASS 5/5 | 6253 / 6945 / 7285 | duplicate results dropped 95 / 107 / 116 |

How to read them: loss multiplies completion time by about 5. Roughly 1 in 5 exchanges
(dispatch + result + ACK) loses a packet and waits for the 200–300 ms timers. Delay
multiplies it by about 14. Each worker gets 2 tasks per ~157 ms round trip, and the
worker's 300 ms result timeout is longer than the 150 ms ACK delay, so it waits instead
of retransmitting. Under netem, `tcpdump` on `lo` records packets after the netem queue:
dropped packets do not appear, and delayed packets show their delivery time.

## 7. Example Use Case Walkthrough

**Normal task (real log, `results/baseline/run_1`, task 10, fragmented).** Times are
milliseconds relative to the first packet (from `server_packets.csv` and
`worker_2_packets.csv`). Task 10 is created by `make_tasks()` with 150 numbers.

| t (ms) | Who | Packet | Notes |
|---|---|---|---|
| 0.000 | server → W2 | TASK_DISPATCH task 10, attempt 1, payload 512 B | fragment 0/2 |
| 0.015 | server → W2 | TASK_DISPATCH task 10, attempt 1, payload 371 B | fragment 1/2 |
| 4.932 / 4.954 | W2 reads both fragments | — | W2 was still computing its other task |
| 10.207 | W2 → server | TASK_RESULT task 10, payload 7 B | 5 ms compute |
| 10.302 | server | result received, matches expected sum, counted | |
| 10.358 | server → W2 | ACK_RESULT task 10 | slot freed, next task sent |
| 15.527 | W2 | ACK read, task 10 removed from `pending` | |

**Recovery (real log, `results/app_loss/run_1`, task 4, lost ACK).**

| t (ms) | Who | Packet |
|---|---|---|
| 0.000 | server → W1 | TASK_DISPATCH task 4, attempt 1 |
| 11.231 | W1 → server | TASK_RESULT task 4 → accepted at 11.437 (counted once) |
| 11.508 | server → W1 | ACK_RESULT task 4: **dropped** (emulated loss) |
| 318.387 | W1 → server | TASK_RESULT task 4 (retransmission, 300 ms timer) |
| 318.628 | server → W1 | ACK_RESULT task 4, logged "duplicate result, re-ACK"; `duplicate_results_dropped += 1` |
| 318.799 | W1 | ACK received, task 4 removed from `pending`, no more retransmissions |

**PCAP excerpt (real netem loss, `results/severe_loss/run_1/capture.pcap`, task 9),
decoded with `analysis/decode_pcap.py --task 9`:**

```
1797692809.780637   5000 -> 42497  TASK_DISPATCH task=9 worker=1 attempt=1 len=95
1797692809.791810  42497 -> 5000   TASK_RESULT   task=9 worker=1 attempt=1 len=6
1797692810.097779  42497 -> 5000   TASK_RESULT   task=9 worker=1 attempt=1 len=6   <- retransmission
1797692810.098120   5000 -> 42497  ACK_RESULT    task=9 worker=1 attempt=1 len=0
```

The server's packet log shows it sent the first `ACK_RESULT` at .792922. netem dropped it,
so it is missing from the capture. 306 ms later the worker retransmitted. The server
logged "duplicate result, re-ACK" and counted the result only once.

## 8. Limitations & Future Work

- Exactly-once *acceptance*, not *execution*: a task from a worker wrongly declared dead
  may run twice. The second result is suppressed.
- No authentication. Any host that knows a `Worker_ID` can impersonate a worker. Its
  results are only checked against the expected sum in our test setup.
- The server keeps all results in memory, and `Task_ID` is 32 bits. One server is a
  single point of failure.
- Fixed worker timeout (0.5 s). An adaptive timeout based on heartbeat jitter could
  react faster.
- Test limits: all tests are on loopback in one VM, and netem randomness is not seeded
  (the task seed is). netem `loss` on `lo` hits every packet, including heartbeats and
  JOINs.
- The worker crash is triggered by time (0.8 s), so the exact crash point varies a little
  between runs.

## 9. References

- RFC 768, User Datagram Protocol.
- RFC 6298, Computing TCP's Retransmission Timer (SRTT/RTTVAR/RTO, Karn's rule).
- Linux `tc-netem(8)` manual; Python `socket`, `struct`, `zlib` documentation.
