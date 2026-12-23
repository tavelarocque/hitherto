// Zero-dependency Rust runtime for Hitherto (`--backend rust`).
//
// Uses only the Rust standard library (`std::collections::BTreeMap`,
// `std::collections::VecDeque`) so compiled pipelines build directly with
// `rustc -O` without external crates.
//
// Representations:
//   Stream   = contiguous SoA timestamps (`Vec<i64>` ns) + values (`Vec<f64>`)
//   Panel    = `BTreeMap<String, Stream>`
//   Universe = `BTreeMap<String, Vec<i64>>`

use std::collections::{BTreeMap, BTreeSet, VecDeque};

#[derive(Clone, Debug)]
pub struct Stream {
    pub ts: Vec<i64>,
    pub val: Vec<f64>,
}

pub type Panel = BTreeMap<String, Stream>;
pub type Universe = BTreeMap<String, Vec<i64>>;

impl Stream {
    pub fn empty() -> Self {
        Self { ts: Vec::new(), val: Vec::new() }
    }

    pub fn from_vecs(ts: Vec<i64>, val: Vec<f64>) -> Self {
        assert_eq!(ts.len(), val.len(), "Stream ts and val lengths must match");
        Self { ts, val }
    }

    pub fn len(&self) -> usize {
        self.ts.len()
    }

    pub fn is_empty(&self) -> bool {
        self.ts.is_empty()
    }
}

/// Refuse stamps an input may not have, as `hto_rt.py` does. The operators walk
/// each stream once, so out of order stamps do not fail there: `asof` on an
/// unsorted clock hands a tick a row stamped after it. `width` is the bar the
/// input is declared on, in ns, or 0 for an event stream.
fn check_stamps(name: &str, ts: &[i64], width: i64) {
    if let Some(i) = (1..ts.len()).find(|&i| ts[i] <= ts[i - 1]) {
        panic!("input `{}` must have strictly increasing timestamps: {} comes after {}", name, ts[i], ts[i - 1]);
    }
    if width > 0 {
        if let Some(t) = ts.iter().find(|&&t| t.rem_euclid(width) != 0) {
            panic!("input `{}` has the timestamp {}, not a whole multiple of its {} ns bar", name, t, width);
        }
    }
}

pub fn check_stream(name: &str, s: &Stream, width: i64) {
    if s.ts.len() != s.val.len() {
        panic!("input `{}` has {} timestamps and {} values", name, s.ts.len(), s.val.len());
    }
    check_stamps(name, &s.ts, width);
}

pub fn check_panel(name: &str, p: &Panel, width: i64) {
    for (k, s) in p {
        check_stream(&format!("{}[{}]", name, k), s, width);
    }
}

pub fn check_universe(name: &str, u: &Universe, width: i64) {
    for (k, ts) in u {
        check_stamps(&format!("{}[{}]", name, k), ts, width);
    }
}

/// Revisions may come in any order: `as_of` sorts them. Their event times are
/// on the declared grid, and the three columns are of one length.
pub fn check_bitemporal(name: &str, b: &Bitemporal, width: i64) {
    let n = b.event_ts.len();
    if b.known_ts.len() != n || b.val.len() != n {
        panic!("input `{}` has {} event times, {} known times and {} values", name, n, b.known_ts.len(), b.val.len());
    }
    if width > 0 {
        if let Some(t) = b.event_ts.iter().find(|&&t| t.rem_euclid(width) != 0) {
            panic!("input `{}` has the event time {}, not a whole multiple of its {} ns bar", name, t, width);
        }
    }
}

#[inline]
fn ceil_div_mul(ts: i64, step: i64) -> i64 {
    // Ceiling multiple of positive `step` at or above `ts`
    let q = ts.div_euclid(step);
    let r = ts.rem_euclid(step);
    if r == 0 { q * step } else { (q + 1) * step }
}

#[inline]
fn block_of(t: i64, w: i64) -> i64 {
    // Matches Python `-(-t // w) - 1`: t in (k * w, (k + 1) * w] is in block k.
    let q = t.div_euclid(w);
    let r = t.rem_euclid(w);
    if r == 0 { q - 1 } else { q }
}

#[inline]
fn kahan_step(s: &mut f64, c: &mut f64, v: f64) -> f64 {
    // Matches pandas `Series.groupby(label).cumsum()`.
    if v.is_nan() {
        return f64::NAN;
    }
    let y = v - *c;
    let t = *s + y;
    *c = (t - *s) - y;
    *s = t;
    t
}

pub fn neg(s: &Stream) -> Stream {
    Stream {
        ts: s.ts.clone(),
        val: s.val.iter().map(|&v| -v).collect(),
    }
}

pub fn binop_scalar(s: &Stream, c: f64, op: char, scalar_left: bool) -> Stream {
    let val = s
        .val
        .iter()
        .map(|&v| {
            let (a, b) = if scalar_left { (c, v) } else { (v, c) };
            match op {
                '+' => a + b,
                '-' => a - b,
                '*' => a * b,
                '/' => a / b,
                _ => f64::NAN,
            }
        })
        .collect();
    Stream { ts: s.ts.clone(), val }
}

pub fn binop(a: &Stream, b: &Stream, op: char) -> Stream {
    // O(n + m) merge-join on sorted timestamps (matches pandas index alignment)
    let mut ts = Vec::with_capacity(a.len().max(b.len()));
    let mut val = Vec::with_capacity(a.len().max(b.len()));
    let (mut i, mut j) = (0usize, 0usize);
    while i < a.len() && j < b.len() {
        if a.ts[i] == b.ts[j] {
            let x = a.val[i];
            let y = b.val[j];
            let r = match op {
                '+' => x + y,
                '-' => x - y,
                '*' => x * y,
                '/' => x / y,
                _ => f64::NAN,
            };
            ts.push(a.ts[i]);
            val.push(r);
            i += 1;
            j += 1;
        } else if a.ts[i] < b.ts[j] {
            ts.push(a.ts[i]);
            val.push(f64::NAN);
            i += 1;
        } else {
            ts.push(b.ts[j]);
            val.push(f64::NAN);
            j += 1;
        }
    }
    while i < a.len() {
        ts.push(a.ts[i]);
        val.push(f64::NAN);
        i += 1;
    }
    while j < b.len() {
        ts.push(b.ts[j]);
        val.push(f64::NAN);
        j += 1;
    }
    Stream { ts, val }
}

pub fn shift(s: &Stream, by_ns: i64) -> Stream {
    Stream {
        ts: s.ts.iter().map(|&t| t + by_ns).collect(),
        val: s.val.clone(),
    }
}

pub fn fill_scalar(s: &Stream, c: f64) -> Stream {
    Stream {
        ts: s.ts.clone(),
        val: s.val.iter().map(|&v| if v.is_nan() { c } else { v }).collect(),
    }
}

pub fn fill_stream(s: &Stream, b: &Stream) -> Stream {
    let mut val = Vec::with_capacity(s.len());
    let mut j = 0usize;
    for (i, &t) in s.ts.iter().enumerate() {
        let v = s.val[i];
        if !v.is_nan() {
            val.push(v);
            continue;
        }
        while j < b.len() && b.ts[j] < t {
            j += 1;
        }
        if j < b.len() && b.ts[j] == t {
            val.push(b.val[j]);
        } else {
            val.push(f64::NAN);
        }
    }
    Stream { ts: s.ts.clone(), val }
}

pub fn asof(a: &Stream, b: &Stream, direction: &str) -> Stream {
    let mut val = Vec::with_capacity(a.len());
    if direction == "forward" {
        let mut j = 0usize;
        for &t in &a.ts {
            while j < b.len() && b.ts[j] < t {
                j += 1;
            }
            val.push(if j < b.len() { b.val[j] } else { f64::NAN });
        }
    } else {
        let mut j = 0usize;
        let mut has = false;
        let mut last = f64::NAN;
        for &t in &a.ts {
            while j < b.len() && b.ts[j] <= t {
                last = b.val[j];
                has = true;
                j += 1;
            }
            val.push(if has { last } else { f64::NAN });
        }
    }
    Stream { ts: a.ts.clone(), val }
}

pub fn bar(s: &Stream, width_ns: i64, how: &str, stamp: &str) -> Stream {
    if s.is_empty() {
        return Stream::empty();
    }
    let first_end = ceil_div_mul(s.ts[0], width_ns);
    let last_end = ceil_div_mul(*s.ts.last().unwrap(), width_ns);
    let n_bars = ((last_end - first_end) / width_ns + 1) as usize;
    let empty_val = if how == "count" { 0.0 } else { f64::NAN };
    let mut ts = Vec::with_capacity(n_bars);
    let mut out = vec![empty_val; n_bars];
    let offset = if stamp == "at_start" { -width_ns } else { 0 };
    for k in 0..n_bars {
        ts.push(first_end + (k as i64) * width_ns + offset);
    }

    let mut i = 0usize;
    while i < s.len() {
        let b_end = ceil_div_mul(s.ts[i], width_ns);
        let b_idx = ((b_end - first_end) / width_ns) as usize;
        let mut n = 0usize;
        let mut ksum = 0.0f64;
        let mut kc = 0.0f64;
        let mut wmean = 0.0f64;
        let mut wm2 = 0.0f64;
        let mut lo = f64::INFINITY;
        let mut hi = f64::NEG_INFINITY;
        let mut first = f64::NAN;
        let mut last = f64::NAN;
        while i < s.len() && ceil_div_mul(s.ts[i], width_ns) == b_end {
            let v = s.val[i];
            i += 1;
            if v.is_nan() {
                continue;
            }
            if n == 0 {
                n = 1;
                ksum = v;
                kc = 0.0;
                wmean = v;
                wm2 = 0.0;
                lo = v;
                hi = v;
                first = v;
                last = v;
            } else {
                n += 1;
                let y = v - kc;
                let t = ksum + y;
                let c = t - ksum - y;
                kc = if c.is_nan() { 0.0 } else { c };
                ksum = t;
                let before = wmean;
                let after = before + (v - before) / (n as f64);
                wm2 += (v - after) * (v - before);
                wmean = after;
                if v < lo { lo = v; }
                if v > hi { hi = v; }
                last = v;
            }
        }
        out[b_idx] = match how {
            "count" => n as f64,
            "sum" => if n == 0 { f64::NAN } else { ksum },
            "mean" => if n == 0 { f64::NAN } else if lo == hi { lo } else { ksum / (n as f64) },
            "std" => if n < 2 { f64::NAN } else if lo == hi { 0.0 } else { (wm2 / ((n - 1) as f64)).max(0.0).sqrt() },
            "min" => if n == 0 { f64::NAN } else { lo },
            "max" => if n == 0 { f64::NAN } else { hi },
            "first" => first,
            "last" => last,
            _ => f64::NAN,
        };
    }
    Stream { ts, val: out }
}

fn slice_agg(slice: &[f64], how: &str, min_count: Option<usize>) -> f64 {
    if how == "count" {
        let n = slice.iter().filter(|v| !v.is_nan()).count();
        return if min_count.map_or(false, |mc| n < mc) { f64::NAN } else { n as f64 };
    }
    if how == "first" {
        let mut n = 0usize;
        let mut first = f64::NAN;
        for &v in slice {
            if !v.is_nan() {
                if n == 0 { first = v; }
                n += 1;
            }
        }
        return if n == 0 || min_count.map_or(false, |mc| n < mc) { f64::NAN } else { first };
    }
    if how == "last" {
        let mut n = 0usize;
        let mut last = f64::NAN;
        for &v in slice {
            if !v.is_nan() {
                last = v;
                n += 1;
            }
        }
        return if n == 0 || min_count.map_or(false, |mc| n < mc) { f64::NAN } else { last };
    }
    let mut n = 0usize;
    let mut sum = 0.0f64;
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for &v in slice {
        if !v.is_nan() {
            n += 1;
            sum += v;
            if v < lo { lo = v; }
            if v > hi { hi = v; }
        }
    }
    if n == 0 || min_count.map_or(false, |mc| n < mc) {
        return f64::NAN;
    }
    match how {
        "min" => lo,
        "max" => hi,
        "sum" => sum,
        "mean" => if lo == hi { lo } else { sum / (n as f64) },
        "std" => {
            if n < 2 {
                f64::NAN
            } else if lo == hi {
                0.0
            } else {
                let mean = sum / (n as f64);
                let mut ss = 0.0f64;
                for &v in slice {
                    if !v.is_nan() {
                        let d = v - mean;
                        ss += d * d;
                    }
                }
                (ss / ((n - 1) as f64)).max(0.0).sqrt()
            }
        }
        _ => f64::NAN,
    }
}

fn rolling_own_rows(s: &Stream, width_ns: i64, how: &str, min_count: Option<usize>) -> Stream {
    let n_rows = s.len();
    if n_rows == 0 {
        return Stream::empty();
    }
    let least = min_count.unwrap_or(1);
    let mut out = Vec::with_capacity(n_rows);

    let mut prev_count_b: Vec<usize> = Vec::new();
    let mut prev_up_b: Vec<usize> = Vec::new();
    let mut prev_down_b: Vec<usize> = Vec::new();
    let mut prev_sum_b: Vec<f64> = Vec::new();
    let mut prev_qb: Vec<f64> = Vec::new();
    let mut prev_min_b: Vec<f64> = Vec::new();
    let mut prev_max_b: Vec<f64> = Vec::new();
    let mut prev_c_b = 0.0f64;

    let mut has_prev = false;
    let mut prev_has_inf = false;
    let mut prev_start = 0usize;
    let mut prev_end = 0usize;
    let mut left = 0usize;

    let is_sum = how == "sum";
    let is_mean = how == "mean";

    let mut b_start = 0usize;
    while b_start < n_rows {
        let cur_blk = block_of(s.ts[b_start], width_ns);
        let mut b_end = b_start + 1;
        while b_end < n_rows && block_of(s.ts[b_end], width_ns) == cur_blk {
            b_end += 1;
        }

        let need_prev = has_prev && (s.ts[b_start] - width_ns < s.ts[prev_end - 1]);
        if need_prev {
            let m = prev_end - prev_start;
            prev_count_b.resize(m, 0);
            prev_sum_b.resize(m, 0.0);
            if prev_has_inf {
                prev_up_b.resize(m, 0);
                prev_down_b.resize(m, 0);
            }
            if is_sum {
                let (mut nb, mut upb, mut dnb) = (0usize, 0usize, 0usize);
                let (mut sb, mut csb) = (0.0f64, 0.0f64);
                for k in (0..m).rev() {
                    let v = s.val[prev_start + k];
                    let x = if v.is_finite() {
                        nb += 1;
                        v
                    } else {
                        if v == f64::INFINITY { upb += 1; } else if v == f64::NEG_INFINITY { dnb += 1; }
                        0.0
                    };
                    prev_sum_b[k] = kahan_step(&mut sb, &mut csb, x);
                    prev_count_b[k] = nb;
                    if prev_has_inf {
                        prev_up_b[k] = upb;
                        prev_down_b[k] = dnb;
                    }
                }
            } else if is_mean {
                prev_min_b.resize(m, f64::INFINITY);
                prev_max_b.resize(m, f64::NEG_INFINITY);
                let (mut nb, mut upb, mut dnb) = (0usize, 0usize, 0usize);
                let (mut sb, mut csb) = (0.0f64, 0.0f64);
                let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
                for k in (0..m).rev() {
                    let v = s.val[prev_start + k];
                    let x = if v.is_finite() {
                        nb += 1;
                        if v < lo { lo = v; }
                        if v > hi { hi = v; }
                        v
                    } else {
                        if v == f64::INFINITY { upb += 1; } else if v == f64::NEG_INFINITY { dnb += 1; }
                        0.0
                    };
                    prev_sum_b[k] = kahan_step(&mut sb, &mut csb, x);
                    prev_count_b[k] = nb;
                    prev_min_b[k] = lo;
                    prev_max_b[k] = hi;
                    if prev_has_inf {
                        prev_up_b[k] = upb;
                        prev_down_b[k] = dnb;
                    }
                }
            } else {
                prev_qb.resize(m, 0.0);
                prev_min_b.resize(m, f64::INFINITY);
                prev_max_b.resize(m, f64::NEG_INFINITY);
                let mut has_cb = false;
                let mut c_b = 0.0f64;
                let (mut nb, mut upb, mut dnb) = (0usize, 0usize, 0usize);
                let (mut sb, mut csb, mut qb, mut cqb) = (0.0f64, 0.0f64, 0.0f64, 0.0f64);
                let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
                for k in (0..m).rev() {
                    let v = s.val[prev_start + k];
                    let (yb, yb2) = if v.is_finite() {
                        if !has_cb {
                            c_b = v;
                            has_cb = true;
                        }
                        nb += 1;
                        if v < lo { lo = v; }
                        if v > hi { hi = v; }
                        let d = v - c_b;
                        (d, d * d)
                    } else {
                        if v == f64::INFINITY { upb += 1; } else if v == f64::NEG_INFINITY { dnb += 1; }
                        (0.0, 0.0)
                    };
                    prev_sum_b[k] = kahan_step(&mut sb, &mut csb, yb);
                    prev_qb[k] = kahan_step(&mut qb, &mut cqb, yb2);
                    prev_count_b[k] = nb;
                    prev_min_b[k] = lo;
                    prev_max_b[k] = hi;
                    if prev_has_inf {
                        prev_up_b[k] = upb;
                        prev_down_b[k] = dnb;
                    }
                }
                prev_c_b = c_b;
            }
        }

        let mut cur_up = 0usize;
        let mut cur_down = 0usize;

        if is_sum {
            let (mut n2, mut s2_acc, mut cs2) = (0usize, 0.0f64, 0.0f64);
            for i in b_start..b_end {
                let cutoff = s.ts[i] - width_ns;
                while left <= i && s.ts[left] <= cutoff {
                    left += 1;
                }
                let v = s.val[i];
                let x = if v.is_finite() {
                    n2 += 1;
                    v
                } else {
                    if v == f64::INFINITY { cur_up += 1; } else if v == f64::NEG_INFINITY { cur_down += 1; }
                    0.0
                };
                let sum_f = kahan_step(&mut s2_acc, &mut cs2, x);
                let (n1, up1, dn1, part1) = if left < b_start {
                    let k = left - prev_start;
                    let (u1, d1) = if prev_has_inf { (prev_up_b[k], prev_down_b[k]) } else { (0, 0) };
                    (prev_count_b[k], u1, d1, prev_sum_b[k])
                } else {
                    (0, 0, 0, 0.0)
                };
                let n = n1 + n2;
                let up = up1 + cur_up;
                let down = dn1 + cur_down;
                let present = n + up + down;
                let res = if present < least {
                    f64::NAN
                } else if up > 0 && down > 0 {
                    f64::NAN
                } else if up > 0 {
                    f64::INFINITY
                } else if down > 0 {
                    f64::NEG_INFINITY
                } else {
                    part1 + sum_f
                };
                out.push(res);
            }
        } else if is_mean {
            let (mut n2, mut s2_acc, mut cs2) = (0usize, 0.0f64, 0.0f64);
            let (mut lo_f, mut hi_f) = (f64::INFINITY, f64::NEG_INFINITY);
            for i in b_start..b_end {
                let cutoff = s.ts[i] - width_ns;
                while left <= i && s.ts[left] <= cutoff {
                    left += 1;
                }
                let v = s.val[i];
                let x = if v.is_finite() {
                    n2 += 1;
                    if v < lo_f { lo_f = v; }
                    if v >= hi_f { hi_f = v; }
                    v
                } else {
                    if v == f64::INFINITY { cur_up += 1; } else if v == f64::NEG_INFINITY { cur_down += 1; }
                    0.0
                };
                let sum_f = kahan_step(&mut s2_acc, &mut cs2, x);
                let (n1, up1, dn1, part1, lo, hi) = if left < b_start {
                    let k = left - prev_start;
                    let (u1, d1) = if prev_has_inf { (prev_up_b[k], prev_down_b[k]) } else { (0, 0) };
                    let lo_b = prev_min_b[k];
                    let hi_b = prev_max_b[k];
                    (
                        prev_count_b[k],
                        u1,
                        d1,
                        prev_sum_b[k],
                        if lo_b < lo_f { lo_b } else { lo_f },
                        if hi_b > hi_f { hi_b } else { hi_f },
                    )
                } else {
                    (0, 0, 0, 0.0, lo_f, hi_f)
                };
                let n = n1 + n2;
                let up = up1 + cur_up;
                let down = dn1 + cur_down;
                let present = n + up + down;
                let res = if present < least {
                    f64::NAN
                } else if up > 0 && down > 0 {
                    f64::NAN
                } else if up > 0 {
                    f64::INFINITY
                } else if down > 0 {
                    f64::NEG_INFINITY
                } else if present == 0 {
                    f64::NAN
                } else if lo == hi {
                    hi
                } else {
                    (part1 + sum_f) / (present as f64)
                };
                out.push(res);
            }
        } else {
            let mut has_cf = false;
            let mut c_f = 0.0f64;
            let (mut n2, mut s2_acc, mut cs2, mut q2_acc, mut cq2) = (0usize, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
            let (mut lo_f, mut hi_f) = (f64::INFINITY, f64::NEG_INFINITY);
            for i in b_start..b_end {
                let cutoff = s.ts[i] - width_ns;
                while left <= i && s.ts[left] <= cutoff {
                    left += 1;
                }
                let v = s.val[i];
                let (yf, yf2) = if v.is_finite() {
                    if !has_cf {
                        c_f = v;
                        has_cf = true;
                    }
                    n2 += 1;
                    if v < lo_f { lo_f = v; }
                    if v > hi_f { hi_f = v; }
                    let d = v - c_f;
                    (d, d * d)
                } else {
                    if v == f64::INFINITY { cur_up += 1; } else if v == f64::NEG_INFINITY { cur_down += 1; }
                    (0.0, 0.0)
                };
                let s2 = kahan_step(&mut s2_acc, &mut cs2, yf);
                let q2 = kahan_step(&mut q2_acc, &mut cq2, yf2);
                let (n1, up1, dn1, s1, q1, lo, hi) = if left < b_start {
                    let k = left - prev_start;
                    let (u1, d1) = if prev_has_inf { (prev_up_b[k], prev_down_b[k]) } else { (0, 0) };
                    let lo_b = prev_min_b[k];
                    let hi_b = prev_max_b[k];
                    (
                        prev_count_b[k],
                        u1,
                        d1,
                        prev_sum_b[k],
                        prev_qb[k],
                        if lo_b < lo_f { lo_b } else { lo_f },
                        if hi_b > hi_f { hi_b } else { hi_f },
                    )
                } else {
                    (0, 0, 0, 0.0, 0.0, lo_f, hi_f)
                };
                let n = n1 + n2;
                let up = up1 + cur_up;
                let down = dn1 + cur_down;
                let present = n + up + down;
                let res = if present < least {
                    f64::NAN
                } else if up + down > 0 {
                    if n == 0 && ((up >= 2 && down == 0) || (down >= 2 && up == 0)) {
                        0.0
                    } else {
                        f64::NAN
                    }
                } else if n < 2 {
                    f64::NAN
                } else if lo == hi {
                    0.0
                } else {
                    let n1f = n1 as f64;
                    let n2f = n2 as f64;
                    let nf = n as f64;
                    let m2_1 = if n1 > 0 { q1 - (s1 * s1) / n1f } else { 0.0 };
                    let m2_2 = if n2 > 0 { q2 - (s2 * s2) / n2f } else { 0.0 };
                    let term = if n1 > 0 && n2 > 0 {
                        let delta = (c_f - prev_c_b) + (s2 / n2f - s1 / n1f);
                        (((delta * delta) * n1f) * n2f) / nf
                    } else {
                        0.0
                    };
                    let joined = (m2_1 + m2_2) + term;
                    let clamped = if joined <= 0.0 { 0.0 } else { joined };
                    (clamped / ((n - 1) as f64)).sqrt()
                };
                out.push(res);
            }
        }

        has_prev = true;
        prev_has_inf = (cur_up + cur_down) > 0;
        prev_start = b_start;
        prev_end = b_end;
        b_start = b_end;
    }

    Stream { ts: s.ts.clone(), val: out }
}

pub fn rolling(s: &Stream, width_ns: i64, mode: &str, how: &str, min_count: Option<usize>) -> Stream {
    let n_rows = s.len();
    let mut out = Vec::with_capacity(n_rows);
    if mode == "trailing" {
        if how == "sum" || how == "mean" || how == "std" {
            return rolling_own_rows(s, width_ns, how, min_count);
        }
        if how == "count" {
            let mut left = 0usize;
            let mut n_valid = 0usize;
            for i in 0..n_rows {
                let t = s.ts[i];
                if !s.val[i].is_nan() {
                    n_valid += 1;
                }
                let cutoff = t - width_ns;
                while left <= i && s.ts[left] <= cutoff {
                    if !s.val[left].is_nan() {
                        n_valid -= 1;
                    }
                    left += 1;
                }
                let res = if min_count.map_or(false, |mc| n_valid < mc) {
                    f64::NAN
                } else {
                    n_valid as f64
                };
                out.push(res);
            }
            return Stream { ts: s.ts.clone(), val: out };
        }
        if how == "min" || how == "max" {
            let is_min = how == "min";
            let mut left = 0usize;
            let mut n_valid = 0usize;
            let mut dq: VecDeque<usize> = VecDeque::new();
            for i in 0..n_rows {
                let t = s.ts[i];
                let v_in = s.val[i];
                if !v_in.is_nan() {
                    n_valid += 1;
                    while let Some(&back) = dq.back() {
                        let vb = s.val[back];
                        if (is_min && vb >= v_in) || (!is_min && vb <= v_in) {
                            dq.pop_back();
                        } else {
                            break;
                        }
                    }
                    dq.push_back(i);
                }
                let cutoff = t - width_ns;
                while left <= i && s.ts[left] <= cutoff {
                    if !s.val[left].is_nan() {
                        n_valid -= 1;
                    }
                    if dq.front() == Some(&left) {
                        dq.pop_front();
                    }
                    left += 1;
                }
                let res = if n_valid == 0 || min_count.map_or(false, |mc| n_valid < mc) {
                    f64::NAN
                } else {
                    s.val[*dq.front().unwrap()]
                };
                out.push(res);
            }
            return Stream { ts: s.ts.clone(), val: out };
        }
        let mut left = 0usize;
        for i in 0..n_rows {
            let cutoff = s.ts[i] - width_ns;
            while left <= i && s.ts[left] <= cutoff {
                left += 1;
            }
            out.push(slice_agg(&s.val[left..=i], how, min_count));
        }
        return Stream { ts: s.ts.clone(), val: out };
    }
    // As pandas: the window of a row at t is (t - w/2, t + w/2], open on the
    // left, the odd nanosecond of an odd width on the left (as in paired).
    let left_half = (width_ns / 2) + (width_ns & 1);
    let right_half = width_ns / 2;
    let mut left = 0usize;
    let mut right = 0usize;
    for i in 0..n_rows {
        let t = s.ts[i];
        let lo_t = t - left_half;
        let hi_t = t + right_half;
        while left < n_rows && s.ts[left] <= lo_t {
            left += 1;
        }
        while right < n_rows && s.ts[right] <= hi_t {
            right += 1;
        }
        out.push(slice_agg(&s.val[left..right], how, min_count));
    }
    Stream { ts: s.ts.clone(), val: out }
}

fn align_outer(a: &Stream, b: &Stream) -> (Vec<i64>, Vec<f64>, Vec<f64>) {
    let cap = a.len().max(b.len());
    let mut ts = Vec::with_capacity(cap);
    let mut xs = Vec::with_capacity(cap);
    let mut ys = Vec::with_capacity(cap);
    let (mut i, mut j) = (0usize, 0usize);
    while i < a.len() && j < b.len() {
        if a.ts[i] == b.ts[j] {
            ts.push(a.ts[i]);
            xs.push(a.val[i]);
            ys.push(b.val[j]);
            i += 1;
            j += 1;
        } else if a.ts[i] < b.ts[j] {
            ts.push(a.ts[i]);
            xs.push(a.val[i]);
            ys.push(f64::NAN);
            i += 1;
        } else {
            ts.push(b.ts[j]);
            xs.push(f64::NAN);
            ys.push(b.val[j]);
            j += 1;
        }
    }
    while i < a.len() {
        ts.push(a.ts[i]);
        xs.push(a.val[i]);
        ys.push(f64::NAN);
        i += 1;
    }
    while j < b.len() {
        ts.push(b.ts[j]);
        xs.push(f64::NAN);
        ys.push(b.val[j]);
        j += 1;
    }
    (ts, xs, ys)
}

#[inline]
fn paired_finalize(
    n: usize,
    cxy_in: f64,
    cxx_in: f64,
    cyy_in: f64,
    flat_x: bool,
    flat_y: bool,
    how: &str,
) -> f64 {
    let cxx = if flat_x { 0.0 } else { cxx_in };
    let cyy = if flat_y { 0.0 } else { cyy_in };
    let cxy = if flat_x || flat_y { 0.0 } else { cxy_in };
    match how {
        "cov" => cxy / ((n - 1) as f64),
        "beta" => {
            if cyy > 0.0 {
                cxy / cyy
            } else {
                f64::NAN
            }
        }
        "corr" => {
            if cxx > 0.0 && cyy > 0.0 {
                let r = cxy / (cxx * cyy).sqrt();
                if n == 2 {
                    if r > 0.0 {
                        1.0
                    } else if r < 0.0 {
                        -1.0
                    } else if r == 0.0 {
                        0.0
                    } else {
                        f64::NAN
                    }
                } else if r < -1.0 {
                    -1.0
                } else if r > 1.0 {
                    1.0
                } else {
                    r
                }
            } else {
                f64::NAN
            }
        }
        _ => f64::NAN,
    }
}

fn paired_trailing(
    ts: Vec<i64>,
    xs: &[f64],
    ys: &[f64],
    width_ns: i64,
    how: &str,
    min_count: Option<usize>,
) -> Stream {
    let n_rows = ts.len();
    if n_rows == 0 {
        return Stream::empty();
    }
    let least = min_count.unwrap_or(2).max(2);
    let need_xx = how == "corr";
    let need_yy = how == "beta" || how == "corr";
    let mut out = Vec::with_capacity(n_rows);

    let mut prev_n_b: Vec<usize> = Vec::new();
    let mut prev_inf_b: Vec<usize> = Vec::new();
    let mut prev_sx_b: Vec<f64> = Vec::new();
    let mut prev_sy_b: Vec<f64> = Vec::new();
    let mut prev_qxy_b: Vec<f64> = Vec::new();
    let mut prev_qxx_b: Vec<f64> = Vec::new();
    let mut prev_qyy_b: Vec<f64> = Vec::new();
    let mut prev_minx_b: Vec<f64> = Vec::new();
    let mut prev_maxx_b: Vec<f64> = Vec::new();
    let mut prev_miny_b: Vec<f64> = Vec::new();
    let mut prev_maxy_b: Vec<f64> = Vec::new();
    let mut prev_cx_b = 0.0f64;
    let mut prev_cy_b = 0.0f64;

    let mut has_prev = false;
    let mut prev_has_inf = false;
    let mut prev_start = 0usize;
    let mut prev_end = 0usize;
    let mut left = 0usize;

    let mut b_start = 0usize;
    while b_start < n_rows {
        let cur_blk = block_of(ts[b_start], width_ns);
        let mut b_end = b_start + 1;
        while b_end < n_rows && block_of(ts[b_end], width_ns) == cur_blk {
            b_end += 1;
        }

        let need_prev = has_prev && (ts[b_start] - width_ns < ts[prev_end - 1]);
        if need_prev {
            let m = prev_end - prev_start;
            prev_n_b.resize(m, 0);
            prev_sx_b.resize(m, 0.0);
            prev_sy_b.resize(m, 0.0);
            prev_qxy_b.resize(m, 0.0);
            if need_xx { prev_qxx_b.resize(m, 0.0); }
            if need_yy { prev_qyy_b.resize(m, 0.0); }
            prev_minx_b.resize(m, f64::INFINITY);
            prev_maxx_b.resize(m, f64::NEG_INFINITY);
            prev_miny_b.resize(m, f64::INFINITY);
            prev_maxy_b.resize(m, f64::NEG_INFINITY);
            if prev_has_inf { prev_inf_b.resize(m, 0); }

            let mut has_cb = false;
            let (mut cx_b, mut cy_b) = (0.0f64, 0.0f64);
            let (mut nb, mut infb) = (0usize, 0usize);
            let (mut sxb, mut csxb) = (0.0f64, 0.0f64);
            let (mut syb, mut csyb) = (0.0f64, 0.0f64);
            let (mut qxyb, mut cqxyb) = (0.0f64, 0.0f64);
            let (mut qxxb, mut cqxxb) = (0.0f64, 0.0f64);
            let (mut qyyb, mut cqyyb) = (0.0f64, 0.0f64);
            let (mut lox, mut hix) = (f64::INFINITY, f64::NEG_INFINITY);
            let (mut loy, mut hiy) = (f64::INFINITY, f64::NEG_INFINITY);

            for k in (0..m).rev() {
                let x = xs[prev_start + k];
                let y = ys[prev_start + k];
                let (ub, vb, uvb, uub, vvb) = if x.is_finite() && y.is_finite() {
                    if !has_cb {
                        cx_b = x;
                        cy_b = y;
                        has_cb = true;
                    }
                    nb += 1;
                    if x < lox { lox = x; }
                    if x > hix { hix = x; }
                    if y < loy { loy = y; }
                    if y > hiy { hiy = y; }
                    let dx = x - cx_b;
                    let dy = y - cy_b;
                    (dx, dy, dx * dy, dx * dx, dy * dy)
                } else {
                    if !x.is_nan() && !y.is_nan() {
                        infb += 1;
                    }
                    (0.0, 0.0, 0.0, 0.0, 0.0)
                };
                prev_sx_b[k] = kahan_step(&mut sxb, &mut csxb, ub);
                prev_sy_b[k] = kahan_step(&mut syb, &mut csyb, vb);
                prev_qxy_b[k] = kahan_step(&mut qxyb, &mut cqxyb, uvb);
                if need_xx { prev_qxx_b[k] = kahan_step(&mut qxxb, &mut cqxxb, uub); }
                if need_yy { prev_qyy_b[k] = kahan_step(&mut qyyb, &mut cqyyb, vvb); }
                prev_n_b[k] = nb;
                prev_minx_b[k] = lox;
                prev_maxx_b[k] = hix;
                prev_miny_b[k] = loy;
                prev_maxy_b[k] = hiy;
                if prev_has_inf { prev_inf_b[k] = infb; }
            }
            prev_cx_b = cx_b;
            prev_cy_b = cy_b;
        }

        let mut cur_inf = 0usize;
        let mut has_cf = false;
        let (mut cx_f, mut cy_f) = (0.0f64, 0.0f64);
        let mut n2 = 0usize;
        let (mut sx2_acc, mut csx2) = (0.0f64, 0.0f64);
        let (mut sy2_acc, mut csy2) = (0.0f64, 0.0f64);
        let (mut qxy2_acc, mut cqxy2) = (0.0f64, 0.0f64);
        let (mut qxx2_acc, mut cqxx2) = (0.0f64, 0.0f64);
        let (mut qyy2_acc, mut cqyy2) = (0.0f64, 0.0f64);
        let (mut lox_f, mut hix_f) = (f64::INFINITY, f64::NEG_INFINITY);
        let (mut loy_f, mut hiy_f) = (f64::INFINITY, f64::NEG_INFINITY);

        for i in b_start..b_end {
            let cutoff = ts[i] - width_ns;
            while left <= i && ts[left] <= cutoff {
                left += 1;
            }
            let x = xs[i];
            let y = ys[i];
            let (uf, vf, uvf, uuf, vvf) = if x.is_finite() && y.is_finite() {
                if !has_cf {
                    cx_f = x;
                    cy_f = y;
                    has_cf = true;
                }
                n2 += 1;
                if x < lox_f { lox_f = x; }
                if x > hix_f { hix_f = x; }
                if y < loy_f { loy_f = y; }
                if y > hiy_f { hiy_f = y; }
                let dx = x - cx_f;
                let dy = y - cy_f;
                (dx, dy, dx * dy, dx * dx, dy * dy)
            } else {
                if !x.is_nan() && !y.is_nan() {
                    cur_inf += 1;
                }
                (0.0, 0.0, 0.0, 0.0, 0.0)
            };
            let sx2 = kahan_step(&mut sx2_acc, &mut csx2, uf);
            let sy2 = kahan_step(&mut sy2_acc, &mut csy2, vf);
            let qxy2 = kahan_step(&mut qxy2_acc, &mut cqxy2, uvf);
            let qxx2 = if need_xx { kahan_step(&mut qxx2_acc, &mut cqxx2, uuf) } else { 0.0 };
            let qyy2 = if need_yy { kahan_step(&mut qyy2_acc, &mut cqyy2, vvf) } else { 0.0 };

            let (n1, inf1, sx1, sy1, qxy1, qxx1, qyy1, lox, hix, loy, hiy) = if left < b_start {
                let k = left - prev_start;
                let inf_p = if prev_has_inf { prev_inf_b[k] } else { 0 };
                let lox_p = prev_minx_b[k];
                let hix_p = prev_maxx_b[k];
                let loy_p = prev_miny_b[k];
                let hiy_p = prev_maxy_b[k];
                (
                    prev_n_b[k],
                    inf_p,
                    prev_sx_b[k],
                    prev_sy_b[k],
                    prev_qxy_b[k],
                    if need_xx { prev_qxx_b[k] } else { 0.0 },
                    if need_yy { prev_qyy_b[k] } else { 0.0 },
                    if lox_p < lox_f { lox_p } else { lox_f },
                    if hix_p > hix_f { hix_p } else { hix_f },
                    if loy_p < loy_f { loy_p } else { loy_f },
                    if hiy_p > hiy_f { hiy_p } else { hiy_f },
                )
            } else {
                (0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, lox_f, hix_f, loy_f, hiy_f)
            };

            let n = n1 + n2;
            let inf_cnt = inf1 + cur_inf;
            if inf_cnt > 0 || n < least {
                out.push(f64::NAN);
                continue;
            }
            let n1f = n1 as f64;
            let n2f = n2 as f64;
            let nf = n as f64;
            let both = n1 > 0 && n2 > 0;
            let (du, dv) = if both {
                (
                    (cx_f - prev_cx_b) + (sx2 / n2f - sx1 / n1f),
                    (cy_f - prev_cy_b) + (sy2 / n2f - sy1 / n1f),
                )
            } else {
                (0.0, 0.0)
            };
            let mxy_1 = if n1 > 0 { qxy1 - (sx1 * sy1) / n1f } else { 0.0 };
            let mxy_2 = if n2 > 0 { qxy2 - (sx2 * sy2) / n2f } else { 0.0 };
            let term_xy = if both { (((du * dv) * n1f) * n2f) / nf } else { 0.0 };
            let cxy = (mxy_1 + mxy_2) + term_xy;

            let cxx = if need_xx {
                let mxx_1 = if n1 > 0 { qxx1 - (sx1 * sx1) / n1f } else { 0.0 };
                let mxx_2 = if n2 > 0 { qxx2 - (sx2 * sx2) / n2f } else { 0.0 };
                let term_xx = if both { (((du * du) * n1f) * n2f) / nf } else { 0.0 };
                (mxx_1 + mxx_2) + term_xx
            } else {
                0.0
            };

            let cyy = if need_yy {
                let myy_1 = if n1 > 0 { qyy1 - (sy1 * sy1) / n1f } else { 0.0 };
                let myy_2 = if n2 > 0 { qyy2 - (sy2 * sy2) / n2f } else { 0.0 };
                let term_yy = if both { (((dv * dv) * n1f) * n2f) / nf } else { 0.0 };
                (myy_1 + myy_2) + term_yy
            } else {
                0.0
            };

            let flat_x = lox == hix;
            let flat_y = loy == hiy;
            out.push(paired_finalize(n, cxy, cxx, cyy, flat_x, flat_y, how));
        }

        has_prev = true;
        prev_has_inf = cur_inf > 0;
        prev_start = b_start;
        prev_end = b_end;
        b_start = b_end;
    }

    Stream { ts, val: out }
}

fn paired_centred(
    ts: Vec<i64>,
    xs: &[f64],
    ys: &[f64],
    width_ns: i64,
    how: &str,
    min_count: Option<usize>,
) -> Stream {
    let n_rows = ts.len();
    if n_rows == 0 {
        return Stream::empty();
    }
    let least = min_count.unwrap_or(2).max(2);
    let left_half = (width_ns / 2) + (width_ns & 1);
    let right_half = width_ns / 2;
    let mut out = Vec::with_capacity(n_rows);
    let mut left = 0usize;
    let mut right = 0usize;
    for i in 0..n_rows {
        let t = ts[i];
        let lo_excl = t - left_half;
        let hi_incl = t + right_half;
        while left < n_rows && ts[left] <= lo_excl {
            left += 1;
        }
        while right < n_rows && ts[right] <= hi_incl {
            right += 1;
        }
        let mut n = 0usize;
        let mut has_inf = false;
        let mut x0 = 0.0f64;
        let mut y0 = 0.0f64;
        let mut sx = 0.0f64;
        let mut sy = 0.0f64;
        let mut lox = f64::INFINITY;
        let mut hix = f64::NEG_INFINITY;
        let mut loy = f64::INFINITY;
        let mut hiy = f64::NEG_INFINITY;
        for k in left..right {
            let x = xs[k];
            let y = ys[k];
            if x.is_finite() && y.is_finite() {
                if n == 0 {
                    x0 = x;
                    y0 = y;
                }
                n += 1;
                sx += x - x0;
                sy += y - y0;
                if x < lox { lox = x; }
                if x > hix { hix = x; }
                if y < loy { loy = y; }
                if y > hiy { hiy = y; }
            } else if !x.is_nan() && !y.is_nan() {
                has_inf = true;
                break;
            }
        }
        if has_inf || n < least {
            out.push(f64::NAN);
            continue;
        }
        let nf = n as f64;
        let dmx = sx / nf;
        let dmy = sy / nf;
        let mut cxy = 0.0f64;
        let mut cxx = 0.0f64;
        let mut cyy = 0.0f64;
        for k in left..right {
            let x = xs[k];
            let y = ys[k];
            if x.is_finite() && y.is_finite() {
                let dx = (x - x0) - dmx;
                let dy = (y - y0) - dmy;
                cxy += dx * dy;
                cxx += dx * dx;
                cyy += dy * dy;
            }
        }
        let flat_x = lox == hix;
        let flat_y = loy == hiy;
        out.push(paired_finalize(n, cxy, cxx, cyy, flat_x, flat_y, how));
    }
    Stream { ts, val: out }
}

pub fn paired(
    a: &Stream,
    b: &Stream,
    width_ns: i64,
    mode: &str,
    how: &str,
    min_count: Option<usize>,
) -> Stream {
    let (ts, xs, ys) = align_outer(a, b);
    if ts.is_empty() {
        return Stream::empty();
    }
    if mode == "trailing" {
        paired_trailing(ts, &xs, &ys, width_ns, how, min_count)
    } else {
        paired_centred(ts, &xs, &ys, width_ns, how, min_count)
    }
}

pub fn zscore(s: &Stream, mode: &str) -> Stream {
    let mut out = vec![f64::NAN; s.len()];
    if mode == "expanding" {
        let (mut n, mut mean, mut m2) = (0usize, 0.0f64, 0.0f64);
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        for (i, &v) in s.val.iter().enumerate() {
            if v.is_nan() { continue; }
            n += 1;
            let before = mean;
            mean = before + (v - before) / (n as f64);
            m2 += (v - mean) * (v - before);
            if v < lo { lo = v; }
            if v > hi { hi = v; }
            if n >= 2 && lo != hi {
                let sd = (m2 / ((n - 1) as f64)).max(0.0).sqrt();
                if sd > 0.0 { out[i] = (v - mean) / sd; }
            }
        }
    } else {
        let valid: Vec<f64> = s.val.iter().cloned().filter(|v| !v.is_nan()).collect();
        if valid.len() >= 2 {
            let lo = valid.iter().cloned().fold(f64::INFINITY, f64::min);
            let hi = valid.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
            if lo != hi {
                let mean = valid.iter().sum::<f64>() / (valid.len() as f64);
                let ss: f64 = valid.iter().map(|&v| (v - mean) * (v - mean)).sum();
                let sd = (ss / ((valid.len() - 1) as f64)).sqrt();
                for (i, &v) in s.val.iter().enumerate() {
                    if !v.is_nan() { out[i] = (v - mean) / sd; }
                }
            }
        }
    }
    Stream { ts: s.ts.clone(), val: out }
}

pub fn minmax(s: &Stream, mode: &str) -> Stream {
    let mut out = vec![f64::NAN; s.len()];
    if mode == "expanding" {
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        for (i, &v) in s.val.iter().enumerate() {
            if v.is_nan() { continue; }
            if v < lo { lo = v; }
            if v > hi { hi = v; }
            if lo != hi { out[i] = (v - lo) / (hi - lo); }
        }
    } else {
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        for &v in &s.val {
            if !v.is_nan() {
                if v < lo { lo = v; }
                if v > hi { hi = v; }
            }
        }
        if lo < hi {
            for (i, &v) in s.val.iter().enumerate() {
                if !v.is_nan() { out[i] = (v - lo) / (hi - lo); }
            }
        }
    }
    Stream { ts: s.ts.clone(), val: out }
}

pub fn ewm(s: &Stream, halflife_ns: i64, how: &str) -> Stream {
    let ln2_over_h = std::f64::consts::LN_2 / (halflife_ns as f64);
    let mut out = vec![f64::NAN; s.len()];
    let (mut count, mut w, mut w2, mut mean, mut m2) = (0usize, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
    let (mut lo, mut hi, mut last_t) = (0.0f64, 0.0f64, 0i64);
    for i in 0..s.len() {
        let t = s.ts[i];
        let v = s.val[i];
        if count > 0 && t > last_t {
            let d = (-ln2_over_h * ((t - last_t) as f64)).exp();
            w *= d;
            w2 *= d * d;
            m2 *= d;
            last_t = t;
        }
        if !v.is_nan() {
            if count == 0 {
                count = 1; w = 1.0; w2 = 1.0; mean = v; m2 = 0.0; lo = v; hi = v; last_t = t;
            } else {
                count += 1;
                let w_prev = w;
                w = w_prev + 1.0;
                w2 += 1.0;
                let delta = v - mean;
                mean += delta / w;
                m2 += (w_prev / w) * delta * delta;
                if v < lo { lo = v; }
                if v > hi { hi = v; }
            }
        }
        if count > 0 {
            if how == "mean" {
                out[i] = if lo == hi { lo } else { mean };
            } else if count >= 2 {
                if lo == hi {
                    out[i] = 0.0;
                } else {
                    let denom = w - (w2 / w);
                    if denom > 0.0 { out[i] = (m2 / denom).max(0.0).sqrt(); }
                }
            }
        }
    }
    Stream { ts: s.ts.clone(), val: out }
}

pub fn each<F: Fn(&Stream) -> Stream>(p: &Panel, f: F) -> Panel {
    p.iter().map(|(k, s)| (k.clone(), f(s))).collect()
}

pub fn end_of_sample(streams: &[&Stream], panels: &[&Panel]) -> Option<i64> {
    let mut latest: Option<i64> = None;
    for s in streams {
        if let Some(&t) = s.ts.last() {
            latest = Some(match latest { Some(cur) => cur.max(t), None => t });
        }
    }
    for p in panels {
        for s in p.values() {
            if let Some(&t) = s.ts.last() {
                latest = Some(match latest { Some(cur) => cur.max(t), None => t });
            }
        }
    }
    latest
}

// The reach of a series: how far its rows can go, worked out from the end
// of the sample. Every bar runs to the reach of what it bars (docs/53).
pub fn reach_moved(m: Option<i64>, by: i64) -> Option<i64> {
    m.map(|e| e.wrapping_add(by))
}

pub fn reach_barred(m: Option<i64>, width_ns: i64, at_start: bool) -> Option<i64> {
    m.map(|e| ceil_div_mul(e, width_ns) - if at_start { width_ns } else { 0 })
}

pub fn reach_latest(ms: &[Option<i64>]) -> Option<i64> {
    ms.iter().flatten().copied().max()
}

pub fn bar_until(s: &Stream, width_ns: i64, how: &str, stamp: &str, until: Option<i64>) -> Stream {
    let mut b = bar(s, width_ns, how, stamp);
    if b.is_empty() {
        return b;
    }
    if let Some(u) = until {
        let offset = if stamp == "at_start" { -width_ns } else { 0 };
        let last_end = ceil_div_mul(u, width_ns) + offset;
        let empty_val = if how == "count" { 0.0 } else { f64::NAN };
        let mut next_ts = *b.ts.last().unwrap() + width_ns;
        while next_ts <= last_end {
            b.ts.push(next_ts);
            b.val.push(empty_val);
            next_ts += width_ns;
        }
    }
    b
}

pub fn bar_panel(p: &Panel, width_ns: i64, how: &str, stamp: &str, until: Option<i64>) -> Panel {
    p.iter()
        .map(|(k, s)| (k.clone(), bar_until(s, width_ns, how, stamp, until)))
        .collect()
}

fn since(stream: &Stream, other: &Stream) -> Stream {
    if other.is_empty() {
        return Stream::empty();
    }
    let first_t = other.ts[0];
    let pos = stream.ts.partition_point(|&t| t < first_t);
    Stream {
        ts: stream.ts[pos..].to_vec(),
        val: stream.val[pos..].to_vec(),
    }
}

pub fn pair_pp<F: Fn(&Stream, &Stream) -> Stream>(a: &Panel, b: &Panel, f: F) -> Panel {
    let mut keys: BTreeSet<&String> = BTreeSet::new();
    for k in a.keys() { keys.insert(k); }
    for k in b.keys() { keys.insert(k); }
    let empty = Stream::empty();
    keys.into_iter()
        .map(|k| {
            let sa = a.get(k).unwrap_or(&empty);
            let sb = b.get(k).unwrap_or(&empty);
            (k.clone(), f(sa, sb))
        })
        .collect()
}

pub fn pair_ps<F: Fn(&Stream, &Stream) -> Stream>(a: &Panel, b: &Stream, f: F) -> Panel {
    a.iter()
        .map(|(k, sa)| (k.clone(), f(sa, &since(b, sa))))
        .collect()
}

pub fn pair_sp<F: Fn(&Stream, &Stream) -> Stream>(a: &Stream, b: &Panel, f: F) -> Panel {
    b.iter()
        .map(|(k, sb)| (k.clone(), f(&since(a, sb), sb)))
        .collect()
}

pub fn beside<F: Fn(&Stream, &Stream) -> Stream>(a: &Panel, b: &Stream, f: F) -> Panel {
    a.iter().map(|(k, sa)| (k.clone(), f(sa, b))).collect()
}

pub fn present(p: &Panel) -> Universe {
    p.iter()
        .map(|(k, s)| {
            let mem = s.ts.iter().zip(s.val.iter()).filter_map(|(&t, &v)| if v.is_nan() { None } else { Some(t) }).collect();
            (k.clone(), mem)
        })
        .collect()
}

fn union_ts(p: &Panel) -> Vec<i64> {
    let total: usize = p.values().map(|s| s.ts.len()).sum();
    let mut all = Vec::with_capacity(total);
    for s in p.values() {
        all.extend_from_slice(&s.ts);
    }
    all.sort();
    all.dedup();
    all
}

pub fn ever(p: &Panel) -> Universe {
    let bars = union_ts(p);
    p.iter()
        .map(|(k, s)| {
            let has = s.val.iter().any(|v| !v.is_nan());
            (k.clone(), if has { bars.clone() } else { Vec::new() })
        })
        .collect()
}

pub fn top(p: &Panel, n: usize) -> Universe {
    let all_ts = union_ts(p);
    let syms: Vec<&String> = p.keys().collect();
    let streams: Vec<&Stream> = p.values().collect();
    let ncols = syms.len();
    if n == 0 || all_ts.is_empty() {
        return syms.into_iter().map(|k| (k.clone(), Vec::new())).collect();
    }
    let mut out_ts: Vec<Vec<i64>> = (0..ncols).map(|_| Vec::new()).collect();
    let mut s_pos: Vec<usize> = vec![0; ncols];
    let mut row: Vec<(usize, f64)> = Vec::with_capacity(ncols);
    for &t in &all_ts {
        row.clear();
        for k in 0..ncols {
            let s = streams[k];
            let mut pos = s_pos[k];
            while pos < s.ts.len() && s.ts[pos] < t {
                pos += 1;
            }
            s_pos[k] = pos;
            if pos < s.ts.len() && s.ts[pos] == t {
                let v = s.val[pos];
                if !v.is_nan() {
                    row.push((k, v));
                }
            }
        }
        if row.len() > n {
            row.select_nth_unstable_by(n, |a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
            row.truncate(n);
        }
        for &(k, _) in &row {
            out_ts[k].push(t);
        }
    }
    syms.into_iter()
        .zip(out_ts.into_iter())
        .map(|(k, ts)| (k.clone(), ts))
        .collect()
}

pub fn move_universe(u: &Universe, by_ns: i64) -> Universe {
    u.iter().map(|(k, ts)| (k.clone(), ts.iter().map(|&t| t + by_ns).collect())).collect()
}

pub fn across_stream(p: &Panel, u: &Universe, how: &str) -> Stream {
    let ts = union_ts(p);
    let ncols = p.len();
    let streams: Vec<&Stream> = p.values().collect();
    let empty_u: &[i64] = &[];
    let u_slices: Vec<&[i64]> = p
        .keys()
        .map(|k| u.get(k).map(|v| v.as_slice()).unwrap_or(empty_u))
        .collect();
    let mut s_pos: Vec<usize> = vec![0; ncols];
    let mut u_pos: Vec<usize> = vec![0; ncols];
    let mut out = Vec::with_capacity(ts.len());
    for &t in &ts {
        let mut n = 0usize;
        let mut sum = 0.0f64;
        let mut lo = f64::INFINITY;
        let mut hi = f64::NEG_INFINITY;
        for k in 0..ncols {
            let us = u_slices[k];
            let mut up = u_pos[k];
            while up < us.len() && us[up] < t {
                up += 1;
            }
            u_pos[k] = up;
            let in_u = up < us.len() && us[up] == t;
            let s = streams[k];
            let mut sp = s_pos[k];
            while sp < s.ts.len() && s.ts[sp] < t {
                sp += 1;
            }
            s_pos[k] = sp;
            if in_u && sp < s.ts.len() && s.ts[sp] == t {
                let v = s.val[sp];
                if !v.is_nan() {
                    n += 1;
                    sum += v;
                    if v < lo { lo = v; }
                    if v > hi { hi = v; }
                }
            }
        }
        out.push(match how {
            "count" => n as f64,
            "sum" => if n == 0 { f64::NAN } else { sum },
            "mean" => if n == 0 { f64::NAN } else if lo == hi { lo } else { sum / (n as f64) },
            _ => f64::NAN,
        });
    }
    Stream { ts, val: out }
}

pub fn across_panel(p: &Panel, u: &Universe, how: &str) -> Panel {
    let all_ts = union_ts(p);
    let syms: Vec<&String> = p.keys().collect();
    let streams: Vec<&Stream> = p.values().collect();
    let ncols = syms.len();
    let empty_u: &[i64] = &[];
    let u_slices: Vec<&[i64]> = syms
        .iter()
        .map(|k| u.get(*k).map(|v| v.as_slice()).unwrap_or(empty_u))
        .collect();
    let mut out_vals: Vec<Vec<f64>> = streams.iter().map(|s| vec![f64::NAN; s.len()]).collect();
    let mut s_pos: Vec<usize> = vec![0; ncols];
    let mut u_pos: Vec<usize> = vec![0; ncols];
    let mut group: Vec<(usize, usize, f64)> = Vec::with_capacity(ncols);
    for &t in &all_ts {
        group.clear();
        for k in 0..ncols {
            let us = u_slices[k];
            let mut up = u_pos[k];
            while up < us.len() && us[up] < t {
                up += 1;
            }
            u_pos[k] = up;
            let in_u = up < us.len() && us[up] == t;
            let s = streams[k];
            let mut sp = s_pos[k];
            while sp < s.ts.len() && s.ts[sp] < t {
                sp += 1;
            }
            s_pos[k] = sp;
            if in_u && sp < s.ts.len() && s.ts[sp] == t {
                let v = s.val[sp];
                if !v.is_nan() {
                    group.push((k, sp, v));
                }
            }
        }
        let n = group.len();
        if n == 0 { continue; }
        if how == "rank" {
            if n == 1 {
                let (k, idx, _) = group[0];
                out_vals[k][idx] = 0.5;
            } else {
                group.sort_unstable_by(|a, b| a.2.total_cmp(&b.2));
                let mut i = 0usize;
                while i < n {
                    let mut j = i;
                    while j + 1 < n && group[j + 1].2 == group[i].2 { j += 1; }
                    let r = 0.5 * ((i + j) as f64) / ((n - 1) as f64);
                    for m in i..=j {
                        let (k, idx, _) = group[m];
                        out_vals[k][idx] = r;
                    }
                    i = j + 1;
                }
            }
        } else {
            let mut sum = 0.0f64;
            let mut lo = f64::INFINITY;
            let mut hi = f64::NEG_INFINITY;
            for &(_, _, v) in &group {
                sum += v;
                if v < lo { lo = v; }
                if v > hi { hi = v; }
            }
            let mean = if lo == hi { lo } else { sum / (n as f64) };
            if how == "demean" {
                for &(k, idx, v) in &group {
                    out_vals[k][idx] = v - mean;
                }
            } else if how == "zscore" && n >= 2 {
                let sd = if lo == hi {
                    0.0
                } else {
                    let mut ss = 0.0f64;
                    for &(_, _, v) in &group {
                        let d = v - mean;
                        ss += d * d;
                    }
                    (ss / ((n - 1) as f64)).max(0.0).sqrt()
                };
                for &(k, idx, v) in &group {
                    out_vals[k][idx] = (v - mean) / sd;
                }
            }
        }
    }
    syms.into_iter()
        .zip(streams.into_iter())
        .zip(out_vals.into_iter())
        .map(|((k, s), val)| (k.clone(), Stream { ts: s.ts.clone(), val }))
        .collect()
}

#[derive(Clone, Debug)]
pub struct Bitemporal {
    pub event_ts: Vec<i64>,
    pub known_ts: Vec<i64>,
    pub val: Vec<f64>,
}

pub fn as_of(clock: &Stream, bt: &Bitemporal) -> Stream {
    let m = bt.known_ts.len();
    let mut order: Vec<usize> = (0..m).collect();
    order.sort_by_key(|&i| bt.known_ts[i]);
    let mut known_by_event: BTreeMap<i64, (i64, f64)> = BTreeMap::new();
    let mut out = vec![f64::NAN; clock.len()];
    let mut j = 0usize;
    for (i, &t) in clock.ts.iter().enumerate() {
        while j < m && bt.known_ts[order[j]] <= t {
            let idx = order[j];
            let et = bt.event_ts[idx];
            let kt = bt.known_ts[idx];
            let v = bt.val[idx];
            let replace = match known_by_event.get(&et) {
                None => true,
                Some(&(prev_k, _)) => kt >= prev_k,
            };
            if replace {
                known_by_event.insert(et, (kt, v));
            }
            j += 1;
        }
        if let Some((_, &(_, v))) = known_by_event.range(..=t).next_back() {
            out[i] = v;
        }
    }
    Stream { ts: clock.ts.clone(), val: out }
}

/// The last event time of a Bitemporal: where the rows of its
/// `latest_revision` stop.
pub fn last_event(bt: &Bitemporal) -> Option<i64> {
    bt.event_ts.iter().copied().max()
}

pub fn latest_revision(bt: &Bitemporal) -> Stream {
    let mut by_event: BTreeMap<i64, (i64, f64)> = BTreeMap::new();
    for i in 0..bt.event_ts.len() {
        let et = bt.event_ts[i];
        let kt = bt.known_ts[i];
        let v = bt.val[i];
        let replace = match by_event.get(&et) {
            None => true,
            Some(&(prev_k, _)) => kt >= prev_k,
        };
        if replace {
            by_event.insert(et, (kt, v));
        }
    }
    let ts: Vec<i64> = by_event.keys().cloned().collect();
    let val: Vec<f64> = by_event.values().map(|&(_, v)| v).collect();
    Stream { ts, val }
}

pub fn unary_math_scalar(v: f64, op: &str) -> f64 {
    if v.is_nan() {
        return f64::NAN;
    }
    match op {
        "abs" => v.abs(),
        "log" => if v > 0.0 { v.ln() } else { f64::NAN },
        "exp" => v.exp(),
        "sqrt" => if v >= 0.0 { v.sqrt() } else { f64::NAN },
        "sign" => if v > 0.0 { 1.0 } else if v < 0.0 { -1.0 } else { 0.0 },
        _ => f64::NAN,
    }
}

pub fn unary_math(s: &Stream, op: &str) -> Stream {
    Stream {
        ts: s.ts.clone(),
        val: s.val.iter().map(|&v| unary_math_scalar(v, op)).collect(),
    }
}

// clip as pandas' Series.clip does it: both bounds are compared with the
// value itself, the upper first, and a missing bound does not clip. When
// the bounds cross, a value above the upper bound gets the upper bound and
// any other value below the lower bound gets the lower bound.
pub fn clip_value(v: f64, lo: f64, hi: f64) -> f64 {
    if v.is_nan() {
        f64::NAN
    } else if !hi.is_nan() && v > hi {
        hi
    } else if !lo.is_nan() && v < lo {
        lo
    } else {
        v
    }
}

pub fn clip_scalar(s: &Stream, lo: f64, hi: f64) -> Stream {
    Stream { ts: s.ts.clone(), val: s.val.iter().map(|&v| clip_value(v, lo, hi)).collect() }
}

pub fn cmp_scalar(a: f64, b: f64, op: &str) -> f64 {
    if a.is_nan() || b.is_nan() {
        return f64::NAN;
    }
    let ok = match op {
        "gt" => a > b,
        "ge" => a >= b,
        "lt" => a < b,
        "le" => a <= b,
        "eq" => a == b,
        "ne" => a != b,
        _ => return f64::NAN,
    };
    if ok { 1.0 } else { 0.0 }
}

pub fn cmp_stream_scalar(s: &Stream, c: f64, op: &str, scalar_left: bool) -> Stream {
    Stream {
        ts: s.ts.clone(),
        val: s.val.iter().map(|&v| if scalar_left { cmp_scalar(c, v, op) } else { cmp_scalar(v, c, op) }).collect(),
    }
}

pub fn cmp_op(a: &Stream, b: &Stream, op: &str) -> Stream {
    let mut ts = Vec::with_capacity(a.len().max(b.len()));
    let mut val = Vec::with_capacity(a.len().max(b.len()));
    let (mut i, mut j) = (0usize, 0usize);
    while i < a.len() && j < b.len() {
        if a.ts[i] == b.ts[j] {
            ts.push(a.ts[i]);
            val.push(cmp_scalar(a.val[i], b.val[j], op));
            i += 1;
            j += 1;
        } else if a.ts[i] < b.ts[j] {
            ts.push(a.ts[i]);
            val.push(f64::NAN);
            i += 1;
        } else {
            ts.push(b.ts[j]);
            val.push(f64::NAN);
            j += 1;
        }
    }
    while i < a.len() { ts.push(a.ts[i]); val.push(f64::NAN); i += 1; }
    while j < b.len() { ts.push(b.ts[j]); val.push(f64::NAN); j += 1; }
    Stream { ts, val }
}

pub fn where_scalar(cond: &Stream, a: f64, b: f64) -> Stream {
    Stream {
        ts: cond.ts.clone(),
        val: cond.val.iter().map(|&c| if c.is_nan() { f64::NAN } else if c != 0.0 { a } else { b }).collect(),
    }
}

pub fn where_stream(cond: &Stream, a: &Stream, b: &Stream) -> Stream {
    let mut all_ts: BTreeSet<i64> = BTreeSet::new();
    for &t in &cond.ts { all_ts.insert(t); }
    for &t in &a.ts { all_ts.insert(t); }
    for &t in &b.ts { all_ts.insert(t); }
    let ts: Vec<i64> = all_ts.into_iter().collect();
    let mut val = Vec::with_capacity(ts.len());
    for &t in &ts {
        let vc = cond.ts.binary_search(&t).map(|i| cond.val[i]).unwrap_or(f64::NAN);
        if vc.is_nan() {
            val.push(f64::NAN);
        } else if vc != 0.0 {
            val.push(a.ts.binary_search(&t).map(|i| a.val[i]).unwrap_or(f64::NAN));
        } else {
            val.push(b.ts.binary_search(&t).map(|i| b.val[i]).unwrap_or(f64::NAN));
        }
    }
    Stream { ts, val }
}

// `where` and `clip` with any mix of numbers, streams and panels, as the
// pandas runtime does them: a number is spread over the times of the first
// stream among the three arguments, then the three are lined up on every
// time any of them has, a missing value where one has no row. A panel is
// taken symbol by symbol over the symbols of all its panels, an empty
// stream standing in for a symbol a panel does not have. A stream beside a
// panel is cut to start at the symbol's first row in any of the panels, as in
// `pair_ps`: rows from before it would exist only because the symbol turns up
// later.
#[derive(Clone, Copy)]
pub enum Arg<'a> {
    Num(f64),
    Ser(&'a Stream),
}

#[derive(Clone, Copy)]
pub enum PArg<'a> {
    Num(f64),
    Ser(&'a Stream),
    Pan(&'a Panel),
}

fn ternary_any(args: [Arg; 3], f: impl Fn(f64, f64, f64) -> f64) -> Stream {
    let reference = args
        .iter()
        .find_map(|a| if let Arg::Ser(s) = a { Some(*s) } else { None })
        .expect("where/clip needs at least one stream");
    let mut all_ts: BTreeSet<i64> = BTreeSet::new();
    for a in &args {
        if let Arg::Ser(s) = a {
            all_ts.extend(s.ts.iter().copied());
        }
    }
    let ts: Vec<i64> = all_ts.into_iter().collect();
    let at = |a: &Arg, t: i64| -> f64 {
        match a {
            Arg::Num(v) => {
                if reference.ts.binary_search(&t).is_ok() { *v } else { f64::NAN }
            }
            Arg::Ser(s) => s.ts.binary_search(&t).map(|i| s.val[i]).unwrap_or(f64::NAN),
        }
    };
    let val = ts.iter().map(|&t| f(at(&args[0], t), at(&args[1], t), at(&args[2], t))).collect();
    Stream { ts, val }
}

pub fn where_any(args: [Arg; 3]) -> Stream {
    ternary_any(args, |c, a, b| if c.is_nan() { f64::NAN } else if c != 0.0 { a } else { b })
}

pub fn clip_any(args: [Arg; 3]) -> Stream {
    ternary_any(args, clip_value)
}

pub fn ternary_panel(args: [PArg; 3], f: fn([Arg; 3]) -> Stream) -> Panel {
    let mut keys: BTreeSet<&String> = BTreeSet::new();
    for a in &args {
        if let PArg::Pan(p) = a {
            keys.extend(p.keys());
        }
    }
    let empty = Stream::empty();
    let mut out = Panel::new();
    for k in keys {
        let first = args
            .iter()
            .filter_map(|a| if let PArg::Pan(p) = a { p.get(k).filter(|s| !s.is_empty()) } else { None })
            .min_by_key(|s| s.ts[0])
            .unwrap_or(&empty);
        let cut: Vec<Stream> = args
            .iter()
            .map(|a| if let PArg::Ser(s) = a { since(s, first) } else { Stream::empty() })
            .collect();
        let mut sym = [Arg::Num(f64::NAN); 3];
        for i in 0..3 {
            sym[i] = match args[i] {
                PArg::Num(v) => Arg::Num(v),
                PArg::Ser(_) => Arg::Ser(&cut[i]),
                PArg::Pan(p) => Arg::Ser(p.get(k).unwrap_or(&empty)),
            };
        }
        out.insert(k.clone(), f(sym));
    }
    out
}


// ============================================================================
// Live watermark-driven streaming runtime for panels, universes and streams
// (`hto_rt::live`), a port of `hto_rt::live` in `hto_rt.hpp`: the same
// operators, the same watermark rules and the same floating-point steps in
// the same order, so a row comes out on the same push with the same bits.
// ============================================================================
pub mod live {
    use super::{block_of, ceil_div_mul, clip_value, cmp_scalar, kahan_step, paired_finalize, unary_math_scalar};
    use std::collections::{BTreeMap, HashMap, VecDeque};

    const NAN: f64 = f64::NAN;
    const INF: f64 = f64::INFINITY;

    pub type SymId = u32;

    #[derive(Clone, Copy, Debug, PartialEq)]
    pub struct Event {
        pub ts: i64,
        pub value: f64,
    }

    #[derive(Clone, Copy, Debug, PartialEq)]
    pub struct PanelEvent {
        pub sym: SymId,
        pub ts: i64,
        pub value: f64,
    }

    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct UniverseEvent {
        pub sym: SymId,
        pub ts: i64,
    }

    pub type Batch = Vec<Event>;
    pub type PanelBatch = Vec<PanelEvent>;
    pub type UniverseBatch = Vec<UniverseEvent>;

    #[derive(Clone, Debug, Default)]
    pub struct StreamSignal {
        pub rows: Batch,
        pub wm: Option<i64>,
    }

    impl StreamSignal {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn clear(&mut self) {
            self.rows.clear();
            self.wm = None;
        }
        pub fn is_empty(&self) -> bool {
            self.rows.is_empty() && self.wm.is_none()
        }
    }

    #[derive(Clone, Debug, Default)]
    pub struct PanelSignal {
        pub rows: PanelBatch,
        pub wm: Option<i64>,
    }

    impl PanelSignal {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn clear(&mut self) {
            self.rows.clear();
            self.wm = None;
        }
        pub fn is_empty(&self) -> bool {
            self.rows.is_empty() && self.wm.is_none()
        }
    }

    #[derive(Clone, Debug, Default)]
    pub struct UniverseSignal {
        pub rows: UniverseBatch,
        pub wm: Option<i64>,
    }

    impl UniverseSignal {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn clear(&mut self) {
            self.rows.clear();
            self.wm = None;
        }
        pub fn is_empty(&self) -> bool {
            self.rows.is_empty() && self.wm.is_none()
        }
    }

    /// Symbols interned once to dense ids.
    #[derive(Clone, Debug, Default)]
    pub struct SymTable {
        names: Vec<String>,
        to_id: HashMap<String, SymId>,
    }

    impl SymTable {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn intern(&mut self, sv: &str) -> SymId {
            if let Some(&id) = self.to_id.get(sv) {
                return id;
            }
            let id = self.names.len() as SymId;
            self.names.push(sv.to_string());
            self.to_id.insert(sv.to_string(), id);
            id
        }
        pub fn name(&self, id: SymId) -> &str {
            &self.names[id as usize]
        }
        pub fn len(&self) -> usize {
            self.names.len()
        }
        pub fn is_empty(&self) -> bool {
            self.names.is_empty()
        }
    }

    /// Rows held for lateness. In live mode with a lateness of L nanoseconds a
    /// row may come up to L earlier than the latest row seen. It waits here and
    /// goes in, in time order, once the latest row is L past it, so the
    /// operators still see rows in time order. Rows with equal times go in in
    /// the order they came. A row before the floor (the latest row less L, or
    /// the latest row let in if that is later) is refused and nothing changes.
    #[derive(Clone, Copy, Debug)]
    pub struct HeldRow {
        pub ts: i64,
        pub seq: u64,
        pub input: u32,
        pub sym: SymId,
        pub value: f64,
    }

    impl PartialEq for HeldRow {
        fn eq(&self, o: &Self) -> bool {
            self.ts == o.ts && self.seq == o.seq
        }
    }
    impl Eq for HeldRow {}
    impl PartialOrd for HeldRow {
        fn partial_cmp(&self, o: &Self) -> Option<std::cmp::Ordering> {
            Some(self.cmp(o))
        }
    }
    impl Ord for HeldRow {
        // Reversed, so the std max-heap pops the earliest row first.
        fn cmp(&self, o: &Self) -> std::cmp::Ordering {
            (o.ts, o.seq).cmp(&(self.ts, self.seq))
        }
    }

    #[derive(Clone, Debug, Default)]
    pub struct LateRows {
        heap: std::collections::BinaryHeap<HeldRow>,
        seq: u64,
        lateness: i64,
        max: Option<i64>,
    }

    impl LateRows {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn lateness(&self) -> i64 {
            self.lateness
        }
        pub fn set_lateness(&mut self, ns: i64) -> Result<(), String> {
            if ns < 0 {
                return Err(format!("lateness must not be negative, got {}", ns));
            }
            self.lateness = ns;
            Ok(())
        }
        pub fn is_empty(&self) -> bool {
            self.heap.is_empty()
        }
        /// The latest row less the lateness, or the least time if no row came yet.
        pub fn frontier(&self) -> i64 {
            match self.max {
                Some(m) => m.saturating_sub(self.lateness),
                None => i64::MIN,
            }
        }
        pub fn hold(&mut self, ts: i64, input: u32, sym: SymId, value: f64, clock: Option<i64>) -> Result<(), String> {
            let mut floor = self.frontier();
            if let Some(c) = clock {
                if c > floor {
                    floor = c;
                }
            }
            if (self.max.is_some() || clock.is_some()) && ts < floor {
                return Err(format!(
                    "live mode takes rows at most {} ns late: got {}, but rows before {} are closed",
                    self.lateness, ts, floor
                ));
            }
            self.heap.push(HeldRow { ts, seq: self.seq, input, sym, value });
            self.seq += 1;
            if self.max.map_or(true, |m| ts > m) {
                self.max = Some(ts);
            }
            Ok(())
        }
        /// The earliest held row if it is at or before `upto`.
        pub fn pop_upto(&mut self, upto: i64) -> Option<HeldRow> {
            if self.heap.peek().map_or(false, |r| r.ts <= upto) {
                self.heap.pop()
            } else {
                None
            }
        }
    }

    #[inline]
    pub fn update_wm(cur: &mut Option<i64>, w: i64) {
        match *cur {
            Some(c) if w <= c => {}
            _ => *cur = Some(w),
        }
    }

    #[inline]
    pub fn advance_wm(cur: &mut Option<i64>, w: Option<i64>) -> Option<i64> {
        let w = match w {
            Some(w) => w,
            None => return None,
        };
        match *cur {
            Some(c) if w <= c => None,
            _ => {
                *cur = Some(w);
                Some(w)
            }
        }
    }

    #[inline]
    fn note_stream_events(cur: &mut Option<i64>, rows: &[Event]) {
        for e in rows {
            update_wm(cur, e.ts);
        }
    }

    #[inline]
    fn neumaier_add(s: &mut f64, c: &mut f64, v: f64) {
        let t = *s + v;
        if s.abs() >= v.abs() {
            *c += (*s - t) + v;
        } else {
            *c += (v - t) + *s;
        }
        *s = t;
    }

    #[inline]
    fn neumaier_finish(s: f64, c: f64) -> f64 {
        let r = s + c;
        if r.is_nan() && !s.is_nan() {
            s
        } else {
            r
        }
    }

    /// `std::max(0.0, x)`: 0.0 unless `0.0 < x`, so a missing value or a
    /// negative zero gives 0.0.
    #[inline]
    fn max0(x: f64) -> f64 {
        if 0.0 < x {
            x
        } else {
            0.0
        }
    }

    #[inline]
    fn apply_binop(a: f64, b: f64, op: char) -> f64 {
        match op {
            '+' => a + b,
            '-' => a - b,
            '*' => a * b,
            '/' => a / b,
            _ => NAN,
        }
    }

    #[inline]
    fn where_value(v: f64, a: f64, b: f64) -> f64 {
        if v.is_nan() {
            NAN
        } else if v != 0.0 {
            a
        } else {
            b
        }
    }

    // ------------------------------------------------------------------
    // Input trackers
    // ------------------------------------------------------------------
    #[derive(Clone, Debug, Default)]
    pub struct InputStream {
        cur_wm: Option<i64>,
    }

    impl InputStream {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn step(&mut self, input: &Batch, wm_in: Option<i64>, out: &mut StreamSignal) {
            out.rows.clear();
            out.rows.extend_from_slice(input);
            note_stream_events(&mut self.cur_wm, &out.rows);
            out.wm = advance_wm(&mut self.cur_wm, wm_in);
        }
    }

    #[derive(Clone, Debug, Default)]
    pub struct InputPanel {
        cur_wm: Option<i64>,
    }

    impl InputPanel {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn step(&mut self, input: &PanelBatch, wm_in: Option<i64>, out: &mut PanelSignal) {
            out.rows.clear();
            out.rows.extend_from_slice(input);
            out.wm = advance_wm(&mut self.cur_wm, wm_in);
        }
    }

    #[derive(Clone, Debug, Default)]
    pub struct InputUniverse {
        cur_wm: Option<i64>,
    }

    impl InputUniverse {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn step(&mut self, input: &UniverseBatch, wm_in: Option<i64>, out: &mut UniverseSignal) {
            out.rows.clear();
            out.rows.extend_from_slice(input);
            out.wm = advance_wm(&mut self.cur_wm, wm_in);
        }
    }

    // ------------------------------------------------------------------
    // Stateless unary stream, panel and universe mappers
    // ------------------------------------------------------------------
    #[inline]
    fn map_stream_values<F: Fn(f64) -> f64>(
        input: &StreamSignal,
        out: &mut StreamSignal,
        cur_wm: &mut Option<i64>,
        f: F,
    ) {
        out.rows.clear();
        out.rows.reserve(input.rows.len());
        for e in &input.rows {
            out.rows.push(Event { ts: e.ts, value: f(e.value) });
        }
        note_stream_events(cur_wm, &out.rows);
        out.wm = advance_wm(cur_wm, input.wm);
    }

    #[inline]
    fn map_panel_values<F: Fn(f64) -> f64>(
        input: &PanelSignal,
        out: &mut PanelSignal,
        cur_wm: &mut Option<i64>,
        f: F,
    ) {
        out.rows.clear();
        out.rows.reserve(input.rows.len());
        for e in &input.rows {
            out.rows.push(PanelEvent { sym: e.sym, ts: e.ts, value: f(e.value) });
        }
        out.wm = advance_wm(cur_wm, input.wm);
    }

    pub fn map_stream_neg(input: &StreamSignal, out: &mut StreamSignal, cur_wm: &mut Option<i64>) {
        map_stream_values(input, out, cur_wm, |v| -v);
    }

    pub fn map_stream_binop_scalar(
        input: &StreamSignal,
        c: f64,
        op: char,
        scalar_left: bool,
        out: &mut StreamSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_stream_values(input, out, cur_wm, |v| {
            if scalar_left {
                apply_binop(c, v, op)
            } else {
                apply_binop(v, c, op)
            }
        });
    }

    pub fn map_stream_shift(input: &StreamSignal, by_ns: i64, out: &mut StreamSignal, cur_wm: &mut Option<i64>) {
        out.rows.clear();
        out.rows.reserve(input.rows.len());
        for e in &input.rows {
            out.rows.push(Event { ts: e.ts + by_ns, value: e.value });
        }
        note_stream_events(cur_wm, &out.rows);
        out.wm = match input.wm {
            Some(w) => advance_wm(cur_wm, Some(w + by_ns)),
            None => None,
        };
    }

    pub fn map_stream_fill_scalar(input: &StreamSignal, c: f64, out: &mut StreamSignal, cur_wm: &mut Option<i64>) {
        map_stream_values(input, out, cur_wm, |v| if v.is_nan() { c } else { v });
    }

    pub fn map_stream_unary_math(input: &StreamSignal, op: &str, out: &mut StreamSignal, cur_wm: &mut Option<i64>) {
        map_stream_values(input, out, cur_wm, |v| unary_math_scalar(v, op));
    }

    pub fn map_stream_clip_scalar(
        input: &StreamSignal,
        lo: f64,
        hi: f64,
        out: &mut StreamSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_stream_values(input, out, cur_wm, |v| clip_value(v, lo, hi));
    }

    pub fn map_stream_cmp_scalar(
        input: &StreamSignal,
        c: f64,
        op: &str,
        scalar_left: bool,
        out: &mut StreamSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_stream_values(input, out, cur_wm, |v| {
            if scalar_left {
                cmp_scalar(c, v, op)
            } else {
                cmp_scalar(v, c, op)
            }
        });
    }

    pub fn map_stream_where_scalar(
        input: &StreamSignal,
        a: f64,
        b: f64,
        out: &mut StreamSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_stream_values(input, out, cur_wm, |v| where_value(v, a, b));
    }

    pub fn map_panel_neg(input: &PanelSignal, out: &mut PanelSignal, cur_wm: &mut Option<i64>) {
        map_panel_values(input, out, cur_wm, |v| -v);
    }

    pub fn map_panel_binop_scalar(
        input: &PanelSignal,
        c: f64,
        op: char,
        scalar_left: bool,
        out: &mut PanelSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_panel_values(input, out, cur_wm, |v| {
            if scalar_left {
                apply_binop(c, v, op)
            } else {
                apply_binop(v, c, op)
            }
        });
    }

    pub fn map_panel_shift(input: &PanelSignal, by_ns: i64, out: &mut PanelSignal, cur_wm: &mut Option<i64>) {
        out.rows.clear();
        out.rows.reserve(input.rows.len());
        for e in &input.rows {
            out.rows.push(PanelEvent { sym: e.sym, ts: e.ts + by_ns, value: e.value });
        }
        out.wm = match input.wm {
            Some(w) => advance_wm(cur_wm, Some(w + by_ns)),
            None => None,
        };
    }

    pub fn map_panel_fill_scalar(input: &PanelSignal, c: f64, out: &mut PanelSignal, cur_wm: &mut Option<i64>) {
        map_panel_values(input, out, cur_wm, |v| if v.is_nan() { c } else { v });
    }

    pub fn map_panel_unary_math(input: &PanelSignal, op: &str, out: &mut PanelSignal, cur_wm: &mut Option<i64>) {
        map_panel_values(input, out, cur_wm, |v| unary_math_scalar(v, op));
    }

    pub fn map_panel_clip_scalar(
        input: &PanelSignal,
        lo: f64,
        hi: f64,
        out: &mut PanelSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_panel_values(input, out, cur_wm, |v| clip_value(v, lo, hi));
    }

    pub fn map_panel_cmp_scalar(
        input: &PanelSignal,
        c: f64,
        op: &str,
        scalar_left: bool,
        out: &mut PanelSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_panel_values(input, out, cur_wm, |v| {
            if scalar_left {
                cmp_scalar(c, v, op)
            } else {
                cmp_scalar(v, c, op)
            }
        });
    }

    pub fn map_panel_where_scalar(
        input: &PanelSignal,
        a: f64,
        b: f64,
        out: &mut PanelSignal,
        cur_wm: &mut Option<i64>,
    ) {
        map_panel_values(input, out, cur_wm, |v| where_value(v, a, b));
    }

    pub fn map_present(input: &PanelSignal, out: &mut UniverseSignal, cur_wm: &mut Option<i64>) {
        out.rows.clear();
        out.rows.reserve(input.rows.len());
        for e in &input.rows {
            if !e.value.is_nan() {
                out.rows.push(UniverseEvent { sym: e.sym, ts: e.ts });
            }
        }
        out.wm = advance_wm(cur_wm, input.wm);
    }

    pub fn map_move_universe(input: &UniverseSignal, by_ns: i64, out: &mut UniverseSignal, cur_wm: &mut Option<i64>) {
        out.rows.clear();
        out.rows.reserve(input.rows.len());
        for e in &input.rows {
            out.rows.push(UniverseEvent { sym: e.sym, ts: e.ts + by_ns });
        }
        out.wm = match input.wm {
            Some(w) => advance_wm(cur_wm, Some(w + by_ns)),
            None => None,
        };
    }

    // ------------------------------------------------------------------
    // Bar accumulator, LiveBar (stream) and PanelBar (panel)
    // ------------------------------------------------------------------
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    enum BarAgg {
        Count,
        Sum,
        Mean,
        Std,
        Min,
        Max,
        First,
        Last,
        Other,
    }

    fn parse_bar_agg(how: &str) -> BarAgg {
        match how {
            "count" => BarAgg::Count,
            "sum" => BarAgg::Sum,
            "mean" => BarAgg::Mean,
            "std" => BarAgg::Std,
            "min" => BarAgg::Min,
            "max" => BarAgg::Max,
            "first" => BarAgg::First,
            "last" => BarAgg::Last,
            _ => BarAgg::Other,
        }
    }

    #[derive(Clone, Debug)]
    struct BarAcc {
        has_cur: bool,
        has_last: bool,
        cur_end: i64,
        last_end: i64,
        n: usize,
        ksum: f64,
        kc: f64,
        wmean: f64,
        wm2: f64,
        lo: f64,
        hi: f64,
        first: f64,
        last: f64,
    }

    impl BarAcc {
        fn new() -> Self {
            BarAcc {
                has_cur: false,
                has_last: false,
                cur_end: 0,
                last_end: 0,
                n: 0,
                ksum: 0.0,
                kc: 0.0,
                wmean: 0.0,
                wm2: 0.0,
                lo: INF,
                hi: -INF,
                first: NAN,
                last: NAN,
            }
        }

        fn reset_acc(&mut self) {
            self.n = 0;
            self.ksum = 0.0;
            self.kc = 0.0;
            self.wmean = 0.0;
            self.wm2 = 0.0;
            self.lo = INF;
            self.hi = -INF;
            self.first = NAN;
            self.last = NAN;
        }

        fn add_val(&mut self, v: f64) {
            if v.is_nan() {
                return;
            }
            if self.n == 0 {
                self.n = 1;
                self.ksum = v;
                self.kc = 0.0;
                self.wmean = v;
                self.wm2 = 0.0;
                self.lo = v;
                self.hi = v;
                self.first = v;
                self.last = v;
            } else {
                self.n += 1;
                let y = v - self.kc;
                let t = self.ksum + y;
                let c = t - self.ksum - y;
                self.kc = if c.is_nan() { 0.0 } else { c };
                self.ksum = t;
                let before = self.wmean;
                let after = before + (v - before) / (self.n as f64);
                self.wm2 += (v - after) * (v - before);
                self.wmean = after;
                if v < self.lo {
                    self.lo = v;
                }
                if v > self.hi {
                    self.hi = v;
                }
                self.last = v;
            }
        }

        fn finalize(&self, agg: BarAgg) -> f64 {
            match agg {
                BarAgg::Count => self.n as f64,
                BarAgg::Sum => {
                    if self.n == 0 {
                        NAN
                    } else {
                        self.ksum
                    }
                }
                BarAgg::Mean => {
                    if self.n == 0 {
                        NAN
                    } else if self.lo == self.hi {
                        self.lo
                    } else {
                        self.ksum / (self.n as f64)
                    }
                }
                BarAgg::Std => {
                    if self.n < 2 {
                        NAN
                    } else if self.lo == self.hi {
                        0.0
                    } else {
                        max0(self.wm2 / ((self.n - 1) as f64)).sqrt()
                    }
                }
                BarAgg::Min => {
                    if self.n == 0 {
                        NAN
                    } else {
                        self.lo
                    }
                }
                BarAgg::Max => {
                    if self.n == 0 {
                        NAN
                    } else {
                        self.hi
                    }
                }
                BarAgg::First => self.first,
                BarAgg::Last => self.last,
                BarAgg::Other => NAN,
            }
        }
    }

    #[derive(Clone, Debug)]
    pub struct LiveBar {
        width_ns: i64,
        agg: BarAgg,
        offset: i64,
        empty_val: f64,
        extend_to_end: bool,
        acc: BarAcc,
        cur_wm: Option<i64>,
    }

    #[inline]
    fn bar_emit(acc: &mut BarAcc, offset: i64, out: &mut Batch, bar_end: i64, v: f64) {
        acc.last_end = bar_end;
        acc.has_last = true;
        out.push(Event { ts: bar_end + offset, value: v });
    }

    impl LiveBar {
        pub fn new(width_ns: i64, how: &str, stamp: &str, extend_to_end: bool) -> Self {
            let agg = parse_bar_agg(how);
            LiveBar {
                width_ns: width_ns,
                agg: agg,
                offset: if stamp == "at_start" { -width_ns } else { 0 },
                empty_val: if agg == BarAgg::Count { 0.0 } else { NAN },
                extend_to_end: extend_to_end,
                acc: BarAcc::new(),
                cur_wm: None,
            }
        }

        fn fill_empty_before(&mut self, out: &mut Batch, target_end: i64) {
            if !self.acc.has_last {
                return;
            }
            let mut b = self.acc.last_end + self.width_ns;
            while b < target_end {
                bar_emit(&mut self.acc, self.offset, out, b, self.empty_val);
                b += self.width_ns;
            }
        }

        pub fn step(&mut self, input: &StreamSignal, flush: bool, end_ns: Option<i64>, out: &mut StreamSignal) {
            out.clear();
            if input.is_empty() && !flush {
                return;
            }
            let (w, off, agg, empty) = (self.width_ns, self.offset, self.agg, self.empty_val);
            for e in &input.rows {
                let b_end = ceil_div_mul(e.ts, w);
                if !self.acc.has_cur {
                    self.fill_empty_before(&mut out.rows, b_end);
                    self.acc.has_cur = true;
                    self.acc.cur_end = b_end;
                    self.acc.reset_acc();
                    self.acc.add_val(e.value);
                } else if b_end == self.acc.cur_end {
                    self.acc.add_val(e.value);
                } else {
                    let (ce, v) = (self.acc.cur_end, self.acc.finalize(agg));
                    bar_emit(&mut self.acc, off, &mut out.rows, ce, v);
                    self.acc.reset_acc();
                    self.fill_empty_before(&mut out.rows, b_end);
                    self.acc.cur_end = b_end;
                    self.acc.add_val(e.value);
                }
            }

            let mut wm_candidate: Option<i64> = None;
            if let Some(wm_ns) = input.wm {
                if self.acc.has_cur && wm_ns >= self.acc.cur_end {
                    let (ce, v) = (self.acc.cur_end, self.acc.finalize(agg));
                    bar_emit(&mut self.acc, off, &mut out.rows, ce, v);
                    self.acc.reset_acc();
                    self.acc.has_cur = false;
                }
                if self.extend_to_end {
                    if !self.acc.has_cur && self.acc.has_last {
                        let mut b = self.acc.last_end + w;
                        while b <= wm_ns {
                            bar_emit(&mut self.acc, off, &mut out.rows, b, empty);
                            b += w;
                        }
                    }
                    wm_candidate = Some(wm_ns + off);
                } else if self.acc.has_last {
                    wm_candidate = Some(self.acc.last_end + off);
                }
            }

            if flush {
                if self.acc.has_cur {
                    let (ce, v) = (self.acc.cur_end, self.acc.finalize(agg));
                    bar_emit(&mut self.acc, off, &mut out.rows, ce, v);
                    self.acc.reset_acc();
                    self.acc.has_cur = false;
                }
                if self.extend_to_end && self.acc.has_last {
                    if let Some(end) = end_ns {
                        let final_end = ceil_div_mul(end, w);
                        let mut b = self.acc.last_end + w;
                        while b <= final_end {
                            bar_emit(&mut self.acc, off, &mut out.rows, b, empty);
                            b += w;
                        }
                    }
                }
            }

            note_stream_events(&mut self.cur_wm, &out.rows);
            out.wm = advance_wm(&mut self.cur_wm, wm_candidate);
        }
    }

    #[derive(Clone, Debug)]
    struct BarEntry {
        sym: SymId,
        acc: BarAcc,
    }

    #[inline]
    fn panel_bar_emit(ent: &mut BarEntry, offset: i64, out: &mut PanelBatch, bar_end: i64, v: f64) {
        ent.acc.last_end = bar_end;
        ent.acc.has_last = true;
        out.push(PanelEvent { sym: ent.sym, ts: bar_end + offset, value: v });
    }

    #[inline]
    fn panel_bar_fill_before(ent: &mut BarEntry, width: i64, offset: i64, empty: f64, out: &mut PanelBatch, target_end: i64) {
        if !ent.acc.has_last {
            return;
        }
        let mut b = ent.acc.last_end + width;
        while b < target_end {
            panel_bar_emit(ent, offset, out, b, empty);
            b += width;
        }
    }

    fn slot_of(sym_to_slot: &mut Vec<i32>, sym: SymId) -> Option<usize> {
        let s = sym as usize;
        if s >= sym_to_slot.len() {
            sym_to_slot.resize(s + 1, -1);
        }
        let slot = sym_to_slot[s];
        if slot < 0 {
            None
        } else {
            Some(slot as usize)
        }
    }

    /// Indices of `syms_of` sorted by symbol name, the order a flush drains in.
    fn by_name<F: Fn(usize) -> SymId>(n: usize, syms: &SymTable, sym_of: F) -> Vec<usize> {
        let mut order: Vec<usize> = (0..n).collect();
        order.sort_by(|&a, &b| syms.name(sym_of(a)).cmp(syms.name(sym_of(b))));
        order
    }

    #[derive(Clone, Debug)]
    pub struct PanelBar {
        width_ns: i64,
        agg: BarAgg,
        offset: i64,
        empty_val: f64,
        sym_to_slot: Vec<i32>,
        entries: Vec<BarEntry>,
        next_bar_due: i64,
        cur_wm: Option<i64>,
    }

    impl PanelBar {
        pub fn new(width_ns: i64, how: &str, stamp: &str) -> Self {
            let agg = parse_bar_agg(how);
            PanelBar {
                width_ns: width_ns,
                agg: agg,
                offset: if stamp == "at_start" { -width_ns } else { 0 },
                empty_val: if agg == BarAgg::Count { 0.0 } else { NAN },
                sym_to_slot: Vec::new(),
                entries: Vec::new(),
                next_bar_due: i64::MAX,
                cur_wm: None,
            }
        }

        fn get_or_create(&mut self, sym: SymId) -> usize {
            match slot_of(&mut self.sym_to_slot, sym) {
                Some(s) => s,
                None => {
                    let s = self.entries.len();
                    self.sym_to_slot[sym as usize] = s as i32;
                    self.entries.push(BarEntry { sym: sym, acc: BarAcc::new() });
                    s
                }
            }
        }

        pub fn step(
            &mut self,
            input: &PanelSignal,
            flush: bool,
            end_ns: Option<i64>,
            syms: &SymTable,
            out: &mut PanelSignal,
        ) {
            out.clear();
            if input.is_empty() && !flush {
                return;
            }
            let (w, off, agg, empty) = (self.width_ns, self.offset, self.agg, self.empty_val);

            for e in &input.rows {
                let slot = self.get_or_create(e.sym);
                let ent = &mut self.entries[slot];
                let b_end = ceil_div_mul(e.ts, w);
                if !ent.acc.has_cur {
                    panel_bar_fill_before(ent, w, off, empty, &mut out.rows, b_end);
                    ent.acc.has_cur = true;
                    ent.acc.cur_end = b_end;
                    ent.acc.reset_acc();
                    ent.acc.add_val(e.value);
                } else if b_end == ent.acc.cur_end {
                    ent.acc.add_val(e.value);
                } else {
                    let (ce, v) = (ent.acc.cur_end, ent.acc.finalize(agg));
                    panel_bar_emit(ent, off, &mut out.rows, ce, v);
                    ent.acc.reset_acc();
                    panel_bar_fill_before(ent, w, off, empty, &mut out.rows, b_end);
                    ent.acc.cur_end = b_end;
                    ent.acc.add_val(e.value);
                }
                if b_end < self.next_bar_due {
                    self.next_bar_due = b_end;
                }
            }

            if let Some(wm_ns) = input.wm {
                if wm_ns >= self.next_bar_due {
                    let mut new_due = i64::MAX;
                    for ent in self.entries.iter_mut() {
                        if ent.acc.has_cur && wm_ns >= ent.acc.cur_end {
                            let (ce, v) = (ent.acc.cur_end, ent.acc.finalize(agg));
                            panel_bar_emit(ent, off, &mut out.rows, ce, v);
                            ent.acc.reset_acc();
                            ent.acc.has_cur = false;
                        }
                        if !ent.acc.has_cur && ent.acc.has_last {
                            let mut b = ent.acc.last_end + w;
                            while b <= wm_ns {
                                panel_bar_emit(ent, off, &mut out.rows, b, empty);
                                b += w;
                            }
                        }
                        let due = if ent.acc.has_cur {
                            ent.acc.cur_end
                        } else if ent.acc.has_last {
                            ent.acc.last_end + w
                        } else {
                            i64::MAX
                        };
                        if due < new_due {
                            new_due = due;
                        }
                    }
                    self.next_bar_due = new_due;
                }
                out.wm = advance_wm(&mut self.cur_wm, Some(wm_ns + off));
            }

            if flush && !self.entries.is_empty() {
                let order = {
                    let entries = &self.entries;
                    by_name(entries.len(), syms, |i| entries[i].sym)
                };
                for idx in order {
                    let ent = &mut self.entries[idx];
                    if ent.acc.has_cur {
                        let (ce, v) = (ent.acc.cur_end, ent.acc.finalize(agg));
                        panel_bar_emit(ent, off, &mut out.rows, ce, v);
                        ent.acc.reset_acc();
                        ent.acc.has_cur = false;
                    }
                    if ent.acc.has_last {
                        if let Some(end) = end_ns {
                            let final_end = ceil_div_mul(end, w);
                            let mut b = ent.acc.last_end + w;
                            while b <= final_end {
                                panel_bar_emit(ent, off, &mut out.rows, b, empty);
                                b += w;
                            }
                        }
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Online one-row-at-a-time operators (`hto_rt::stream` in C++)
    // ------------------------------------------------------------------

    /// A stateful operator on one stream's rows: rolling, ewm, zscore and
    /// minmax. Panels clone a fresh one for each symbol.
    pub trait UnaryOp: Clone {
        fn step_rows(&mut self, input: &[Event], out: &mut Batch);
    }

    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    enum RollAgg {
        Sum,
        Mean,
        Std,
        Count,
        Min,
        Max,
        First,
        Last,
        Other,
    }

    fn parse_roll_agg(how: &str) -> RollAgg {
        match how {
            "sum" => RollAgg::Sum,
            "mean" => RollAgg::Mean,
            "std" => RollAgg::Std,
            "count" => RollAgg::Count,
            "min" => RollAgg::Min,
            "max" => RollAgg::Max,
            "first" => RollAgg::First,
            "last" => RollAgg::Last,
            _ => RollAgg::Other,
        }
    }

    /// Trailing rolling window, one row at a time. Sums, means and spreads
    /// come from each window's own rows (docs/41), as in the batch runtime.
    #[derive(Clone, Debug)]
    pub struct OnlineRolling {
        width_ns: i64,
        min_count: Option<usize>,
        least: usize,
        agg: RollAgg,

        win: VecDeque<Event>,
        n_valid: usize,

        has_block: bool,
        cur_blk: i64,
        cur_block: Vec<Event>,
        has_cf: bool,
        c_f: f64,
        n2: usize,
        cur_up: usize,
        cur_down: usize,
        s2_acc: f64,
        cs2: f64,
        q2_acc: f64,
        cq2: f64,
        lo_f: f64,
        hi_f: f64,

        prev_valid: bool,
        prev_has_inf: bool,
        prev_pos: usize,
        prev_c_b: f64,
        prev_ts: Vec<i64>,
        prev_count_b: Vec<usize>,
        prev_up_b: Vec<usize>,
        prev_down_b: Vec<usize>,
        prev_sum_b: Vec<f64>,
        prev_qb: Vec<f64>,
        prev_min_b: Vec<f64>,
        prev_max_b: Vec<f64>,
    }

    impl OnlineRolling {
        pub fn new(width_ns: i64, how: &str, min_count: Option<usize>) -> Self {
            OnlineRolling {
                width_ns: width_ns,
                min_count: min_count,
                least: min_count.unwrap_or(1),
                agg: parse_roll_agg(how),
                win: VecDeque::new(),
                n_valid: 0,
                has_block: false,
                cur_blk: 0,
                cur_block: Vec::new(),
                has_cf: false,
                c_f: 0.0,
                n2: 0,
                cur_up: 0,
                cur_down: 0,
                s2_acc: 0.0,
                cs2: 0.0,
                q2_acc: 0.0,
                cq2: 0.0,
                lo_f: INF,
                hi_f: -INF,
                prev_valid: false,
                prev_has_inf: false,
                prev_pos: 0,
                prev_c_b: 0.0,
                prev_ts: Vec::new(),
                prev_count_b: Vec::new(),
                prev_up_b: Vec::new(),
                prev_down_b: Vec::new(),
                prev_sum_b: Vec::new(),
                prev_qb: Vec::new(),
                prev_min_b: Vec::new(),
                prev_max_b: Vec::new(),
            }
        }

        fn build_prev_from_cur(&mut self) {
            let m = self.cur_block.len();
            self.prev_has_inf = (self.cur_up + self.cur_down) > 0;
            self.prev_ts.resize(m, 0);
            self.prev_count_b.resize(m, 0);
            self.prev_sum_b.resize(m, 0.0);
            if self.prev_has_inf {
                self.prev_up_b.resize(m, 0);
                self.prev_down_b.resize(m, 0);
            }
            if self.agg == RollAgg::Sum {
                let (mut nb, mut upb, mut dnb) = (0usize, 0usize, 0usize);
                let (mut sb, mut csb) = (0.0f64, 0.0f64);
                for k in (0..m).rev() {
                    self.prev_ts[k] = self.cur_block[k].ts;
                    let v = self.cur_block[k].value;
                    let mut x = 0.0;
                    if v.is_finite() {
                        nb += 1;
                        x = v;
                    } else if v == INF {
                        upb += 1;
                    } else if v == -INF {
                        dnb += 1;
                    }
                    self.prev_sum_b[k] = kahan_step(&mut sb, &mut csb, x);
                    self.prev_count_b[k] = nb;
                    if self.prev_has_inf {
                        self.prev_up_b[k] = upb;
                        self.prev_down_b[k] = dnb;
                    }
                }
            } else if self.agg == RollAgg::Mean {
                self.prev_min_b.resize(m, 0.0);
                self.prev_max_b.resize(m, 0.0);
                let (mut nb, mut upb, mut dnb) = (0usize, 0usize, 0usize);
                let (mut sb, mut csb, mut lo, mut hi) = (0.0f64, 0.0f64, INF, -INF);
                for k in (0..m).rev() {
                    self.prev_ts[k] = self.cur_block[k].ts;
                    let v = self.cur_block[k].value;
                    let mut x = 0.0;
                    if v.is_finite() {
                        nb += 1;
                        if v < lo {
                            lo = v;
                        }
                        if v > hi {
                            hi = v;
                        }
                        x = v;
                    } else if v == INF {
                        upb += 1;
                    } else if v == -INF {
                        dnb += 1;
                    }
                    self.prev_sum_b[k] = kahan_step(&mut sb, &mut csb, x);
                    self.prev_count_b[k] = nb;
                    self.prev_min_b[k] = lo;
                    self.prev_max_b[k] = hi;
                    if self.prev_has_inf {
                        self.prev_up_b[k] = upb;
                        self.prev_down_b[k] = dnb;
                    }
                }
            } else {
                self.prev_qb.resize(m, 0.0);
                self.prev_min_b.resize(m, 0.0);
                self.prev_max_b.resize(m, 0.0);
                let mut has_cb = false;
                let mut c_b = 0.0f64;
                let (mut nb, mut upb, mut dnb) = (0usize, 0usize, 0usize);
                let (mut sb, mut csb, mut qb, mut cqb, mut lo, mut hi) = (0.0f64, 0.0f64, 0.0f64, 0.0f64, INF, -INF);
                for k in (0..m).rev() {
                    self.prev_ts[k] = self.cur_block[k].ts;
                    let v = self.cur_block[k].value;
                    let (mut yb, mut yb2) = (0.0f64, 0.0f64);
                    if v.is_finite() {
                        if !has_cb {
                            c_b = v;
                            has_cb = true;
                        }
                        nb += 1;
                        if v < lo {
                            lo = v;
                        }
                        if v > hi {
                            hi = v;
                        }
                        yb = v - c_b;
                        yb2 = yb * yb;
                    } else if v == INF {
                        upb += 1;
                    } else if v == -INF {
                        dnb += 1;
                    }
                    self.prev_sum_b[k] = kahan_step(&mut sb, &mut csb, yb);
                    self.prev_qb[k] = kahan_step(&mut qb, &mut cqb, yb2);
                    self.prev_count_b[k] = nb;
                    self.prev_min_b[k] = lo;
                    self.prev_max_b[k] = hi;
                    if self.prev_has_inf {
                        self.prev_up_b[k] = upb;
                        self.prev_down_b[k] = dnb;
                    }
                }
                self.prev_c_b = c_b;
            }
            self.prev_valid = true;
            self.prev_pos = 0;
        }

        fn reset_cur_block(&mut self, blk: i64) {
            self.has_block = true;
            self.cur_blk = blk;
            self.cur_block.clear();
            self.has_cf = false;
            self.c_f = 0.0;
            self.n2 = 0;
            self.cur_up = 0;
            self.cur_down = 0;
            self.s2_acc = 0.0;
            self.cs2 = 0.0;
            self.q2_acc = 0.0;
            self.cq2 = 0.0;
            self.lo_f = INF;
            self.hi_f = -INF;
        }

        fn step_own_rows(&mut self, input: &[Event], out: &mut Batch) {
            for e in input {
                let blk = block_of(e.ts, self.width_ns);
                if !self.has_block || blk != self.cur_blk {
                    let follows = self.has_block
                        && blk == self.cur_blk + 1
                        && !self.cur_block.is_empty()
                        && (e.ts - self.width_ns < self.cur_block[self.cur_block.len() - 1].ts);
                    if follows {
                        self.build_prev_from_cur();
                    } else {
                        self.prev_valid = false;
                        self.prev_pos = 0;
                        self.prev_ts.clear();
                    }
                    self.reset_cur_block(blk);
                }
                self.cur_block.push(*e);

                let cutoff = e.ts - self.width_ns;
                if self.prev_valid {
                    while self.prev_pos < self.prev_ts.len() && self.prev_ts[self.prev_pos] <= cutoff {
                        self.prev_pos += 1;
                    }
                    if self.prev_pos >= self.prev_ts.len() {
                        self.prev_valid = false;
                    }
                }
                let earlier = self.prev_valid;

                let v = e.value;
                let mut res = NAN;

                if self.agg == RollAgg::Sum {
                    let mut x = 0.0;
                    if v.is_finite() {
                        self.n2 += 1;
                        x = v;
                    } else if v == INF {
                        self.cur_up += 1;
                    } else if v == -INF {
                        self.cur_down += 1;
                    }
                    let sum_f = kahan_step(&mut self.s2_acc, &mut self.cs2, x);
                    let (mut n1, mut up1, mut dn1) = (0usize, 0usize, 0usize);
                    let mut part1 = 0.0;
                    if earlier {
                        let k = self.prev_pos;
                        n1 = self.prev_count_b[k];
                        part1 = self.prev_sum_b[k];
                        if self.prev_has_inf {
                            up1 = self.prev_up_b[k];
                            dn1 = self.prev_down_b[k];
                        }
                    }
                    let n = n1 + self.n2;
                    let up = up1 + self.cur_up;
                    let down = dn1 + self.cur_down;
                    let present = n + up + down;
                    if present >= self.least {
                        res = if up > 0 && down > 0 {
                            NAN
                        } else if up > 0 {
                            INF
                        } else if down > 0 {
                            -INF
                        } else {
                            part1 + sum_f
                        };
                    }
                } else if self.agg == RollAgg::Mean {
                    let mut x = 0.0;
                    if v.is_finite() {
                        self.n2 += 1;
                        if v < self.lo_f {
                            self.lo_f = v;
                        }
                        if v >= self.hi_f {
                            self.hi_f = v;
                        }
                        x = v;
                    } else if v == INF {
                        self.cur_up += 1;
                    } else if v == -INF {
                        self.cur_down += 1;
                    }
                    let sum_f = kahan_step(&mut self.s2_acc, &mut self.cs2, x);
                    let (mut n1, mut up1, mut dn1) = (0usize, 0usize, 0usize);
                    let (mut part1, mut lo, mut hi) = (0.0f64, self.lo_f, self.hi_f);
                    if earlier {
                        let k = self.prev_pos;
                        n1 = self.prev_count_b[k];
                        part1 = self.prev_sum_b[k];
                        if self.prev_min_b[k] < lo {
                            lo = self.prev_min_b[k];
                        }
                        if self.prev_max_b[k] > hi {
                            hi = self.prev_max_b[k];
                        }
                        if self.prev_has_inf {
                            up1 = self.prev_up_b[k];
                            dn1 = self.prev_down_b[k];
                        }
                    }
                    let n = n1 + self.n2;
                    let up = up1 + self.cur_up;
                    let down = dn1 + self.cur_down;
                    let present = n + up + down;
                    if present >= self.least {
                        res = if up > 0 && down > 0 {
                            NAN
                        } else if up > 0 {
                            INF
                        } else if down > 0 {
                            -INF
                        } else if present == 0 {
                            NAN
                        } else if lo == hi {
                            hi
                        } else {
                            (part1 + sum_f) / (present as f64)
                        };
                    }
                } else {
                    let (mut yf, mut yf2) = (0.0f64, 0.0f64);
                    if v.is_finite() {
                        if !self.has_cf {
                            self.c_f = v;
                            self.has_cf = true;
                        }
                        self.n2 += 1;
                        if v < self.lo_f {
                            self.lo_f = v;
                        }
                        if v > self.hi_f {
                            self.hi_f = v;
                        }
                        yf = v - self.c_f;
                        yf2 = yf * yf;
                    } else if v == INF {
                        self.cur_up += 1;
                    } else if v == -INF {
                        self.cur_down += 1;
                    }
                    let s2 = kahan_step(&mut self.s2_acc, &mut self.cs2, yf);
                    let q2 = kahan_step(&mut self.q2_acc, &mut self.cq2, yf2);
                    let (mut n1, mut up1, mut dn1) = (0usize, 0usize, 0usize);
                    let (mut s1, mut q1, mut lo, mut hi) = (0.0f64, 0.0f64, self.lo_f, self.hi_f);
                    if earlier {
                        let k = self.prev_pos;
                        n1 = self.prev_count_b[k];
                        s1 = self.prev_sum_b[k];
                        q1 = self.prev_qb[k];
                        if self.prev_min_b[k] < lo {
                            lo = self.prev_min_b[k];
                        }
                        if self.prev_max_b[k] > hi {
                            hi = self.prev_max_b[k];
                        }
                        if self.prev_has_inf {
                            up1 = self.prev_up_b[k];
                            dn1 = self.prev_down_b[k];
                        }
                    }
                    let n2 = self.n2;
                    let n = n1 + n2;
                    let up = up1 + self.cur_up;
                    let down = dn1 + self.cur_down;
                    let present = n + up + down;
                    if present >= self.least {
                        if up + down > 0 {
                            if n == 0 && ((up >= 2 && down == 0) || (down >= 2 && up == 0)) {
                                res = 0.0;
                            }
                        } else if n >= 2 {
                            if lo == hi {
                                res = 0.0;
                            } else {
                                let n1f = n1 as f64;
                                let n2f = n2 as f64;
                                let nf = n as f64;
                                let m2_1 = if n1 > 0 { q1 - (s1 * s1) / n1f } else { 0.0 };
                                let m2_2 = if n2 > 0 { q2 - (s2 * s2) / n2f } else { 0.0 };
                                let mut term = 0.0;
                                if n1 > 0 && n2 > 0 {
                                    let delta = (self.c_f - self.prev_c_b) + (s2 / n2f - s1 / n1f);
                                    term = (((delta * delta) * n1f) * n2f) / nf;
                                }
                                let joined = (m2_1 + m2_2) + term;
                                let clamped = if joined <= 0.0 { 0.0 } else { joined };
                                res = (clamped / ((n - 1) as f64)).sqrt();
                            }
                        }
                    }
                }
                out.push(Event { ts: e.ts, value: res });
            }
        }
    }

    impl UnaryOp for OnlineRolling {
        fn step_rows(&mut self, input: &[Event], out: &mut Batch) {
            out.clear();
            if input.is_empty() {
                return;
            }
            out.reserve(input.len());
            if self.agg == RollAgg::Sum || self.agg == RollAgg::Mean || self.agg == RollAgg::Std {
                self.step_own_rows(input, out);
                return;
            }
            for e in input {
                self.win.push_back(*e);
                if !e.value.is_nan() {
                    self.n_valid += 1;
                }
                let cutoff = e.ts - self.width_ns;
                while let Some(front) = self.win.front().cloned() {
                    if front.ts > cutoff {
                        break;
                    }
                    if !front.value.is_nan() {
                        self.n_valid -= 1;
                    }
                    self.win.pop_front();
                }
                let short = match self.min_count {
                    Some(mc) => self.n_valid < mc,
                    None => false,
                };
                let mut res = NAN;
                if self.agg == RollAgg::Count {
                    res = if short { NAN } else { self.n_valid as f64 };
                } else if self.n_valid > 0 && !short {
                    if self.agg == RollAgg::Min {
                        let mut lo = INF;
                        for x in self.win.iter() {
                            if !x.value.is_nan() && x.value < lo {
                                lo = x.value;
                            }
                        }
                        res = lo;
                    } else if self.agg == RollAgg::Max {
                        let mut hi = -INF;
                        for x in self.win.iter() {
                            if !x.value.is_nan() && x.value > hi {
                                hi = x.value;
                            }
                        }
                        res = hi;
                    } else if self.agg == RollAgg::First {
                        for x in self.win.iter() {
                            if !x.value.is_nan() {
                                res = x.value;
                                break;
                            }
                        }
                    } else if self.agg == RollAgg::Last {
                        for x in self.win.iter().rev() {
                            if !x.value.is_nan() {
                                res = x.value;
                                break;
                            }
                        }
                    }
                }
                out.push(Event { ts: e.ts, value: res });
            }
        }
    }

    #[derive(Clone, Copy, Debug)]
    struct PairEvent {
        ts: i64,
        x: f64,
        y: f64,
    }

    /// Trailing covariance, beta or correlation of two aligned series, one
    /// row at a time, from each window's own rows.
    #[derive(Clone, Debug)]
    pub struct OnlinePaired {
        width_ns: i64,
        least: usize,
        how: String,
        need_xx: bool,
        need_yy: bool,

        has_block: bool,
        cur_blk: i64,
        cur_block: Vec<PairEvent>,
        has_cf: bool,
        cx_f: f64,
        cy_f: f64,
        n2: usize,
        cur_inf: usize,
        sx2_acc: f64,
        csx2: f64,
        sy2_acc: f64,
        csy2: f64,
        qxy2_acc: f64,
        cqxy2: f64,
        qxx2_acc: f64,
        cqxx2: f64,
        qyy2_acc: f64,
        cqyy2: f64,
        lox_f: f64,
        hix_f: f64,
        loy_f: f64,
        hiy_f: f64,

        prev_valid: bool,
        prev_has_inf: bool,
        prev_pos: usize,
        prev_cx_b: f64,
        prev_cy_b: f64,
        prev_ts: Vec<i64>,
        prev_n_b: Vec<usize>,
        prev_inf_b: Vec<usize>,
        prev_sx_b: Vec<f64>,
        prev_sy_b: Vec<f64>,
        prev_qxy_b: Vec<f64>,
        prev_qxx_b: Vec<f64>,
        prev_qyy_b: Vec<f64>,
        prev_minx_b: Vec<f64>,
        prev_maxx_b: Vec<f64>,
        prev_miny_b: Vec<f64>,
        prev_maxy_b: Vec<f64>,
    }

    impl OnlinePaired {
        pub fn new(width_ns: i64, how: &str, min_count: Option<usize>) -> Self {
            let mc = min_count.unwrap_or(2);
            OnlinePaired {
                width_ns: width_ns,
                least: if mc > 2 { mc } else { 2 },
                how: how.to_string(),
                need_xx: how == "corr",
                need_yy: how == "beta" || how == "corr",
                has_block: false,
                cur_blk: 0,
                cur_block: Vec::new(),
                has_cf: false,
                cx_f: 0.0,
                cy_f: 0.0,
                n2: 0,
                cur_inf: 0,
                sx2_acc: 0.0,
                csx2: 0.0,
                sy2_acc: 0.0,
                csy2: 0.0,
                qxy2_acc: 0.0,
                cqxy2: 0.0,
                qxx2_acc: 0.0,
                cqxx2: 0.0,
                qyy2_acc: 0.0,
                cqyy2: 0.0,
                lox_f: INF,
                hix_f: -INF,
                loy_f: INF,
                hiy_f: -INF,
                prev_valid: false,
                prev_has_inf: false,
                prev_pos: 0,
                prev_cx_b: 0.0,
                prev_cy_b: 0.0,
                prev_ts: Vec::new(),
                prev_n_b: Vec::new(),
                prev_inf_b: Vec::new(),
                prev_sx_b: Vec::new(),
                prev_sy_b: Vec::new(),
                prev_qxy_b: Vec::new(),
                prev_qxx_b: Vec::new(),
                prev_qyy_b: Vec::new(),
                prev_minx_b: Vec::new(),
                prev_maxx_b: Vec::new(),
                prev_miny_b: Vec::new(),
                prev_maxy_b: Vec::new(),
            }
        }

        fn build_prev_from_cur(&mut self) {
            let m = self.cur_block.len();
            self.prev_has_inf = self.cur_inf > 0;
            self.prev_ts.resize(m, 0);
            self.prev_n_b.resize(m, 0);
            self.prev_sx_b.resize(m, 0.0);
            self.prev_sy_b.resize(m, 0.0);
            self.prev_qxy_b.resize(m, 0.0);
            if self.need_xx {
                self.prev_qxx_b.resize(m, 0.0);
            }
            if self.need_yy {
                self.prev_qyy_b.resize(m, 0.0);
            }
            self.prev_minx_b.resize(m, 0.0);
            self.prev_maxx_b.resize(m, 0.0);
            self.prev_miny_b.resize(m, 0.0);
            self.prev_maxy_b.resize(m, 0.0);
            if self.prev_has_inf {
                self.prev_inf_b.resize(m, 0);
            }

            let mut has_cb = false;
            let (mut cx_b, mut cy_b) = (0.0f64, 0.0f64);
            let (mut nb, mut infb) = (0usize, 0usize);
            let (mut sxb, mut csxb, mut syb, mut csyb) = (0.0f64, 0.0f64, 0.0f64, 0.0f64);
            let (mut qxyb, mut cqxyb, mut qxxb, mut cqxxb, mut qyyb, mut cqyyb) =
                (0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
            let (mut lox, mut hix, mut loy, mut hiy) = (INF, -INF, INF, -INF);

            for k in (0..m).rev() {
                self.prev_ts[k] = self.cur_block[k].ts;
                let x = self.cur_block[k].x;
                let y = self.cur_block[k].y;
                let (mut ub, mut vb, mut uvb, mut uub, mut vvb) = (0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
                if x.is_finite() && y.is_finite() {
                    if !has_cb {
                        cx_b = x;
                        cy_b = y;
                        has_cb = true;
                    }
                    nb += 1;
                    if x < lox {
                        lox = x;
                    }
                    if x > hix {
                        hix = x;
                    }
                    if y < loy {
                        loy = y;
                    }
                    if y > hiy {
                        hiy = y;
                    }
                    ub = x - cx_b;
                    vb = y - cy_b;
                    uvb = ub * vb;
                    uub = ub * ub;
                    vvb = vb * vb;
                } else if !x.is_nan() && !y.is_nan() {
                    infb += 1;
                }
                self.prev_sx_b[k] = kahan_step(&mut sxb, &mut csxb, ub);
                self.prev_sy_b[k] = kahan_step(&mut syb, &mut csyb, vb);
                self.prev_qxy_b[k] = kahan_step(&mut qxyb, &mut cqxyb, uvb);
                if self.need_xx {
                    self.prev_qxx_b[k] = kahan_step(&mut qxxb, &mut cqxxb, uub);
                }
                if self.need_yy {
                    self.prev_qyy_b[k] = kahan_step(&mut qyyb, &mut cqyyb, vvb);
                }
                self.prev_n_b[k] = nb;
                self.prev_minx_b[k] = lox;
                self.prev_maxx_b[k] = hix;
                self.prev_miny_b[k] = loy;
                self.prev_maxy_b[k] = hiy;
                if self.prev_has_inf {
                    self.prev_inf_b[k] = infb;
                }
            }
            self.prev_cx_b = cx_b;
            self.prev_cy_b = cy_b;
            self.prev_valid = true;
            self.prev_pos = 0;
        }

        fn reset_cur_block(&mut self, blk: i64) {
            self.has_block = true;
            self.cur_blk = blk;
            self.cur_block.clear();
            self.has_cf = false;
            self.cx_f = 0.0;
            self.cy_f = 0.0;
            self.n2 = 0;
            self.cur_inf = 0;
            self.sx2_acc = 0.0;
            self.csx2 = 0.0;
            self.sy2_acc = 0.0;
            self.csy2 = 0.0;
            self.qxy2_acc = 0.0;
            self.cqxy2 = 0.0;
            self.qxx2_acc = 0.0;
            self.cqxx2 = 0.0;
            self.qyy2_acc = 0.0;
            self.cqyy2 = 0.0;
            self.lox_f = INF;
            self.hix_f = -INF;
            self.loy_f = INF;
            self.hiy_f = -INF;
        }

        /// One aligned row: `x` and `y` at the same time, either missing.
        pub fn push_aligned(&mut self, ts: i64, x: f64, y: f64, out: &mut Batch) {
            let blk = block_of(ts, self.width_ns);
            if !self.has_block || blk != self.cur_blk {
                let follows = self.has_block
                    && blk == self.cur_blk + 1
                    && !self.cur_block.is_empty()
                    && (ts - self.width_ns < self.cur_block[self.cur_block.len() - 1].ts);
                if follows {
                    self.build_prev_from_cur();
                } else {
                    self.prev_valid = false;
                    self.prev_pos = 0;
                    self.prev_ts.clear();
                }
                self.reset_cur_block(blk);
            }
            self.cur_block.push(PairEvent { ts: ts, x: x, y: y });

            let cutoff = ts - self.width_ns;
            if self.prev_valid {
                while self.prev_pos < self.prev_ts.len() && self.prev_ts[self.prev_pos] <= cutoff {
                    self.prev_pos += 1;
                }
                if self.prev_pos >= self.prev_ts.len() {
                    self.prev_valid = false;
                }
            }

            let (mut uf, mut vf, mut uvf, mut uuf, mut vvf) = (0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
            if x.is_finite() && y.is_finite() {
                if !self.has_cf {
                    self.cx_f = x;
                    self.cy_f = y;
                    self.has_cf = true;
                }
                self.n2 += 1;
                if x < self.lox_f {
                    self.lox_f = x;
                }
                if x > self.hix_f {
                    self.hix_f = x;
                }
                if y < self.loy_f {
                    self.loy_f = y;
                }
                if y > self.hiy_f {
                    self.hiy_f = y;
                }
                uf = x - self.cx_f;
                vf = y - self.cy_f;
                uvf = uf * vf;
                uuf = uf * uf;
                vvf = vf * vf;
            } else if !x.is_nan() && !y.is_nan() {
                self.cur_inf += 1;
            }

            let sx2 = kahan_step(&mut self.sx2_acc, &mut self.csx2, uf);
            let sy2 = kahan_step(&mut self.sy2_acc, &mut self.csy2, vf);
            let qxy2 = kahan_step(&mut self.qxy2_acc, &mut self.cqxy2, uvf);
            let qxx2 = if self.need_xx { kahan_step(&mut self.qxx2_acc, &mut self.cqxx2, uuf) } else { 0.0 };
            let qyy2 = if self.need_yy { kahan_step(&mut self.qyy2_acc, &mut self.cqyy2, vvf) } else { 0.0 };

            let (mut n1, mut inf1) = (0usize, 0usize);
            let (mut sx1, mut sy1, mut qxy1, mut qxx1, mut qyy1) = (0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
            let (mut lox, mut hix, mut loy, mut hiy) = (self.lox_f, self.hix_f, self.loy_f, self.hiy_f);
            if self.prev_valid {
                let k = self.prev_pos;
                n1 = self.prev_n_b[k];
                if self.prev_has_inf {
                    inf1 = self.prev_inf_b[k];
                }
                sx1 = self.prev_sx_b[k];
                sy1 = self.prev_sy_b[k];
                qxy1 = self.prev_qxy_b[k];
                if self.need_xx {
                    qxx1 = self.prev_qxx_b[k];
                }
                if self.need_yy {
                    qyy1 = self.prev_qyy_b[k];
                }
                if self.prev_minx_b[k] < lox {
                    lox = self.prev_minx_b[k];
                }
                if self.prev_maxx_b[k] > hix {
                    hix = self.prev_maxx_b[k];
                }
                if self.prev_miny_b[k] < loy {
                    loy = self.prev_miny_b[k];
                }
                if self.prev_maxy_b[k] > hiy {
                    hiy = self.prev_maxy_b[k];
                }
            }

            let n2 = self.n2;
            let n = n1 + n2;
            let inf_cnt = inf1 + self.cur_inf;
            if inf_cnt > 0 || n < self.least {
                out.push(Event { ts: ts, value: NAN });
                return;
            }
            let n1f = n1 as f64;
            let n2f = n2 as f64;
            let nf = n as f64;
            let both = n1 > 0 && n2 > 0;
            let du = if both { (self.cx_f - self.prev_cx_b) + (sx2 / n2f - sx1 / n1f) } else { 0.0 };
            let dv = if both { (self.cy_f - self.prev_cy_b) + (sy2 / n2f - sy1 / n1f) } else { 0.0 };

            let mxy_1 = if n1 > 0 { qxy1 - (sx1 * sy1) / n1f } else { 0.0 };
            let mxy_2 = if n2 > 0 { qxy2 - (sx2 * sy2) / n2f } else { 0.0 };
            let term_xy = if both { (((du * dv) * n1f) * n2f) / nf } else { 0.0 };
            let cxy = (mxy_1 + mxy_2) + term_xy;

            let mut cxx = 0.0;
            if self.need_xx {
                let mxx_1 = if n1 > 0 { qxx1 - (sx1 * sx1) / n1f } else { 0.0 };
                let mxx_2 = if n2 > 0 { qxx2 - (sx2 * sx2) / n2f } else { 0.0 };
                let term_xx = if both { (((du * du) * n1f) * n2f) / nf } else { 0.0 };
                cxx = (mxx_1 + mxx_2) + term_xx;
            }

            let mut cyy = 0.0;
            if self.need_yy {
                let myy_1 = if n1 > 0 { qyy1 - (sy1 * sy1) / n1f } else { 0.0 };
                let myy_2 = if n2 > 0 { qyy2 - (sy2 * sy2) / n2f } else { 0.0 };
                let term_yy = if both { (((dv * dv) * n1f) * n2f) / nf } else { 0.0 };
                cyy = (myy_1 + myy_2) + term_yy;
            }

            out.push(Event {
                ts: ts,
                value: paired_finalize(n, cxy, cxx, cyy, lox == hix, loy == hiy, &self.how),
            });
        }
    }

    /// Exponentially weighted mean or spread over time.
    #[derive(Clone, Debug)]
    pub struct OnlineEwm {
        ln2_over_h: f64,
        is_mean: bool,
        count: usize,
        w: f64,
        w2: f64,
        mean: f64,
        m2: f64,
        lo: f64,
        hi: f64,
        last_t: i64,
    }

    impl OnlineEwm {
        pub fn new(halflife_ns: i64, how: &str) -> Self {
            OnlineEwm {
                ln2_over_h: ::std::f64::consts::LN_2 / (halflife_ns as f64),
                is_mean: how == "mean",
                count: 0,
                w: 0.0,
                w2: 0.0,
                mean: 0.0,
                m2: 0.0,
                lo: 0.0,
                hi: 0.0,
                last_t: 0,
            }
        }
    }

    impl UnaryOp for OnlineEwm {
        fn step_rows(&mut self, input: &[Event], out: &mut Batch) {
            out.clear();
            if input.is_empty() {
                return;
            }
            out.reserve(input.len());
            for e in input {
                if self.count > 0 && e.ts > self.last_t {
                    let d = (-self.ln2_over_h * ((e.ts - self.last_t) as f64)).exp();
                    self.w *= d;
                    self.w2 *= d * d;
                    self.m2 *= d;
                    self.last_t = e.ts;
                }
                if !e.value.is_nan() {
                    if self.count == 0 {
                        self.count = 1;
                        self.w = 1.0;
                        self.w2 = 1.0;
                        self.mean = e.value;
                        self.m2 = 0.0;
                        self.lo = e.value;
                        self.hi = e.value;
                        self.last_t = e.ts;
                    } else {
                        self.count += 1;
                        let w_prev = self.w;
                        self.w = w_prev + 1.0;
                        self.w2 += 1.0;
                        let delta = e.value - self.mean;
                        self.mean += delta / self.w;
                        self.m2 += (w_prev / self.w) * delta * delta;
                        if e.value < self.lo {
                            self.lo = e.value;
                        }
                        if e.value > self.hi {
                            self.hi = e.value;
                        }
                    }
                }
                let mut res = NAN;
                if self.count > 0 {
                    if self.is_mean {
                        res = if self.lo == self.hi { self.lo } else { self.mean };
                    } else if self.count >= 2 {
                        if self.lo == self.hi {
                            res = 0.0;
                        } else {
                            let denom = self.w - (self.w2 / self.w);
                            if denom > 0.0 {
                                res = max0(self.m2 / denom).sqrt();
                            }
                        }
                    }
                }
                out.push(Event { ts: e.ts, value: res });
            }
        }
    }

    /// Distance from the mean of all rows so far, in standard deviations.
    #[derive(Clone, Debug)]
    pub struct OnlineZscore {
        n: usize,
        mean: f64,
        m2: f64,
        lo: f64,
        hi: f64,
    }

    impl OnlineZscore {
        pub fn new() -> Self {
            OnlineZscore { n: 0, mean: 0.0, m2: 0.0, lo: INF, hi: -INF }
        }
    }

    impl Default for OnlineZscore {
        fn default() -> Self {
            Self::new()
        }
    }

    impl UnaryOp for OnlineZscore {
        fn step_rows(&mut self, input: &[Event], out: &mut Batch) {
            out.clear();
            if input.is_empty() {
                return;
            }
            out.reserve(input.len());
            for e in input {
                if e.value.is_nan() {
                    out.push(*e);
                    continue;
                }
                self.n += 1;
                let before = self.mean;
                self.mean = before + (e.value - before) / (self.n as f64);
                self.m2 += (e.value - self.mean) * (e.value - before);
                if e.value < self.lo {
                    self.lo = e.value;
                }
                if e.value > self.hi {
                    self.hi = e.value;
                }
                let mut res = NAN;
                if self.n >= 2 && self.lo != self.hi {
                    let sd = max0(self.m2 / ((self.n - 1) as f64)).sqrt();
                    if sd > 0.0 {
                        res = (e.value - self.mean) / sd;
                    }
                }
                out.push(Event { ts: e.ts, value: res });
            }
        }
    }

    /// Where each value sits between the smallest and largest so far.
    #[derive(Clone, Debug)]
    pub struct OnlineMinmax {
        lo: f64,
        hi: f64,
    }

    impl OnlineMinmax {
        pub fn new() -> Self {
            OnlineMinmax { lo: INF, hi: -INF }
        }
    }

    impl Default for OnlineMinmax {
        fn default() -> Self {
            Self::new()
        }
    }

    impl UnaryOp for OnlineMinmax {
        fn step_rows(&mut self, input: &[Event], out: &mut Batch) {
            out.clear();
            if input.is_empty() {
                return;
            }
            out.reserve(input.len());
            for e in input {
                if e.value.is_nan() {
                    out.push(*e);
                    continue;
                }
                if e.value < self.lo {
                    self.lo = e.value;
                }
                if e.value > self.hi {
                    self.hi = e.value;
                }
                let v = if self.lo != self.hi { (e.value - self.lo) / (self.hi - self.lo) } else { NAN };
                out.push(Event { ts: e.ts, value: v });
            }
        }
    }

    // ------------------------------------------------------------------
    // Stateful pass-through unary operators on streams and panels
    // ------------------------------------------------------------------
    #[derive(Clone, Debug)]
    pub struct LiveUnary<Op> {
        op: Op,
        cur_wm: Option<i64>,
    }

    impl<Op: UnaryOp> LiveUnary<Op> {
        pub fn new(op: Op) -> Self {
            LiveUnary { op: op, cur_wm: None }
        }

        pub fn step(&mut self, input: &StreamSignal, out: &mut StreamSignal) {
            out.clear();
            if input.is_empty() {
                return;
            }
            if !input.rows.is_empty() {
                self.op.step_rows(&input.rows, &mut out.rows);
                note_stream_events(&mut self.cur_wm, &out.rows);
            }
            out.wm = advance_wm(&mut self.cur_wm, input.wm);
        }
    }

    #[derive(Clone, Debug)]
    pub struct PanelUnary<Op> {
        proto: Op,
        sym_to_slot: Vec<i32>,
        ops: Vec<Op>,
        in1: Batch,
        out1: Batch,
        cur_wm: Option<i64>,
    }

    impl<Op: UnaryOp> PanelUnary<Op> {
        pub fn new(proto: Op) -> Self {
            PanelUnary {
                proto: proto,
                sym_to_slot: Vec::new(),
                ops: Vec::new(),
                in1: Vec::with_capacity(1),
                out1: Vec::with_capacity(1),
                cur_wm: None,
            }
        }

        fn get_or_create(&mut self, sym: SymId) -> usize {
            match slot_of(&mut self.sym_to_slot, sym) {
                Some(s) => s,
                None => {
                    let s = self.ops.len();
                    self.sym_to_slot[sym as usize] = s as i32;
                    self.ops.push(self.proto.clone());
                    s
                }
            }
        }

        pub fn step(&mut self, input: &PanelSignal, out: &mut PanelSignal) {
            out.clear();
            if input.is_empty() {
                return;
            }
            if !input.rows.is_empty() {
                out.rows.reserve(input.rows.len());
                for e in &input.rows {
                    let slot = self.get_or_create(e.sym);
                    self.in1.clear();
                    self.in1.push(Event { ts: e.ts, value: e.value });
                    self.ops[slot].step_rows(&self.in1, &mut self.out1);
                    for r in &self.out1 {
                        out.rows.push(PanelEvent { sym: e.sym, ts: r.ts, value: r.value });
                    }
                }
            }
            out.wm = advance_wm(&mut self.cur_wm, input.wm);
        }
    }

    // ------------------------------------------------------------------
    // Watermark-aware binary stream operators (shared by stream and panel
    // pairs)
    // ------------------------------------------------------------------

    /// A two-input operator that holds rows until the other side's
    /// watermark says nothing earlier can still come. Panel pairs keep one
    /// per symbol, cloned from a prototype.
    pub trait PairOp: Clone {
        fn push_left(&mut self, e: Event);
        fn push_right(&mut self, e: Event);
        fn advance_lwm(&mut self, w: i64);
        fn advance_rwm(&mut self, w: i64);
        fn drain(&mut self, flush: bool, out: &mut Batch);
        fn finalize_wm(&mut self) -> Option<i64>;
        fn wm(&self) -> Option<i64>;
        fn lwm(&self) -> Option<i64>;
        fn rwm(&self) -> Option<i64>;
        fn needed_lwm(&self) -> Option<i64>;
        fn needed_rwm(&self) -> Option<i64>;
    }

    fn pair_step<Op: PairOp>(op: &mut Op, sa: &StreamSignal, sb: &StreamSignal, flush: bool, out: &mut StreamSignal) {
        out.clear();
        if sa.is_empty() && sb.is_empty() && !flush {
            return;
        }
        for e in &sa.rows {
            op.push_left(*e);
        }
        for e in &sb.rows {
            op.push_right(*e);
        }
        if let Some(w) = sa.wm {
            op.advance_lwm(w);
        }
        if let Some(w) = sb.wm {
            op.advance_rwm(w);
        }
        op.drain(flush, &mut out.rows);
        if sa.wm.is_some() || sb.wm.is_some() {
            out.wm = op.finalize_wm();
        }
    }

    #[inline]
    fn min_of(a: Option<i64>, b: Option<i64>) -> Option<i64> {
        match (a, b) {
            (Some(x), Some(y)) => Some(if x < y { x } else { y }),
            _ => None,
        }
    }

    /// The queues and watermarks of an outer-aligned pair (binop, cmp,
    /// paired): rows at the same time meet, a lone row goes out once the
    /// other side's watermark has reached it.
    #[derive(Clone, Debug, Default)]
    struct Merge {
        qa: VecDeque<Event>,
        qb: VecDeque<Event>,
        lwm: Option<i64>,
        rwm: Option<i64>,
        cur_wm: Option<i64>,
    }

    impl Merge {
        /// `f(ts, x, y, both, out)`; a missing side is NaN.
        fn drain_with<F: FnMut(i64, f64, f64, bool, &mut Batch)>(&mut self, flush: bool, out: &mut Batch, mut f: F) {
            loop {
                if let (Some(x), Some(y)) = (self.qa.front().cloned(), self.qb.front().cloned()) {
                    if x.ts == y.ts {
                        f(x.ts, x.value, y.value, true, out);
                        update_wm(&mut self.cur_wm, x.ts);
                        self.qa.pop_front();
                        self.qb.pop_front();
                    } else if x.ts < y.ts {
                        f(x.ts, x.value, NAN, false, out);
                        update_wm(&mut self.cur_wm, x.ts);
                        self.qa.pop_front();
                    } else {
                        f(y.ts, NAN, y.value, false, out);
                        update_wm(&mut self.cur_wm, y.ts);
                        self.qb.pop_front();
                    }
                    continue;
                }
                if let Some(x) = self.qa.front().cloned() {
                    if flush || self.rwm.map_or(false, |r| x.ts <= r) {
                        f(x.ts, x.value, NAN, false, out);
                        update_wm(&mut self.cur_wm, x.ts);
                        self.qa.pop_front();
                        continue;
                    }
                }
                if let Some(y) = self.qb.front().cloned() {
                    if flush || self.lwm.map_or(false, |l| y.ts <= l) {
                        f(y.ts, NAN, y.value, false, out);
                        update_wm(&mut self.cur_wm, y.ts);
                        self.qb.pop_front();
                        continue;
                    }
                }
                break;
            }
        }

        fn push_left(&mut self, e: Event) {
            update_wm(&mut self.lwm, e.ts);
            self.qa.push_back(e);
        }
        fn push_right(&mut self, e: Event) {
            update_wm(&mut self.rwm, e.ts);
            self.qb.push_back(e);
        }
        fn finalize_wm(&mut self) -> Option<i64> {
            match min_of(self.lwm, self.rwm) {
                Some(m) => advance_wm(&mut self.cur_wm, Some(m)),
                None => None,
            }
        }
        fn needed_lwm(&self) -> Option<i64> {
            if self.qa.is_empty() {
                self.qb.front().map(|e| e.ts)
            } else {
                None
            }
        }
        fn needed_rwm(&self) -> Option<i64> {
            if self.qb.is_empty() {
                self.qa.front().map(|e| e.ts)
            } else {
                None
            }
        }
    }

    macro_rules! merge_pair_common {
        () => {
            fn push_left(&mut self, e: Event) {
                self.m.push_left(e);
            }
            fn push_right(&mut self, e: Event) {
                self.m.push_right(e);
            }
            fn advance_lwm(&mut self, w: i64) {
                update_wm(&mut self.m.lwm, w);
            }
            fn advance_rwm(&mut self, w: i64) {
                update_wm(&mut self.m.rwm, w);
            }
            fn finalize_wm(&mut self) -> Option<i64> {
                self.m.finalize_wm()
            }
            fn wm(&self) -> Option<i64> {
                self.m.cur_wm
            }
            fn lwm(&self) -> Option<i64> {
                self.m.lwm
            }
            fn rwm(&self) -> Option<i64> {
                self.m.rwm
            }
            fn needed_lwm(&self) -> Option<i64> {
                self.m.needed_lwm()
            }
            fn needed_rwm(&self) -> Option<i64> {
                self.m.needed_rwm()
            }
        };
    }

    #[derive(Clone, Debug)]
    pub struct LiveBinop {
        op: char,
        m: Merge,
    }

    impl LiveBinop {
        pub fn new(op: char) -> Self {
            LiveBinop { op: op, m: Merge::default() }
        }
        pub fn step(&mut self, sa: &StreamSignal, sb: &StreamSignal, flush: bool, out: &mut StreamSignal) {
            pair_step(self, sa, sb, flush, out);
        }
    }

    impl PairOp for LiveBinop {
        merge_pair_common!();
        fn drain(&mut self, flush: bool, out: &mut Batch) {
            let op = self.op;
            self.m.drain_with(flush, out, |ts, x, y, both, out| {
                out.push(Event { ts: ts, value: if both { apply_binop(x, y, op) } else { NAN } });
            });
        }
    }

    #[derive(Clone, Debug)]
    pub struct LiveCmp {
        op: String,
        m: Merge,
    }

    impl LiveCmp {
        pub fn new(op: &str) -> Self {
            LiveCmp { op: op.to_string(), m: Merge::default() }
        }
        pub fn step(&mut self, sa: &StreamSignal, sb: &StreamSignal, flush: bool, out: &mut StreamSignal) {
            pair_step(self, sa, sb, flush, out);
        }
    }

    impl PairOp for LiveCmp {
        merge_pair_common!();
        fn drain(&mut self, flush: bool, out: &mut Batch) {
            let op = &self.op;
            self.m.drain_with(flush, out, |ts, x, y, both, out| {
                out.push(Event { ts: ts, value: if both { cmp_scalar(x, y, op) } else { NAN } });
            });
        }
    }

    #[derive(Clone, Debug)]
    pub struct LivePaired {
        paired: OnlinePaired,
        m: Merge,
    }

    impl LivePaired {
        pub fn new(width_ns: i64, how: &str, min_count: Option<usize>) -> Self {
            LivePaired { paired: OnlinePaired::new(width_ns, how, min_count), m: Merge::default() }
        }
        pub fn step(&mut self, sa: &StreamSignal, sb: &StreamSignal, flush: bool, out: &mut StreamSignal) {
            pair_step(self, sa, sb, flush, out);
        }
    }

    impl PairOp for LivePaired {
        merge_pair_common!();
        fn drain(&mut self, flush: bool, out: &mut Batch) {
            let paired = &mut self.paired;
            self.m.drain_with(flush, out, |ts, x, y, _both, out| {
                paired.push_aligned(ts, x, y, out);
            });
        }
    }

    /// `fill(s, b)`: a missing value of `s` takes `b` at the same time.
    #[derive(Clone, Debug, Default)]
    pub struct LiveFillStream {
        qs: VecDeque<Event>,
        qb: VecDeque<Event>,
        lwm: Option<i64>,
        rwm: Option<i64>,
        cur_wm: Option<i64>,
    }

    impl LiveFillStream {
        pub fn new() -> Self {
            Self::default()
        }
        pub fn step(&mut self, sa: &StreamSignal, sb: &StreamSignal, flush: bool, out: &mut StreamSignal) {
            pair_step(self, sa, sb, flush, out);
        }
    }

    impl PairOp for LiveFillStream {
        fn push_left(&mut self, e: Event) {
            update_wm(&mut self.lwm, e.ts);
            self.qs.push_back(e);
        }
        fn push_right(&mut self, e: Event) {
            update_wm(&mut self.rwm, e.ts);
            self.qb.push_back(e);
        }
        fn advance_lwm(&mut self, w: i64) {
            update_wm(&mut self.lwm, w);
        }
        fn advance_rwm(&mut self, w: i64) {
            update_wm(&mut self.rwm, w);
        }
        fn drain(&mut self, flush: bool, out: &mut Batch) {
            while let Some(x) = self.qs.front().cloned() {
                if !x.value.is_nan() {
                    let t = x.ts;
                    out.push(x);
                    update_wm(&mut self.cur_wm, t);
                    self.qs.pop_front();
                    while self.qb.front().map_or(false, |b| b.ts <= t) {
                        self.qb.pop_front();
                    }
                } else {
                    if !flush && self.rwm.map_or(true, |r| r < x.ts) {
                        break;
                    }
                    let t = x.ts;
                    self.qs.pop_front();
                    while self.qb.front().map_or(false, |b| b.ts < t) {
                        self.qb.pop_front();
                    }
                    let mut v = NAN;
                    if let Some(b) = self.qb.front().cloned() {
                        if b.ts == t {
                            v = b.value;
                            self.qb.pop_front();
                        }
                    }
                    out.push(Event { ts: t, value: v });
                    update_wm(&mut self.cur_wm, t);
                }
            }
        }
        fn finalize_wm(&mut self) -> Option<i64> {
            match min_of(self.lwm, self.rwm) {
                Some(m) => advance_wm(&mut self.cur_wm, Some(m)),
                None => None,
            }
        }
        fn wm(&self) -> Option<i64> {
            self.cur_wm
        }
        fn lwm(&self) -> Option<i64> {
            self.lwm
        }
        fn rwm(&self) -> Option<i64> {
            self.rwm
        }
        fn needed_lwm(&self) -> Option<i64> {
            None
        }
        fn needed_rwm(&self) -> Option<i64> {
            self.qs.front().map(|e| e.ts)
        }
    }

    /// Backward `asof(a, b)`: at each time of `a`, the latest `b` at or
    /// before it.
    #[derive(Clone, Debug)]
    pub struct LiveAsof {
        qa: VecDeque<i64>,
        qb: VecDeque<Event>,
        has_last: bool,
        last_val: f64,
        lwm: Option<i64>,
        rwm: Option<i64>,
        cur_wm: Option<i64>,
    }

    impl LiveAsof {
        pub fn new() -> Self {
            LiveAsof {
                qa: VecDeque::new(),
                qb: VecDeque::new(),
                has_last: false,
                last_val: NAN,
                lwm: None,
                rwm: None,
                cur_wm: None,
            }
        }
        pub fn step(&mut self, sa: &StreamSignal, sb: &StreamSignal, flush: bool, out: &mut StreamSignal) {
            pair_step(self, sa, sb, flush, out);
        }
    }

    impl Default for LiveAsof {
        fn default() -> Self {
            Self::new()
        }
    }

    impl PairOp for LiveAsof {
        fn push_left(&mut self, e: Event) {
            update_wm(&mut self.lwm, e.ts);
            self.qa.push_back(e.ts);
        }
        fn push_right(&mut self, e: Event) {
            update_wm(&mut self.rwm, e.ts);
            self.qb.push_back(e);
        }
        fn advance_lwm(&mut self, w: i64) {
            update_wm(&mut self.lwm, w);
        }
        fn advance_rwm(&mut self, w: i64) {
            update_wm(&mut self.rwm, w);
        }
        fn drain(&mut self, flush: bool, out: &mut Batch) {
            while let Some(ta) = self.qa.front().cloned() {
                if !flush && self.rwm.map_or(true, |r| r < ta) {
                    break;
                }
                self.qa.pop_front();
                while let Some(b) = self.qb.front().cloned() {
                    if b.ts > ta {
                        break;
                    }
                    self.last_val = b.value;
                    self.has_last = true;
                    self.qb.pop_front();
                }
                out.push(Event { ts: ta, value: if self.has_last { self.last_val } else { NAN } });
                update_wm(&mut self.cur_wm, ta);
            }
        }
        fn finalize_wm(&mut self) -> Option<i64> {
            match min_of(self.lwm, self.rwm) {
                Some(m) => advance_wm(&mut self.cur_wm, Some(m)),
                None => None,
            }
        }
        fn wm(&self) -> Option<i64> {
            self.cur_wm
        }
        fn lwm(&self) -> Option<i64> {
            self.lwm
        }
        fn rwm(&self) -> Option<i64> {
            self.rwm
        }
        fn needed_lwm(&self) -> Option<i64> {
            None
        }
        fn needed_rwm(&self) -> Option<i64> {
            self.qa.front().cloned()
        }
    }

    // ------------------------------------------------------------------
    // Panel-panel and panel-stream binary operators with lazy watermarks
    // ------------------------------------------------------------------
    #[derive(Clone, Debug)]
    struct PairEntry<Op> {
        sym: SymId,
        op: Op,
        seen_lgen: u64,
        seen_rgen: u64,
        touched: bool,
        in_lagging: bool,
        in_wait_l: bool,
        in_wait_r: bool,
    }

    fn drain_pair_entry<Op: PairOp>(ent: &mut PairEntry<Op>, tmp: &mut Batch, flush: bool, out: &mut PanelSignal) {
        tmp.clear();
        ent.op.drain(flush, tmp);
        for ev in tmp.iter() {
            out.rows.push(PanelEvent { sym: ent.sym, ts: ev.ts, value: ev.value });
        }
    }

    const NO_NEED: i64 = i64::MAX;

    #[derive(Clone, Debug)]
    pub struct PanelPair<Op> {
        proto: Op,
        sym_to_slot: Vec<i32>,
        entries: Vec<PairEntry<Op>>,
        touched_slots: Vec<usize>,
        lagging_slots: Vec<usize>,
        wait_l_slots: Vec<usize>,
        wait_r_slots: Vec<usize>,
        min_need_l: i64,
        min_need_r: i64,
        lwm: Option<i64>,
        rwm: Option<i64>,
        cur_wm: Option<i64>,
        lgen: u64,
        rgen: u64,
        tmp_out: Batch,
    }

    impl<Op: PairOp> PanelPair<Op> {
        pub fn new(proto: Op) -> Self {
            PanelPair {
                proto: proto,
                sym_to_slot: Vec::new(),
                entries: Vec::new(),
                touched_slots: Vec::new(),
                lagging_slots: Vec::new(),
                wait_l_slots: Vec::new(),
                wait_r_slots: Vec::new(),
                min_need_l: NO_NEED,
                min_need_r: NO_NEED,
                lwm: None,
                rwm: None,
                cur_wm: None,
                lgen: 0,
                rgen: 0,
                tmp_out: Vec::new(),
            }
        }

        pub fn step(&mut self, sa: &PanelSignal, sb: &PanelSignal, flush: bool, syms: &SymTable, out: &mut PanelSignal) {
            out.clear();
            if sa.is_empty() && sb.is_empty() && !flush {
                return;
            }

            if !sa.rows.is_empty() || !sb.rows.is_empty() {
                for e in &sa.rows {
                    let slot = self.get_or_create(e.sym, true);
                    self.entries[slot].op.push_left(Event { ts: e.ts, value: e.value });
                    self.mark_touched(slot);
                }
                for e in &sb.rows {
                    let slot = self.get_or_create(e.sym, true);
                    self.entries[slot].op.push_right(Event { ts: e.ts, value: e.value });
                    self.mark_touched(slot);
                }
                let mut touched = ::std::mem::replace(&mut self.touched_slots, Vec::new());
                for &slot in &touched {
                    self.entries[slot].touched = false;
                    drain_pair_entry(&mut self.entries[slot], &mut self.tmp_out, false, out);
                    self.refresh_tracking(slot);
                }
                touched.clear();
                self.touched_slots = touched;
            }

            if sa.wm.is_some() || sb.wm.is_some() {
                if let Some(w) = sa.wm {
                    update_wm(&mut self.lwm, w);
                    self.lgen += 1;
                }
                if let Some(w) = sb.wm {
                    update_wm(&mut self.rwm, w);
                    self.rgen += 1;
                }

                if !self.lagging_slots.is_empty() {
                    let mut write = 0;
                    for i in 0..self.lagging_slots.len() {
                        let slot = self.lagging_slots[i];
                        self.catch_up_and_drain(slot, out);
                        if self.is_lagging(slot) {
                            self.lagging_slots[write] = slot;
                            write += 1;
                        } else {
                            self.entries[slot].in_lagging = false;
                        }
                        self.refresh_wait(slot);
                    }
                    self.lagging_slots.truncate(write);
                }

                if sa.wm.is_some() && self.lwm.unwrap() >= self.min_need_l {
                    self.min_need_l = NO_NEED;
                    let mut write = 0;
                    for i in 0..self.wait_l_slots.len() {
                        let slot = self.wait_l_slots[i];
                        self.catch_up_and_drain(slot, out);
                        if let Some(nl) = self.entries[slot].op.needed_lwm() {
                            if nl < self.min_need_l {
                                self.min_need_l = nl;
                            }
                            self.wait_l_slots[write] = slot;
                            write += 1;
                        } else {
                            self.entries[slot].in_wait_l = false;
                        }
                    }
                    self.wait_l_slots.truncate(write);
                }

                if sb.wm.is_some() && self.rwm.unwrap() >= self.min_need_r {
                    self.min_need_r = NO_NEED;
                    let mut write = 0;
                    for i in 0..self.wait_r_slots.len() {
                        let slot = self.wait_r_slots[i];
                        self.catch_up_and_drain(slot, out);
                        if let Some(nr) = self.entries[slot].op.needed_rwm() {
                            if nr < self.min_need_r {
                                self.min_need_r = nr;
                            }
                            self.wait_r_slots[write] = slot;
                            write += 1;
                        } else {
                            self.entries[slot].in_wait_r = false;
                        }
                    }
                    self.wait_r_slots.truncate(write);
                }

                if let Some(mut b) = min_of(self.lwm, self.rwm) {
                    let mut bound = Some(b);
                    for &slot in &self.lagging_slots {
                        match self.entries[slot].op.wm() {
                            None => {
                                bound = None;
                                break;
                            }
                            Some(w) => {
                                if w < b {
                                    b = w;
                                    bound = Some(b);
                                }
                            }
                        }
                    }
                    out.wm = advance_wm(&mut self.cur_wm, bound);
                }
            }

            if flush && !self.entries.is_empty() {
                let order = {
                    let entries = &self.entries;
                    by_name(entries.len(), syms, |i| entries[i].sym)
                };
                for idx in order {
                    drain_pair_entry(&mut self.entries[idx], &mut self.tmp_out, true, out);
                }
            }
        }

        fn is_lagging(&self, slot: usize) -> bool {
            let ent = &self.entries[slot];
            let (ow, ol, or) = (ent.op.wm(), ent.op.lwm(), ent.op.rwm());
            if ow.is_none() || ol.is_none() || or.is_none() {
                return true;
            }
            if let Some(l) = self.lwm {
                if ent.seen_lgen == self.lgen && ol.unwrap() < l {
                    return true;
                }
            }
            if let Some(r) = self.rwm {
                if ent.seen_rgen == self.rgen && or.unwrap() < r {
                    return true;
                }
            }
            false
        }

        fn catch_up_wm_only(&mut self, slot: usize) {
            let (lgen, rgen, lwm, rwm) = (self.lgen, self.rgen, self.lwm, self.rwm);
            let ent = &mut self.entries[slot];
            let mut moved = false;
            if ent.seen_lgen < lgen {
                ent.op.advance_lwm(lwm.unwrap());
                ent.seen_lgen = lgen;
                moved = true;
            }
            if ent.seen_rgen < rgen {
                ent.op.advance_rwm(rwm.unwrap());
                ent.seen_rgen = rgen;
                moved = true;
            }
            if moved {
                ent.op.finalize_wm();
            }
        }

        fn catch_up_and_drain(&mut self, slot: usize, out: &mut PanelSignal) {
            let (lgen, rgen, lwm, rwm) = (self.lgen, self.rgen, self.lwm, self.rwm);
            let ent = &mut self.entries[slot];
            let mut moved = false;
            if ent.seen_lgen < lgen {
                ent.op.advance_lwm(lwm.unwrap());
                ent.seen_lgen = lgen;
                moved = true;
            }
            if ent.seen_rgen < rgen {
                ent.op.advance_rwm(rwm.unwrap());
                ent.seen_rgen = rgen;
                moved = true;
            }
            if moved {
                drain_pair_entry(ent, &mut self.tmp_out, false, out);
                ent.op.finalize_wm();
            }
        }

        fn refresh_wait(&mut self, slot: usize) {
            if let Some(nl) = self.entries[slot].op.needed_lwm() {
                if nl < self.min_need_l {
                    self.min_need_l = nl;
                }
                if !self.entries[slot].in_wait_l {
                    self.entries[slot].in_wait_l = true;
                    self.wait_l_slots.push(slot);
                }
            }
            if let Some(nr) = self.entries[slot].op.needed_rwm() {
                if nr < self.min_need_r {
                    self.min_need_r = nr;
                }
                if !self.entries[slot].in_wait_r {
                    self.entries[slot].in_wait_r = true;
                    self.wait_r_slots.push(slot);
                }
            }
        }

        fn refresh_tracking(&mut self, slot: usize) {
            if self.is_lagging(slot) && !self.entries[slot].in_lagging {
                self.entries[slot].in_lagging = true;
                self.lagging_slots.push(slot);
            }
            self.refresh_wait(slot);
        }

        fn get_or_create(&mut self, sym: SymId, catch_existing: bool) -> usize {
            match slot_of(&mut self.sym_to_slot, sym) {
                Some(s) => {
                    if catch_existing {
                        self.catch_up_wm_only(s);
                    }
                    s
                }
                None => {
                    let s = self.entries.len();
                    self.sym_to_slot[sym as usize] = s as i32;
                    self.entries.push(PairEntry {
                        sym: sym,
                        op: self.proto.clone(),
                        seen_lgen: self.lgen,
                        seen_rgen: self.rgen,
                        touched: false,
                        in_lagging: false,
                        in_wait_l: false,
                        in_wait_r: false,
                    });
                    s
                }
            }
        }

        fn mark_touched(&mut self, slot: usize) {
            if !self.entries[slot].touched {
                self.entries[slot].touched = true;
                self.touched_slots.push(slot);
            }
        }
    }

    #[derive(Clone, Debug)]
    struct AsofEntry {
        sym: SymId,
        pending_a: VecDeque<i64>,
        b_pos: usize,
        has_last: bool,
        last_val: f64,
        lwm: Option<i64>,
        op_wm: Option<i64>,
        seen_pgen: u64,
        seen_sgen: u64,
        in_lagging: bool,
        in_wait_r: bool,
    }

    fn drain_asof_entry(ent: &mut AsofEntry, history: &[Event], swm: Option<i64>, flush: bool, out: &mut PanelSignal) {
        while let Some(ta) = ent.pending_a.front().cloned() {
            if !flush && swm.map_or(true, |s| s < ta) {
                break;
            }
            ent.pending_a.pop_front();
            while ent.b_pos < history.len() && history[ent.b_pos].ts <= ta {
                ent.last_val = history[ent.b_pos].value;
                ent.has_last = true;
                ent.b_pos += 1;
            }
            out.rows.push(PanelEvent { sym: ent.sym, ts: ta, value: if ent.has_last { ent.last_val } else { NAN } });
            update_wm(&mut ent.op_wm, ta);
        }
    }

    /// Backward `asof(panel, stream)`, all symbols sharing one stream
    /// history.
    #[derive(Clone, Debug)]
    pub struct PanelStreamAsof {
        history: Vec<Event>,
        sym_to_slot: Vec<i32>,
        entries: Vec<AsofEntry>,
        lagging_slots: Vec<usize>,
        wait_r_slots: Vec<usize>,
        min_need_r: i64,
        pwm: Option<i64>,
        swm: Option<i64>,
        cur_wm: Option<i64>,
        pgen: u64,
        sgen: u64,
    }

    impl Default for PanelStreamAsof {
        fn default() -> Self {
            Self::new()
        }
    }

    impl PanelStreamAsof {
        pub fn new() -> Self {
            PanelStreamAsof {
                history: Vec::new(),
                sym_to_slot: Vec::new(),
                entries: Vec::new(),
                lagging_slots: Vec::new(),
                wait_r_slots: Vec::new(),
                min_need_r: NO_NEED,
                pwm: None,
                swm: None,
                cur_wm: None,
                pgen: 0,
                sgen: 0,
            }
        }

        pub fn step(&mut self, sp: &PanelSignal, ss: &StreamSignal, flush: bool, syms: &SymTable, out: &mut PanelSignal) {
            out.clear();
            if sp.is_empty() && ss.is_empty() && !flush {
                return;
            }

            if !ss.rows.is_empty() {
                for e in &ss.rows {
                    update_wm(&mut self.swm, e.ts);
                    self.history.push(*e);
                }
                if self.swm.map_or(false, |s| s >= self.min_need_r) {
                    self.drain_wait_r(out);
                }
            }

            if !sp.rows.is_empty() {
                for e in &sp.rows {
                    let slot = self.get_or_create(e.sym);
                    {
                        let ent = &mut self.entries[slot];
                        update_wm(&mut ent.lwm, e.ts);
                        ent.pending_a.push_back(e.ts);
                        drain_asof_entry(ent, &self.history, self.swm, false, out);
                    }
                    self.refresh_tracking(slot);
                }
            }

            if sp.wm.is_some() || ss.wm.is_some() {
                if let Some(w) = sp.wm {
                    update_wm(&mut self.pwm, w);
                    self.pgen += 1;
                }
                if let Some(w) = ss.wm {
                    update_wm(&mut self.swm, w);
                    self.sgen += 1;
                }

                if !self.lagging_slots.is_empty() {
                    let mut write = 0;
                    for i in 0..self.lagging_slots.len() {
                        let slot = self.lagging_slots[i];
                        self.catch_up_and_drain(slot, out);
                        if self.is_lagging(slot) {
                            self.lagging_slots[write] = slot;
                            write += 1;
                        } else {
                            self.entries[slot].in_lagging = false;
                        }
                        self.refresh_wait_r(slot);
                    }
                    self.lagging_slots.truncate(write);
                }

                if ss.wm.is_some() && self.swm.map_or(false, |s| s >= self.min_need_r) {
                    self.drain_wait_r(out);
                }

                if let Some(mut b) = min_of(self.pwm, self.swm) {
                    let mut bound = Some(b);
                    for &slot in &self.lagging_slots {
                        match self.entries[slot].op_wm {
                            None => {
                                bound = None;
                                break;
                            }
                            Some(w) => {
                                if w < b {
                                    b = w;
                                    bound = Some(b);
                                }
                            }
                        }
                    }
                    out.wm = advance_wm(&mut self.cur_wm, bound);
                }
            }

            if flush && !self.entries.is_empty() {
                let order = {
                    let entries = &self.entries;
                    by_name(entries.len(), syms, |i| entries[i].sym)
                };
                for idx in order {
                    drain_asof_entry(&mut self.entries[idx], &self.history, self.swm, true, out);
                }
            }
        }

        fn is_lagging(&self, slot: usize) -> bool {
            let ent = &self.entries[slot];
            if ent.op_wm.is_none() || ent.lwm.is_none() || self.swm.is_none() {
                return true;
            }
            if let Some(p) = self.pwm {
                if ent.seen_pgen == self.pgen && ent.lwm.unwrap() < p {
                    return true;
                }
            }
            false
        }

        fn catch_up_wm_only(&mut self, slot: usize) {
            let (pgen, sgen, pwm, swm) = (self.pgen, self.sgen, self.pwm, self.swm);
            let ent = &mut self.entries[slot];
            let mut moved = false;
            if ent.seen_pgen < pgen {
                update_wm(&mut ent.lwm, pwm.unwrap());
                ent.seen_pgen = pgen;
                moved = true;
            }
            if ent.seen_sgen < sgen {
                ent.seen_sgen = sgen;
                moved = true;
            }
            if moved {
                if let Some(m) = min_of(ent.lwm, swm) {
                    update_wm(&mut ent.op_wm, m);
                }
            }
        }

        fn catch_up_and_drain(&mut self, slot: usize, out: &mut PanelSignal) {
            let (pgen, sgen, pwm, swm) = (self.pgen, self.sgen, self.pwm, self.swm);
            let ent = &mut self.entries[slot];
            let mut moved = false;
            if ent.seen_pgen < pgen {
                update_wm(&mut ent.lwm, pwm.unwrap());
                ent.seen_pgen = pgen;
                moved = true;
            }
            if ent.seen_sgen < sgen {
                ent.seen_sgen = sgen;
                moved = true;
            }
            if moved {
                drain_asof_entry(ent, &self.history, swm, false, out);
                if let Some(m) = min_of(ent.lwm, swm) {
                    update_wm(&mut ent.op_wm, m);
                }
            }
        }

        fn drain_wait_r(&mut self, out: &mut PanelSignal) {
            self.min_need_r = NO_NEED;
            let mut write = 0;
            for i in 0..self.wait_r_slots.len() {
                let slot = self.wait_r_slots[i];
                self.catch_up_wm_only(slot);
                let ent = &mut self.entries[slot];
                drain_asof_entry(ent, &self.history, self.swm, false, out);
                if let Some(&front) = ent.pending_a.front() {
                    if front < self.min_need_r {
                        self.min_need_r = front;
                    }
                    self.wait_r_slots[write] = slot;
                    write += 1;
                } else {
                    ent.in_wait_r = false;
                }
            }
            self.wait_r_slots.truncate(write);
        }

        fn refresh_wait_r(&mut self, slot: usize) {
            if let Some(&front) = self.entries[slot].pending_a.front() {
                if front < self.min_need_r {
                    self.min_need_r = front;
                }
                if !self.entries[slot].in_wait_r {
                    self.entries[slot].in_wait_r = true;
                    self.wait_r_slots.push(slot);
                }
            }
        }

        fn refresh_tracking(&mut self, slot: usize) {
            if self.is_lagging(slot) && !self.entries[slot].in_lagging {
                self.entries[slot].in_lagging = true;
                self.lagging_slots.push(slot);
            }
            self.refresh_wait_r(slot);
        }

        fn get_or_create(&mut self, sym: SymId) -> usize {
            match slot_of(&mut self.sym_to_slot, sym) {
                Some(s) => {
                    self.catch_up_wm_only(s);
                    s
                }
                None => {
                    let s = self.entries.len();
                    self.sym_to_slot[sym as usize] = s as i32;
                    self.entries.push(AsofEntry {
                        sym: sym,
                        pending_a: VecDeque::new(),
                        b_pos: 0,
                        has_last: false,
                        last_val: NAN,
                        lwm: None,
                        op_wm: None,
                        seen_pgen: self.pgen,
                        seen_sgen: self.sgen,
                        in_lagging: false,
                        in_wait_r: false,
                    });
                    s
                }
            }
        }
    }

    #[derive(Clone, Debug)]
    struct PsEntry<Op> {
        sym: SymId,
        first_ts: i64,
        op: Op,
        seen_pgen: u64,
        seen_sgen: u64,
        touched: bool,
        in_lagging: bool,
        in_wait_p: bool,
        in_wait_s: bool,
    }

    fn drain_ps_entry<Op: PairOp>(ent: &mut PsEntry<Op>, tmp: &mut Batch, flush: bool, out: &mut PanelSignal) {
        tmp.clear();
        ent.op.drain(flush, tmp);
        for ev in tmp.iter() {
            out.rows.push(PanelEvent { sym: ent.sym, ts: ev.ts, value: ev.value });
        }
    }

    #[inline]
    fn push_panel_side<Op: PairOp>(stream_left: bool, op: &mut Op, e: Event) {
        if stream_left {
            op.push_right(e)
        } else {
            op.push_left(e)
        }
    }
    #[inline]
    fn push_stream_side<Op: PairOp>(stream_left: bool, op: &mut Op, e: Event) {
        if stream_left {
            op.push_left(e)
        } else {
            op.push_right(e)
        }
    }
    #[inline]
    fn advance_panel_side<Op: PairOp>(stream_left: bool, op: &mut Op, w: i64) {
        if stream_left {
            op.advance_rwm(w)
        } else {
            op.advance_lwm(w)
        }
    }
    #[inline]
    fn advance_stream_side<Op: PairOp>(stream_left: bool, op: &mut Op, w: i64) {
        if stream_left {
            op.advance_lwm(w)
        } else {
            op.advance_rwm(w)
        }
    }

    /// A panel with a stream (`panel - stream`, `fill(panel, stream)`,
    /// `paired(stream, panel)`, ...), one pair operator per symbol; a new
    /// symbol replays the stream history first.
    #[derive(Clone, Debug)]
    pub struct PanelStreamPair<Op> {
        proto: Op,
        reads: bool,
        stream_left: bool,
        history: Vec<Event>,
        sym_to_slot: Vec<i32>,
        entries: Vec<PsEntry<Op>>,
        touched_slots: Vec<usize>,
        lagging_slots: Vec<usize>,
        wait_p_slots: Vec<usize>,
        wait_s_slots: Vec<usize>,
        min_need_p: i64,
        min_need_s: i64,
        pwm: Option<i64>,
        swm: Option<i64>,
        cur_wm: Option<i64>,
        pgen: u64,
        sgen: u64,
        tmp_out: Batch,
    }

    impl<Op: PairOp> PanelStreamPair<Op> {
        pub fn new(proto: Op, reads: bool, stream_left: bool) -> Self {
            PanelStreamPair {
                proto: proto,
                reads: reads,
                stream_left: stream_left,
                history: Vec::new(),
                sym_to_slot: Vec::new(),
                entries: Vec::new(),
                touched_slots: Vec::new(),
                lagging_slots: Vec::new(),
                wait_p_slots: Vec::new(),
                wait_s_slots: Vec::new(),
                min_need_p: NO_NEED,
                min_need_s: NO_NEED,
                pwm: None,
                swm: None,
                cur_wm: None,
                pgen: 0,
                sgen: 0,
                tmp_out: Vec::new(),
            }
        }

        fn panel_side_wm(&self, op: &Op) -> Option<i64> {
            if self.stream_left {
                op.rwm()
            } else {
                op.lwm()
            }
        }
        fn stream_side_wm(&self, op: &Op) -> Option<i64> {
            if self.stream_left {
                op.lwm()
            } else {
                op.rwm()
            }
        }
        fn needed_panel_wm(&self, op: &Op) -> Option<i64> {
            if self.stream_left {
                op.needed_rwm()
            } else {
                op.needed_lwm()
            }
        }
        fn needed_stream_wm(&self, op: &Op) -> Option<i64> {
            if self.stream_left {
                op.needed_lwm()
            } else {
                op.needed_rwm()
            }
        }

        pub fn step(&mut self, sp: &PanelSignal, ss: &StreamSignal, flush: bool, syms: &SymTable, out: &mut PanelSignal) {
            out.clear();
            if sp.is_empty() && ss.is_empty() && !flush {
                return;
            }
            let sl = self.stream_left;

            if !ss.rows.is_empty() {
                for e in &ss.rows {
                    update_wm(&mut self.swm, e.ts);
                    self.history.push(*e);
                }
                for slot in 0..self.entries.len() {
                    self.catch_up_wm_only(slot);
                    let mut pushed = false;
                    {
                        let reads = self.reads;
                        let ent = &mut self.entries[slot];
                        for e in &ss.rows {
                            if reads || e.ts >= ent.first_ts {
                                push_stream_side(sl, &mut ent.op, *e);
                                pushed = true;
                            }
                        }
                        if pushed {
                            drain_ps_entry(ent, &mut self.tmp_out, false, out);
                        }
                    }
                    if pushed {
                        self.refresh_tracking(slot);
                    }
                }
            }

            if !sp.rows.is_empty() {
                for e in &sp.rows {
                    let slot = self.get_or_create(e.sym, e.ts);
                    push_panel_side(sl, &mut self.entries[slot].op, Event { ts: e.ts, value: e.value });
                    self.mark_touched(slot);
                }
                let mut touched = ::std::mem::replace(&mut self.touched_slots, Vec::new());
                for &slot in &touched {
                    self.entries[slot].touched = false;
                    drain_ps_entry(&mut self.entries[slot], &mut self.tmp_out, false, out);
                    self.refresh_tracking(slot);
                }
                touched.clear();
                self.touched_slots = touched;
            }

            if sp.wm.is_some() || ss.wm.is_some() {
                if let Some(w) = sp.wm {
                    update_wm(&mut self.pwm, w);
                    self.pgen += 1;
                }
                if let Some(w) = ss.wm {
                    update_wm(&mut self.swm, w);
                    self.sgen += 1;
                }

                if !self.lagging_slots.is_empty() {
                    let mut write = 0;
                    for i in 0..self.lagging_slots.len() {
                        let slot = self.lagging_slots[i];
                        self.catch_up_and_drain(slot, out);
                        if self.is_lagging(slot) {
                            self.lagging_slots[write] = slot;
                            write += 1;
                        } else {
                            self.entries[slot].in_lagging = false;
                        }
                        self.refresh_wait(slot);
                    }
                    self.lagging_slots.truncate(write);
                }

                if sp.wm.is_some() && self.pwm.unwrap() >= self.min_need_p {
                    self.min_need_p = NO_NEED;
                    let mut write = 0;
                    for i in 0..self.wait_p_slots.len() {
                        let slot = self.wait_p_slots[i];
                        self.catch_up_and_drain(slot, out);
                        if let Some(np) = self.needed_panel_wm(&self.entries[slot].op) {
                            if np < self.min_need_p {
                                self.min_need_p = np;
                            }
                            self.wait_p_slots[write] = slot;
                            write += 1;
                        } else {
                            self.entries[slot].in_wait_p = false;
                        }
                    }
                    self.wait_p_slots.truncate(write);
                }

                if ss.wm.is_some() && self.swm.unwrap() >= self.min_need_s {
                    self.min_need_s = NO_NEED;
                    let mut write = 0;
                    for i in 0..self.wait_s_slots.len() {
                        let slot = self.wait_s_slots[i];
                        self.catch_up_and_drain(slot, out);
                        if let Some(ns) = self.needed_stream_wm(&self.entries[slot].op) {
                            if ns < self.min_need_s {
                                self.min_need_s = ns;
                            }
                            self.wait_s_slots[write] = slot;
                            write += 1;
                        } else {
                            self.entries[slot].in_wait_s = false;
                        }
                    }
                    self.wait_s_slots.truncate(write);
                }

                if let Some(mut b) = min_of(self.pwm, self.swm) {
                    let mut bound = Some(b);
                    for &slot in &self.lagging_slots {
                        match self.entries[slot].op.wm() {
                            None => {
                                bound = None;
                                break;
                            }
                            Some(w) => {
                                if w < b {
                                    b = w;
                                    bound = Some(b);
                                }
                            }
                        }
                    }
                    out.wm = advance_wm(&mut self.cur_wm, bound);
                }
            }

            if flush && !self.entries.is_empty() {
                let order = {
                    let entries = &self.entries;
                    by_name(entries.len(), syms, |i| entries[i].sym)
                };
                for idx in order {
                    drain_ps_entry(&mut self.entries[idx], &mut self.tmp_out, true, out);
                }
            }
        }

        fn is_lagging(&self, slot: usize) -> bool {
            let ent = &self.entries[slot];
            if ent.op.wm().is_none() || ent.op.lwm().is_none() || ent.op.rwm().is_none() {
                return true;
            }
            let pw = self.panel_side_wm(&ent.op).unwrap();
            let sw = self.stream_side_wm(&ent.op).unwrap();
            if let Some(p) = self.pwm {
                if ent.seen_pgen == self.pgen && pw < p {
                    return true;
                }
            }
            if let Some(s) = self.swm {
                if ent.seen_sgen == self.sgen && sw < s {
                    return true;
                }
            }
            false
        }

        fn catch_up_wm_only(&mut self, slot: usize) {
            let (sl, pgen, sgen, pwm, swm) = (self.stream_left, self.pgen, self.sgen, self.pwm, self.swm);
            let ent = &mut self.entries[slot];
            let mut moved = false;
            if ent.seen_pgen < pgen {
                advance_panel_side(sl, &mut ent.op, pwm.unwrap());
                ent.seen_pgen = pgen;
                moved = true;
            }
            if ent.seen_sgen < sgen {
                advance_stream_side(sl, &mut ent.op, swm.unwrap());
                ent.seen_sgen = sgen;
                moved = true;
            }
            if moved {
                ent.op.finalize_wm();
            }
        }

        fn catch_up_and_drain(&mut self, slot: usize, out: &mut PanelSignal) {
            let (sl, pgen, sgen, pwm, swm) = (self.stream_left, self.pgen, self.sgen, self.pwm, self.swm);
            let ent = &mut self.entries[slot];
            let mut moved = false;
            if ent.seen_pgen < pgen {
                advance_panel_side(sl, &mut ent.op, pwm.unwrap());
                ent.seen_pgen = pgen;
                moved = true;
            }
            if ent.seen_sgen < sgen {
                advance_stream_side(sl, &mut ent.op, swm.unwrap());
                ent.seen_sgen = sgen;
                moved = true;
            }
            if moved {
                drain_ps_entry(ent, &mut self.tmp_out, false, out);
                ent.op.finalize_wm();
            }
        }

        fn refresh_wait(&mut self, slot: usize) {
            if let Some(np) = self.needed_panel_wm(&self.entries[slot].op) {
                if np < self.min_need_p {
                    self.min_need_p = np;
                }
                if !self.entries[slot].in_wait_p {
                    self.entries[slot].in_wait_p = true;
                    self.wait_p_slots.push(slot);
                }
            }
            if let Some(ns) = self.needed_stream_wm(&self.entries[slot].op) {
                if ns < self.min_need_s {
                    self.min_need_s = ns;
                }
                if !self.entries[slot].in_wait_s {
                    self.entries[slot].in_wait_s = true;
                    self.wait_s_slots.push(slot);
                }
            }
        }

        fn refresh_tracking(&mut self, slot: usize) {
            if self.is_lagging(slot) && !self.entries[slot].in_lagging {
                self.entries[slot].in_lagging = true;
                self.lagging_slots.push(slot);
            }
            self.refresh_wait(slot);
        }

        fn get_or_create(&mut self, sym: SymId, first_ts: i64) -> usize {
            match slot_of(&mut self.sym_to_slot, sym) {
                Some(s) => {
                    self.catch_up_wm_only(s);
                    s
                }
                None => {
                    let s = self.entries.len();
                    self.sym_to_slot[sym as usize] = s as i32;
                    self.entries.push(PsEntry {
                        sym: sym,
                        first_ts: first_ts,
                        op: self.proto.clone(),
                        seen_pgen: self.pgen,
                        seen_sgen: self.sgen,
                        touched: false,
                        in_lagging: false,
                        in_wait_p: false,
                        in_wait_s: false,
                    });
                    let sl = self.stream_left;
                    let ent = &mut self.entries[s];
                    if !self.history.is_empty() {
                        let start = if self.reads { 0 } else { self.history.partition_point(|e| e.ts < first_ts) };
                        for e in &self.history[start..] {
                            push_stream_side(sl, &mut ent.op, *e);
                        }
                    }
                    if let Some(w) = self.swm {
                        advance_stream_side(sl, &mut ent.op, w);
                    }
                    s
                }
            }
        }

        fn mark_touched(&mut self, slot: usize) {
            if !self.entries[slot].touched {
                self.entries[slot].touched = true;
                self.touched_slots.push(slot);
            }
        }
    }

    // ------------------------------------------------------------------
    // Cross-sectional operators: LiveTop, LiveAcrossStream, LiveAcrossPanel
    // ------------------------------------------------------------------
    type RowVec = Vec<(SymId, f64)>;
    type MemVec = Vec<SymId>;

    /// The `n` largest values of each bar, released once the watermark has
    /// reached the bar.
    #[derive(Clone, Debug)]
    pub struct LiveTop {
        n: usize,
        by_ts: BTreeMap<i64, RowVec>,
        pool: Vec<RowVec>,
        cur_wm: Option<i64>,
    }

    impl LiveTop {
        pub fn new(n: usize) -> Self {
            LiveTop { n: n, by_ts: BTreeMap::new(), pool: Vec::new(), cur_wm: None }
        }

        fn emit_bar(n: usize, syms: &SymTable, t: i64, mut row: RowVec, out: &mut UniverseSignal, pool: &mut Vec<RowVec>) {
            if n > 0 && !row.is_empty() {
                row.sort_by(|a, b| {
                    if a.1 != b.1 {
                        if a.1 > b.1 {
                            ::std::cmp::Ordering::Less
                        } else {
                            ::std::cmp::Ordering::Greater
                        }
                    } else {
                        syms.name(a.0).cmp(syms.name(b.0))
                    }
                });
                let k = if n < row.len() { n } else { row.len() };
                for item in row.iter().take(k) {
                    out.rows.push(UniverseEvent { sym: item.0, ts: t });
                }
            }
            row.clear();
            pool.push(row);
        }

        pub fn step(&mut self, sp: &PanelSignal, flush: bool, syms: &SymTable, out: &mut UniverseSignal) {
            out.clear();
            if sp.is_empty() && !flush {
                return;
            }

            for e in &sp.rows {
                if !e.value.is_nan() {
                    if !self.by_ts.contains_key(&e.ts) {
                        let v = self.pool.pop().unwrap_or_default();
                        self.by_ts.insert(e.ts, v);
                    }
                    self.by_ts.get_mut(&e.ts).unwrap().push((e.sym, e.value));
                }
            }

            if flush {
                let all = ::std::mem::replace(&mut self.by_ts, BTreeMap::new());
                for (t, row) in all {
                    Self::emit_bar(self.n, syms, t, row, out, &mut self.pool);
                }
            } else if let Some(wm_ns) = sp.wm {
                loop {
                    let t = match self.by_ts.keys().next() {
                        Some(&t) if t <= wm_ns => t,
                        _ => break,
                    };
                    let row = self.by_ts.remove(&t).unwrap();
                    Self::emit_bar(self.n, syms, t, row, out, &mut self.pool);
                }
            }

            out.wm = advance_wm(&mut self.cur_wm, sp.wm);
        }
    }

    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    enum AcrossAgg {
        Count,
        Sum,
        Mean,
        Demean,
        Zscore,
        Rank,
        Other,
    }

    fn parse_across_agg(how: &str) -> AcrossAgg {
        match how {
            "count" => AcrossAgg::Count,
            "sum" => AcrossAgg::Sum,
            "mean" => AcrossAgg::Mean,
            "demean" => AcrossAgg::Demean,
            "zscore" => AcrossAgg::Zscore,
            "rank" => AcrossAgg::Rank,
            _ => AcrossAgg::Other,
        }
    }

    /// What both `across` forms share: bars of the panel and of the
    /// universe held by time until both watermarks have passed them.
    #[derive(Clone, Debug)]
    struct AcrossBase {
        agg: AcrossAgg,
        pbuf: BTreeMap<i64, RowVec>,
        ubuf: BTreeMap<i64, MemVec>,
        row_pool: Vec<RowVec>,
        mem_pool: Vec<MemVec>,
        member_mark: Vec<u32>,
        mark_epoch: u32,
        pwm: Option<i64>,
        uwm: Option<i64>,
        cur_wm: Option<i64>,
    }

    impl AcrossBase {
        fn new(how: &str) -> Self {
            AcrossBase {
                agg: parse_across_agg(how),
                pbuf: BTreeMap::new(),
                ubuf: BTreeMap::new(),
                row_pool: Vec::new(),
                mem_pool: Vec::new(),
                member_mark: Vec::new(),
                mark_epoch: 0,
                pwm: None,
                uwm: None,
                cur_wm: None,
            }
        }

        fn ingest(&mut self, sp: &PanelSignal, su: &UniverseSignal) {
            for e in &sp.rows {
                if !self.pbuf.contains_key(&e.ts) {
                    let v = self.row_pool.pop().unwrap_or_default();
                    self.pbuf.insert(e.ts, v);
                }
                self.pbuf.get_mut(&e.ts).unwrap().push((e.sym, e.value));
            }
            for u in &su.rows {
                if !self.ubuf.contains_key(&u.ts) {
                    let v = self.mem_pool.pop().unwrap_or_default();
                    self.ubuf.insert(u.ts, v);
                }
                self.ubuf.get_mut(&u.ts).unwrap().push(u.sym);
            }
        }

        fn mark_members(&mut self, n_syms: usize, members: Option<&MemVec>) {
            self.mark_epoch = self.mark_epoch.wrapping_add(1);
            if self.mark_epoch == 0 {
                for m in self.member_mark.iter_mut() {
                    *m = 0;
                }
                self.mark_epoch = 1;
            }
            if self.member_mark.len() < n_syms {
                self.member_mark.resize(n_syms, 0);
            }
            if let Some(ms) = members {
                for &s in ms {
                    let s = s as usize;
                    if s >= self.member_mark.len() {
                        self.member_mark.resize(s + 1, 0);
                    }
                    self.member_mark[s] = self.mark_epoch;
                }
            }
        }

        #[inline]
        fn is_member(&self, sym: SymId) -> bool {
            let s = sym as usize;
            s < self.member_mark.len() && self.member_mark[s] == self.mark_epoch
        }

        fn recycle_row(&mut self, mut r: RowVec) {
            r.clear();
            self.row_pool.push(r);
        }

        fn recycle_mem(&mut self, mut m: MemVec) {
            m.clear();
            self.mem_pool.push(m);
        }

        fn drop_stale_ubuf(&mut self, limit: i64) {
            loop {
                let t = match self.ubuf.keys().next() {
                    Some(&t) if t <= limit => t,
                    _ => break,
                };
                let m = self.ubuf.remove(&t).unwrap();
                self.recycle_mem(m);
            }
        }

        /// The bars due now, each with its universe members: every bar on a
        /// flush, else the bars up to the smaller watermark. Returns None
        /// when nothing may be released.
        fn take_due(&mut self, flush: bool, wm_moved: bool) -> Option<Vec<(i64, RowVec, Option<MemVec>)>> {
            if flush {
                let p = ::std::mem::replace(&mut self.pbuf, BTreeMap::new());
                let mut due = Vec::with_capacity(p.len());
                for (t, row) in p {
                    let mem = self.ubuf.remove(&t);
                    due.push((t, row, mem));
                }
                let rest = ::std::mem::replace(&mut self.ubuf, BTreeMap::new());
                for (_, m) in rest {
                    self.recycle_mem(m);
                }
                Some(due)
            } else if wm_moved && self.pwm.is_some() && self.uwm.is_some() {
                let limit = min_of(self.pwm, self.uwm).unwrap();
                let mut due = Vec::new();
                loop {
                    let t = match self.pbuf.keys().next() {
                        Some(&t) if t <= limit => t,
                        _ => break,
                    };
                    let row = self.pbuf.remove(&t).unwrap();
                    let mem = self.ubuf.remove(&t);
                    due.push((t, row, mem));
                }
                self.drop_stale_ubuf(limit);
                Some(due)
            } else {
                None
            }
        }
    }

    /// `across(panel, universe, count|sum|mean)`: one value per bar.
    #[derive(Clone, Debug)]
    pub struct LiveAcrossStream {
        base: AcrossBase,
    }

    impl LiveAcrossStream {
        pub fn new(how: &str) -> Self {
            LiveAcrossStream { base: AcrossBase::new(how) }
        }

        pub fn step(&mut self, sp: &PanelSignal, su: &UniverseSignal, flush: bool, syms: &SymTable, out: &mut StreamSignal) {
            out.clear();
            if sp.is_empty() && su.is_empty() && !flush {
                return;
            }
            let base = &mut self.base;
            base.ingest(sp, su);
            let wm_moved = sp.wm.is_some() || su.wm.is_some();
            if let Some(w) = sp.wm {
                update_wm(&mut base.pwm, w);
            }
            if let Some(w) = su.wm {
                update_wm(&mut base.uwm, w);
            }

            if let Some(due) = base.take_due(flush, wm_moved) {
                for (t, row, mem) in due {
                    base.mark_members(syms.len(), mem.as_ref());
                    let mut n = 0usize;
                    let (mut s, mut c, mut lo, mut hi) = (0.0f64, 0.0f64, INF, -INF);
                    for &(sym, v) in &row {
                        if base.is_member(sym) && !v.is_nan() {
                            n += 1;
                            neumaier_add(&mut s, &mut c, v);
                            if v < lo {
                                lo = v;
                            }
                            if v > hi {
                                hi = v;
                            }
                        }
                    }
                    let res = match base.agg {
                        AcrossAgg::Count => n as f64,
                        AcrossAgg::Sum => {
                            if n == 0 {
                                NAN
                            } else {
                                neumaier_finish(s, c)
                            }
                        }
                        AcrossAgg::Mean => {
                            if n == 0 {
                                NAN
                            } else if lo == hi {
                                lo
                            } else {
                                neumaier_finish(s, c) / (n as f64)
                            }
                        }
                        _ => NAN,
                    };
                    out.rows.push(Event { ts: t, value: res });
                    base.recycle_row(row);
                    if let Some(m) = mem {
                        base.recycle_mem(m);
                    }
                }
            }

            note_stream_events(&mut base.cur_wm, &out.rows);
            if wm_moved {
                if let Some(m) = min_of(base.pwm, base.uwm) {
                    out.wm = advance_wm(&mut base.cur_wm, Some(m));
                }
            }
        }
    }

    /// `across(panel, universe, demean|zscore|rank)`: one value per member.
    #[derive(Clone, Debug)]
    pub struct LiveAcrossPanel {
        base: AcrossBase,
        group: Vec<(usize, f64)>,
        out_vals: Vec<f64>,
    }

    impl LiveAcrossPanel {
        pub fn new(how: &str) -> Self {
            LiveAcrossPanel { base: AcrossBase::new(how), group: Vec::new(), out_vals: Vec::new() }
        }

        pub fn step(&mut self, sp: &PanelSignal, su: &UniverseSignal, flush: bool, syms: &SymTable, out: &mut PanelSignal) {
            out.clear();
            if sp.is_empty() && su.is_empty() && !flush {
                return;
            }
            let base = &mut self.base;
            base.ingest(sp, su);
            let wm_moved = sp.wm.is_some() || su.wm.is_some();
            if let Some(w) = sp.wm {
                update_wm(&mut base.pwm, w);
            }
            if let Some(w) = su.wm {
                update_wm(&mut base.uwm, w);
            }

            if let Some(due) = base.take_due(flush, wm_moved) {
                let group = &mut self.group;
                let out_vals = &mut self.out_vals;
                for (t, row, mem) in due {
                    base.mark_members(syms.len(), mem.as_ref());
                    out_vals.clear();
                    out_vals.resize(row.len(), NAN);
                    group.clear();
                    for (idx, &(sym, v)) in row.iter().enumerate() {
                        if base.is_member(sym) && !v.is_nan() {
                            group.push((idx, v));
                        }
                    }
                    let n = group.len();
                    if n > 0 {
                        if base.agg == AcrossAgg::Rank {
                            if n == 1 {
                                out_vals[group[0].0] = 0.5;
                            } else {
                                group.sort_by(|a, b| {
                                    if a.1 < b.1 {
                                        ::std::cmp::Ordering::Less
                                    } else if b.1 < a.1 {
                                        ::std::cmp::Ordering::Greater
                                    } else {
                                        ::std::cmp::Ordering::Equal
                                    }
                                });
                                let mut i = 0usize;
                                while i < n {
                                    let mut j = i;
                                    while j + 1 < n && group[j + 1].1 == group[i].1 {
                                        j += 1;
                                    }
                                    let r = 0.5 * ((i + j) as f64) / ((n - 1) as f64);
                                    for m in i..(j + 1) {
                                        out_vals[group[m].0] = r;
                                    }
                                    i = j + 1;
                                }
                            }
                        } else {
                            let (mut s, mut c, mut lo, mut hi) = (0.0f64, 0.0f64, INF, -INF);
                            for &(_, v) in group.iter() {
                                neumaier_add(&mut s, &mut c, v);
                                if v < lo {
                                    lo = v;
                                }
                                if v > hi {
                                    hi = v;
                                }
                            }
                            let mean = if lo == hi { lo } else { neumaier_finish(s, c) / (n as f64) };
                            if base.agg == AcrossAgg::Demean {
                                for &(idx, v) in group.iter() {
                                    out_vals[idx] = v - mean;
                                }
                            } else if base.agg == AcrossAgg::Zscore && n >= 2 {
                                let mut sd = 0.0;
                                if lo != hi {
                                    let (mut ss, mut sc) = (0.0f64, 0.0f64);
                                    for &(_, v) in group.iter() {
                                        let d = v - mean;
                                        neumaier_add(&mut ss, &mut sc, d * d);
                                    }
                                    sd = max0(neumaier_finish(ss, sc) / ((n - 1) as f64)).sqrt();
                                }
                                for &(idx, v) in group.iter() {
                                    out_vals[idx] = (v - mean) / sd;
                                }
                            }
                        }
                    }
                    for (idx, &(sym, _)) in row.iter().enumerate() {
                        out.rows.push(PanelEvent { sym: sym, ts: t, value: out_vals[idx] });
                    }
                    base.recycle_row(row);
                    if let Some(m) = mem {
                        base.recycle_mem(m);
                    }
                }
            }

            if wm_moved {
                if let Some(m) = min_of(base.pwm, base.uwm) {
                    out.wm = advance_wm(&mut base.cur_wm, Some(m));
                }
            }
        }
    }
}
