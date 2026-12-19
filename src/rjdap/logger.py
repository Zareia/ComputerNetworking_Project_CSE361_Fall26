"""Packet and metrics logging.

Every sent/received packet is logged with a timestamp and header metadata (CSV).
Metrics: total_completion_time, reassigned_task_count,
duplicate_results_dropped, worker_idle_time_ms.
"""

import csv
import threading
import time

from protocol import MsgType

PACKET_LOG_FIELDS = [
    "timestamp", "direction", "peer", "message_type",
    "task_id", "worker_id", "attempt_number", "payload_length", "note"
]


def open_packet_log(path):
    """Open a CSV packet log. The lock lets two threads write safely."""

    log_file = open(path, "w", newline="")
    writer = csv.writer(log_file)
    writer.writerow(PACKET_LOG_FIELDS)
    return {"file": log_file, "writer": writer, "lock": threading.Lock()}


def log_packet(packet_log, direction, peer, message, note=""):
    """direction is SEND, RECV or DROP. message is a decoded message dict."""

    if packet_log is None:
        return
    row = [
        f"{time.time():.6f}",
        direction,
        f"{peer[0]}:{peer[1]}",
        MsgType(message["message_type"]).name,
        message["task_id"],
        message["worker_id"],
        message["attempt_number"],
        len(message["payload"]),
        note
    ]
    with packet_log["lock"]:
        packet_log["writer"].writerow(row)


def close_packet_log(packet_log):
    if packet_log is not None:
        packet_log["file"].close()


def write_metrics(path, metrics):
    """Write one metrics dictionary as a CSV file (header + one row)."""

    with open(path, "w", newline="") as metrics_file:
        writer = csv.DictWriter(metrics_file, fieldnames=list(metrics.keys()))
        writer.writeheader()
        writer.writerow(metrics)
