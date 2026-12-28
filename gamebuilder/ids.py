"""
ids — 雪花算法 Base62 ID 与 hexid 互转（game-builder 共享库）。

图内部 join / MERGE 锚用裸 Base62 id；文件系统路径段 / manifest 键 / voice_key / 章 stem 用 hexid
（to_hexid = 16 位小写 hex，NTFS 大小写脱敏）。

结构（64 bit）: 1 符号位 0 | 41 位毫秒时间戳（相对 custom_epoch）| 10 位机器 ID | 12 位序列号。

CLI：uv run python .claude/scripts/snowflake_base62.py -n 1 -q   # 安静模式，每行一个 id（hexid）
"""


import re
import time
import threading

# ── Base62 编码 ───────────────────────────────────────────────

BASE62_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
BASE = 62


def base62_encode(num: int) -> str:
    """将非负整数编码为 Base62 字符串。"""
    if num < 0:
        raise ValueError("只支持非负整数")
    if num == 0:
        return "0"
    chars = []
    while num:
        num, rem = divmod(num, BASE)
        chars.append(BASE62_CHARSET[rem])
    return "".join(reversed(chars))


def base62_decode(s: str) -> int:
    """将 Base62 字符串解码回非负整数（与 base62_encode 互逆）。"""
    num = 0
    for ch in s:
        idx = BASE62_CHARSET.find(ch)
        if idx < 0:
            raise ValueError(f"非法 Base62 字符: {ch!r}")
        num = num * BASE + idx
    return num


# ── hexid：文件系统/运行时键安全形态 ──────────────────────────
# NTFS/大小写不敏感文件系统与 Base62（大小写敏感）不兼容：同批雪花 id 共享前缀、
# 仅末位大小写不同（如 04fe002dea400000 / 04fe002dea40001a），裸 id 作文件名必撞。凡进
# 文件名/目录名/manifest 键的 id 一律用 hexid（16 位小写 hex，可逆、全平台安全）。
# 2026-12-01 hexid 迁移后图内 n.id 也是 hexid——节点 id 只此一种形态，
# to_hexid / from_hexid 对 hexid 输入均幂等（历史 Base62 仍可逆兼容）。

_HEXID_RE = re.compile(r"[0-9a-f]{16}")


def is_hexid(s) -> bool:
    """是否已是 hexid 形态（16 位小写 hex）。裸 Base62 雪花 id 只有 9~11 位，两种形态不会混淆。"""
    return isinstance(s, str) and bool(_HEXID_RE.fullmatch(s.strip()))

def to_hexid(base62_id: str) -> str:
    """节点 id → 16 位小写 hex（文件名/目录名/运行时键安全形态）。

    幂等：输入已经是 hexid 就原样返回。必须判形态——hex 字符全在 Base62 字符表里，
    把 16 位 hexid 当 Base62 解码不报错，只会静默算出另一个值。"""
    s = "" if base62_id is None else str(base62_id).strip()
    if not s:
        raise ValueError("空 id")
    if _HEXID_RE.fullmatch(s):
        return s
    if re.fullmatch(r"[0-9A-F]{16}", s):
        raise ValueError(f"hexid 须小写: {base62_id!r}")   # 16 位大写 hex 同样会被当 Base62 静默解码
    num = base62_decode(s)
    if num >> 64:
        raise ValueError(f"超出 64 bit: {base62_id!r}")
    return f"{num:016x}"


def from_hexid(hexid: str) -> str:
    """hexid → Base62 id（与 to_hexid 互逆）。

    2026-12-01 hexid 迁移后图内 n.id 就是 hexid：输入是 hexid 时原样返回（幂等），
    历史 Base62 输入仍可逆解码。"""
    s = "" if hexid is None else str(hexid).strip()
    if _HEXID_RE.fullmatch(s):
        return s
    if not re.fullmatch(r"[0-9a-fA-F]{16}", s):
        raise ValueError(f"非法 hexid: {hexid!r}")
    return base62_encode(int(s, 16))


# ── 雪花算法 ──────────────────────────────────────────────────

TIMESTAMP_BITS = 41
MACHINE_ID_BITS = 10
SEQUENCE_BITS = 12

MACHINE_ID_MAX = (1 << MACHINE_ID_BITS) - 1  # 1023
SEQUENCE_MAX = (1 << SEQUENCE_BITS) - 1  # 4095

TIMESTAMP_SHIFT = MACHINE_ID_BITS + SEQUENCE_BITS  # 22
MACHINE_ID_SHIFT = SEQUENCE_BITS  # 12


class SnowflakeGenerator:
    """
    线程安全的雪花 ID 生成器。

    Parameters
    ----------
    machine_id : int
        机器 / 实例标识（0 ~ 1023）。
    custom_epoch : int
        自定义纪元（毫秒时间戳），默认 2024-01-01 00:00:00 UTC。
    """

    def __init__(
        self,
        machine_id: int = 0,
        custom_epoch: int = 1704067200000,  # 2024-01-01 00:00:00 UTC
    ):
        if not (0 <= machine_id <= MACHINE_ID_MAX):
            raise ValueError(f"machine_id 必须在 0 ~ {MACHINE_ID_MAX} 之间")

        self.machine_id = machine_id
        self.custom_epoch = custom_epoch
        self._sequence = 0
        self._last_timestamp = -1
        self._lock = threading.Lock()

    # ── 内部方法 ────────────────────────────────────────────

    def _current_ms(self) -> int:
        return int(time.time() * 1000)

    def _wait_next_ms(self, last: int) -> int:
        """自旋等待到下一毫秒。"""
        ts = self._current_ms()
        while ts <= last:
            time.sleep(0.0001)
            ts = self._current_ms()
        return ts

    def _generate_one(self) -> int:
        """生成单个雪花 ID（int），调用方须持有锁。"""
        ts = self._current_ms()

        if ts < self._last_timestamp:
            raise RuntimeError(
                f"时钟回拨: 当前 {ts} < 上次 {self._last_timestamp}"
            )

        if ts == self._last_timestamp:
            self._sequence = (self._sequence + 1) & SEQUENCE_MAX
            if self._sequence == 0:
                ts = self._wait_next_ms(ts)
        else:
            self._sequence = 0

        self._last_timestamp = ts

        delta = ts - self.custom_epoch
        return (
            (delta << TIMESTAMP_SHIFT)
            | (self.machine_id << MACHINE_ID_SHIFT)
            | self._sequence
        )

    # ── 公开 API ────────────────────────────────────────────

    def next_id(self) -> int:
        """生成下一个雪花 ID（int）。"""
        with self._lock:
            return self._generate_one()

    def next_id_base62(self) -> str:
        """生成下一个雪花 ID 并以 Base62 编码返回（历史形态，仅测试/兼容用）。"""
        return base62_encode(self.next_id())

    def next_id_hexid(self) -> str:
        """生成下一个雪花 ID 并以 hexid（16 位小写 hex）返回——2026-12-01 起的节点 id 形态。"""
        return f"{self.next_id():016x}"

    def batch_hexid(self, count: int) -> list[str]:
        """批量生成 hexid 形态的雪花 ID（同 batch()，一次性获取锁）。"""
        if count < 1:
            raise ValueError("count 必须 ≥ 1")
        with self._lock:
            return [f"{self._generate_one():016x}" for _ in range(count)]

    def batch(self, count: int) -> list[str]:
        """
        批量生成 Base62 编码的雪花 ID。

        一次性获取锁，在锁内连续生成，比逐个调用更高效。

        Parameters
        ----------
        count : int
            生成数量（≥ 1）。

        Returns
        -------
        list[str]
            Base62 编码的 ID 列表，长度 == count。
        """
        if count < 1:
            raise ValueError("count 必须 ≥ 1")
        with self._lock:
            return [base62_encode(self._generate_one()) for _ in range(count)]


# ── CLI ──────────────────────────────────────────────────────

def main(argv=None) -> int:
    """CLI（.claude/scripts/snowflake_base62.py 是它的壳）。"""
    import argparse

    parser = argparse.ArgumentParser(
        description="雪花算法 Base62 ID 生成器 + hexid 转换（文件名/键安全形态）")
    parser.add_argument(
        "-n", "--count", type=int, default=5, help="生成数量（默认 5）"
    )
    parser.add_argument(
        "-m", "--machine-id", type=int, default=0, help="机器 ID（0~1023）"
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="安静模式：仅输出 ID，每行一个"
    )
    parser.add_argument(
        "-x", "--hexid", nargs="+", metavar="ID",
        help="id → 16 位小写 hexid（可批量；幂等，hexid 输入原样返回，每行一个输出）"
    )
    parser.add_argument(
        "--raw", action="store_true",
        help="生成时输出裸 Base62（默认输出 hexid——2026-12-01 起节点 id 就是 hexid）"
    )
    args = parser.parse_args(argv)

    if args.hexid:
        for i in args.hexid:
            print(to_hexid(i))
    else:
        gen = SnowflakeGenerator(machine_id=args.machine_id)
        ids = gen.batch(args.count) if args.raw else gen.batch_hexid(args.count)

        if args.quiet:
            for uid in ids:
                print(uid)
        else:
            print(f"生成 {args.count} 个 ID（machine_id={args.machine_id}）:")
            for i, uid in enumerate(ids, 1):
                print(f"  {i:>3}. {uid}")
    return 0
