"""Лёгкий чистый ISO/IEC 18004 QR-генератор (Byte mode, ECC-L, V1–V10) и QWidget-рендерер.

Не требует внешних зависимостей (qrcode/Pillow) и идеально упаковывается в PyInstaller.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

# GF(256) таблицы (примитивный полином 0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]

# Таблица версий V1..V10 для уровня коррекции L (ISO/IEC 18004 Table 9):
# version: (total_data_cw, ec_per_block, [(num_blocks, data_cw_in_block), ...], align_coords)
_VERSION_SPEC: dict[int, tuple[int, int, list[tuple[int, int]], list[int]]] = {
    1: (19, 7, [(1, 19)], []),
    2: (34, 10, [(1, 34)], [6, 18]),
    3: (55, 15, [(1, 55)], [6, 22]),
    4: (80, 20, [(1, 80)], [6, 26]),
    5: (108, 26, [(1, 108)], [6, 30]),
    6: (136, 18, [(2, 68)], [6, 34]),
    7: (156, 20, [(2, 78)], [6, 22, 38]),
    8: (194, 24, [(2, 97)], [6, 24, 42]),
    9: (232, 30, [(2, 116)], [6, 26, 46]),
    10: (274, 18, [(2, 68), (2, 69)], [6, 28, 50]),
}

# 18-битная информация о версии (BCH) для V7..V10
_VERSION_INFO_BITS: dict[int, int] = {
    7: 0x07C94,
    8: 0x085BC,
    9: 0x09A99,
    10: 0x0A4D3,
}

# 15-битная информация о формате (ECC Level L = 01, маски 0..7, уже с XOR 0x5412)
_FORMAT_INFO_L: tuple[int, ...] = (
    0x77C4,  # mask 0
    0x72F3,  # mask 1
    0x7DAA,  # mask 2
    0x789D,  # mask 3
    0x662F,  # mask 4
    0x6318,  # mask 5
    0x6C41,  # mask 6
    0x6976,  # mask 7
)


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, root)
        poly = next_poly
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = rem[i]
        if factor != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], factor)
    return rem[len(data) :]


def _select_version(byte_len: int) -> int:
    for v in range(1, 11):
        cap_cw = _VERSION_SPEC[v][0]
        header_bits = 4 + (8 if v <= 9 else 16)
        if (header_bits + byte_len * 8) <= cap_cw * 8:
            return v
    raise ValueError("QR payload too long for V1..V10 ECC-L")


def _encode_data_codewords(payload: bytes, version: int) -> list[int]:
    cap_cw = _VERSION_SPEC[version][0]
    bits: list[int] = []

    def _push(val: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _push(0b0100, 4)  # Byte mode
    _push(len(payload), 8 if version <= 9 else 16)
    for b in payload:
        _push(b, 8)

    cap_bits = cap_cw * 8
    term = min(4, cap_bits - len(bits))
    _push(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)

    cws: list[int] = []
    for i in range(0, len(bits), 8):
        val = 0
        for bit in bits[i : i + 8]:
            val = (val << 1) | bit
        cws.append(val)

    pad_bytes = (0xEC, 0x11)
    p_idx = 0
    while len(cws) < cap_cw:
        cws.append(pad_bytes[p_idx & 1])
        p_idx += 1
    return cws


def _interleave_blocks(data_cws: list[int], version: int) -> list[int]:
    _, ec_len, groups, _ = _VERSION_SPEC[version]
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for count, blk_len in groups:
        for _ in range(count):
            blk = data_cws[pos : pos + blk_len]
            pos += blk_len
            data_blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))

    out: list[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_len):
        for ec in ec_blocks:
            out.append(ec[i])
    return out


def _mask_bit(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _penalty(mat: list[list[int]]) -> int:
    n = len(mat)
    score = 0
    # Rule 1: runs in rows/cols
    for r in range(n):
        run_r, run_c = 1, 1
        for i in range(1, n):
            if mat[r][i] == mat[r][i - 1]:
                run_r += 1
            else:
                if run_r >= 5:
                    score += run_r - 2
                run_r = 1
            if mat[i][r] == mat[i - 1][r]:
                run_c += 1
            else:
                if run_c >= 5:
                    score += run_c - 2
                run_c = 1
        if run_r >= 5:
            score += run_r - 2
        if run_c >= 5:
            score += run_c - 2
    # Rule 2: 2x2 blocks
    for r in range(n - 1):
        for c in range(n - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                score += 3
    # Rule 4: dark ratio balance
    dark = sum(sum(row) for row in mat)
    pct = (dark * 100) // (n * n)
    score += (abs(pct - 50) // 5) * 10
    return score


def encode_qr_matrix(text: str) -> list[list[int]]:
    """Кодирует UTF-8 строку в квадратную матрицу QR-кода (1 = тёмный модуль, 0 = светлый)."""
    payload = text.encode("utf-8")
    version = _select_version(len(payload))
    size = 17 + 4 * version

    mat = [[0] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            mat[r][c] = val
            is_func[r][c] = True

    # 1. Finder patterns + separators
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = fr + dr, fc + dc
                if not (0 <= rr < size and 0 <= cc < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dark = (
                        dr in (0, 6)
                        or dc in (0, 6)
                        or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                    _set_func(rr, cc, 1 if dark else 0)
                else:
                    _set_func(rr, cc, 0)

    # 2. Alignment patterns
    coords = _VERSION_SPEC[version][3]
    for ar in coords:
        for ac in coords:
            if is_func[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    _set_func(ar + dr, ac + dc, 1 if dark else 0)

    # 3. Timing patterns
    for i in range(8, size - 8):
        if not is_func[6][i]:
            _set_func(6, i, 1 if i % 2 == 0 else 0)
        if not is_func[i][6]:
            _set_func(i, 6, 1 if i % 2 == 0 else 0)

    # 4. Dark module + reserve format areas
    _set_func(size - 8, 8, 1)
    for i in range(9):
        if not is_func[8][i]:
            is_func[8][i] = True
        if not is_func[i][8]:
            is_func[i][8] = True
    for i in range(size - 8, size):
        is_func[8][i] = True
        is_func[i][8] = True

    # 5. Version info (V7..V10)
    if version >= 7:
        vbits = _VERSION_INFO_BITS[version]
        for i in range(18):
            bit = (vbits >> i) & 1
            r = i // 3
            c = size - 11 + (i % 3)
            _set_func(r, c, bit)
            _set_func(c, r, bit)

    # 6. Place data + EC bits in zigzag
    data_cws = _encode_data_codewords(payload, version)
    stream = _interleave_blocks(data_cws, version)
    all_bits: list[int] = []
    for byte in stream:
        for shift in range(7, -1, -1):
            all_bits.append((byte >> shift) & 1)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for r in row_iter:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    mat[r][c] = all_bits[bit_idx] if bit_idx < len(all_bits) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2

    # 7. Try all 8 masks & write format info, pick lowest penalty
    best_mat: list[list[int]] | None = None
    best_score = 10**9

    for m_id in range(8):
        cand = [row[:] for row in mat]
        for r in range(size):
            for c in range(size):
                if not is_func[r][c] and _mask_bit(m_id, r, c):
                    cand[r][c] ^= 1

        fmt = _FORMAT_INFO_L[m_id]
        # Copy 1 around top-left
        tl_coords = [
            (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
        ]
        # Copy 2 bottom-left & top-right
        br_coords = [
            (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
            (size - 5, 8), (size - 6, 8), (size - 7, 8),
            (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
            (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
        ]
        for i in range(15):
            bit = (fmt >> (14 - i)) & 1
            r1, c1 = tl_coords[i]
            r2, c2 = br_coords[i]
            cand[r1][c1] = bit
            cand[r2][c2] = bit

        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand

    return best_mat or mat


class QrCodeWidget(QWidget):
    """Виджет отображения чёткого QR-кода на белой подложке с quiet zone."""

    def __init__(self, size_px: int = 188, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._matrix: list[list[int]] = []
        self._payload = ""
        self._error = ""
        self.setFixedSize(size_px, size_px)

    def set_payload(self, payload: str) -> None:
        text = payload or ""
        if text == self._payload and self._matrix:
            return
        self._payload = text
        self._error = ""
        try:
            self._matrix = encode_qr_matrix(text) if text else []
        except ValueError as err:
            self._matrix = []
            self._error = str(err)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.fillRect(self.rect(), QColor("#FFFFFF"))

        if not self._matrix:
            if self._error:
                p.setPen(QColor("#B42318"))
                p.drawText(
                    self.rect().adjusted(8, 8, -8, -8),
                    Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                    "QR maglumat gaty uzyn",
                )
            p.end()
            return

        n = len(self._matrix)
        quiet = 3
        total_mod = n + quiet * 2
        side = min(self.width(), self.height())
        mod_px = side / float(total_mod)
        ox = (self.width() - mod_px * total_mod) / 2.0
        oy = (self.height() - mod_px * total_mod) / 2.0

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0F172A"))
        for r, row in enumerate(self._matrix):
            y = oy + (r + quiet) * mod_px
            for c, val in enumerate(row):
                if val:
                    x = ox + (c + quiet) * mod_px
                    p.drawRect(QRectF(x, y, mod_px + 0.15, mod_px + 0.15))
        p.end()
