import math


def encode(value, point, config):
    if point.kind == 'text':
        if not isinstance(value, str):
            raise ValueError('PLC text must be a string')
        raw = value.encode(config.encoding)
        if len(raw) > point.count * 2:
            raise ValueError('PLC text byte length exceeds capacity')
        raw = raw.ljust(point.count * 2, b'\0')
    else:
        if point.kind == 'bool':
            if not isinstance(value, bool) and value not in (0, 1):
                raise ValueError('PLC boolean must be 0 or 1')
            value = int(value)
        elif point.kind == 'dimension':
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError('Invalid PLC dimension')
            scaled = value * config.dimension_scale
            if abs(scaled - round(scaled)) > 1e-6:
                raise ValueError('PLC dimension cannot be represented by configured scale')
            value = round(scaled)
        elif isinstance(value, bool) or not isinstance(value, int):
            raise ValueError('PLC integer required')
        maximum = 2 ** (16 * point.count) - 1
        if not 0 <= value <= maximum:
            raise ValueError('PLC integer overflow')
        raw = value.to_bytes(point.count * 2, 'big')
    chunks = [raw[i:i + 2] for i in range(0, len(raw), 2)]
    if config.byte_order == 'little':
        chunks = [chunk[::-1] for chunk in chunks]
    if config.word_order == 'little' and point.kind != 'text':
        chunks.reverse()
    return [int.from_bytes(chunk, 'big') for chunk in chunks]


def decode(words, point, config, length=None):
    if len(words) != point.count:
        raise ValueError('PLC response width mismatch')
    if any(isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 65535 for n in words):
        raise ValueError('Invalid PLC register')
    if point.bit is not None:
        return bool(words[0] & (1 << point.bit))
    chunks = [n.to_bytes(2, 'big') for n in words]
    if config.word_order == 'little' and point.kind != 'text':
        chunks.reverse()
    if config.byte_order == 'little':
        chunks = [chunk[::-1] for chunk in chunks]
    raw = b''.join(chunks)
    if point.kind == 'text':
        if length is None:
            raw = raw.rstrip(b'\0')
        else:
            if not isinstance(length, int) or not 0 <= length <= len(raw):
                raise ValueError('Invalid PLC string byte length')
            raw = raw[:length]
        return raw.decode(config.encoding, errors='strict')
    value = int.from_bytes(raw, 'big')
    if point.kind == 'bool':
        if value not in (0, 1):
            raise ValueError('Invalid PLC boolean register')
        return bool(value)
    return value / config.dimension_scale if point.kind == 'dimension' else value
