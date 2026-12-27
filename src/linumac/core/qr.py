"""Pure-Python QR code generator (byte mode, versions 1-10, ECC L/M).

No third-party dependencies. Produces a boolean module matrix, SVG, and
terminal-friendly ASCII art. Used for LAN sideload download links.
"""

from __future__ import annotations

from typing import Iterable


class QRError(Exception):
    pass


# Tables indexed by version (1..10).
_TOTAL_CODEWORDS = [0, 26, 44, 70, 100, 134, 172, 196, 242, 292, 346]
_ECC_PER_BLOCK = {
    "L": [0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18],
    "M": [0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26],
}
_NUM_BLOCKS = {
    "L": [0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4],
    "M": [0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5],
}
_ALIGNMENT = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}
_ECC_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for i, coeff in enumerate(poly):
            nxt[i] ^= coeff
            nxt[i + 1] ^= _gf_mul(coeff, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly


def _rs_remainder(data: Iterable[int], degree: int) -> list[int]:
    gen = _rs_generator(degree)
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for i in range(degree):
            rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _data_capacity(version: int, ecc: str) -> int:
    total = _TOTAL_CODEWORDS[version]
    ecc_len = _ECC_PER_BLOCK[ecc][version] * _NUM_BLOCKS[ecc][version]
    return total - ecc_len


def _encode_data(payload: bytes, version: int, ecc: str) -> list[int]:
    capacity_bits = _data_capacity(version, ecc) * 8
    count_bits = 8 if version <= 9 else 16
    bits: list[int] = []

    def append_bits(value: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((value >> i) & 1)

    append_bits(0b0100, 4)
    append_bits(len(payload), count_bits)
    for byte in payload:
        append_bits(byte, 8)
    if len(bits) > capacity_bits:
        raise QRError("Payload exceeds QR capacity")
    append_bits(0, min(4, capacity_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    data = bytearray()
    for i in range(0, len(bits), 8):
        val = 0
        for bit in bits[i:i + 8]:
            val = (val << 1) | bit
        data.append(val)
    pad = [0xEC, 0x11]
    idx = 0
    while len(data) < capacity_bits // 8:
        data.append(pad[idx % 2])
        idx += 1
    return list(data)


def _interleave(data: list[int], version: int, ecc: str) -> list[int]:
    num_blocks = _NUM_BLOCKS[ecc][version]
    ecc_len = _ECC_PER_BLOCK[ecc][version]
    total_data = len(data)
    short_len = total_data // num_blocks
    num_short = num_blocks - (total_data % num_blocks)
    blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    offset = 0
    for i in range(num_blocks):
        length = short_len + (0 if i < num_short else 1)
        block = data[offset:offset + length]
        offset += length
        blocks.append(block)
        ecc_blocks.append(_rs_remainder(block, ecc_len))
    result: list[int] = []
    max_len = max(len(b) for b in blocks)
    for i in range(max_len):
        for block in blocks:
            if i < len(block):
                result.append(block[i])
    for i in range(ecc_len):
        for block in ecc_blocks:
            result.append(block[i])
    return result


def _draw_function_patterns(size: int, version: int):
    modules = [[False] * size for _ in range(size)]
    is_function = [[False] * size for _ in range(size)]

    def set_fn(x: int, y: int, dark: bool) -> None:
        if 0 <= x < size and 0 <= y < size:
            modules[y][x] = dark
            is_function[y][x] = True

    # Timing patterns
    for i in range(size):
        set_fn(6, i, i % 2 == 0)
        set_fn(i, 6, i % 2 == 0)

    # Finder patterns + separators
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                dark = dist not in (2, 4)
                set_fn(cx + dx, cy + dy, dark)

    # Alignment patterns
    positions = _ALIGNMENT[version]
    last = len(positions) - 1
    for i, cy in enumerate(positions):
        for j, cx in enumerate(positions):
            # Skip only the three alignment positions that overlap finder patterns.
            if (i == 0 and j == 0) or (i == 0 and j == last) or (i == last and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    dark = max(abs(dx), abs(dy)) != 1
                    set_fn(cx + dx, cy + dy, dark)

    return modules, is_function, set_fn


def _format_bits(ecc: str, mask: int) -> int:
    data = (_ECC_BITS[ecc] << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _draw_format_bits(set_fn, size: int, ecc: str, mask: int) -> None:
    bits = _format_bits(ecc, mask)

    def bit(i: int) -> bool:
        return ((bits >> i) & 1) != 0

    for i in range(6):
        set_fn(8, i, bit(i))
    set_fn(8, 7, bit(6))
    set_fn(8, 8, bit(7))
    set_fn(7, 8, bit(8))
    for i in range(9, 15):
        set_fn(14 - i, 8, bit(i))
    for i in range(8):
        set_fn(size - 1 - i, 8, bit(i))
    for i in range(8, 15):
        set_fn(8, size - 15 + i, bit(i))
    set_fn(8, size - 8, True)


def _draw_version_info(set_fn, size: int, version: int) -> None:
    if version < 7:
        return
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    bits = (version << 12) | rem
    for i in range(18):
        dark = ((bits >> i) & 1) != 0
        a = size - 11 + (i % 3)
        b = i // 3
        set_fn(a, b, dark)
        set_fn(b, a, dark)


def _mask_condition(mask: int, x: int, y: int) -> bool:
    if mask == 0:
        return (x + y) % 2 == 0
    if mask == 1:
        return y % 2 == 0
    if mask == 2:
        return x % 3 == 0
    if mask == 3:
        return (x + y) % 3 == 0
    if mask == 4:
        return (x // 3 + y // 2) % 2 == 0
    if mask == 5:
        return (x * y) % 2 + (x * y) % 3 == 0
    if mask == 6:
        return ((x * y) % 2 + (x * y) % 3) % 2 == 0
    return ((x + y) % 2 + (x * y) % 3) % 2 == 0


def _penalty_score(modules: list[list[bool]]) -> int:
    size = len(modules)
    score = 0
    # Rule 1: runs of 5+ same-color modules
    for row in modules:
        run_color = row[0]
        run_len = 1
        for val in row[1:]:
            if val == run_color:
                run_len += 1
                if run_len == 5:
                    score += 3
                elif run_len > 5:
                    score += 1
            else:
                run_color = val
                run_len = 1
    for x in range(size):
        run_color = modules[0][x]
        run_len = 1
        for y in range(1, size):
            val = modules[y][x]
            if val == run_color:
                run_len += 1
                if run_len == 5:
                    score += 3
                elif run_len > 5:
                    score += 1
            else:
                run_color = val
                run_len = 1
    # Rule 2: 2x2 blocks
    for y in range(size - 1):
        row0 = modules[y]
        row1 = modules[y + 1]
        for x in range(size - 1):
            if row0[x] == row0[x + 1] == row1[x] == row1[x + 1]:
                score += 3
    # Rule 3: finder-like patterns
    pat_a = [True, False, True, True, True, False, True, False, False, False, False]
    pat_b = [False, False, False, False, True, False, True, True, True, False, True]
    for y in range(size):
        row = modules[y]
        for x in range(size - 10):
            window = row[x:x + 11]
            if window == pat_a or window == pat_b:
                score += 40
    for x in range(size):
        col = [modules[y][x] for y in range(size)]
        for y in range(size - 10):
            window = col[y:y + 11]
            if window == pat_a or window == pat_b:
                score += 40
    # Rule 4: dark balance
    dark = sum(1 for row in modules for val in row if val)
    total = size * size
    percent = dark * 100 / total
    score += int(abs(percent - 50) / 5) * 10
    return score


def make_qr(text: str, ecc: str = "L") -> list[list[bool]]:
    """Return a QR module matrix (list of rows, True = dark)."""
    if ecc not in _ECC_PER_BLOCK:
        raise QRError("Supported ECC levels: L, M")
    payload = text.encode("utf-8")
    version = None
    for v in range(1, 11):
        count_bits = 8 if v <= 9 else 16
        needed_bits = 4 + count_bits + len(payload) * 8
        if needed_bits <= _data_capacity(v, ecc) * 8:
            version = v
            break
    if version is None:
        raise QRError("Payload too large for supported QR versions (1-10)")

    size = 17 + 4 * version
    modules, is_function, set_fn = _draw_function_patterns(size, version)
    _draw_format_bits(set_fn, size, ecc, 0)
    _draw_version_info(set_fn, size, version)

    data_codewords = _encode_data(payload, version, ecc)
    all_codewords = _interleave(data_codewords, version, ecc)
    bits: list[int] = []
    for byte in all_codewords:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)

    bit_index = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = size - 1 - vert if upward else vert
                if not is_function[y][x]:
                    dark = False
                    if bit_index < len(bits):
                        dark = bits[bit_index] == 1
                    bit_index += 1
                    modules[y][x] = dark
        right -= 2

    best_modules: list[list[bool]] | None = None
    best_score: int | None = None
    for mask in range(8):
        candidate = [row[:] for row in modules]
        for y in range(size):
            for x in range(size):
                if not is_function[y][x] and _mask_condition(mask, x, y):
                    candidate[y][x] = not candidate[y][x]

        def set_mask_fn(x: int, y: int, dark: bool) -> None:
            if 0 <= x < size and 0 <= y < size:
                candidate[y][x] = dark

        _draw_format_bits(set_mask_fn, size, ecc, mask)
        score = _penalty_score(candidate)
        if best_score is None or score < best_score:
            best_score = score
            best_modules = candidate
    assert best_modules is not None
    return best_modules


def qr_svg(text: str, *, border: int = 4, scale: int = 6, ecc: str = "L") -> str:
    matrix = make_qr(text, ecc=ecc)
    size = len(matrix)
    dim = size + border * 2
    parts: list[str] = []
    for y, row in enumerate(matrix):
        x = 0
        while x < size:
            if row[x]:
                start = x
                while x < size and row[x]:
                    x += 1
                parts.append(
                    f'<rect x="{(start + border) * scale}" y="{(y + border) * scale}" '
                    f'width="{(x - start) * scale}" height="{scale}"/>'
                )
            else:
                x += 1
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim * scale} {dim * scale}" '
        f'width="100%" height="100%" shape-rendering="crispEdges" role="img" aria-label="QR code">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<g fill="#000000">{"".join(parts)}</g></svg>'
    )


def qr_ascii(text: str, *, border: int = 2, ecc: str = "L") -> str:
    matrix = make_qr(text, ecc=ecc)
    size = len(matrix)
    lines: list[str] = []
    for _ in range(border):
        lines.append("  " * (size + border * 2))
    for row in matrix:
        line = "  " * border
        line += "".join("██" if val else "  " for val in row)
        line += "  " * border
        lines.append(line)
    for _ in range(border):
        lines.append("  " * (size + border * 2))
    return "\n".join(lines)
