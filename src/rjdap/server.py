"""RJDAP Command Hub (server).

Run:  python3 server.py --tasks 1000 --min-workers 4 --out <folder>

The server keeps a queue of tasks, dispatches them to registered workers,
detects workers that stop sending heartbeats, reassigns their unfinished
tasks, and accepts each task result exactly once.
"""

import argparse
import os
import random
import time
from collections import deque
from socket import socket, AF_INET, SOCK_DGRAM, timeout as SocketTimeout

from protocol import *
from logger import open_packet_log, log_packet, close_packet_log, write_metrics

# Config
SERVER_IP = "127.0.0.1"
SERVER_PORT = 5000

MAX_TASKS_PER_WORKER = 2      # tasks a worker may hold at the same time
WORKER_TIMEOUT = 0.5          # seconds without any packet -> worker is dead
MIN_RTO = 0.2                 # 200 ms, the example timeout from the spec
MAX_RTO = 2.0
INITIAL_RTO = 0.5             # used until the first RTT sample arrives
POLL_INTERVAL = 0.02          # socket timeout so we can check timers often

# registered workers list, tasks list, results list
workers = {}
tasks = {}
results = {}
task_queue = deque()          # task IDs waiting to be dispatched

metrics = {
    "tasks_total": 0,
    "tasks_completed": 0,
    "total_completion_time_ms": 0,
    "reassigned_task_count": 0,
    "duplicate_results_dropped": 0,
    "dispatch_retransmissions": 0,
    "wrong_results": 0,
    "workers_timed_out": 0,
    "malformed_packets": 0,
    "final_rto_ms": 0,
}

# Adaptive retransmission timeout (same idea as TCP, RFC 6298):
#   srtt   = 7/8 * srtt   + 1/8 * sample
#   rttvar = 3/4 * rttvar + 1/4 * |srtt - sample|
#   RTO    = srtt + 4 * rttvar, kept between MIN_RTO and MAX_RTO
rtt = {"srtt": None, "rttvar": None, "rto": INITIAL_RTO}

server_socket = None
packet_log = None
drop_random = random.Random(0)
drop_rate = 0.0


def update_rto(sample):
    if rtt["srtt"] is None:
        rtt["srtt"] = sample
        rtt["rttvar"] = sample / 2
    else:
        rtt["rttvar"] = 0.75 * rtt["rttvar"] + 0.25 * abs(rtt["srtt"] - sample)
        rtt["srtt"] = 0.875 * rtt["srtt"] + 0.125 * sample
    rtt["rto"] = min(MAX_RTO, max(MIN_RTO, rtt["srtt"] + 4 * rtt["rttvar"]))


def send_packet(packet, address, note=""):
    """Send one packet and log it. --drop-rate can drop it on purpose."""
    message = decode_message(packet)
    if drop_rate > 0 and drop_random.random() < drop_rate:
        log_packet(packet_log, "DROP", address, message, "emulated loss")
        return
    server_socket.sendto(packet, address)
    log_packet(packet_log, "SEND", address, message, note)


def make_tasks(count, seed):
    """Create the task queue. Each task: sum a list of numbers.
    Every 10th task has 150 numbers (~900 bytes), so it needs 2 fragments."""
    generator = random.Random(seed)
    for task_id in range(1, count + 1):
        if task_id % 10 == 0:
            size = 150
        else:
            size = generator.randint(2, 20)
        numbers = [generator.randint(0, 99999) for _ in range(size)]
        tasks[task_id] = {
            "payload": ",".join(str(n) for n in numbers),
            "expected": sum(numbers),
            "status": "queued",       # queued -> assigned -> done
            "worker_id": None,        # current owner
            "attempt": 0,             # goes up every time the task is sent
            "sent_time": 0.0,         # last time the task was sent
            "first_sent_time": 0.0,   # first send to the current owner
            "sends_to_owner": 0,      # sends to the current owner (for Karn's rule)
        }
        task_queue.append(task_id)
    metrics["tasks_total"] = count


def dispatch_task(task_id, worker_id):
    """Send (or re-send) a task to a worker. Attempt_Num goes up each time."""
    task = tasks[task_id]
    task["attempt"] += 1
    task["sent_time"] = time.time()
    packets = make_dispatch_packets(task_id, worker_id, task["attempt"], task["payload"])
    for packet in packets:
        send_packet(packet, workers[worker_id]["address"])


def assign_free_workers():
    """Give queued tasks to alive workers that have room."""
    for worker_id, worker in workers.items():
        while worker["alive"] and len(worker["tasks"]) < MAX_TASKS_PER_WORKER and task_queue:
            task_id = task_queue.popleft()
            task = tasks[task_id]
            task["status"] = "assigned"
            task["worker_id"] = worker_id
            task["sends_to_owner"] = 1
            worker["tasks"].add(task_id)
            dispatch_task(task_id, worker_id)
            task["first_sent_time"] = task["sent_time"]


def check_timeouts():
    now = time.time()

    for worker_id, worker in workers.items():
        if not worker["alive"]:
            continue

        # 1. Worker failure: no packet (heartbeat or result) for WORKER_TIMEOUT
        if now - worker["last_seen"] > WORKER_TIMEOUT:
            worker["alive"] = False
            metrics["workers_timed_out"] += 1
            print(f"Worker {worker_id} timed out "
                  f"({now - worker['last_seen']:.3f}s silent); "
                  f"reassigning {len(worker['tasks'])} task(s)")
            for task_id in sorted(worker["tasks"]):
                tasks[task_id]["status"] = "queued"
                tasks[task_id]["worker_id"] = None
                task_queue.appendleft(task_id)   # reassigned tasks go first
                metrics["reassigned_task_count"] += 1
            worker["tasks"].clear()
            continue

        # 2. Lost dispatch or lost result: worker is alive but no result
        #    within RTO -> send the task again to the same worker
        for task_id in worker["tasks"]:
            task = tasks[task_id]
            if now - task["sent_time"] > rtt["rto"]:
                task["sends_to_owner"] += 1
                metrics["dispatch_retransmissions"] += 1
                dispatch_task(task_id, worker_id)


def handle_join(message, address):
    worker_id = message["worker_id"]
    if worker_id == 0:
        print("invalid worker id")
        return
    if worker_id in workers:
        # A repeated WORKER_JOIN (our JOIN_ACK was lost): keep the state
        print(f"Worker {worker_id} re-registered")
        workers[worker_id]["address"] = address
        workers[worker_id]["last_seen"] = time.time()
        workers[worker_id]["alive"] = True
    else:
        print(f"Worker {worker_id} registered from {address}")
        workers[worker_id] = {
            "address": address,
            "last_seen": time.time(),
            "alive": True,
            "tasks": set(),
            "results_accepted": 0,
        }
    print(f"Total workers: {len(workers)}")

    # Send JOIN_ACK
    responce = encode_message(msg_type=MsgType.JOIN_ACK, worker_id=worker_id)
    send_packet(responce, address)


def handle_result(message, address):
    worker_id = message["worker_id"]
    task_id = message["task_id"]

    if task_id not in tasks:
        print(f"Unkown task ID: {task_id}")
        return

    ack_message = encode_message(
        msg_type=MsgType.ACK_RESULT,
        worker_id=worker_id,
        task_id=task_id,
        attempt_num=message["attempt_number"]
    )

    # Duplicate suppression: the result was already accepted earlier.
    # Re-send the ACK (the first one was probably lost) but do not count it.
    if task_id in results:
        metrics["duplicate_results_dropped"] += 1
        workers[worker_id]["tasks"].discard(task_id)
        send_packet(ack_message, address, "duplicate result, re-ACK")
        return

    try:
        result_value = int(message["payload"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        print(f"Bad result payload for task {task_id}")
        return

    task = tasks[task_id]

    # RTT sample only if the task was sent once to this owner (Karn's rule)
    if task["worker_id"] == worker_id and task["sends_to_owner"] == 1:
        update_rto(time.time() - task["first_sent_time"])

    # Accept the first result for this task (exactly-once acceptance)
    results[task_id] = result_value
    if result_value != task["expected"]:
        metrics["wrong_results"] += 1
        print(f"Task {task_id}: wrong result {result_value}, expected {task['expected']}")
    task["status"] = "done"

    # Free the task from whoever holds it (owner, or the late sender)
    if task["worker_id"] is not None:
        workers[task["worker_id"]]["tasks"].discard(task_id)
    workers[worker_id]["tasks"].discard(task_id)
    if task_id in task_queue:
        task_queue.remove(task_id)     # a "dead" worker's late result
    workers[worker_id]["results_accepted"] += 1

    send_packet(ack_message, address)


def handle_packet(data, address):
    try:
        message = decode_message(data)
    except ValueError as error:
        metrics["malformed_packets"] += 1
        print(f"Invalid Packet from {address}: {error}")
        return

    log_packet(packet_log, "RECV", address, message)
    worker_id = message["worker_id"]
    message_type = message["message_type"]

    if message_type == MsgType.WORKER_JOIN:
        handle_join(message, address)
        return

    if worker_id not in workers:
        print(f"Packet from unkown worker {worker_id}")
        return
    if address != workers[worker_id]["address"]:
        print("Packet received from an unexpected address")
        return

    # Any packet from the worker proves it is alive
    workers[worker_id]["last_seen"] = time.time()
    if not workers[worker_id]["alive"]:
        print(f"Worker {worker_id} is alive again")
        workers[worker_id]["alive"] = True

    if message_type == MsgType.HEARTBEAT:
        pass
    elif message_type == MsgType.TASK_RESULT:
        handle_result(message, address)
    else:
        print(f"Unexpected message type {MsgType(message_type).name}")


def send_shutdown():
    """Tell every worker that the queue is done. Sent 3 times in case of loss."""
    for _ in range(3):
        for worker_id, worker in workers.items():
            packet = encode_message(msg_type=MsgType.SHUTDOWN, worker_id=worker_id)
            send_packet(packet, worker["address"])
        time.sleep(0.05)


def main():
    global server_socket, packet_log, drop_rate

    parser = argparse.ArgumentParser(description="RJDAP Command Hub")
    parser.add_argument("--ip", default=SERVER_IP)
    parser.add_argument("--port", type=int, default=SERVER_PORT)
    parser.add_argument("--tasks", type=int, default=1000)
    parser.add_argument("--min-workers", type=int, default=4,
                        help="wait for this many workers before dispatching")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--max-runtime", type=float, default=600,
                        help="give up after this many seconds")
    parser.add_argument("--drop-rate", type=float, default=0.0,
                        help="emulated loss of outgoing packets (testing only)")
    parser.add_argument("--out", default=".", help="folder for logs and metrics")
    args = parser.parse_args()

    os.makedirs(args.out, exist_ok=True)
    packet_log = open_packet_log(os.path.join(args.out, "server_packets.csv"))
    drop_rate = args.drop_rate
    drop_random.seed(args.seed)
    make_tasks(args.tasks, args.seed)

    server_socket = socket(AF_INET, SOCK_DGRAM)
    server_socket.bind((args.ip, args.port))
    server_socket.settimeout(POLL_INTERVAL)
    print(f"Command Server listening on {args.ip}:{args.port}")
    print(f"{args.tasks} tasks queued, waiting for {args.min_workers} workers")

    start_time = None
    deadline = time.time() + args.max_runtime

    while len(results) < args.tasks and time.time() < deadline:
        try:
            data, address = server_socket.recvfrom(2048)
            handle_packet(data, address)
        except SocketTimeout:
            pass
        except ConnectionResetError:
            pass   # Windows reports ICMP "port unreachable" this way

        if start_time is None:
            alive = sum(1 for w in workers.values() if w["alive"])
            if alive < args.min_workers:
                continue
            start_time = time.time()
            print(f"{alive} workers registered, starting dispatch")

        check_timeouts()
        assign_free_workers()

    end_time = time.time()
    finished = len(results) == args.tasks
    print("All tasks completed" if finished else "STOPPED: max runtime reached")

    send_shutdown()

    metrics["tasks_completed"] = len(results)
    if start_time is not None:
        metrics["total_completion_time_ms"] = round((end_time - start_time) * 1000, 1)
    metrics["final_rto_ms"] = round(rtt["rto"] * 1000, 1)
    for worker_id in sorted(workers):
        print(f"Worker {worker_id}: {workers[worker_id]['results_accepted']} results accepted")
    for name, value in metrics.items():
        print(f"{name}: {value}")

    write_metrics(os.path.join(args.out, "server_metrics.csv"), metrics)
    close_packet_log(packet_log)
    server_socket.close()


if __name__ == "__main__":
    main()
