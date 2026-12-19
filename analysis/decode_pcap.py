"""Print the RJDAP header of every packet in a pcap (standard library only).

Usage:
    python3 analysis/decode_pcap.py results/severe_loss/run_1/capture.pcap            # all packets
    python3 analysis/decode_pcap.py results/severe_loss/run_1/capture.pcap --task 9   # one task
    add --heartbeats to also show HEARTBEAT packets
"""

import argparse
import struct

NAMES = ["WORKER_JOIN", "JOIN_ACK", "HEARTBEAT", "TASK_DISPATCH",
         "TASK_RESULT", "ACK_RESULT", "SHUTDOWN"]

parser = argparse.ArgumentParser()
parser.add_argument("pcap")
parser.add_argument("--task", type=int)
parser.add_argument("--heartbeats", action="store_true")
args = parser.parse_args()

with open(args.pcap, "rb") as pcap:
    pcap.read(24)   # pcap file header (tcpdump on lo uses Ethernet framing)
    while True:
        record = pcap.read(16)
        if len(record) < 16:
            break
        seconds, micros, length, _ = struct.unpack("<IIII", record)
        frame = pcap.read(length)
        ip = frame[14:]                      # skip 14-byte Ethernet header
        udp = ip[(ip[0] & 0x0F) * 4:]        # skip IP header
        source_port, dest_port = struct.unpack("!HH", udp[:4])
        rjdap = udp[8:]                      # skip 8-byte UDP header
        if len(rjdap) < 16:
            continue
        version, msg_type, task_id, worker_id, attempt, payload_len, checksum = \
            struct.unpack("!BBIHHHI", rjdap[:16])
        if args.task is not None and task_id != args.task:
            continue
        if msg_type == 2 and not args.heartbeats:
            continue
        name = NAMES[msg_type] if msg_type < len(NAMES) else f"TYPE_{msg_type}"
        print(f"{seconds}.{micros:06d}  {source_port:>5} -> {dest_port:<5}  {name:<13} "
              f"task={task_id} worker={worker_id} attempt={attempt} len={payload_len} "
              f"crc={checksum:#010x}")
