"""LZMA1 streams as Supvan's printers take them: the .lzma header with the exact size, no end marker, as a printer
drops what follows one and Python's lzma always writes it (heeen/supvan-cups, MIT, compress.rs). Coded as the LZMA
SDK's LzmaEnc.c, its matches found on hash chains, within a few percent of liblzma on labels."""

import struct

# lc 3, lp 0, pb 2: (pb * 5 + lp) * 9 + lc
PROPERTIES = 0x5d
DICTIONARY = 8192
MIN_MATCH, MAX_MATCH = 2, 273
# Positions looked at back along a hash chain, and the length of a match
# taken without looking further
DEPTH = 32
NICE = 128

_TOP = 1 << 24
# Probabilities of 11 bits, half to start with, moved by a 32nd
_HALF, _MOVE = 1024, 5
# The state after a literal, by the state before
_AFTER_LITERAL = (0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 4, 5)


class _RangeCoder:
    """The range coder of LzmaEnc.c: bits by their probabilities, which
    learn from them, and bits as likely one as the other (direct)."""

    def __init__(self):
        self.out = bytearray()
        self.low, self.range, self.cache, self.pending = 0, 0xffffffff, 0, 1

    def shift(self):
        low = self.low
        if low < 0xff000000 or low >> 32:
            carry = low >> 32
            self.out.append((self.cache + carry) & 0xff)
            self.out += bytes([(0xff + carry) & 0xff]) * (self.pending - 1)
            self.pending, self.cache = 0, (low >> 24) & 0xff
        self.pending += 1
        self.low = (low & 0xffffff) << 8

    def bit(self, probs: list[int], i: int, bit: int):
        p = probs[i]
        bound = (self.range >> 11) * p
        if bit:
            self.low += bound
            self.range -= bound
            probs[i] = p - (p >> _MOVE)
        else:
            self.range = bound
            probs[i] = p + ((2048 - p) >> _MOVE)
        while self.range < _TOP:
            self.range <<= 8
            self.shift()

    def direct(self, value: int, bits: int):
        for k in range(bits - 1, -1, -1):
            self.range >>= 1
            if value >> k & 1:
                self.low += self.range
            if self.range < _TOP:
                self.range <<= 8
                self.shift()

    def tree(self, probs: list[int], base: int, bits: int, symbol: int):
        m = 1
        for k in range(bits - 1, -1, -1):
            b = symbol >> k & 1
            self.bit(probs, base + m, b)
            m = m << 1 | b

    def reverse(self, probs: list[int], base: int, bits: int, symbol: int):
        m = 1
        for _ in range(bits):
            b = symbol & 1
            self.bit(probs, base + m, b)
            m = m << 1 | b
            symbol >>= 1

    def finish(self) -> bytes:
        for _ in range(5):
            self.shift()
        return bytes(self.out)


def _lengths() -> list[list[int]]:
    """Probabilities of a length coder: choice and choice 2, the low and middle
    trees of the 4 positions, the high tree."""
    return [[_HALF] * 2, [_HALF] * 32, [_HALF] * 32, [_HALF] * 256]


def _length(rc: _RangeCoder, coder: list[list[int]], length: int, pos_state: int):
    choice, low, mid, high = coder
    length -= MIN_MATCH
    if length < 8:
        rc.bit(choice, 0, 0)
        rc.tree(low, pos_state << 3, 3, length)
        return
    rc.bit(choice, 0, 1)
    if length < 16:
        rc.bit(choice, 1, 0)
        rc.tree(mid, pos_state << 3, 3, length - 8)
    else:
        rc.bit(choice, 1, 1)
        rc.tree(high, 0, 8, length - 16)


def _slot(distance: int) -> int:
    if distance < 4:
        return distance
    top = distance.bit_length() - 1
    return 2 * top + (distance >> (top - 1) & 1)


def _same(data: bytes, a: int, b: int, limit: int) -> int:
    """How many bytes from a and from b on are the same, up to limit."""
    n = 0
    while n + 16 <= limit and data[a + n:a + n + 16] == data[b + n:b + n + 16]:
        n += 16
    while n < limit and data[a + n] == data[b + n]:
        n += 1
    return n


def _worth(length: int, distance: int) -> bool:
    """Whether a match takes fewer bits than its bytes do as literals, about:
    the farther back, the longer it has to be."""
    return length >= 3 + (distance >= 64) + (distance >= 512) + (distance >= 4096)


class _Chains:
    """The positions of each 3 bytes of data inserted so far, each linked to
    the one before it, and the longest match at a position along them."""

    def __init__(self, data: bytes):
        self.data, self.last, self.before = data, {}, [-1] * len(data)

    def insert(self, pos: int):
        if pos + 2 < len(self.data):
            key = self.data[pos:pos + 3]
            self.before[pos] = self.last.get(key, -1)
            self.last[key] = pos

    def longest(self, pos: int) -> tuple[int, int]:
        """The longest match at pos along its hash chain, and its distance."""
        data, before, n = self.data, self.before, len(self.data)
        length = distance = 0
        if pos + 2 < n:
            limit = min(MAX_MATCH, n - pos)
            candidate, depth = self.last.get(data[pos:pos + 3], -1), DEPTH
            while candidate >= 0 and depth and length < limit and pos - candidate - 1 < DICTIONARY:
                if data[candidate + length] == data[pos + length]:
                    found = _same(data, candidate, pos, limit)
                    if found > length:
                        length, distance = found, pos - candidate - 1
                        if found >= NICE:
                            break
                candidate, depth = before[candidate], depth - 1
        return length, distance


def compress(data: bytes) -> bytes:
    """data as an LZMA1 stream with the header of the .lzma format, its exact
    size and no end marker."""
    data = bytes(data)
    n = len(data)
    rc = _RangeCoder()
    bit = rc.bit
    # By state and position: whether a match, by state whether a repeated one,
    # which of the four and whether a repeated match of one byte
    is_match, is_rep0_long = [_HALF] * 48, [_HALF] * 48
    is_rep, is_rep_g0, is_rep_g1, is_rep_g2 = ([_HALF] * 12 for _ in range(4))
    literals = [_HALF] * (0x300 << 3)
    slots, special, align = [_HALF] * 256, [_HALF] * 114, [_HALF] * 16
    match_lengths, rep_lengths = _lengths(), _lengths()
    reps, state = [0, 0, 0, 0], 0
    chains = _Chains(data)
    insert, longest = chains.insert, chains.longest
    # The match at the next position the lazy check looked for: the chains
    # stay as they are until it is coded
    ahead = None
    pos = 0
    while pos < n:
        pos_state = pos & 3
        limit = min(MAX_MATCH, n - pos)
        rep_length = rep_index = 0
        byte = data[pos]
        for i, distance in enumerate(reps):
            if distance < pos and data[pos - distance - 1] == byte:
                length = _same(data, pos - distance - 1, pos, limit)
                if length > rep_length:
                    rep_length, rep_index = length, i
        main_length, main_distance = ahead[1] if ahead is not None and ahead[0] == pos else longest(pos)
        insert(pos)
        context = (state << 2) + pos_state
        # A repeated match costs fewer bits than a new one a byte or two longer (LzmaEnc.c GetOptimumFast)
        if rep_length >= MIN_MATCH and (rep_length + 1 >= main_length
                                        or rep_length + 2 >= main_length and main_distance >= 1 << 9):
            rc.bit(is_match, context, 1)
            rc.bit(is_rep, state, 1)
            if rep_index == 0:
                rc.bit(is_rep_g0, state, 0)
                rc.bit(is_rep0_long, context, 1)
            else:
                rc.bit(is_rep_g0, state, 1)
                rc.bit(is_rep_g1, state, rep_index > 1)
                if rep_index > 1:
                    rc.bit(is_rep_g2, state, rep_index - 2)
                reps.insert(0, reps.pop(rep_index))
            _length(rc, rep_lengths, rep_length, pos_state)
            state = 8 if state < 7 else 11
            length = rep_length
        elif _worth(main_length, main_distance) and (ahead := (pos + 1, longest(pos + 1)))[1][0] <= main_length + 1:
            rc.bit(is_match, context, 1)
            rc.bit(is_rep, state, 0)
            _length(rc, match_lengths, main_length, pos_state)
            slot = _slot(main_distance)
            rc.tree(slots, min(main_length - MIN_MATCH, 3) << 6, 6, slot)
            if slot >= 4:
                bits = (slot >> 1) - 1
                base = (2 | slot & 1) << bits
                if slot < 14:
                    rc.reverse(special, base - slot - 1, bits, main_distance - base)
                else:
                    rc.direct((main_distance - base) >> 4, bits - 4)
                    rc.reverse(align, 0, 4, (main_distance - base) & 15)
            reps = [main_distance] + reps[:3]
            state = 7 if state < 7 else 10
            length = main_length
        elif reps[0] < pos and data[pos - reps[0] - 1] == byte:
            # The byte of the last match again
            rc.bit(is_match, context, 1)
            rc.bit(is_rep, state, 1)
            rc.bit(is_rep_g0, state, 0)
            rc.bit(is_rep0_long, context, 0)
            state = 9 if state < 7 else 11
            length = 1
        else:
            rc.bit(is_match, context, 0)
            base = 0x300 * (data[pos - 1] >> 5) if pos else 0
            symbol = byte | 0x100
            if state < 7:
                while symbol < 0x10000:
                    bit(literals, base + (symbol >> 8), symbol >> 7 & 1)
                    symbol <<= 1
            else:
                # After a match the byte at its distance tells the likely bits
                match, offset = data[pos - reps[0] - 1], 0x100
                while symbol < 0x10000:
                    match <<= 1
                    bit(literals, base + offset + (match & offset) + (symbol >> 8), symbol >> 7 & 1)
                    symbol <<= 1
                    offset &= ~(match ^ symbol)
            state = _AFTER_LITERAL[state]
            length = 1
        for skipped in range(pos + 1, pos + length):
            insert(skipped)
        pos += length
    return struct.pack('<BIQ', PROPERTIES, DICTIONARY, n) + rc.finish()
