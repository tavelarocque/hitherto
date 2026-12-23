"""Zero-dependency streaming online runtime for Hitherto (`--backend stream`).

Executes a type-checked Hitherto feature pipeline incrementally, one event
at a time, using only the Python standard library (no pandas, NumPy, or
Polars required).

Timestamps are integer nanoseconds since the Unix epoch. Missing values
are float('nan'). Every causal operator matches the batch semantics of
`runtime/hto_rt.py` and `scripts/eval_ref.py`:

- Bars cover `(t - width, t]` stamped at `t = ceil(ts / width) * width`
  (or `t - width` for `at_start`), with Kahan summation and Welford
  spread.
- Trailing rolling windows cover `(t - width, t]` with exact-constant
  mean/std handling and optional minimum non-missing value count.
- Expanding zscore, expanding minmax, and time-decayed `ewm` run in O(1)
  time and O(1) memory per tick.
- `asof`, binary operations, `fill`, and cross-sectional `present` /
  `top` / `across` advance deterministically on watermarks so batch and
  online outputs agree on every row.
"""

from collections import deque
import heapq
import math

NAN = float("nan")


def to_ns(ts):
    """Convert an integer nanosecond timestamp or pandas Timestamp to int."""
    if isinstance(ts, int):
        return ts
    val = getattr(ts, "value", None)
    if isinstance(val, int):
        return val
    raise TypeError("timestamp must be int nanoseconds or a Timestamp, not %s" % type(ts).__name__)


def _is_nan(x):
    return x != x


def _binop(a, b, op):
    if _is_nan(a) or _is_nan(b):
        return NAN
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if b == 0.0:
            if a == 0.0:
                return NAN
            sign_a = -1.0 if math.copysign(1.0, a) < 0 else 1.0
            sign_b = -1.0 if math.copysign(1.0, b) < 0 else 1.0
            return math.inf if sign_a * sign_b > 0 else -math.inf
        return a / b
    if op == "gt":
        return 1.0 if a > b else 0.0
    if op == "ge":
        return 1.0 if a >= b else 0.0
    if op == "lt":
        return 1.0 if a < b else 0.0
    if op == "le":
        return 1.0 if a <= b else 0.0
    if op == "eq":
        return 1.0 if a == b else 0.0
    if op == "ne":
        return 1.0 if a != b else 0.0
    raise ValueError("unknown binary operator %r" % (op,))


def _bar_end_ns(ts_ns, width_ns, stamp="at_end"):
    end = -(-ts_ns // width_ns) * width_ns
    return end - width_ns if stamp == "at_start" else end


# ---------------------------------------------------------------------------
# Base node interface
# ---------------------------------------------------------------------------

class Node:
    """Base class for a streaming DAG node."""

    def __init__(self):
        self.downstream = []
        self.wm = None  # latest finalized timestamp (int ns) or None

    def connect(self, child):
        # A node with the same source on both sides, as in `x * x`, connects
        # to it twice. It is told of each event once, and handles it for
        # every side that source is on.
        if not any(c is child for c in self.downstream):
            self.downstream.append(child)
        return child

    def _emit(self, ts_ns, val):
        if self.wm is None or ts_ns > self.wm:
            self.wm = ts_ns
        for child in self.downstream:
            child.on_event(self, ts_ns, val)

    def _advance_wm(self, wm_ns):
        if wm_ns is None:
            return
        if self.wm is None or wm_ns > self.wm:
            self.wm = wm_ns
            for child in self.downstream:
                child.on_watermark(self, wm_ns)

    def on_event(self, src, ts_ns, val):
        raise NotImplementedError

    def on_watermark(self, src, wm_ns):
        self._advance_wm(wm_ns)

    def flush(self, end_ns=None):
        for child in self.downstream:
            child.on_flush(self, end_ns)

    def on_flush(self, src, end_ns):
        self.flush(end_ns)


class StreamInput(Node):
    """Input stream node accepting (ts_ns, value) ticks in strictly increasing order."""

    def __init__(self, name, bar_ns=None):
        super().__init__()
        self.name = name
        self.bar_ns = bar_ns
        self.last_ts = None

    def push(self, ts_ns, val):
        ts_ns = to_ns(ts_ns)
        if self.last_ts is not None and ts_ns <= self.last_ts:
            raise ValueError("input `%s` must have strictly increasing timestamps" % self.name)
        if self.bar_ns is not None and ts_ns % self.bar_ns != 0:
            raise ValueError(
                "input `%s` is declared on grid `bar %dns`, got off-grid timestamp %d"
                % (self.name, self.bar_ns, ts_ns)
            )
        self.last_ts = ts_ns
        self._emit(ts_ns, float(val))

    def advance(self, wm_ns):
        self._advance_wm(to_ns(wm_ns))


class StreamSink(Node):
    """Collects emitted (ts_ns, value) rows for a feature output."""

    def __init__(self, name):
        super().__init__()
        self.name = name
        self.buffer = []
        self.last_value = NAN
        self.last_ts = None

    def on_event(self, src, ts_ns, val):
        self.last_ts = ts_ns
        self.last_value = val
        self.buffer.append((ts_ns, val))

    def drain(self):
        out = self.buffer
        self.buffer = []
        return out


# ---------------------------------------------------------------------------
# Unary stream operators
# ---------------------------------------------------------------------------

class NegNode(Node):
    def on_event(self, src, ts_ns, val):
        self._emit(ts_ns, NAN if _is_nan(val) else -val)


class ScalarBinOpNode(Node):
    def __init__(self, scalar, op, scalar_left=False):
        super().__init__()
        self.scalar = float(scalar)
        self.op = op
        self.scalar_left = scalar_left

    def on_event(self, src, ts_ns, val):
        if self.scalar_left:
            self._emit(ts_ns, _binop(self.scalar, val, self.op))
        else:
            self._emit(ts_ns, _binop(val, self.scalar, self.op))


class ShiftNode(Node):
    """Moves every timestamp by `by_ns` (+ for shift, - for lead)."""

    def __init__(self, by_ns):
        super().__init__()
        self.by_ns = int(by_ns)

    def on_event(self, src, ts_ns, val):
        self._emit(ts_ns + self.by_ns, val)

    def on_watermark(self, src, wm_ns):
        self._advance_wm(wm_ns + self.by_ns)


class FillScalarNode(Node):
    def __init__(self, scalar):
        super().__init__()
        self.scalar = float(scalar)

    def on_event(self, src, ts_ns, val):
        self._emit(ts_ns, self.scalar if _is_nan(val) else val)


def unary_math_scalar(v, op):
    v = float(v)
    if _is_nan(v):
        return NAN
    if op == "abs":
        return abs(v)
    if op == "log":
        return math.log(v) if v > 0.0 else NAN
    if op == "exp":
        return math.exp(v)
    if op == "sqrt":
        return math.sqrt(v) if v >= 0.0 else NAN
    if op == "sign":
        return 1.0 if v > 0.0 else (-1.0 if v < 0.0 else 0.0)
    raise ValueError("unknown math op %r" % (op,))


class UnaryMathNode(Node):
    def __init__(self, op):
        super().__init__()
        self.op = op

    def on_event(self, src, ts_ns, val):
        self._emit(ts_ns, unary_math_scalar(val, self.op))


def clip_value(v, lo, hi):
    """clip as pandas' Series.clip does it: both bounds are compared with
    the value itself, the upper first, and a missing bound does not clip."""
    if _is_nan(v):
        return NAN
    if not _is_nan(hi) and v > hi:
        return hi
    if not _is_nan(lo) and v < lo:
        return lo
    return v


class ClipScalarNode(Node):
    def __init__(self, lo, hi):
        super().__init__()
        self.lo = float(lo)
        self.hi = float(hi)

    def on_event(self, src, ts_ns, val):
        self._emit(ts_ns, clip_value(val, self.lo, self.hi))


class WhereScalarNode(Node):
    def __init__(self, a, b):
        super().__init__()
        self.a = float(a)
        self.b = float(b)

    def on_event(self, src, ts_ns, val):
        if _is_nan(val):
            self._emit(ts_ns, NAN)
        else:
            self._emit(ts_ns, self.a if val != 0.0 else self.b)


class WhereAlignNode(Node):
    """Exact index-aligned ternary conditional `where(cond, a, b)` for streams/scalars."""

    def __init__(self, c_src, a_src, b_src, a_scalar=None, b_scalar=None):
        super().__init__()
        self.c_src = c_src
        self.a_src = a_src
        self.b_src = b_src
        self.a_scalar = None if a_scalar is None else float(a_scalar)
        self.b_scalar = None if b_scalar is None else float(b_scalar)
        self._bufs = {s: {} for s in (c_src, a_src, b_src) if s is not None}
        self._wms = {s: None for s in (c_src, a_src, b_src) if s is not None}
        self._flushed = {s: False for s in (c_src, a_src, b_src) if s is not None}
        for s in self._bufs:
            s.connect(self)

    def _drain(self):
        all_flushed = all(self._flushed.values())
        all_ts = set()
        for buf in self._bufs.values():
            all_ts.update(buf.keys())
        if not all_ts:
            return
        if all_flushed:
            ready = sorted(all_ts)
        else:
            active_wms = [self._wms[s] for s in self._bufs if not self._flushed[s]]
            if any(w is None for w in active_wms):
                return
            limit = min(active_wms)
            ready = sorted(t for t in all_ts if t <= limit)
        for t in ready:
            # Two or three of the arguments may be one source with one buffer.
            vals = {s: buf.pop(t, NAN) for s, buf in self._bufs.items()}
            vc = vals[self.c_src]
            va = vals[self.a_src] if self.a_src is not None else self.a_scalar
            vb = vals[self.b_src] if self.b_src is not None else self.b_scalar
            if _is_nan(vc):
                self._emit(t, NAN)
            else:
                self._emit(t, va if vc != 0.0 else vb)

    def on_event(self, src, ts_ns, val):
        self._bufs[src][ts_ns] = val
        if self._wms[src] is None or ts_ns > self._wms[src]:
            self._wms[src] = ts_ns
        self._drain()

    def on_watermark(self, src, wm_ns):
        if self._wms[src] is None or wm_ns > self._wms[src]:
            self._wms[src] = wm_ns
        self._drain()
        active = [self._wms[s] for s in self._bufs if not self._flushed[s]]
        if active and all(w is not None for w in active):
            self._advance_wm(min(active))

    def on_flush(self, src, end_ns):
        self._flushed[src] = True
        self._drain()
        if all(self._flushed.values()):
            self.flush(end_ns)


def reach_barred(moment, width_ns, at_start):
    """The stamp of the bar of `width_ns` that holds `moment`."""
    end = -(-moment // width_ns) * width_ns
    return end - width_ns if at_start else end


class BarNode(Node):
    """Incremental bar aggregation with Kahan sum and Welford spread."""

    def __init__(self, width_ns, how, stamp="at_end", extend_to_end=False, reach=None):
        super().__init__()
        self.width_ns = int(width_ns)
        self.how = how
        self.stamp = stamp
        self.extend_to_end = extend_to_end
        # The reach of what is barred, as a function of the end of the
        # sample: how far its bars run at the flush (docs/53).
        self.reach = reach
        self._cur_end = None
        self._last_emitted_end = None
        self._reset_acc()

    def _reset_acc(self):
        self._n = 0
        self._kahan_sum = 0.0
        self._kahan_c = 0.0
        self._w_mean = 0.0
        self._w_m2 = 0.0
        self._lo = 0.0
        self._hi = 0.0
        self._first = NAN
        self._last = NAN

    def _add(self, v):
        if _is_nan(v):
            return
        if self._n == 0:
            self._n = 1
            self._kahan_sum = v
            self._kahan_c = 0.0
            self._w_mean = v
            self._w_m2 = 0.0
            self._lo = v
            self._hi = v
            self._first = v
            self._last = v
            return
        self._n += 1
        # Kahan sum
        y = v - self._kahan_c
        t = self._kahan_sum + y
        c = t - self._kahan_sum - y
        self._kahan_c = 0.0 if _is_nan(c) else c
        self._kahan_sum = t
        # Welford variance
        before = self._w_mean
        after = before + (v - before) / self._n
        self._w_m2 += (v - after) * (v - before)
        self._w_mean = after
        if v < self._lo:
            self._lo = v
        if v > self._hi:
            self._hi = v
        self._last = v

    def _finish_acc(self):
        if self.how == "count":
            return float(self._n)
        if self._n == 0:
            return NAN
        if self.how == "sum":
            return self._kahan_sum
        if self.how == "mean":
            if self._lo == self._hi:
                return self._lo
            return self._kahan_sum / self._n
        if self.how == "std":
            if self._n < 2:
                return NAN
            if self._lo == self._hi:
                return 0.0
            return math.sqrt(max(0.0, self._w_m2 / (self._n - 1)))
        if self.how == "min":
            return self._lo
        if self.how == "max":
            return self._hi
        if self.how == "first":
            return self._first
        if self.how == "last":
            return self._last
        raise ValueError("unknown bar aggregation %r" % (self.how,))

    def _emit_bar(self, bar_end, val):
        self._last_emitted_end = bar_end
        ts = bar_end - self.width_ns if self.stamp == "at_start" else bar_end
        self._emit(ts, val)

    def _fill_empty_before(self, target_end):
        if self._last_emitted_end is None:
            return
        empty = 0.0 if self.how == "count" else NAN
        b = self._last_emitted_end + self.width_ns
        while b < target_end:
            self._emit_bar(b, empty)
            b += self.width_ns

    def on_event(self, src, ts_ns, val):
        b_end = -(-ts_ns // self.width_ns) * self.width_ns
        if self._cur_end is None:
            self._fill_empty_before(b_end)
            self._cur_end = b_end
        elif b_end > self._cur_end:
            self._emit_bar(self._cur_end, self._finish_acc())
            self._reset_acc()
            self._fill_empty_before(b_end)
            self._cur_end = b_end
        self._add(val)

    def on_watermark(self, src, wm_ns):
        # A watermark W says every row stamped at or before W has arrived, so
        # a bar ending at or before W is complete.
        if self._cur_end is not None and wm_ns >= self._cur_end:
            self._emit_bar(self._cur_end, self._finish_acc())
            self._reset_acc()
            self._cur_end = None
        if self.extend_to_end:
            # A panel's bars run on through quiet time, as in the batch
            # runtime, but only once that time has passed.
            if self._cur_end is None and self._last_emitted_end is not None:
                empty = 0.0 if self.how == "count" else NAN
                b = self._last_emitted_end + self.width_ns
                while b <= wm_ns:
                    self._emit_bar(b, empty)
                    b += self.width_ns
            # Every bar ending at or before W has now been emitted.
            out_end = wm_ns
        elif self._last_emitted_end is not None:
            # Empty bars in a gap are emitted only when the next row arrives,
            # so nothing past the last emitted bar can be vouched for.
            out_end = self._last_emitted_end
        else:
            return
        self._advance_wm(out_end - self.width_ns if self.stamp == "at_start" else out_end)

    def on_flush(self, src, end_ns):
        if self._cur_end is not None:
            self._emit_bar(self._cur_end, self._finish_acc())
            self._reset_acc()
            self._cur_end = None
        if self.extend_to_end and end_ns is not None and self._last_emitted_end is not None:
            until = end_ns if self.reach is None else self.reach(end_ns)
            final_end = -(-until // self.width_ns) * self.width_ns
            empty = 0.0 if self.how == "count" else NAN
            b = self._last_emitted_end + self.width_ns
            while b <= final_end:
                self._emit_bar(b, empty)
                b += self.width_ns
        self.flush(end_ns)


class RollingNode(Node):
    """Streaming rolling window (trailing O(w) deque, plus buffered centred support)."""

    def __init__(self, width_ns, mode, how, min_count=None):
        super().__init__()
        self.width_ns = int(width_ns)
        self.mode = mode
        self.how = how
        self.min_count = min_count
        self._win = deque()  # (ts_ns, val)
        self._pending = deque()  # for centred mode

    def _eval_values(self, vals):
        n = len(vals)
        if self.how == "count":
            if self.min_count is not None and n < self.min_count:
                return NAN
            return float(n)
        if n == 0 or (self.min_count is not None and n < self.min_count):
            return NAN
        if self.how == "first":
            return vals[0]
        if self.how == "last":
            return vals[-1]
        if self.how == "min":
            return min(vals)
        if self.how == "max":
            return max(vals)
        if self.how == "sum":
            return math.fsum(vals)
        if self.how == "mean":
            lo, hi = min(vals), max(vals)
            if lo == hi:
                return lo
            return math.fsum(vals) / n
        if self.how == "std":
            if n < 2:
                return NAN
            lo, hi = min(vals), max(vals)
            if lo == hi:
                return 0.0
            mean = math.fsum(vals) / n
            return math.sqrt(max(0.0, math.fsum((x - mean) ** 2 for x in vals) / (n - 1)))
        raise ValueError("unknown rolling aggregation %r" % (self.how,))

    def on_event(self, src, ts_ns, val):
        if self.mode == "trailing":
            self._win.append((ts_ns, val))
            cutoff = ts_ns - self.width_ns
            while self._win and self._win[0][0] <= cutoff:
                self._win.popleft()
            valid = [v for _, v in self._win if not _is_nan(v)]
            self._emit(ts_ns, self._eval_values(valid))
        else:
            # Centred window: half_w = width_ns // 2, covers [t - half_w, t + half_w]
            # (or pandas center=True semantics for bar grids).
            self._win.append((ts_ns, val))
            self._pending.append(ts_ns)
            half = self.width_ns // 2
            self._drain_centred(ts_ns - half)

    def _drain_centred(self, ready_up_to):
        half = self.width_ns // 2
        while self._pending and self._pending[0] <= ready_up_to:
            t = self._pending.popleft()
            lo_t = t - half
            hi_t = t + half
            while self._win and self._win[0][0] < lo_t:
                self._win.popleft()
            valid = [v for u, v in self._win if lo_t <= u <= hi_t and not _is_nan(v)]
            self._emit(t, self._eval_values(valid))

    def on_watermark(self, src, wm_ns):
        if self.mode == "trailing":
            self._advance_wm(wm_ns)
            return
        # A centred value at t needs every row up to t + half.
        half = self.width_ns // 2
        self._drain_centred(wm_ns - half)
        self._advance_wm(wm_ns - half)

    def on_flush(self, src, end_ns):
        if self.mode != "trailing" and self._pending:
            self._drain_centred(self._pending[-1])
        self.flush(end_ns)


def _deviations(values):
    """Each value less the mean, exactly zero when all are the same."""
    if min(values) == max(values):
        return [0.0] * len(values)
    mean = math.fsum(values) / len(values)
    return [v - mean for v in values]


def paired_value(pairs, how, min_count=None):
    """cov, corr or beta of the (x, y) pairs of one window. Pairs with a
    missing side are left out; fewer than two, or fewer than min_count,
    or an infinite value among them, gives a missing value."""
    pairs = [(x, y) for x, y in pairs if not _is_nan(x) and not _is_nan(y)]
    n = len(pairs)
    if n < 2 or (min_count is not None and n < min_count):
        return NAN
    if any(math.isinf(x) or math.isinf(y) for x, y in pairs):
        return NAN
    dx = _deviations([x for x, _ in pairs])
    dy = _deviations([y for _, y in pairs])
    cxy = math.fsum(u * v for u, v in zip(dx, dy))
    cyy = math.fsum(v * v for v in dy)
    if how == "cov":
        return cxy / (n - 1)
    if how == "beta":
        return cxy / cyy if cyy > 0 else NAN
    cxx = math.fsum(u * u for u in dx)
    if cxx > 0 and cyy > 0 and n == 2:
        return math.copysign(1.0, cxy)  # two points lie on a line
    if cxx > 0 and cyy > 0:
        return min(1.0, max(-1.0, cxy / math.sqrt(cxx * cyy)))
    return NAN


class PairedRollingNode(Node):
    """cov, corr or beta over a window of (x, y) rows from a zipping
    BinaryAlignNode. A trailing window (t - w, t] is released with its
    row; a centred one (t - w/2, t + w/2] once every row up to t + w/2
    has arrived."""

    def __init__(self, width_ns, mode, how, min_count=None):
        super().__init__()
        self.width_ns = int(width_ns)
        self.mode = mode
        self.how = how
        self.min_count = min_count
        self._win = deque()  # (ts_ns, (x, y))
        self._pending = deque()  # centred rows not yet released

    def on_event(self, src, ts_ns, val):
        self._win.append((ts_ns, val))
        if self.mode == "trailing":
            cutoff = ts_ns - self.width_ns
            while self._win and self._win[0][0] <= cutoff:
                self._win.popleft()
            self._emit(ts_ns, paired_value([v for _, v in self._win], self.how, self.min_count))
        else:
            self._pending.append(ts_ns)
            self._drain_centred(ts_ns - (self.width_ns + 1) // 2)

    def _drain_centred(self, ready_up_to):
        w = self.width_ns
        while self._pending and self._pending[0] <= ready_up_to:
            t = self._pending.popleft()
            while self._win and -w >= 2 * (self._win[0][0] - t):
                self._win.popleft()
            inside = [v for u, v in self._win if -w < 2 * (u - t) <= w]
            self._emit(t, paired_value(inside, self.how, self.min_count))

    def on_watermark(self, src, wm_ns):
        if self.mode == "trailing":
            self._advance_wm(wm_ns)
            return
        reach = (self.width_ns + 1) // 2  # the furthest row a centred window reads
        self._drain_centred(wm_ns - reach)
        self._advance_wm(wm_ns - reach)

    def on_flush(self, src, end_ns):
        if self.mode != "trailing" and self._pending:
            self._drain_centred(self._pending[-1])
        self.flush(end_ns)


def paired_node(left_src, right_src, width_ns, mode, how, min_count=None):
    """`paired` of two streams: their rows side by side, as for a + b,
    then the window."""
    window = PairedRollingNode(width_ns, mode, how, min_count)
    BinaryAlignNode(left_src, right_src, "zip").connect(window)
    return window


class ExpandingZScoreNode(Node):
    """O(1)-per-tick expanding z-score via Welford's recurrence."""

    def __init__(self):
        super().__init__()
        self._n = 0
        self._mean = 0.0
        self._m2 = 0.0
        self._lo = 0.0
        self._hi = 0.0

    def on_event(self, src, ts_ns, val):
        if _is_nan(val):
            self._emit(ts_ns, NAN)
            return
        if self._n == 0:
            self._n = 1
            self._mean = val
            self._m2 = 0.0
            self._lo = val
            self._hi = val
            self._emit(ts_ns, NAN)
            return
        self._n += 1
        before = self._mean
        after = before + (val - before) / self._n
        self._m2 += (val - after) * (val - before)
        self._mean = after
        if val < self._lo:
            self._lo = val
        if val > self._hi:
            self._hi = val
        if self._lo == self._hi:
            self._emit(ts_ns, NAN)
            return
        spread = math.sqrt(max(0.0, self._m2 / (self._n - 1)))
        self._emit(ts_ns, (val - self._mean) / spread if spread > 0.0 else NAN)


class ExpandingMinMaxNode(Node):
    """O(1)-per-tick expanding min-max scaling."""

    def __init__(self):
        super().__init__()
        self._has = False
        self._lo = 0.0
        self._hi = 0.0

    def on_event(self, src, ts_ns, val):
        if _is_nan(val):
            self._emit(ts_ns, NAN)
            return
        if not self._has:
            self._has = True
            self._lo = val
            self._hi = val
            self._emit(ts_ns, NAN)
            return
        if val < self._lo:
            self._lo = val
        if val > self._hi:
            self._hi = val
        if self._lo == self._hi:
            self._emit(ts_ns, NAN)
        else:
            self._emit(ts_ns, (val - self._lo) / (self._hi - self._lo))


class EwmNode(Node):
    """O(1)-per-tick causal time-decayed EWM mean or std (exact match to hto_rt.ewm)."""

    def __init__(self, halflife_ns, how):
        super().__init__()
        self._ln2_over_h = math.log(2.0) / float(halflife_ns)
        self._how = how
        self._count = 0
        self._w = 0.0
        self._w2 = 0.0
        self._mean = 0.0
        self._m2 = 0.0
        self._lo = 0.0
        self._hi = 0.0
        self._last_t = 0

    def on_event(self, src, ts_ns, val):
        if self._count > 0 and ts_ns > self._last_t:
            d = math.exp(-self._ln2_over_h * float(ts_ns - self._last_t))
            self._w *= d
            self._w2 *= d * d
            self._m2 *= d
            self._last_t = ts_ns
        if not _is_nan(val):
            if self._count == 0:
                self._count = 1
                self._w = 1.0
                self._w2 = 1.0
                self._mean = val
                self._m2 = 0.0
                self._lo = val
                self._hi = val
                self._last_t = ts_ns
            else:
                self._count += 1
                w_prev = self._w
                self._w = w_prev + 1.0
                self._w2 = self._w2 + 1.0
                delta = val - self._mean
                self._mean = self._mean + delta / self._w
                self._m2 = self._m2 + (w_prev / self._w) * delta * delta
                if val < self._lo:
                    self._lo = val
                if val > self._hi:
                    self._hi = val
        out = NAN
        if self._count > 0:
            if self._how == "mean":
                out = self._lo if self._lo == self._hi else self._mean
            elif self._count >= 2:
                if self._lo == self._hi:
                    out = 0.0
                else:
                    denom = self._w - (self._w2 / self._w) if self._w > 0.0 else 0.0  # after a long gap every weight can be 0
                    out = math.sqrt(max(0.0, self._m2 / denom)) if denom > 0.0 else NAN
        self._emit(ts_ns, out)


# ---------------------------------------------------------------------------
# Binary stream operators (aligning two causal streams on watermarks)
# ---------------------------------------------------------------------------

class BinaryAlignNode(Node):
    """Exact index-aligned binary operation between two streams (`+`, `-`, `*`, `/`)."""

    def __init__(self, left_src, right_src, op):
        super().__init__()
        self.left_src = left_src
        self.right_src = right_src
        self.op = op
        self._lbuf = {}
        self._rbuf = {}
        self._lwm = None
        self._rwm = None
        self._lflushed = False
        self._rflushed = False
        left_src.connect(self)
        right_src.connect(self)

    def _drain(self):
        if self._lflushed and self._rflushed:
            ready = sorted(set(self._lbuf) | set(self._rbuf))
        else:
            if self._lflushed:
                limit = self._rwm
            elif self._rflushed:
                limit = self._lwm
            elif self._lwm is not None and self._rwm is not None:
                limit = min(self._lwm, self._rwm)
            else:
                return
            if limit is None:
                return
            ready = sorted(t for t in (set(self._lbuf) | set(self._rbuf)) if t <= limit)
        for t in ready:
            has_l = t in self._lbuf
            has_r = t in self._rbuf
            vl = self._lbuf.pop(t, NAN)
            vr = self._rbuf.pop(t, NAN)
            if self.op == "zip":
                # The two values side by side, for `paired`: a side with
                # no row here is missing.
                self._emit(t, (vl, vr))
            elif has_l and has_r:
                self._emit(t, _binop(vl, vr, self.op))
            else:
                self._emit(t, NAN)

    def on_event(self, src, ts_ns, val):
        if src is self.left_src:
            self._lbuf[ts_ns] = val
            if self._lwm is None or ts_ns > self._lwm:
                self._lwm = ts_ns
        if src is self.right_src:
            self._rbuf[ts_ns] = val
            if self._rwm is None or ts_ns > self._rwm:
                self._rwm = ts_ns
        self._drain()

    def on_watermark(self, src, wm_ns):
        if src is self.left_src and (self._lwm is None or wm_ns > self._lwm):
            self._lwm = wm_ns
        if src is self.right_src and (self._rwm is None or wm_ns > self._rwm):
            self._rwm = wm_ns
        self._drain()
        if self._lwm is not None and self._rwm is not None:
            self._advance_wm(min(self._lwm, self._rwm))

    def on_flush(self, src, end_ns):
        if src is self.left_src:
            self._lflushed = True
        if src is self.right_src:
            self._rflushed = True
        self._drain()
        if self._lflushed and self._rflushed:
            self.flush(end_ns)


class FillStreamNode(Node):
    """`fill(s, b)`: keeps `s`'s timestamps and substitutes `b(t)` where `s(t)` is NaN."""

    def __init__(self, left_src, right_src):
        super().__init__()
        self.left_src = left_src
        self.right_src = right_src
        self._lbuf = deque()  # (ts_ns, val)
        self._rbuf = {}
        self._lwm = None
        self._rwm = None
        self._lflushed = False
        self._rflushed = False
        left_src.connect(self)
        right_src.connect(self)

    def _drain(self):
        while self._lbuf:
            t, vl = self._lbuf[0]
            if not _is_nan(vl):
                self._lbuf.popleft()
                self._rbuf.pop(t, None)
                self._emit(t, vl)
                continue
            if not self._rflushed and (self._rwm is None or self._rwm < t):
                break
            self._lbuf.popleft()
            vr = self._rbuf.pop(t, NAN)
            self._emit(t, vr)
        if self._lbuf:
            oldest = self._lbuf[0][0]
            stale = [k for k in self._rbuf if k < oldest]
            for k in stale:
                del self._rbuf[k]

    def on_event(self, src, ts_ns, val):
        if src is self.left_src:
            self._lbuf.append((ts_ns, val))
            if self._lwm is None or ts_ns > self._lwm:
                self._lwm = ts_ns
        if src is self.right_src:
            self._rbuf[ts_ns] = val
            if self._rwm is None or ts_ns > self._rwm:
                self._rwm = ts_ns
        self._drain()

    def on_watermark(self, src, wm_ns):
        if src is self.left_src and (self._lwm is None or wm_ns > self._lwm):
            self._lwm = wm_ns
        if src is self.right_src and (self._rwm is None or wm_ns > self._rwm):
            self._rwm = wm_ns
        self._drain()
        # Every left row up to both watermarks has been emitted.
        if self._lwm is not None and self._rwm is not None:
            self._advance_wm(min(self._lwm, self._rwm))

    def on_flush(self, src, end_ns):
        if src is self.left_src:
            self._lflushed = True
        if src is self.right_src:
            self._rflushed = True
        self._drain()
        if self._lflushed and self._rflushed:
            self.flush(end_ns)


class AsofNode(Node):
    """Backward `asof(a, b)`: at each timestamp of `a`, latest row of `b` at or before it."""

    def __init__(self, left_src, right_src):
        super().__init__()
        self.left_src = left_src
        self.right_src = right_src
        self._pending_a = deque()  # ts_ns
        self._hist_b = deque()  # (ts_ns, val)
        self._last_b_val = NAN
        self._has_b = False
        self._lwm = None
        self._rwm = None
        self._lflushed = False
        self._rflushed = False
        left_src.connect(self)
        right_src.connect(self)

    def _drain(self):
        while self._pending_a:
            ta = self._pending_a[0]
            if not self._rflushed and (self._rwm is None or self._rwm < ta):
                break
            self._pending_a.popleft()
            while self._hist_b and self._hist_b[0][0] <= ta:
                _, v = self._hist_b.popleft()
                self._last_b_val = v
                self._has_b = True
            self._emit(ta, self._last_b_val if self._has_b else NAN)

    def on_event(self, src, ts_ns, val):
        if src is self.left_src:
            self._pending_a.append(ts_ns)
            if self._lwm is None or ts_ns > self._lwm:
                self._lwm = ts_ns
        if src is self.right_src:
            self._hist_b.append((ts_ns, val))
            if self._rwm is None or ts_ns > self._rwm:
                self._rwm = ts_ns
        self._drain()

    def on_watermark(self, src, wm_ns):
        if src is self.left_src and (self._lwm is None or wm_ns > self._lwm):
            self._lwm = wm_ns
        if src is self.right_src and (self._rwm is None or wm_ns > self._rwm):
            self._rwm = wm_ns
        self._drain()
        # Every clock row up to both watermarks has been emitted.
        if self._lwm is not None and self._rwm is not None:
            self._advance_wm(min(self._lwm, self._rwm))

    def on_flush(self, src, end_ns):
        if src is self.left_src:
            self._lflushed = True
        if src is self.right_src:
            self._rflushed = True
        self._drain()
        if self._lflushed and self._rflushed:
            self.flush(end_ns)


# ---------------------------------------------------------------------------
# Panel & Universe streaming operators
# ---------------------------------------------------------------------------

class PanelNode:
    """A collection of per-symbol streams managed lazily as symbols arrive."""

    def __init__(self):
        self.downstream = []
        self.wm = None

    def connect(self, child):
        # A node with the same source on both sides, as in `x * x`, connects
        # to it twice. It is told of each event once, and handles it for
        # every side that source is on.
        if not any(c is child for c in self.downstream):
            self.downstream.append(child)
        return child

    def _emit_sym(self, sym, ts_ns, val):
        # One symbol's row says nothing about the others, so it does not move
        # the panel's watermark; only advance() and _advance_wm() do.
        for child in self.downstream:
            child.on_panel_event(self, sym, ts_ns, val)

    def _advance_wm(self, wm_ns):
        if wm_ns is None:
            return
        if self.wm is None or wm_ns > self.wm:
            self.wm = wm_ns
            for child in self.downstream:
                child.on_watermark(self, wm_ns)

    def on_panel_event(self, src, sym, ts_ns, val):
        raise NotImplementedError

    def on_watermark(self, src, wm_ns):
        self._advance_wm(wm_ns)

    def flush(self, end_ns=None):
        for child in self.downstream:
            child.on_flush(self, end_ns)

    def on_flush(self, src, end_ns):
        self.flush(end_ns)


class PanelInput(PanelNode):
    def __init__(self, name, bar_ns=None):
        super().__init__()
        self.name = name
        self.bar_ns = bar_ns
        self._last_ts = {}

    def push(self, sym, ts_ns, val):
        ts_ns = to_ns(ts_ns)
        prev = self._last_ts.get(sym)
        if prev is not None and ts_ns <= prev:
            raise ValueError("input `%s[%r]` must have strictly increasing timestamps" % (self.name, sym))
        if self.bar_ns is not None and ts_ns % self.bar_ns != 0:
            raise ValueError(
                "input `%s[%r]` is declared on grid `bar %dns`, got off-grid timestamp %d"
                % (self.name, sym, self.bar_ns, ts_ns)
            )
        self._last_ts[sym] = ts_ns
        self._emit_sym(sym, ts_ns, float(val))

    def advance(self, wm_ns):
        self._advance_wm(to_ns(wm_ns))


class PanelSink(PanelNode):
    def __init__(self, name):
        super().__init__()
        self.name = name
        self.buffer = {}
        self.last_value = {}

    def on_panel_event(self, src, sym, ts_ns, val):
        self.last_value[sym] = val
        self.buffer.setdefault(sym, []).append((ts_ns, val))

    def drain(self):
        out = self.buffer
        self.buffer = {}
        return out


class _SymForwarder(Node):
    """Bridges a single-symbol StreamNode back into a PanelNode."""

    def __init__(self, parent_panel, sym):
        super().__init__()
        self._parent = parent_panel
        self._sym = sym

    def on_event(self, src, ts_ns, val):
        self._parent._emit_sym(self._sym, ts_ns, val)

    def on_watermark(self, src, wm_ns):
        pass

    def on_flush(self, src, end_ns):
        pass


def _wm_offset(node):
    """How far a node moves time from its input to its output. A symbol that
    first appears after a watermark W has its first output row after W plus
    this, which is what lets a panel vouch for symbols it has not seen yet."""
    if isinstance(node, ShiftNode):
        return node.by_ns
    if isinstance(node, BarNode):
        return -node.width_ns if node.stamp == "at_start" else 0
    if isinstance(node, RollingNode) and node.mode != "trailing":
        return -(node.width_ns // 2)
    return 0


def _panel_wm(bound, nodes):
    """A panel's watermark: the bound for symbols not seen yet, capped by
    each symbol's own. A symbol with no watermark yet holds the panel back."""
    out = bound
    for node in nodes:
        if node.wm is None:
            return None
        out = min(out, node.wm)
    return out


class PanelEachNode(PanelNode):
    """Lifts any unary StreamNode factory over each symbol of a panel."""

    def __init__(self, src_panel, factory):
        super().__init__()
        self._factory = factory
        self._nodes = {}
        self._offset = _wm_offset(factory())
        src_panel.connect(self)

    def _get(self, sym):
        node = self._nodes.get(sym)
        if node is None:
            node = self._factory()
            node.connect(_SymForwarder(self, sym))
            self._nodes[sym] = node
        return node

    def on_panel_event(self, src, sym, ts_ns, val):
        self._get(sym).on_event(None, ts_ns, val)

    def on_watermark(self, src, wm_ns):
        for node in self._nodes.values():
            node.on_watermark(None, wm_ns)
        out = _panel_wm(wm_ns + self._offset, self._nodes.values())
        if out is not None:
            self._advance_wm(out)

    def on_flush(self, src, end_ns):
        for sym in sorted(self._nodes):
            self._nodes[sym].on_flush(None, end_ns)
        self.flush(end_ns)


class PanelPairNode(PanelNode):
    """Symbol-by-symbol binary operation (panel-panel or panel-stream)."""

    def __init__(self, left_src, right_src, kind_l, kind_r, op_factory, reads=False):
        super().__init__()
        self.left_src = left_src
        self.right_src = right_src
        self.kind_l = kind_l  # "panel" or "stream"
        self.kind_r = kind_r
        self.op_factory = op_factory
        self.reads = reads  # True for asof/fill (don't cut stream before symbol's first row)
        self._per_sym = {}  # sym -> (in_l, in_r, op_node)
        self._first_ts = {}  # sym -> first ts on panel side
        self._stream_hist = []  # (ts_ns, val) when one side is a stream
        self._lflushed = False
        self._rflushed = False
        self._lwm = None
        self._rwm = None
        left_src.connect(self)
        right_src.connect(self)

    def _get_sym(self, sym, first_ts=None):
        entry = self._per_sym.get(sym)
        if entry is None:
            in_l = StreamInput("_l")
            in_r = StreamInput("_r")
            op_node = self.op_factory(in_l, in_r)
            op_node.connect(_SymForwarder(self, sym))
            entry = (in_l, in_r, op_node)
            self._per_sym[sym] = entry
            if first_ts is not None:
                self._first_ts[sym] = first_ts
            # Replay stream history into the new symbol's stream side
            if self.kind_l == "stream":
                for t, v in self._stream_hist:
                    if self.reads or first_ts is None or t >= first_ts:
                        in_l._emit(t, v)
                if self._lwm is not None:
                    in_l._advance_wm(self._lwm)
                if self._lflushed:
                    in_l.flush(None)
            elif self.kind_r == "stream":
                for t, v in self._stream_hist:
                    if self.reads or first_ts is None or t >= first_ts:
                        in_r._emit(t, v)
                if self._rwm is not None:
                    in_r._advance_wm(self._rwm)
                if self._rflushed:
                    in_r.flush(None)
            # A panel's watermark holds for symbols it has not seen yet, so a
            # symbol that first shows up on one side starts the other panel
            # side at that panel's watermark, as the C++, Rust and OCaml
            # engines do. Without it the new symbol held the pair back until
            # that side's watermark moved again (docs/53).
            if self.kind_l != "stream" and self._lwm is not None:
                in_l._advance_wm(self._lwm)
            if self.kind_r != "stream" and self._rwm is not None:
                in_r._advance_wm(self._rwm)
        return entry

    def on_panel_event(self, src, sym, ts_ns, val):
        # A row of one symbol is not a watermark for the panel, so _lwm and
        # _rwm move here only for a stream side (on_event) or on_watermark.
        in_l, in_r, _ = self._get_sym(sym, first_ts=ts_ns)
        if src is self.left_src:
            in_l._emit(ts_ns, val)
        if src is self.right_src:
            in_r._emit(ts_ns, val)

    def on_event(self, src, ts_ns, val):
        # Stream side event
        self._stream_hist.append((ts_ns, val))
        if src is self.left_src:
            if self._lwm is None or ts_ns > self._lwm:
                self._lwm = ts_ns
            for sym, (in_l, _, _) in self._per_sym.items():
                if self.reads or ts_ns >= self._first_ts.get(sym, ts_ns):
                    in_l._emit(ts_ns, val)
        if src is self.right_src:
            if self._rwm is None or ts_ns > self._rwm:
                self._rwm = ts_ns
            for sym, (_, in_r, _) in self._per_sym.items():
                if self.reads or ts_ns >= self._first_ts.get(sym, ts_ns):
                    in_r._emit(ts_ns, val)

    def on_watermark(self, src, wm_ns):
        if src is self.left_src:
            if self._lwm is None or wm_ns > self._lwm:
                self._lwm = wm_ns
            for in_l, _, _ in self._per_sym.values():
                in_l._advance_wm(wm_ns)
        if src is self.right_src:
            if self._rwm is None or wm_ns > self._rwm:
                self._rwm = wm_ns
            for _, in_r, _ in self._per_sym.values():
                in_r._advance_wm(wm_ns)
        if self._lwm is not None and self._rwm is not None:
            out = _panel_wm(min(self._lwm, self._rwm), (op for _, _, op in self._per_sym.values()))
            if out is not None:
                self._advance_wm(out)

    def on_flush(self, src, end_ns):
        if src is self.left_src:
            self._lflushed = True
            for in_l, _, _ in self._per_sym.values():
                in_l.flush(end_ns)
        if src is self.right_src:
            self._rflushed = True
            for _, in_r, _ in self._per_sym.values():
                in_r.flush(end_ns)
        if self._lflushed and self._rflushed:
            self.flush(end_ns)


class UniverseNode:
    """Emits per-bar membership sets `{sym, ...}` at bar timestamps."""

    def __init__(self):
        self.downstream = []
        self.wm = None

    def connect(self, child):
        # A node with the same source on both sides, as in `x * x`, connects
        # to it twice. It is told of each event once, and handles it for
        # every side that source is on.
        if not any(c is child for c in self.downstream):
            self.downstream.append(child)
        return child

    def _emit_member(self, sym, ts_ns):
        for child in self.downstream:
            child.on_universe_event(self, sym, ts_ns)

    def _advance_wm(self, wm_ns):
        if wm_ns is None:
            return
        if self.wm is None or wm_ns > self.wm:
            self.wm = wm_ns
            for child in self.downstream:
                child.on_watermark(self, wm_ns)

    def flush(self, end_ns=None):
        for child in self.downstream:
            child.on_flush(self, end_ns)

    def on_flush(self, src, end_ns):
        self.flush(end_ns)


class UniverseInput(UniverseNode):
    def __init__(self, name, bar_ns):
        super().__init__()
        self.name = name
        self.bar_ns = bar_ns

    def push(self, sym, ts_ns):
        ts_ns = to_ns(ts_ns)
        if self.bar_ns is not None and ts_ns % self.bar_ns != 0:
            raise ValueError("universe `%s[%r]` off-grid timestamp %d" % (self.name, sym, ts_ns))
        self._emit_member(sym, ts_ns)

    def advance(self, wm_ns):
        self._advance_wm(to_ns(wm_ns))


class PresentNode(UniverseNode):
    def __init__(self, src_panel):
        super().__init__()
        src_panel.connect(self)

    def on_panel_event(self, src, sym, ts_ns, val):
        if not _is_nan(val):
            self._emit_member(sym, ts_ns)

    def on_watermark(self, src, wm_ns):
        self._advance_wm(wm_ns)


class MoveUniverseNode(UniverseNode):
    def __init__(self, src_u, by_ns):
        super().__init__()
        self.by_ns = int(by_ns)
        src_u.connect(self)

    def on_universe_event(self, src, sym, ts_ns):
        self._emit_member(sym, ts_ns + self.by_ns)

    def on_watermark(self, src, wm_ns):
        self._advance_wm(wm_ns + self.by_ns)


class TopNode(UniverseNode):
    """Cross-sectional top-n universe per bar (ties broken by symbol name)."""

    def __init__(self, src_panel, n):
        super().__init__()
        self.n = int(n)
        self._by_ts = {}  # ts_ns -> {sym: val}
        src_panel.connect(self)

    def _emit_bar(self, ts_ns, row):
        if self.n <= 0:
            return
        items = [(sym, v) for sym, v in row.items() if not _is_nan(v)]
        items.sort(key=lambda kv: (-kv[1], kv[0]))
        for sym, _ in items[: self.n]:
            self._emit_member(sym, ts_ns)

    def on_panel_event(self, src, sym, ts_ns, val):
        if not _is_nan(val):
            self._by_ts.setdefault(ts_ns, {})[sym] = val

    def on_watermark(self, src, wm_ns):
        ready = sorted(t for t in self._by_ts if t <= wm_ns)
        for t in ready:
            self._emit_bar(t, self._by_ts.pop(t))
        self._advance_wm(wm_ns)

    def on_flush(self, src, end_ns):
        for t in sorted(self._by_ts):
            self._emit_bar(t, self._by_ts.pop(t))
        self.flush(end_ns)


class AcrossNode(PanelNode, Node):
    """Cross-sectional reduction/transformation over (panel, universe) per bar.

    `how` in ("count", "sum", "mean") behaves as a Stream Node.
    `how` in ("demean", "zscore", "rank") behaves as a Panel Node.
    """

    def __init__(self, panel_src, univ_src, how):
        self.downstream = []
        self.wm = None
        self.panel_src = panel_src
        self.univ_src = univ_src
        self.how = how
        self.is_stream = how in ("count", "sum", "mean")
        self._pbuf = {}  # ts_ns -> {sym: val}
        self._ubuf = {}  # ts_ns -> set(sym)
        self._pwm = None
        self._uwm = None
        self._pflushed = False
        self._uflushed = False
        panel_src.connect(self)
        univ_src.connect(self)

    def _eval_bar(self, ts_ns, row, members):
        group = [(sym, row[sym]) for sym in sorted(row) if sym in members and not _is_nan(row[sym])]
        n = len(group)
        if self.is_stream:
            if self.how == "count":
                self._emit(ts_ns, float(n))
            elif self.how == "sum":
                self._emit(ts_ns, math.fsum(v for _, v in group) if n > 0 else NAN)
            elif self.how == "mean":
                if n == 0:
                    self._emit(ts_ns, NAN)
                else:
                    vals = [v for _, v in group]
                    lo, hi = min(vals), max(vals)
                    self._emit(ts_ns, lo if lo == hi else math.fsum(vals) / n)
            return
        # Panel output: emit a row for every symbol in `row`
        out = {sym: NAN for sym in row}
        if n > 0:
            if self.how == "rank":
                if n == 1:
                    out[group[0][0]] = 0.5
                else:
                    ordered = sorted(group, key=lambda kv: kv[1])
                    i = 0
                    while i < n:
                        j = i
                        while j + 1 < n and ordered[j + 1][1] == ordered[i][1]:
                            j += 1
                        avg_pos = 0.5 * (i + j)
                        r = avg_pos / (n - 1)
                        for k in range(i, j + 1):
                            out[ordered[k][0]] = r
                        i = j + 1
            else:
                vals = [v for _, v in group]
                lo, hi = min(vals), max(vals)
                mean = lo if lo == hi else math.fsum(vals) / n
                if self.how == "demean":
                    for sym, v in group:
                        out[sym] = v - mean
                elif self.how == "zscore":
                    if n >= 2:
                        if lo == hi:
                            spread = 0.0
                        else:
                            spread = math.sqrt(max(0.0, math.fsum((v - mean) ** 2 for v in vals) / (n - 1)))
                        for sym, v in group:
                            out[sym] = _binop(v - mean, spread, "/")
        for sym in sorted(out):
            self._emit_sym(sym, ts_ns, out[sym])

    def _drain(self):
        if self._pflushed and self._uflushed:
            ready = sorted(self._pbuf)
        else:
            if self._pwm is None or self._uwm is None:
                return
            limit = min(self._pwm, self._uwm)
            ready = sorted(t for t in self._pbuf if t <= limit)
        for t in ready:
            row = self._pbuf.pop(t)
            members = self._ubuf.pop(t, set())
            self._eval_bar(t, row, members)
        if not (self._pflushed and self._uflushed) and self._pwm is not None and self._uwm is not None:
            limit = min(self._pwm, self._uwm)
            stale = [t for t in self._ubuf if t <= limit]
            for t in stale:
                del self._ubuf[t]

    def on_panel_event(self, src, sym, ts_ns, val):
        self._pbuf.setdefault(ts_ns, {})[sym] = val

    def on_universe_event(self, src, sym, ts_ns):
        self._ubuf.setdefault(ts_ns, set()).add(sym)

    def on_watermark(self, src, wm_ns):
        if src is self.panel_src and (self._pwm is None or wm_ns > self._pwm):
            self._pwm = wm_ns
        if src is self.univ_src and (self._uwm is None or wm_ns > self._uwm):
            self._uwm = wm_ns
        self._drain()
        if self._pwm is not None and self._uwm is not None:
            self._advance_wm(min(self._pwm, self._uwm))

    def on_flush(self, src, end_ns):
        if src is self.panel_src:
            self._pflushed = True
        if src is self.univ_src:
            self._uflushed = True
        self._drain()
        if self._pflushed and self._uflushed:
            self.flush(end_ns)


# ---------------------------------------------------------------------------
# Engine base class
# ---------------------------------------------------------------------------

class BaseStreamEngine:
    """Base class for compiled Hitherto streaming engines."""

    def __init__(self):
        self._stream_inputs = {}
        self._panel_inputs = {}
        self._universe_inputs = {}
        self._feature_sinks = {}
        self._max_ts = None
        self._flushed = False
        # In live mode rows must come in time order across all inputs, and
        # each row later than the last tells every operator that all rows up
        # to the last one have arrived. That watermark is what lets bars of
        # quiet symbols close and `top` and `across` release a bar before the
        # end of the stream.
        self.live = False
        self._clock = None
        # With a lateness of L nanoseconds, live mode also takes a row up to
        # L earlier than the latest row seen. Such rows wait in `_held` and go
        # in, in time order, once the latest row is L past them, so the
        # operators still see rows in time order. A row later than that is
        # refused. Rows with equal times go in in the order they came.
        self.lateness = 0
        self._held = []
        self._held_seq = 0
        self._late_max = None
        self._pushed = False

    def set_lateness(self, lateness):
        """Take rows in live mode up to `lateness` (nanoseconds or a
        Timedelta) earlier than the latest row seen. Call before the first push."""
        lateness = to_ns(lateness)
        if lateness < 0:
            raise ValueError("lateness must not be negative, got %d" % lateness)
        if self._pushed:
            raise RuntimeError("set the lateness before the first push")
        self.lateness = lateness

    def _holding(self):
        return self.live and self.lateness > 0

    def _tick(self, ts_ns):
        if not self.live:
            return
        if self._clock is not None:
            if ts_ns < self._clock:
                raise ValueError(
                    "live mode needs rows in time order: got %d after %d" % (ts_ns, self._clock)
                )
            if ts_ns > self._clock:
                self._advance_nodes(self._clock)
        self._clock = ts_ns

    def _hold(self, ts_ns, kind, name, symbol, value):
        # Rows before the floor are closed: the latest row is more than the
        # lateness past them, or `advance` has let rows after them in.
        floor = None if self._late_max is None else self._late_max - self.lateness
        if self._clock is not None and (floor is None or self._clock > floor):
            floor = self._clock
        if floor is not None and ts_ns < floor:
            raise ValueError(
                "live mode takes rows at most %d ns late: got %d, but rows before %d are closed"
                % (self.lateness, ts_ns, floor)
            )
        heapq.heappush(self._held, (ts_ns, self._held_seq, kind, name, symbol, value))
        self._held_seq += 1
        if self._late_max is None or ts_ns > self._late_max:
            self._late_max = ts_ns
        self._release(self._late_max - self.lateness)

    def _release(self, upto):
        held = self._held
        while held and (upto is None or held[0][0] <= upto):
            ts_ns, _, kind, name, symbol, value = heapq.heappop(held)
            if kind == "u":
                self._feed_universe(name, symbol, ts_ns)
            else:
                self._feed(name, ts_ns, value, symbol)

    def push(self, name, ts_ns, value, symbol=None):
        """Push one tick into a stream or panel input."""
        if self._flushed:
            raise RuntimeError("cannot push into a flushed StreamEngine")
        ts_ns = to_ns(ts_ns)
        if symbol is not None:
            if name not in self._panel_inputs:
                raise KeyError("no panel input named `%s`" % name)
        elif name not in self._stream_inputs:
            raise KeyError("no stream input named `%s`" % name)
        self._pushed = True
        if self._holding():
            self._hold(ts_ns, "p" if symbol is not None else "s", name, symbol, value)
        else:
            self._feed(name, ts_ns, value, symbol)

    def _feed(self, name, ts_ns, value, symbol):
        self._tick(ts_ns)
        if self._max_ts is None or ts_ns > self._max_ts:
            self._max_ts = ts_ns
        if symbol is not None:
            self._panel_inputs[name].push(symbol, ts_ns, value)
        else:
            self._stream_inputs[name].push(ts_ns, value)

    def push_panel(self, name, symbol, ts_ns, value):
        self.push(name, ts_ns, value, symbol=symbol)

    def push_universe(self, name, symbol, ts_ns):
        if self._flushed:
            raise RuntimeError("cannot push into a flushed StreamEngine")
        if name not in self._universe_inputs:
            raise KeyError("no universe input named `%s`" % name)
        ts_ns = to_ns(ts_ns)
        self._pushed = True
        if self._holding():
            self._hold(ts_ns, "u", name, symbol, None)
        else:
            self._feed_universe(name, symbol, ts_ns)

    def _feed_universe(self, name, symbol, ts_ns):
        self._tick(ts_ns)
        self._universe_inputs[name].push(symbol, ts_ns)

    def advance(self, wm_ns):
        """Advance the global clock watermark to `wm_ns`, closing completed
        bars. Rows held for lateness up to `wm_ns` go in first."""
        wm_ns = to_ns(wm_ns)
        if self._held:
            self._release(wm_ns)
        self._advance_nodes(wm_ns)

    def _advance_nodes(self, wm_ns):
        for node in self._stream_inputs.values():
            node.advance(wm_ns)
        for node in self._panel_inputs.values():
            node.advance(wm_ns)
        for node in self._universe_inputs.values():
            node.advance(wm_ns)

    def flush(self):
        """Close all open bars and drain buffered operators at end-of-stream."""
        if self._flushed:
            return
        if self._held:
            self._release(None)
        self._flushed = True
        end_ns = self._max_ts
        for node in self._stream_inputs.values():
            node.flush(end_ns)
        for node in self._panel_inputs.values():
            node.flush(end_ns)
        for node in self._universe_inputs.values():
            node.flush(end_ns)

    def latest(self):
        """Return the most recent value for every feature."""
        out = {}
        for name, sink in self._feature_sinks.items():
            if isinstance(sink, PanelSink):
                out[name] = dict(sink.last_value)
            else:
                out[name] = sink.last_value
        return out

    def drain(self):
        """Return and clear all newly emitted rows for every feature."""
        return {name: sink.drain() for name, sink in self._feature_sinks.items()}

    def replay(self, /, **inputs):
        """Feed batch inputs (pandas Series, dicts of Series, or lists of (ts_ns, val))
        in global chronological order tick-by-tick, flush, and return all emitted feature rows."""
        events = []  # (ts_ns, order_idx, kind, name, sym, val)
        seq = 0
        for name in self._stream_inputs:
            if name not in inputs:
                raise TypeError("missing stream input `%s`" % name)
            data = inputs[name]
            if hasattr(data, "index") and hasattr(data, "to_numpy"):
                idx = data.index.as_unit("ns").asi8 if hasattr(data.index, "as_unit") else data.index.asi8
                vals = data.to_numpy(dtype="float64", copy=False)
                for t, v in zip(idx.tolist(), vals.tolist()):
                    events.append((int(t), seq, "s", name, None, float(v)))
                    seq += 1
            else:
                for t, v in data:
                    events.append((to_ns(t), seq, "s", name, None, float(v)))
                    seq += 1
        for name in self._panel_inputs:
            if name not in inputs:
                raise TypeError("missing panel input `%s`" % name)
            panel = inputs[name]
            for sym in sorted(panel):
                data = panel[sym]
                if hasattr(data, "index") and hasattr(data, "to_numpy"):
                    idx = data.index.as_unit("ns").asi8 if hasattr(data.index, "as_unit") else data.index.asi8
                    vals = data.to_numpy(dtype="float64", copy=False)
                    for t, v in zip(idx.tolist(), vals.tolist()):
                        events.append((int(t), seq, "p", name, sym, float(v)))
                        seq += 1
                else:
                    for t, v in data:
                        events.append((to_ns(t), seq, "p", name, sym, float(v)))
                        seq += 1
        for name in self._universe_inputs:
            if name not in inputs:
                raise TypeError("missing universe input `%s`" % name)
            univ = inputs[name]
            for sym in sorted(univ):
                data = univ[sym]
                if hasattr(data, "asi8"):
                    idx = data.as_unit("ns").asi8 if hasattr(data, "as_unit") else data.asi8
                    for t in idx.tolist():
                        events.append((int(t), seq, "u", name, sym, None))
                        seq += 1
                else:
                    for t in data:
                        events.append((to_ns(t), seq, "u", name, sym, None))
                        seq += 1
        events.sort(key=lambda e: (e[0], e[1]))
        # The rows go in in time order, so replay runs in live mode: bars,
        # `top` and `across` release as soon as time has passed them.
        self.live = True
        for ts_ns, _, kind, name, sym, val in events:
            if kind == "s":
                self.push(name, ts_ns, val)
            elif kind == "p":
                self.push_panel(name, sym, ts_ns, val)
            else:
                self.push_universe(name, sym, ts_ns)
        self.flush()
        return self.drain()
