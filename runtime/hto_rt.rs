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
// stream standing in for a symbol a panel does not have.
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
        let mut sym = [Arg::Num(f64::NAN); 3];
        for i in 0..3 {
            sym[i] = match args[i] {
                PArg::Num(v) => Arg::Num(v),
                PArg::Ser(s) => Arg::Ser(s),
                PArg::Pan(p) => Arg::Ser(p.get(k).unwrap_or(&empty)),
            };
        }
        out.insert(k.clone(), f(sym));
    }
    out
}
