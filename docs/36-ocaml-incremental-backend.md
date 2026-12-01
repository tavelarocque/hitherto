# Jane Street Incremental OCaml Backend (`--backend ocaml`)

Hitherto compiles causal (`lag <= 0`) feature pipelines directly onto Jane Street's [`Incremental`](https://github.com/janestreet/incremental) library (`Core` + `Incremental.Make ()`).

## How it works

1. **Type-checked causality before codegen.** Only declarations whose temporal type satisfies `lag <= 0` are lowered. All look-ahead programs (`lead`, centred rolling windows, forward `asof`, future `as_of`, negative `shift`) are refused by the type checker before any OCaml code is emitted. Labels are stripped by dead-code elimination (`keep_labels=False`).
2. **SSA DAG optimization.** `hitherto/ir.py` lowers the checked AST into an SSA DAG and runs constant/algebraic folding, global common subexpression elimination (CSE), and dead-code elimination (DCE). For `examples/pipeline_fill.hto`, this reduces the graph from 21 nodes to 16 nodes before emission.
3. **1-to-1 lowering onto `Incremental.Make ()`.**
   - Each Hitherto `input` stream becomes an `Hto_rt_incr.event list Incr.Var.t` fed tick-by-tick (`push_<name> t ~ts value`).
   - Each shared SSA node becomes a single `Incr.t` node in the stabilization DAG (`runtime/hto_rt_incr.ml`).
   - Every stream node attaches `empty_batch_cutoff` via `Incr.set_cutoff`: when a tick lands inside an open bar and does not close it, the bar node emits `[]` again, the cutoff fires, and `Incremental` prunes the entire downstream subgraph (`asof`, `shift`, `binop`, `rolling`, `fill`) in O(1) without recomputing it.
   - End-of-stream `flush t` flips a `bool Incr.Var.t` so `bar`, `binop`, and `fill_stream` drain any final open bars and unmatched outer-join timestamps in topological height order in a single `Incr.stabilize ()`.

## Usage

```sh
python -m hitherto --backend ocaml examples/pipeline_fill.hto -o pipeline_fill.ml
```

Or from Python:

```python
import hitherto
ml_code = hitherto.compile_file("examples/pipeline_fill.hto", backend="ocaml").python
```

The generated module depends on `core`, `incremental`, and `runtime/hto_rt_incr.ml`, and exposes:

- `create : unit -> t` (or labeled float arguments for `Num` inputs)
- `push_<input> : t -> ts:Int64.t -> float -> unit`
- `flush : t -> unit`
- `<feature> : t -> Hto_rt_incr.event list`

## Real NASDAQ TotalView-ITCH Benchmark (`2020-01-30`, `MSFT`)

Measured on `examples/pipeline_fill.hto` over real `2020-01-30` NASDAQ TotalView-ITCH `MSFT` ticks (`107,931` total ticks: `60,359` mid updates + `47,572` signed order-flow events), compiled natively with `dune build --profile release` against `core v0.17.2` and `incremental v0.17.0` on Apple Silicon (reproducible via `scripts/bench_ocaml_incr.py`).

| Engine | Mode | Wall time | Throughput | Notes |
| --- | --- | ---: | ---: | --- |
| OCaml `Incremental` (`--backend ocaml`) | Online tick-by-tick | **0.0863 s** (best) / 0.1250 s (median) | **1,250,576 ticks/s** | `dune build --profile release`, `core v0.17.2`, `incremental v0.17.0` |
| Python stream (`--backend stream`) | Online tick-by-tick | 0.8397 s | 128,541 ticks/s | Zero-dependency stdlib Python |
| pandas 3.1.1 (`--backend pandas`) | Vectorized batch | 0.0179 s | batch | Full-day in-memory DataFrame |

The OCaml `Incremental` backend is **9.7x faster** than the Python streaming engine on the same tick-by-tick replay, with exact row, timestamp, and `NaN` parity against pandas:

| Feature | Output rows | NaN diffs | Max abs diff vs pandas | Max rel diff vs pandas |
| --- | ---: | ---: | ---: | ---: |
| `momentum` | 23,401 | 0 | `4.73e-14` | `1.05e-13` |
| `imbalance` | 23,400 | 0 | `0.00e+00` | `0.00e+00` |
