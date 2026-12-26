**Team 19, CSE361 Computer Networks, Fall 2026**


# RJDAP version 1

## 1. Introduction

The Reliable Job Dispatch & Aggregation Protocol (RJDAP) distributes independent addition tasks from one command hub to four workers over IPv4 UDP. A lost reply leaves the hub unsure whether a worker has already computed a sum. RJDAP identifies the task across attempts so a worker can reuse a result and the hub can count a reply once.

### Scope and assumptions

Each run starts a fresh hub, a queue of 1,000 immutable tasks and four trusted workers with distinct IDs. The hub listens on port 5000 by default. Both sides keep state in memory. One datagram carries one message with at most 512 payload bytes after the 16-byte header. Experiments cover 10% loss and 150 ms server delay. Completion requires a surviving worker and eventual delivery within the run deadline.

## 2. Protocol Architecture

The hub owns the queue, assignment sets and a result map keyed by Task_ID. Each worker keeps a fragment buffer, a cache of computed sums and a map of replies awaiting acknowledgment. The hub fills up to two slots per live worker. Workers read tasks in a loop while a separate thread sends heartbeats.

### Task state machine

| State | Event | Hub action and next state |
| --- | --- | --- |
| Queued | Live worker has space | Reserve a slot, increment the attempt and send all fragments. Enter Assigned. |
| Assigned | Result timer expires | If the owner remains live, increment the attempt and resend. Stay Assigned. |
| Assigned | Worker silent over 0.5 s | Release the owner and put unfinished work at the queue front. Enter Queued. |
| Queued or Assigned | First parseable result for a known task | Store once, clear any current owner or queue entry, then acknowledge. Enter Done. |
| Done | Another result for this ID | Increment the duplicate counter and acknowledge the sender again. Stay Done. |

### Design justification

UDP supplies datagrams without duplicate protection [1]. CoAP detects duplicate messages using the sender endpoint and Message ID [2]. RJDAP instead tracks one logical task across worker changes. Two design choices support this workload.

**Late completion after reassignment.** A reply can finish work even after its original worker times out. The hub clears the replacement’s slot on acceptance and acknowledges further copies without increasing the completion count.

**Cached replies on fragment zero.** After computing a sum, a worker answers a repeated dispatch only on fragment zero. It echoes the new attempt number, skips the remaining fragments and avoids one reply per repeated fragment.

_src/rjdap/server.py, lines 82–239 and worker.py, lines 167–263. See §9 for standards._

## 3. Message Formats

The sender packs seven unsigned integers in network byte order with Python struct format !BBIHHHI. Offsets start at zero. Bit 0 is the most significant bit of the first byte. The fields occupy 128 bits with no padding. The source constant PROTOCOL_ID is absent from the wire.

| Field | Bytes | Bits | Width | Meaning and sizing |
| --- | --- | --- | --- | --- |
| Version | 0 | 0–7 | 8 | Value 1. One byte supports version checks. |
| Msg_Type | 1 | 8–15 | 8 | Codes 0–6 leave room for extension. |
| Task_ID | 2–5 | 16–47 | 32 | Queue identity across attempts. Zero denotes control. A wide ID avoids reuse in long runs. |
| Worker_ID | 6–7 | 48–63 | 16 | IDs 1–65,535. Zero cannot register. |
| Attempt_Num | 8–9 | 64–79 | 16 | Starts at 1 on dispatch and grows on each resend or change of owner. Control uses 0. |
| Payload_Length | 10–11 | 80–95 | 16 | Number of following bytes, 0–512. The limit exceeds one unsigned byte. |
| Payload_Checksum | 12–15 | 96–127 | 32 | CRC-32 of the payload only, including any fragment prefix. Uses zlib.crc32 [4]. |

### Message codes and payloads

| Code and message | Direction | Body and identity |
| --- | --- | --- |
| 0 WORKER_JOIN | Worker to hub | Empty. Bind the worker ID to the observed endpoint. |
| 1 JOIN_ACK | Hub to worker | Empty. Confirm registration. |
| 2 HEARTBEAT | Worker to hub | Empty. Refresh liveness. |
| 3 TASK_DISPATCH | Hub to worker | Fragment prefix and part of a UTF-8 list of comma-separated decimal integers. |
| 4 TASK_RESULT | Worker to hub | UTF-8 decimal sum. Echo the task, worker and attempt. |
| 5 ACK_RESULT | Hub to worker | Empty. Echo all three identifiers from the reply. |
| 6 SHUTDOWN | Hub to worker | Empty. End the session. |

### Fragmentation and validation

Dispatch bytes 16 and 17 carry an unsigned zero-based index and total count (1–255). Each fragment carries up to 510 data bytes, or 130,050 bytes per task. A single fragment starts with 00 01. The receiver rejects a missing prefix, zero count or index at least equal to count. It joins chunks by ascending index before decoding.

Reject short headers, unsupported versions, unknown types, lengths over 512, mismatched lengths and CRC errors. A full message occupies up to 528 bytes inside UDP.

### Sample TASK_RESULT from capture record 63

```text
01 04 00 00 00 09 00 01 00 01 00 06 7c 9d ea 50  38 37 39 39 31 35
```

Task 9, worker 1, attempt 1. Six bytes encode 879915. The payload CRC is 0x7c9dea50.

_src/rjdap/protocol.py, lines 1–120. Sample from results/severe_loss/run_1/capture.pcap._

## 4. Communication Procedures

### Registration

**1. Open the session.** The hub queues seeded tasks. Each worker sends WORKER_JOIN from its UDP socket and waits 500 ms per try, up to ten tries. A repeated join refreshes the address and liveness while retaining the assignment set. The hub replies with JOIN_ACK.

**2. Start work.** Dispatch starts when four workers are live. A dispatch arriving before JOIN_ACK also ends registration. That packet is discarded during registration, so the hub may need to retry it. A registered worker sends HEARTBEAT every 100 ms.

### Normal exchange

**3. Deliver a task.** The hub assigns a queued ID, records the send time and transmits all fragments for one attempt. The worker stores bytes by task and index. For consistent fragments, a repeated index replaces the same slot. An early tail waits for the missing piece.

**4. Compute and reply.** Once complete, the worker parses the numbers, waits the configured compute interval (5 ms by default), sums the list and caches the number. It sends TASK_RESULT and saves the packet in its pending map.

**5. Acknowledge.** The hub checks the registered source endpoint, known task and first result’s integer syntax. It applies the state machine in §2 and replies with ACK_RESULT. The worker removes the pending entry by task ID. A later ACK for an absent entry increments its stale counter.

### Recovery and shutdown

A worker ignores packets from other server addresses. A live owner can receive a full redispatch after a lost fragment or result. A silent owner loses all unfinished tasks. If the hub receives a repeated result, its second ACK can stop a retry after the first ACK went missing.

When the queue completes or the runtime limit expires, the hub sends three SHUTDOWN rounds 50 ms apart. Workers also exit after more than five seconds of server silence. Check completion metrics separately because a shutdown can follow a deadline.

## 5. Reliability & Performance Features

The hub starts with a 500 ms retransmission timeout (RTO). It samples elapsed dispatch-to-result time R only for the current owner after a single send to that owner. R includes computation and waiting. One estimator serves all workers. The update uses seconds and computes deviation V from the previous smoothed time S [3].

```text
First sample     S = R                   V = R / 2
Later samples    V = 0.75 V + 0.25 abs(S - R)
                 S = 0.875 S + 0.125 R
After a sample   RTO = min(2.0, max(0.2, S + 4 V))
```

For a first sample of 50 ms, the estimate is 150 ms and the floor raises it to 200 ms. The hub checks worker silence first. Its 500 ms threshold can expire before a long RTO. A matching packet refreshes liveness. A worker retries a pending reply after successive waits of 0.3, 0.6, 1.2, 2.4 and 4.8 s. A new dispatch can restart that budget. Both receive loops poll at 20 ms.

_server.py, lines 24–70, 130–161 and 242–350. worker.py, lines 26–32, 96–119 and 170–266._

## 6. Experimental Evaluation Plan

Run five 1,000-task queues per profile with four workers, seeds 1–5 and 5 ms computation. Compare unimpaired loopback, worker 1 killed after 0.8 s, 10% netem loss and 150 ms outbound delay. Application drops form a separate control. Record server queue time, actual owner changes, duplicate receipts and mean idle time across reporting workers. Report each minimum, median and maximum. Save CSV logs and captures for runs 1 and 2.

Use a disposable Linux VM and a fresh clone. The runner replaces numbered run folders. The suite command is sudo bash scripts/run_experiments.sh. These alternative Linux profiles use netem [5]. Clear the root rule between tests and after use. The delay filter selects UDP source port 5000. Verify the rules before accepting measurements.

```text
sudo tc qdisc add dev lo root netem loss 10%
sudo tc qdisc del dev lo root
sudo tc qdisc add dev lo root handle 1: prio
sudo tc qdisc add dev lo parent 1:3 handle 30: netem delay 150ms
sudo tc filter add dev lo parent 1:0 protocol ip u32 \
  match ip protocol 17 0xff match ip sport 5000 0xffff flowid 1:3
sudo tc qdisc del dev lo root
```

Windows users can run the same scripts in WSL2. On macOS, use a Linux VM for netem. Local relay tests demonstrate recovery separately.

## 7. Example Use Case Walkthrough

In severe_loss/run_1, W1 joined at 1797692808.700950 Unix seconds. The hub sent JOIN_ACK at +16.436 ms, logged a heartbeat at +29.795 ms and dispatched task 9 at +1,079.690 ms. It first received 879915 at +1,091.535 ms and re-ACKed a repeat at +1,397.192 ms. W1 received SHUTDOWN at +8,464.216 ms.

## 8. Limitations & Future Work

The first integer wins even when wrong. A registered worker can reply without proving assignment. Fragments share a buffer across attempts. Require valid assignments, correct answers and consistent fragment totals before committing. Persist results across restarts and authenticate peers. Concurrent dispatch permits repeated computation after reassignment and out-of-order completions.

## 9. References

[1] Postel, UDP, RFC 768. [2] Shelby et al., CoAP, RFC 7252 §4.5. [3] Paxson et al., Computing TCP’s Retransmission Timer, RFC 6298 §§2–3. [4] Python 3 Library Reference, socket, struct and zlib. [5] Linux tc-netem(8). [6] CSE361 Project Description, pp. 4–5 and 8–11.

### Appendix excerpt. Task 9 at the hub

```text
Queued --> Assigned --> Done --duplicate / repeat ACK--> Done
PCAP #63   1797692809.791810  W1 result     879915
PCAP #254  1797692810.097779  W1 retry      879915
PCAP #255  1797692810.098120  Hub ACK       attempt 1
```

The capture recorded the results 305.969 ms apart. The first ACK appears only in the hub send log.

_results/severe_loss/run_1/ contains capture.pcap, server_packets.csv and worker_1_packets.csv._

## Appendix A. Session and state diagrams

### A.1. One worker’s view of the four-worker session

```text
Worker 1                      Command hub                  Workers 2-4
   |                              |                              |
   |------- WORKER_JOIN --------->|<-------- WORKER_JOIN --------|
   |<-------- JOIN_ACK -----------|----------- JOIN_ACK -------->|
   |-------- HEARTBEAT ---------->|<--------- HEARTBEAT ---------|
   |                              |   Four workers registered    |
   |<-- TASK_DISPATCH (T, a) -----|----- other tasks ----------->|
   |     buffer and compute       |                              |
   |----- TASK_RESULT (T, a) ---->|   store T once               |
   |       X------ ACK_RESULT ----|   first ACK missing          |
   |     result timer expires     |                              |
   |----- TASK_RESULT (T, a) ---->|   T already present          |
   |<------- ACK_RESULT ----------|   repeat ACK, no new count   |
   |                              |   queue complete or deadline |
   |<-------- SHUTDOWN -----------|---------- SHUTDOWN --------->|
```

T denotes a logical task and a denotes its dispatch attempt. A worker retry preserves both values. A hub redispatch increments a. Other workers can continue while one worker waits for an ACK.

### A.2. Worker state per task

```text
Empty --first fragment--> Collecting --all indices--> Compute
                             ^    |                      |
                             +----+ repeated index       | cache sum
                                                         v
Cached <--ACK for T or retry budget expires-- Pending reply
   |                                             ^      |
   +--new fragment 0 / answer from cache---------+      |
                                                 +------+
                                           retry while pending
```

A cached sum outlives the pending packet. A repeated fragment zero can trigger a cached reply while the earlier transmission is still pending. Other indexes for an already computed task require no work. A shutdown or server silence ends the worker’s entire session.

### A.3. Hub timeout and reassignment

```text
                   +---- live owner, RTO expires ----+
                   |                                  |
                   v                                  |
Queued --------> Assigned ----------------------------+
   ^                 |
   +--silent owner---+
Queued or Assigned --first integer result--> Done
Done --repeat result / send ACK again------> Done
```

The retry edge is an Assigned-to-Assigned transition. Done absorbs repeated results and sends another ACK. A late result can also arrive while a replacement holds the task. Whichever validly parsed result arrives first releases that slot.

_Implementation anchors: server.py, assign_free_workers, check_timeouts and handle_result. worker.py, main._

## Appendix B. Recovery in a recorded session

### B.1. One queue from join to shutdown

Severe loss, run 1, seed 1. The first timestamp is the hub’s receipt of W1’s join. Elapsed times below use that common origin. W1 used UDP port 42497 and the hub used 5000 on 127.0.0.1. The final row uses the worker’s receive log.

| Elapsed ms | Observer | Event |
| --- | --- | --- |
| 0.000 | Hub | Receives WORKER_JOIN from worker 1. |
| 16.436 | Hub | Sends JOIN_ACK to worker 1. |
| 29.795 | Hub | Receives a heartbeat from worker 1. |
| 1,058.116 | Hub | Receives the fourth registration, worker 3. |
| 1,073.207 | Hub | Sends task 1, the first dispatch of the queue. |
| 1,079.690 | Hub | Sends task 9 to worker 1 on attempt 1. |
| 1,091.535 | Hub | Receives the first result for task 9. |
| 1,091.972 | Hub | Logs sending ACK_RESULT for task 9. |
| 1,396.898 | Worker 1 | Logs a result retransmission for task 9. |
| 1,397.071 | Hub | Receives the repeated result. |
| 1,397.192 | Hub | Logs a duplicate and sends another ACK. |
| 1,397.351 | Worker 1 | Receives ACK_RESULT and cancels the pending retry. |
| 8,457.748 | Hub | Receives task 980, the last result, on attempt 3. |
| 8,464.216 | Worker 1 | Receives the first shutdown round. |

### B.2. Decoded capture excerpt for task 9

These are one-based packet numbers from results/severe_loss/run_1/capture.pcap. Each message carries worker ID 1 and attempt 1. Times are Unix seconds at the capture point.

| Packet | Timestamp | UDP ports | Type | Body bytes |
| --- | --- | --- | --- | --- |
| 44 | 1797692809.780637 | 5000 to 42497 | TASK_DISPATCH | 95 |
| 63 | 1797692809.791810 | 42497 to 5000 | TASK_RESULT | 6 |
| 254 | 1797692810.097779 | 42497 to 5000 | TASK_RESULT | 6 |
| 255 | 1797692810.098120 | 5000 to 42497 | ACK_RESULT | 0 |

The two result payloads both contain 879915. The hub logged the first ACK, but the capture has no corresponding record and the worker logged no receipt before retrying. This pattern is consistent with loss. The trace alone cannot locate the drop. The hub re-ACKed and counted one result. Its run totals were 1,000 completions, 125 duplicate receipts and zero wrong answers.

_Cross-check server_packets.csv lines 2–45, 65–66 and 269–270, worker_1_packets.csv lines 20–21, 96–97 and final row, and server_metrics.csv in the same run._
