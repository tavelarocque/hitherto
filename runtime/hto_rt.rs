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

pub fn rolling(s: &Stream, width_ns: i64, mode: &str, how: &str, min_count: Option<usize>) -> Stream {
    let n_rows = s.len();
    let mut out = Vec::with_capacity(n_rows);
    if mode == "trailing" {
        if how == "count" || how == "sum" {
            let mut left = 0usize;
            let mut n_valid = 0usize;
            let mut sum = 0.0f64;
            let mut steps = 0usize;
            for i in 0..n_rows {
                let t = s.ts[i];
                let v_in = s.val[i];
                if !v_in.is_nan() {
                    n_valid += 1;
                    sum += v_in;
                }
                let cutoff = t - width_ns;
                let mut evicted = false;
                while left <= i && s.ts[left] <= cutoff {
                    let v_out = s.val[left];
                    if !v_out.is_nan() {
                        n_valid -= 1;
                        sum -= v_out;
                        evicted = true;
                    }
                    left += 1;
                }
                if evicted && how == "sum" {
                    steps += 1;
                    if steps >= n_valid.max(256) * 8 {
                        let mut exact = 0.0f64;
                        for &x in &s.val[left..=i] {
                            if !x.is_nan() { exact += x; }
                        }
                        sum = exact;
                        steps = 0;
                    }
                }
                let res = if how == "count" {
                    if min_count.map_or(false, |mc| n_valid < mc) { f64::NAN } else { n_valid as f64 }
                } else if n_valid == 0 || min_count.map_or(false, |mc| n_valid < mc) {
                    f64::NAN
                } else {
                    sum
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
    let half = width_ns / 2;
    let mut left = 0usize;
    let mut right = 0usize;
    for i in 0..n_rows {
        let t = s.ts[i];
        let lo_t = t - half;
        let hi_t = t + half;
        while left < n_rows && s.ts[left] < lo_t {
            left += 1;
        }
        while right < n_rows && s.ts[right] <= hi_t {
            right += 1;
        }
        out.push(slice_agg(&s.val[left..right], how, min_count));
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

pub fn clip_scalar(s: &Stream, lo: f64, hi: f64) -> Stream {
    Stream {
        ts: s.ts.clone(),
        val: s.val.iter().map(|&v| if v.is_nan() || lo.is_nan() || hi.is_nan() { f64::NAN } else { v.max(lo).min(hi) }).collect(),
    }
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
