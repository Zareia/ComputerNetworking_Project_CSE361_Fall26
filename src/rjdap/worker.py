"""RJDAP compute node (worker client).

Run:  python3 worker.py <worker_id> --out <folder>

The worker registers with the server, sends a HEARTBEAT every 100 ms,
computes every task it receives, and retransmits each TASK_RESULT until
the matching ACK_RESULT arrives (with a retry limit).
"""

import argparse
import os
import random
import socket
import sys
import threading
import time

from protocol import *
from logger import open_packet_log, log_packet, close_packet_log, write_metrics


# Server configuration
SERVER_IP = "127.0.0.1"
SERVER_PORT = 5000

HEARTBEAT_INTERVAL = 0.1      # seconds between heartbeats
JOIN_RETRY_INTERVAL = 0.5     # resend WORKER_JOIN if no JOIN_ACK
JOIN_MAX_TRIES = 10
RESULT_RTO = 0.3              # first result retransmission timeout
MAX_RESULT_RETRIES = 5        # retries wait 0.3, 0.6, 1.2, 2.4, 4.8 s, then give up
SERVER_SILENCE_LIMIT = 5.0    # exit if the server says nothing for this long
POLL_INTERVAL = 0.02

worker_socket = None
server_address = None
packet_log = None
running = True
drop_random = random.Random(0)
drop_rate = 0.0

metrics = {
    "worker_id": 0,
    "tasks_computed": 0,
    "worker_idle_time_ms": 0,
    "compute_time_ms": 0,
    "result_retransmissions": 0,
    "results_given_up": 0,
    "duplicate_dispatches": 0,
    "stale_acks_ignored": 0,
    "malformed_packets": 0,
    "exit_reason": "",
}


def send_packet(packet, note=""):
    """Send one packet to the server and log it. --drop-rate can drop it."""
    message = decode_message(packet)
    if drop_rate > 0 and drop_random.random() < drop_rate:
        log_packet(packet_log, "DROP", server_address, message, "emulated loss")
        return
    worker_socket.sendto(packet, server_address)
    log_packet(packet_log, "SEND", server_address, message, note)


def heartbeat_loop(worker_id):
    """Runs in a background thread: tells the server we are alive."""
    while running:
        packet = encode_message(msg_type=MsgType.HEARTBEAT, worker_id=worker_id)
        try:
            send_packet(packet)
        except OSError:
            break
        time.sleep(HEARTBEAT_INTERVAL)


def receive_from_server():
    """Return a decoded message from the server, or None on timeout/bad packet."""
    try:
        data, address = worker_socket.recvfrom(2048)
    except (socket.timeout, ConnectionResetError):
        return None
    if address != server_address:
        print("Packet received from unexpected address")
        return None
    try:
        message = decode_message(data)
    except ValueError as error:
        metrics["malformed_packets"] += 1
        print(f"Protocol error: {error}")
        return None
    log_packet(packet_log, "RECV", address, message)
    return message


def register(worker_id):
    """Send WORKER_JOIN until a JOIN_ACK arrives (it may be lost)."""
    join_message = encode_message(msg_type=MsgType.WORKER_JOIN, worker_id=worker_id)
    for attempt in range(JOIN_MAX_TRIES):
        send_packet(join_message)
        print(f"Worker {worker_id}: WORKER_JOIN sent (try {attempt + 1})")
        give_up_time = time.time() + JOIN_RETRY_INTERVAL
        while time.time() < give_up_time:
            response = receive_from_server()
            if response is None or response["worker_id"] != worker_id:
                continue
            if response["message_type"] == MsgType.JOIN_ACK:
                print("JOIN_ACK received. Registration successful!")
                return True
            if response["message_type"] == MsgType.TASK_DISPATCH:
                # The JOIN_ACK was lost but the server is already sending us
                # work, so we are registered. This task packet is dropped;
                # the server re-sends it after its retransmission timeout.
                print("TASK_DISPATCH received before JOIN_ACK. Registration successful!")
                return True
    return False


def compute(task_data, compute_ms):
    """The task: add up a comma-separated list of numbers.
    compute_ms simulates a heavier computation."""
    numbers = [int(n) for n in task_data.decode("utf-8").split(",")]
    time.sleep(compute_ms / 1000)
    return sum(numbers)


def main():
    global worker_socket, server_address, packet_log, running, drop_rate

    parser = argparse.ArgumentParser(description="RJDAP worker")
    parser.add_argument("worker_id", type=int)
    parser.add_argument("--server-ip", default=SERVER_IP)
    parser.add_argument("--port", type=int, default=SERVER_PORT)
    parser.add_argument("--compute-ms", type=float, default=5,
                        help="simulated computation time per task")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--drop-rate", type=float, default=0.0,
                        help="emulated loss of outgoing packets (testing only)")
    parser.add_argument("--out", default=".", help="folder for logs and metrics")
    args = parser.parse_args()

    worker_id = args.worker_id
    if not 1 <= worker_id <= 65535:
        print("Worker ID must be between 1 and 65535")
        sys.exit(1)

    os.makedirs(args.out, exist_ok=True)
    packet_log = open_packet_log(os.path.join(args.out, f"worker_{worker_id}_packets.csv"))
    drop_rate = args.drop_rate
    drop_random.seed(args.seed * 1000 + worker_id)
    metrics["worker_id"] = worker_id

    # Create UDP socket
    worker_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    worker_socket.settimeout(POLL_INTERVAL)
    server_address = (args.server_ip, args.port)

    if not register(worker_id):
        print("Timeout: server did not answer WORKER_JOIN")
        metrics["exit_reason"] = "join_failed"
        finish(worker_id, args.out, time.time(), 0)
        return

    threading.Thread(target=heartbeat_loop, args=(worker_id,), daemon=True).start()

    fragments = {}         # task_id -> {fragment index: data}  (reassembly buffer)
    computed = {}          # task_id -> result  (so a re-sent task is not computed twice)
    pending = {}           # task_id -> [packet, next_retry_time, retries, timeout]
    compute_time = 0.0
    start_time = time.time()
    last_heard = time.time()

    while True:
        message = receive_from_server()
        now = time.time()

        if message is None:
            if now - last_heard > SERVER_SILENCE_LIMIT:
                print("Server silent, exiting")
                metrics["exit_reason"] = "server_silent"
                break
        else:
            last_heard = now
            message_type = message["message_type"]
            task_id = message["task_id"]

            if message["worker_id"] != worker_id:
                print("Message for another worker ignored")

            elif message_type == MsgType.SHUTDOWN:
                print("SHUTDOWN received")
                metrics["exit_reason"] = "shutdown"
                break

            elif message_type == MsgType.ACK_RESULT:
                if task_id in pending:
                    del pending[task_id]          # stop retransmitting
                else:
                    metrics["stale_acks_ignored"] += 1   # late/duplicate ACK

            elif message_type == MsgType.TASK_DISPATCH:
                try:
                    index, count, data = read_fragment(message["payload"])
                except ValueError as error:
                    metrics["malformed_packets"] += 1
                    print(f"Protocol error: {error}")
                    continue

                if task_id in computed:
                    # The server re-sent a task we already did (our result or
                    # its ACK was lost). Re-send the stored result, don't recompute.
                    if index == 0:
                        metrics["duplicate_dispatches"] += 1
                        result_message = encode_message(
                            msg_type=MsgType.TASK_RESULT, worker_id=worker_id,
                            task_id=task_id, attempt_num=message["attempt_number"],
                            payload=str(computed[task_id]))
                        send_packet(result_message, "result re-sent for re-dispatched task")
                        pending[task_id] = [result_message, now + RESULT_RTO, 0, RESULT_RTO]
                    continue

                # Reassemble fragments
                fragments.setdefault(task_id, {})[index] = data
                if len(fragments[task_id]) < count:
                    continue
                task_data = b"".join(fragments[task_id][i] for i in range(count))
                del fragments[task_id]

                try:
                    compute_start = time.time()
                    result = compute(task_data, args.compute_ms)
                    compute_time += time.time() - compute_start
                except ValueError:
                    print(f"Task {task_id}: bad task data")
                    continue

                computed[task_id] = result
                metrics["tasks_computed"] += 1

                result_message = encode_message(
                    msg_type=MsgType.TASK_RESULT, worker_id=worker_id,
                    task_id=task_id, attempt_num=message["attempt_number"],
                    payload=str(result))
                send_packet(result_message)
                pending[task_id] = [result_message, time.time() + RESULT_RTO, 0, RESULT_RTO]

            else:
                print(f"Unexpected message type {MsgType(message_type).name}")

        # Retransmit results whose ACK did not arrive in time.
        # The timeout doubles each retry; after MAX_RESULT_RETRIES we give up
        # (the server will re-send the task if it never got the result).
        now = time.time()
        for task_id in list(pending):
            packet, next_retry, retries, timeout = pending[task_id]
            if now < next_retry:
                continue
            if retries >= MAX_RESULT_RETRIES:
                metrics["results_given_up"] += 1
                del pending[task_id]
                continue
            send_packet(packet, "result retransmission")
            metrics["result_retransmissions"] += 1
            pending[task_id] = [packet, now + timeout * 2, retries + 1, timeout * 2]

    running = False
    finish(worker_id, args.out, start_time, compute_time)


def finish(worker_id, out_folder, start_time, compute_time):
    """Print and save the worker metrics."""
    total_time = time.time() - start_time
    metrics["compute_time_ms"] = round(compute_time * 1000, 1)
    metrics["worker_idle_time_ms"] = round((total_time - compute_time) * 1000, 1)
    for name, value in metrics.items():
        print(f"{name}: {value}")
    write_metrics(os.path.join(out_folder, f"worker_{worker_id}_metrics.csv"), metrics)
    close_packet_log(packet_log)
    worker_socket.close()


if __name__ == "__main__":
    main()
