"""Typed SSA / DAG Intermediate Representation and Optimizer for Hitherto.

Lowers a type-checked Hitherto program into a flat typed SSA DAG and runs
three deterministic optimization passes:

  1. Constant & algebraic folding (numeric constant folding, identity
     simplifications `x + 0`, `x * 1`, `--x`, and `shift`/`lead` fusion).
  2. Global Common Subexpression Elimination (CSE) via value numbering,
     including commutativity for `+` and `*` (critical after `fn` expansion).
  3. Dead-Code Elimination (DCE) via reverse reachability from outputs.

Every pass preserves exact availability lags and grids.
"""

from dataclasses import dataclass, field
import os

from . import checker, emit, lexer, parser


@dataclass
class IRNode:
    id: int
    op: str
    args: tuple
    attrs: tuple  # sorted tuple of (key, value) pairs for hashing
    kind: str  # "num", "stream", "panel", "universe"
    grid: object  # None (event) or int ns
    lag: object  # int ns or "future"
    name: str = ""


@dataclass
class IRProgram:
    source: str
    nodes: list  # list[IRNode] in topological order
    inputs: list  # list[(name, node_id)]
    features: list  # list[(name, node_id)]
    labels: list  # list[(name, node_id)]
    stats: dict = field(default_factory=dict)

    def node_map(self):
        return {n.id: n for n in self.nodes}

    def format_text(self):
        lines = ["; Hitherto SSA IR for %s" % self.source]
        if self.stats:
            lines.append(
                "; passes: folded=%d cse=%d dce=%d (nodes: %d -> %d)"
                % (
                    self.stats.get("folded", 0),
                    self.stats.get("cse", 0),
                    self.stats.get("dce", 0),
                    self.stats.get("before", len(self.nodes)),
                    len(self.nodes),
                )
            )
        for n in self.nodes:
            arg_s = ", ".join("%%%d" % a for a in n.args)
            attr_s = ", ".join("%s=%r" % (k, v) for k, v in n.attrs)
            inside = ", ".join(x for x in (arg_s, attr_s) if x)
            ty = _ir_type_text(n.kind, n.grid, n.lag)
            comment = "  ; %s" % n.name if n.name else ""
            lines.append("  %%%d : %s = %s(%s)%s" % (n.id, ty, n.op, inside, comment))
        if self.features:
            lines.append("  features: " + ", ".join("%s=%%%d" % (k, v) for k, v in self.features))
        if self.labels:
            lines.append("  labels:   " + ", ".join("%s=%%%d" % (k, v) for k, v in self.labels))
        return "\n".join(lines) + "\n"


def _ir_type_text(kind, grid, lag):
    if kind == "num":
        return "Num"
    if kind == "bitemporal":
        return "Bitemporal[%s]" % checker.grid_text(grid)
    word = {"stream": "Stream", "panel": "Panel", "universe": "Universe"}[kind]
    return "%s[%s, lag %s]" % (word, checker.grid_text(grid), checker.lag_text(lag))


class _Lowerer:
    def __init__(self):
        self.nodes = []
        self.env = {}  # var name -> node_id
        self.known_dur = {}  # var name -> int ns
        self._next_id = 0

    def emit_node(self, op, args, attrs, kind, grid, lag, name=""):
        nid = self._next_id
        self._next_id += 1
        node = IRNode(
            id=nid,
            op=op,
            args=tuple(args),
            attrs=tuple(sorted(attrs.items())),
            kind=kind,
            grid=grid,
            lag=lag,
            name=name,
        )
        self.nodes.append(node)
        return nid

    def get(self, nid):
        return self.nodes[nid]

    def dur_ns(self, node):
        if node.kind == "duration":
            return node.value
        if node.kind == "var" and node.text in self.known_dur:
            return self.known_dur[node.text]
        raise emit.Unchecked("unknown duration in IR lowering")

    def lower_expr(self, node):
        if node.kind == "number":
            return self.emit_node("const_num", (), {"value": float(node.text)}, "num", None, 0)
        if node.kind == "var":
            return self.env[node.text]
        if node.kind == "neg":
            inner_id = self.lower_expr(node.children[0])
            inner = self.get(inner_id)
            return self.emit_node(
                "neg", (inner_id,), {}, inner.kind, inner.grid, inner.lag
            )
        if node.kind == "binop":
            lid = self.lower_expr(node.children[0])
            rid = self.lower_expr(node.children[1])
            l, r = self.get(lid), self.get(rid)
            if l.kind == "num" and r.kind == "num":
                kind, grid, lag = "num", None, 0
            elif l.kind == "num":
                kind, grid, lag = r.kind, r.grid, r.lag
            elif r.kind == "num":
                kind, grid, lag = l.kind, l.grid, l.lag
            else:
                kind = "panel" if "panel" in (l.kind, r.kind) else "stream"
                grid = l.grid
                lag = r.lag if checker.lag_at_most(l.lag, r.lag) else l.lag
            return self.emit_node("binop", (lid, rid), {"op": node.text}, kind, grid, lag)
        # call
        f, args = node.text, node.children
        if f in ("shift", "lead"):
            sid = self.lower_expr(args[0])
            s = self.get(sid)
            ns = self.dur_ns(args[1])
            by = ns if f == "shift" else -ns
            new_lag = checker.later(s.lag, -by)
            return self.emit_node("shift", (sid,), {"by_ns": by}, s.kind, s.grid, new_lag)
        if f == "rolling":
            sid = self.lower_expr(args[0])
            s = self.get(sid)
            w_ns = self.dur_ns(args[1])
            mode = emit.word(args[2])
            how = emit.word(args[3])
            min_c = int(args[4].text) if len(args) == 5 else None
            lag = s.lag
            if mode == "centred":
                reach = -(-w_ns // 2) if s.grid is None else s.grid * ((w_ns // 2) // s.grid)
                lag = checker.later(lag, reach)
            return self.emit_node(
                "rolling",
                (sid,),
                {"width_ns": w_ns, "mode": mode, "how": how, "min_count": min_c},
                s.kind,
                s.grid,
                lag,
            )
        if f == "paired":
            aid = self.lower_expr(args[0])
            bid = self.lower_expr(args[1])
            a, b = self.get(aid), self.get(bid)
            w_ns = self.dur_ns(args[2])
            mode = emit.word(args[3])
            how = emit.word(args[4])
            min_c = int(args[5].text) if len(args) == 6 else None
            kind = "panel" if "panel" in (a.kind, b.kind) else "stream"
            lag = b.lag if checker.lag_at_most(a.lag, b.lag) else a.lag
            if mode == "centred":
                reach = -(-w_ns // 2) if a.grid is None else a.grid * ((w_ns // 2) // a.grid)
                lag = checker.later(lag, reach)
            return self.emit_node(
                "paired",
                (aid, bid),
                {"width_ns": w_ns, "mode": mode, "how": how, "min_count": min_c},
                kind,
                a.grid,
                lag,
            )
        if f == "bar":
            sid = self.lower_expr(args[0])
            s = self.get(sid)
            w_ns = self.dur_ns(args[1])
            how = emit.word(args[2])
            stamp = emit.word(args[3]) if len(args) == 4 else "at_end"
            lag = checker.later(s.lag, w_ns) if stamp == "at_start" else s.lag
            return self.emit_node(
                "bar",
                (sid,),
                {"width_ns": w_ns, "how": how, "stamp": stamp},
                s.kind,
                w_ns,
                lag,
            )
        if f == "asof":
            aid = self.lower_expr(args[0])
            bid = self.lower_expr(args[1])
            a, b = self.get(aid), self.get(bid)
            direction = emit.word(args[2]) if len(args) == 3 else "backward"
            kind = "panel" if "panel" in (a.kind, b.kind) else "stream"
            lag = checker.FUTURE if direction == "forward" else (b.lag if checker.lag_at_most(a.lag, b.lag) else a.lag)
            return self.emit_node(
                "asof", (aid, bid), {"direction": direction}, kind, a.grid, lag
            )
        if f == "as_of":
            cid = self.lower_expr(args[0])
            btid = self.lower_expr(args[1])
            c = self.get(cid)
            return self.emit_node(
                "as_of", (cid, btid), {}, c.kind, c.grid, c.lag if checker.lag_at_most(0, c.lag) else 0
            )
        if f == "latest_revision":
            btid = self.lower_expr(args[0])
            bt = self.get(btid)
            return self.emit_node(
                "latest_revision", (btid,), {}, "stream", bt.grid, checker.FUTURE
            )
        if f in ("zscore", "minmax"):
            sid = self.lower_expr(args[0])
            s = self.get(sid)
            mode = emit.word(args[1])
            lag = s.lag if mode == "expanding" else checker.FUTURE
            return self.emit_node(f, (sid,), {"mode": mode}, s.kind, s.grid, lag)
        if f == "ewm":
            sid = self.lower_expr(args[0])
            s = self.get(sid)
            h_ns = self.dur_ns(args[1])
            how = emit.word(args[2])
            return self.emit_node(
                "ewm", (sid,), {"halflife_ns": h_ns, "how": how}, s.kind, s.grid, s.lag
            )
        if f in ("abs", "log", "exp", "sqrt", "sign"):
            sid = self.lower_expr(args[0])
            s = self.get(sid)
            return self.emit_node(
                "unary_math", (sid,), {"op": f}, s.kind, s.grid, s.lag
            )
        if f in ("gt", "ge", "lt", "le", "eq", "ne"):
            lid = self.lower_expr(args[0])
            rid = self.lower_expr(args[1])
            l, r = self.get(lid), self.get(rid)
            if l.kind == "num" and r.kind == "num":
                kind, grid, lag = "num", None, 0
            elif l.kind == "num":
                kind, grid, lag = r.kind, r.grid, r.lag
            elif r.kind == "num":
                kind, grid, lag = l.kind, l.grid, l.lag
            else:
                kind = "panel" if "panel" in (l.kind, r.kind) else "stream"
                grid = l.grid
                lag = r.lag if checker.lag_at_most(l.lag, r.lag) else l.lag
            return self.emit_node("cmp_op", (lid, rid), {"op": f}, kind, grid, lag)
        if f in ("clip", "where"):
            xid = self.lower_expr(args[0])
            loid = self.lower_expr(args[1])
            hiid = self.lower_expr(args[2])
            nodes_c = [self.get(xid), self.get(loid), self.get(hiid)]
            series = [n for n in nodes_c if n.kind in ("stream", "panel")]
            if not series:
                return self.emit_node(f, (xid, loid, hiid), {}, "num", None, 0)
            kind = "panel" if any(n.kind == "panel" for n in series) else "stream"
            grid = series[0].grid
            lag = series[0].lag
            for n in series[1:]:
                lag = n.lag if checker.lag_at_most(lag, n.lag) else lag
            return self.emit_node(f, (xid, loid, hiid), {}, kind, grid, lag)
        if f == "fill":
            sid = self.lower_expr(args[0])
            xid = self.lower_expr(args[1])
            s, x = self.get(sid), self.get(xid)
            if x.kind == "num":
                return self.emit_node("fill", (sid, xid), {}, s.kind, s.grid, s.lag)
            kind = "panel" if "panel" in (s.kind, x.kind) else "stream"
            lag = x.lag if checker.lag_at_most(s.lag, x.lag) else s.lag
            return self.emit_node("fill", (sid, xid), {}, kind, s.grid, lag)
        if f == "present":
            pid = self.lower_expr(args[0])
            p = self.get(pid)
            return self.emit_node("present", (pid,), {}, "universe", p.grid, p.lag)
        if f == "ever":
            pid = self.lower_expr(args[0])
            p = self.get(pid)
            return self.emit_node("ever", (pid,), {}, "universe", p.grid, checker.FUTURE)
        if f == "top":
            pid = self.lower_expr(args[0])
            p = self.get(pid)
            return self.emit_node("top", (pid,), {"n": int(args[1].text)}, "universe", p.grid, p.lag)
        if f == "across":
            pid = self.lower_expr(args[0])
            uid = self.lower_expr(args[1])
            p, u = self.get(pid), self.get(uid)
            how = emit.word(args[2])
            kind = "stream" if how in ("mean", "sum", "count") else "panel"
            lag = u.lag if checker.lag_at_most(p.lag, u.lag) else p.lag
            return self.emit_node("across", (pid, uid), {"how": how}, kind, p.grid, lag)
        raise emit.Unchecked("unsupported call `%s` in IR" % f)


def lower(source, checked):
    """Lower a type-checked program into an unoptimized `IRProgram`."""
    low = _Lowerer()
    inputs, features, labels = [], [], []
    for decl, value in checked:
        name = decl["name"]
        word = decl["word"]
        if word == "input":
            kind = value[0]
            grid = value[1] if kind != "num" else None
            lag = value[2] if kind != "num" else 0
            nid = low.emit_node(
                "input_" + kind, (), {"name": name}, kind, grid, lag, name=name
            )
            low.env[name] = nid
            inputs.append((name, nid))
            continue
        body = decl["body"]
        if word == "let" and value[0] == "duration":
            if body.kind == "duration":
                low.known_dur[name] = body.value
            elif body.kind == "var" and body.text in low.known_dur:
                low.known_dur[name] = low.known_dur[body.text]
            continue
        nid = low.lower_expr(body)
        if not low.nodes[nid].name:
            low.nodes[nid].name = name
        low.env[name] = nid
        if word == "feature":
            features.append((name, nid))
        elif word == "label":
            labels.append((name, nid))
    return IRProgram(source=source, nodes=low.nodes, inputs=inputs, features=features, labels=labels)


def _attr_dict(node):
    return dict(node.attrs)


# How far the rows of a node can reach: emit.bound_of, on IR nodes. A
# list of reaches, each ("sample",) for the end of the sample, ("moved",
# r, by) for r moved later by `by` ns, ("barred", r, width, at_start) for
# the stamp of the bar that holds r, or ("revised", id) for the last event
# time of a Bitemporal input. An empty list means no rows to
# reach. Every `bar` runs to the reach of what it bars, in every backend,
# so where a stream's or a panel's rows stop is never seen in its bars
# (docs/53).
_SAME_REACH = ("neg", "rolling", "zscore", "minmax", "ewm", "unary_math", "asof", "as_of", "fill", "across",
               "latest_revision")
_LATEST_REACH = ("binop", "cmp_op", "paired", "clip", "where")
_NO_REACH = ("const_num", "input_num", "input_universe", "present", "ever", "top")


def reach_of(nodes_by_id, nid):
    node = nodes_by_id[nid]
    op = node.op
    if op in ("input_stream", "input_panel"):
        return [("sample",)]
    if op == "input_bitemporal":
        return [("revised", nid)]
    if op in _NO_REACH:
        return []
    if op == "shift":
        return emit.moved(_attr_dict(node)["by_ns"], reach_of(nodes_by_id, node.args[0]))
    if op == "bar":
        a = _attr_dict(node)
        return [("barred", r, a["width_ns"], a["stamp"] == "at_start") for r in reach_of(nodes_by_id, node.args[0])]
    if op in _SAME_REACH:
        return reach_of(nodes_by_id, node.args[0])
    if op in _LATEST_REACH:
        out = []
        for arg in node.args:
            out = emit.latest(out, reach_of(nodes_by_id, arg))
        return out
    raise emit.Unchecked("no reach rule for the IR operation `%s`" % op)


def render_reach(bound, sample, moved, barred, latest, revised=None):
    """A reach as code: `sample` is the text for the end of the sample, and
    `moved(text, by)`, `barred(text, width, at_start)` and `latest(texts)`
    write the rest, with `revised(input)` where a program may have one."""
    def one(r):
        if r[0] == "sample":
            return sample
        if r[0] == "revised" and revised:
            return revised(r[1])
        if r[0] == "moved":
            return moved(one(r[1]), r[2])
        return barred(one(r[1]), r[2], r[3])
    if not bound:
        raise emit.Unchecked("a bar over a series that has no rows to reach")
    texts = [one(r) for r in bound]
    return texts[0] if len(texts) == 1 else latest(texts)


def optimize(prog, keep_labels=True):
    """Run constant/algebraic folding, global CSE, and dead-code elimination."""
    before_count = len(prog.nodes)
    folded = 0
    cse_hits = 0

    # Combined single-pass forward folding + global value numbering (CSE)
    remap = {}  # old_id -> canonical_id
    new_nodes = []
    by_id = {}
    value_table = {}  # (op, args, attrs) -> node_id

    def add_or_cse(node):
        nonlocal cse_hits
        is_input = node.op.startswith("input_")
        if not is_input:
            args = node.args
            attrs = node.attrs
            if node.op == "binop" and _attr_dict(node).get("op") in ("+", "*"):
                args = tuple(sorted(args))
            key = (node.op, args, attrs)
            if key in value_table:
                cse_hits += 1
                return value_table[key]
            value_table[key] = node.id
        new_nodes.append(node)
        by_id[node.id] = node
        return node.id

    for old in prog.nodes:
        args = tuple(remap.get(a, a) for a in old.args)
        attrs = _attr_dict(old)
        op = old.op

        # 1. Constant & algebraic folding
        if op == "neg":
            inner = by_id[args[0]]
            if inner.op == "const_num":
                folded += 1
                c = IRNode(old.id, "const_num", (), (("value", -_attr_dict(inner)["value"]),), "num", None, 0, old.name)
                remap[old.id] = add_or_cse(c)
                continue
            if inner.op == "neg":
                folded += 1
                remap[old.id] = inner.args[0]
                continue

        if op == "binop":
            bop = attrs["op"]
            ln, rn = by_id[args[0]], by_id[args[1]]
            if ln.op == "const_num" and rn.op == "const_num":
                lv, rv = _attr_dict(ln)["value"], _attr_dict(rn)["value"]
                if not (bop == "/" and rv == 0.0):
                    val = {"+": lv + rv, "-": lv - rv, "*": lv * rv, "/": lv / rv}[bop]
                    folded += 1
                    c = IRNode(old.id, "const_num", (), (("value", val),), "num", None, 0, old.name)
                    remap[old.id] = add_or_cse(c)
                    continue
            if rn.op == "const_num":
                rv = _attr_dict(rn)["value"]
                if (bop in ("+", "-") and rv == 0.0) or (bop in ("*", "/") and rv == 1.0):
                    folded += 1
                    remap[old.id] = args[0]
                    continue
            if ln.op == "const_num":
                lv = _attr_dict(ln)["value"]
                if (bop == "+" and lv == 0.0) or (bop == "*" and lv == 1.0):
                    folded += 1
                    remap[old.id] = args[1]
                    continue

        if op == "shift":
            by_ns = attrs["by_ns"]
            if by_ns == 0:
                folded += 1
                remap[old.id] = args[0]
                continue
            inner = by_id[args[0]]
            if inner.op == "shift":
                combined = _attr_dict(inner)["by_ns"] + by_ns
                folded += 1
                if combined == 0:
                    remap[old.id] = inner.args[0]
                    continue
                fused = IRNode(
                    old.id,
                    "shift",
                    inner.args,
                    (("by_ns", combined),),
                    old.kind,
                    old.grid,
                    old.lag,
                    old.name,
                )
                remap[old.id] = add_or_cse(fused)
                continue

        rebuilt = IRNode(
            old.id, op, args, old.attrs, old.kind, old.grid, old.lag, old.name
        )
        remap[old.id] = add_or_cse(rebuilt)

    inputs = [(n, remap[nid]) for n, nid in prog.inputs]
    features = [(n, remap[nid]) for n, nid in prog.features]
    labels = [(n, remap[nid]) for n, nid in prog.labels] if keep_labels else []

    # 2. Dead-code elimination (always keep input nodes so function signature is preserved)
    live = {nid for _, nid in inputs}
    stack = [nid for _, nid in features] + [nid for _, nid in labels]
    while stack:
        cur = stack.pop()
        if cur in live:
            continue
        live.add(cur)
        for a in by_id[cur].args:
            if a not in live:
                stack.append(a)

    kept_nodes = [n for n in new_nodes if n.id in live]
    dce_eliminated = len(new_nodes) - len(kept_nodes)

    # Compact IDs to 0..k-1
    compact = {n.id: i for i, n in enumerate(kept_nodes)}
    final_nodes = [
        IRNode(
            compact[n.id],
            n.op,
            tuple(compact[a] for a in n.args),
            n.attrs,
            n.kind,
            n.grid,
            n.lag,
            n.name,
        )
        for n in kept_nodes
    ]
    return IRProgram(
        source=prog.source,
        nodes=final_nodes,
        inputs=[(n, compact[nid]) for n, nid in inputs],
        features=[(n, compact[nid]) for n, nid in features],
        labels=[(n, compact[nid]) for n, nid in labels],
        stats={"before": before_count, "folded": folded, "cse": cse_hits, "dce": dce_eliminated},
    )


def compile_ir(src, source, base_dir=None, source_path=None, keep_labels=True):
    checked = checker.checked_program(
        parser.Parser(src).program(), base_dir=base_dir, source_path=source_path
    )
    return optimize(lower(source, checked), keep_labels=keep_labels)


def run(path):
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        ir_prog = compile_ir(
            src, os.path.basename(path), base_dir=os.path.dirname(os.path.abspath(path)), source_path=path
        )
        return ir_prog.format_text(), "", 0
    except (lexer.LexError, parser.SyntaxProblem, checker.CheckProblem) as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1
