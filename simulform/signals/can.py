"""Classical CAN 11-bit data frames. Checks use independently sampled bit values."""

from __future__ import annotations

from .serial import msb, to_byte


def checksum(bits):
    """CAN-15 frame check, generator x^15 + x^14 + x^10 + x^8 + x^7 + x^4 + x^3 + 1."""
    reg = 0
    for b in bits:
        feedback = ((reg >> 14) ^ b) & 1
        reg = (reg << 1) & 0x7FFF
        if feedback:
            reg ^= 0x4599
    return reg


def encode_frame(ident, payload):
    body = [0, *msb(ident, 11), 0, 0, 0, *msb(len(payload), 4)]
    for byte in payload:
        body.extend(msb(byte))
    body.extend(msb(checksum(body), 15))
    line = []
    length = 0
    for b in body:
        length = length + 1 if line and line[-1] == b else 1
        line.append(b)
        if length == 5:
            line.append(1 - b)
            length = 1
    ack_index = len(line) + 1
    line.extend([1] * 10)
    return line, ack_index


def parse_frame(wire):
    out = {
        "valid": False,
        "stuff": False,
        "crc": False,
        "ack": False,
        "header": False,
        "eof": False,
        "decoded": [],
        "id": None,
        "length": None,
        "check": None,
        "error": "帧长度不足",
    }
    bits = []
    last = None
    count = 0
    end = None
    cursor = 0
    while cursor < len(wire):
        b = wire[cursor]
        cursor += 1
        if b not in (0, 1):
            out["error"] = "位电平落在接收门限之间"
            return out
        if count == 5:
            if b == last:
                out["error"] = "填充位错误"
                return out
            count = 1
            last = b
        else:
            count = count + 1 if b == last else 1
            last = b
            bits.append(b)
            if len(bits) == 19:
                out.update(id=to_byte(bits[1:12]), length=to_byte(bits[15:19]))
                if bits[0] != 0 or bits[12:15] != [0, 0, 0] or out["length"] > 8:
                    out["error"] = "需要 11 位标准数据帧，长度 0 到 8"
                    return out
                out["header"] = True
                end = 19 + out["length"] * 8 + 15
        if len(bits) == end and count != 5:
            break
    if len(bits) != end or count == 5 or cursor + 10 > len(wire):
        return out
    out["stuff"] = True
    out["decoded"] = [to_byte(bits[k : k + 8]) for k in range(19, end - 15, 8)]
    out["check"] = to_byte(bits[-15:])
    out["crc"] = checksum(bits[:-15]) == out["check"]
    delim = wire[cursor : cursor + 10]
    out["ack"] = delim[1] == 0
    out["eof"] = delim[0] == 1 and delim[2:] == [1] * 8
    out["valid"] = out["crc"] and out["eof"] and out["ack"]
    out["error"] = "、".join(
        name
        for k, name in (("crc", "CRC 错误"), ("eof", "帧界定符错误"), ("ack", "没有 ACK"))
        if not out[k]
    )
    return out
