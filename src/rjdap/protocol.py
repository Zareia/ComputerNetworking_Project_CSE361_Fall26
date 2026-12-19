from enum import IntEnum
import struct
import zlib

PROTOCOL_ID = 0x524A  # "RJ"
VERSION = 1
MAX_PAYLOAD = 512  # bytes, per project constraint


class MsgType(IntEnum):
    WORKER_JOIN = 0
    JOIN_ACK = 1
    HEARTBEAT = 2
    TASK_DISPATCH = 3
    TASK_RESULT = 4
    ACK_RESULT = 5
    SHUTDOWN = 6  # server tells workers the queue is finished


HEADER_FORMAT = "!BBIHHHI"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)


def encode_message(msg_type, worker_id, task_id=0, attempt_num=0, payload=b""):

    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("Payload exceeds 512 bytes")



    checksum = zlib.crc32(payload)

    header = struct.pack(
        HEADER_FORMAT,
        VERSION,
        msg_type,
        task_id,
        worker_id,
        attempt_num,
        len(payload),
        checksum
    )

    return header + payload


def decode_message(data):

    if len(data) < HEADER_SIZE:
        raise ValueError("Packet is smaller than the header")

    version,msg_type,task_id,worker_id,attempt,payload_length,checksum = struct.unpack(HEADER_FORMAT,data[:HEADER_SIZE])

    payload = data[HEADER_SIZE:]

    if version != VERSION:
        raise ValueError("Unsupported protocol version")
    if msg_type not in [t.value for t in MsgType]:
        raise ValueError(f"Unknown message type {msg_type}")
    if payload_length > MAX_PAYLOAD:
        raise ValueError("Payload exceeds 512 bytes")
    if payload_length != len(payload):
        raise ValueError("Invalid payload length")
    if checksum != (zlib.crc32(payload)):
        raise ValueError("Checksum Mismatch")

    return {
        "version" : version,
        "message_type" : msg_type,
        "task_id" : task_id,
        "worker_id" : worker_id,
        "attempt_number" : attempt,
        "payload" : payload
    }


# ---------------------------------
# Fragmentation of TASK_DISPATCH
# ---------------------------------
# Every TASK_DISPATCH payload starts with a 2-byte fragment prefix:
#   byte 0 = fragment index (0, 1, 2, ...)
#   byte 1 = fragment count (total number of fragments)
# followed by up to 510 bytes of task data, so each packet's payload
# (prefix + data) never exceeds MAX_PAYLOAD = 512 bytes.

FRAGMENT_PREFIX_SIZE = 2
FRAGMENT_DATA_SIZE = MAX_PAYLOAD - FRAGMENT_PREFIX_SIZE  # 510 bytes


def make_dispatch_packets(task_id, worker_id, attempt_num, task_data):
    """Split task data into one or more TASK_DISPATCH packets."""

    if isinstance(task_data, str):
        task_data = task_data.encode("utf-8")

    chunks = []
    for start in range(0, len(task_data), FRAGMENT_DATA_SIZE):
        chunks.append(task_data[start:start + FRAGMENT_DATA_SIZE])
    if not chunks:
        chunks = [b""]
    if len(chunks) > 255:
        raise ValueError("Task data too large (max 255 fragments)")

    packets = []
    for index, chunk in enumerate(chunks):
        payload = bytes([index, len(chunks)]) + chunk
        packets.append(encode_message(
            msg_type=MsgType.TASK_DISPATCH,
            worker_id=worker_id,
            task_id=task_id,
            attempt_num=attempt_num,
            payload=payload
        ))
    return packets


def read_fragment(payload):
    """Return (index, count, data) from a TASK_DISPATCH payload."""

    if len(payload) < FRAGMENT_PREFIX_SIZE:
        raise ValueError("Fragment prefix missing")

    index = payload[0]
    count = payload[1]
    if count == 0 or index >= count:
        raise ValueError("Invalid fragment index/count")

    return index, count, payload[FRAGMENT_PREFIX_SIZE:]
