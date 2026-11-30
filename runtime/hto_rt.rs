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

pub fn rolling(s: &Stream, width_ns: i64, mode: &str, how: &str, min_count: Option<usize>) -> Stream {
    let mut out = Vec::with_capacity(s.len());
    let mut win: VecDeque<(i64, f64)> = VecDeque::new();
    let half = width_ns / 2;
    for i in 0..s.len() {
        let t = s.ts[i];
        let valid: Vec<f64> = if mode == "trailing" {
            win.push_back((t, s.val[i]));
            let cutoff = t - width_ns;
            while let Some(&(u, _)) = win.front() {
                if u <= cutoff { win.pop_front(); } else { break; }
            }
            win.iter().filter_map(|&(_, v)| if v.is_nan() { None } else { Some(v) }).collect()
        } else {
            let lo_t = t - half;
            let hi_t = t + half;
            s.ts.iter()
                .zip(s.val.iter())
                .filter_map(|(&u, &v)| if u >= lo_t && u <= hi_t && !v.is_nan() { Some(v) } else { None })
                .collect()
        };
        let n = valid.len();
        let res = if how == "count" {
            if let Some(mc) = min_count {
                if n < mc { f64::NAN } else { n as f64 }
            } else {
                n as f64
            }
        } else if n == 0 || min_count.map_or(false, |mc| n < mc) {
            f64::NAN
        } else {
            match how {
                "first" => valid[0],
                "last" => valid[n - 1],
                "min" => valid.iter().cloned().fold(f64::INFINITY, f64::min),
                "max" => valid.iter().cloned().fold(f64::NEG_INFINITY, f64::max),
                "sum" => valid.iter().sum(),
                "mean" => {
                    let lo = valid.iter().cloned().fold(f64::INFINITY, f64::min);
                    let hi = valid.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
                    if lo == hi { lo } else { valid.iter().sum::<f64>() / (n as f64) }
                }
                "std" => {
                    if n < 2 {
                        f64::NAN
                    } else {
                        let lo = valid.iter().cloned().fold(f64::INFINITY, f64::min);
                        let hi = valid.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
                        if lo == hi {
                            0.0
                        } else {
                            let mean = valid.iter().sum::<f64>() / (n as f64);
                            let ss: f64 = valid.iter().map(|&x| (x - mean) * (x - mean)).sum();
                            (ss / ((n - 1) as f64)).max(0.0).sqrt()
                        }
                    }
                }
                _ => f64::NAN,
            }
        };
        out.push(res);
    }
    Stream { ts: s.ts.clone(), val: out }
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

pub fn present(p: &Panel) -> Universe {
    p.iter()
        .map(|(k, s)| {
            let mem = s.ts.iter().zip(s.val.iter()).filter_map(|(&t, &v)| if v.is_nan() { None } else { Some(t) }).collect();
            (k.clone(), mem)
        })
        .collect()
}

pub fn move_universe(u: &Universe, by_ns: i64) -> Universe {
    u.iter().map(|(k, ts)| (k.clone(), ts.iter().map(|&t| t + by_ns).collect())).collect()
}

pub fn across_stream(p: &Panel, u: &Universe, how: &str) -> Stream {
    let mut all_ts: BTreeSet<i64> = BTreeSet::new();
    for s in p.values() {
        for &t in &s.ts { all_ts.insert(t); }
    }
    let ts: Vec<i64> = all_ts.into_iter().collect();
    let mut out = Vec::with_capacity(ts.len());
    for &t in &ts {
        let mut vals = Vec::new();
        for (sym, s) in p {
            if let Some(u_ts) = u.get(sym) {
                if u_ts.binary_search(&t).is_ok() {
                    if let Ok(idx) = s.ts.binary_search(&t) {
                        let v = s.val[idx];
                        if !v.is_nan() { vals.push(v); }
                    }
                }
            }
        }
        let n = vals.len();
        out.push(match how {
            "count" => n as f64,
            "sum" => if n == 0 { f64::NAN } else { vals.iter().sum() },
            "mean" => if n == 0 { f64::NAN } else { vals.iter().sum::<f64>() / (n as f64) },
            _ => f64::NAN,
        });
    }
    Stream { ts, val: out }
}
