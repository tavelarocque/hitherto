#pragma once
// Zero-dependency C++20 runtime for Hitherto (`--backend cpp`).
//
// Uses only the C++20 standard library so compiled pipelines build directly
// with `clang++ -std=c++20 -O3` or `g++ -std=c++20 -O3` and zero external
// dependencies.
//
// Provides two execution models sharing identical causal semantics:
//   1. Batch (`hto_rt::Stream`, `Panel`, `Universe`, `Bitemporal`):
//      Contiguous SoA timestamps (`std::vector<int64_t>` ns) + values
//      (`std::vector<double>`), supporting all Hitherto operators.
//   2. Online tick-by-tick streaming (`hto_rt::stream::*`):
//      Stateful causal operators (`OnlineBar`, `OnlineRolling`, `OnlineAsof`,
//      `OnlineShift`, `OnlineBinop`, `OnlineFill`, `OnlineEwm`, `OnlineZscore`,
//      `OnlineMinmax`) for direct integration with low-latency C++ feeds such
//      as `itchbook`.

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <limits>
#include <map>
#include <numeric>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#if defined(__clang__)
#pragma STDC FP_CONTRACT OFF
#endif

namespace hto_rt {

inline constexpr double kNaN = std::numeric_limits<double>::quiet_NaN();
inline constexpr double kInf = std::numeric_limits<double>::infinity();

// Strong type wrappers for timestamps and durations (compile-time unit safety).
struct DurationNs {
  std::int64_t ns = 0;
  constexpr auto operator<=>(const DurationNs&) const = default;
};

struct TimestampNs {
  std::int64_t ns = 0;
  constexpr auto operator<=>(const TimestampNs&) const = default;
  constexpr TimestampNs operator+(DurationNs d) const { return {ns + d.ns}; }
  constexpr TimestampNs operator-(DurationNs d) const { return {ns - d.ns}; }
  constexpr DurationNs operator-(TimestampNs o) const { return {ns - o.ns}; }
};

struct Stream {
  std::vector<std::int64_t> ts;
  std::vector<double> val;

  static Stream empty() { return {}; }

  static Stream from_vecs(std::vector<std::int64_t> t, std::vector<double> v) {
    return Stream{std::move(t), std::move(v)};
  }

  [[nodiscard]] std::size_t size() const noexcept { return ts.size(); }
  [[nodiscard]] bool is_empty() const noexcept { return ts.empty(); }
};

using Panel = std::map<std::string, Stream>;
using Universe = std::map<std::string, std::vector<std::int64_t>>;

struct Bitemporal {
  std::vector<std::int64_t> event_ts;
  std::vector<std::int64_t> known_ts;
  std::vector<double> val;
};

inline std::int64_t ceil_div_mul(std::int64_t ts, std::int64_t step) noexcept {
  std::int64_t r = ts % step;
  if (r < 0) r += step;
  return r == 0 ? ts : ts + (step - r);
}

inline std::int64_t block_of(std::int64_t t, std::int64_t w) noexcept {
  // Matches Python `-(-t // w) - 1`: t in (k * w, (k + 1) * w] is in block k.
  std::int64_t q = t / w;
  std::int64_t r = t % w;
  if (r < 0) {
    r += w;
    --q;
  }
  return r == 0 ? q - 1 : q;
}

inline double kahan_step(double& s, double& c, double v) noexcept {
  // Matches pandas `Series.groupby(label).cumsum()`.
  if (std::isnan(v)) return kNaN;
  const double y = v - c;
  const double t = s + y;
  c = (t - s) - y;
  s = t;
  return t;
}

inline bool is_nan(double v) noexcept { return std::isnan(v); }

inline double apply_binop(double a, double b, char op) noexcept {
  switch (op) {
    case '+': return a + b;
    case '-': return a - b;
    case '*': return a * b;
    case '/': return a / b;
    default: return kNaN;
  }
}

inline Stream neg(const Stream& s) {
  Stream out;
  out.ts = s.ts;
  out.val.resize(s.val.size());
  for (std::size_t i = 0; i < s.val.size(); ++i) out.val[i] = -s.val[i];
  return out;
}

inline Stream binop_scalar(const Stream& s, double c, char op, bool scalar_left) {
  Stream out;
  out.ts = s.ts;
  out.val.resize(s.val.size());
  for (std::size_t i = 0; i < s.val.size(); ++i) {
    out.val[i] = scalar_left ? apply_binop(c, s.val[i], op)
                             : apply_binop(s.val[i], c, op);
  }
  return out;
}

inline Stream binop(const Stream& a, const Stream& b, char op) {
  Stream out;
  const std::size_t cap = std::max(a.size(), b.size());
  out.ts.reserve(cap);
  out.val.reserve(cap);
  std::size_t i = 0, j = 0;
  while (i < a.size() && j < b.size()) {
    if (a.ts[i] == b.ts[j]) {
      out.ts.push_back(a.ts[i]);
      out.val.push_back(apply_binop(a.val[i], b.val[j], op));
      ++i;
      ++j;
    } else if (a.ts[i] < b.ts[j]) {
      out.ts.push_back(a.ts[i]);
      out.val.push_back(kNaN);
      ++i;
    } else {
      out.ts.push_back(b.ts[j]);
      out.val.push_back(kNaN);
      ++j;
    }
  }
  while (i < a.size()) {
    out.ts.push_back(a.ts[i]);
    out.val.push_back(kNaN);
    ++i;
  }
  while (j < b.size()) {
    out.ts.push_back(b.ts[j]);
    out.val.push_back(kNaN);
    ++j;
  }
  return out;
}

inline Stream shift(const Stream& s, std::int64_t by_ns) {
  Stream out;
  out.ts.resize(s.ts.size());
  for (std::size_t i = 0; i < s.ts.size(); ++i) out.ts[i] = s.ts[i] + by_ns;
  out.val = s.val;
  return out;
}

inline Stream fill_scalar(const Stream& s, double c) {
  Stream out;
  out.ts = s.ts;
  out.val.resize(s.val.size());
  for (std::size_t i = 0; i < s.val.size(); ++i) {
    out.val[i] = is_nan(s.val[i]) ? c : s.val[i];
  }
  return out;
}

inline Stream fill_stream(const Stream& s, const Stream& b) {
  Stream out;
  out.ts = s.ts;
  out.val.reserve(s.size());
  std::size_t j = 0;
  for (std::size_t i = 0; i < s.size(); ++i) {
    const double v = s.val[i];
    if (!is_nan(v)) {
      out.val.push_back(v);
      continue;
    }
    const std::int64_t t = s.ts[i];
    while (j < b.size() && b.ts[j] < t) ++j;
    if (j < b.size() && b.ts[j] == t) {
      out.val.push_back(b.val[j]);
    } else {
      out.val.push_back(kNaN);
    }
  }
  return out;
}

inline Stream asof(const Stream& a, const Stream& b, std::string_view direction) {
  Stream out;
  out.ts = a.ts;
  out.val.reserve(a.size());
  if (direction == "forward") {
    std::size_t j = 0;
    for (std::int64_t t : a.ts) {
      while (j < b.size() && b.ts[j] < t) ++j;
      out.val.push_back(j < b.size() ? b.val[j] : kNaN);
    }
  } else {
    std::size_t j = 0;
    bool has = false;
    double last = kNaN;
    for (std::int64_t t : a.ts) {
      while (j < b.size() && b.ts[j] <= t) {
        last = b.val[j];
        has = true;
        ++j;
      }
      out.val.push_back(has ? last : kNaN);
    }
  }
  return out;
}

inline Stream bar(const Stream& s, std::int64_t width_ns, std::string_view how,
                  std::string_view stamp) {
  if (s.is_empty()) return Stream::empty();
  const std::int64_t first_end = ceil_div_mul(s.ts.front(), width_ns);
  const std::int64_t last_end = ceil_div_mul(s.ts.back(), width_ns);
  const auto n_bars = static_cast<std::size_t>((last_end - first_end) / width_ns + 1);
  const double empty_val = (how == "count") ? 0.0 : kNaN;
  const std::int64_t offset = (stamp == "at_start") ? -width_ns : 0;

  Stream out;
  out.ts.resize(n_bars);
  out.val.assign(n_bars, empty_val);
  for (std::size_t k = 0; k < n_bars; ++k) {
    out.ts[k] = first_end + static_cast<std::int64_t>(k) * width_ns + offset;
  }

  std::size_t i = 0;
  while (i < s.size()) {
    const std::int64_t b_end = ceil_div_mul(s.ts[i], width_ns);
    const auto b_idx = static_cast<std::size_t>((b_end - first_end) / width_ns);
    std::size_t n = 0;
    double ksum = 0.0, kc = 0.0;
    double wmean = 0.0, wm2 = 0.0;
    double lo = kInf, hi = -kInf;
    double first = kNaN, last = kNaN;
    while (i < s.size() && ceil_div_mul(s.ts[i], width_ns) == b_end) {
      const double v = s.val[i++];
      if (is_nan(v)) continue;
      if (n == 0) {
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
        ++n;
        const double y = v - kc;
        const double t = ksum + y;
        const double c = t - ksum - y;
        kc = is_nan(c) ? 0.0 : c;
        ksum = t;
        const double before = wmean;
        const double after = before + (v - before) / static_cast<double>(n);
        wm2 += (v - after) * (v - before);
        wmean = after;
        if (v < lo) lo = v;
        if (v > hi) hi = v;
        last = v;
      }
    }
    if (how == "count") {
      out.val[b_idx] = static_cast<double>(n);
    } else if (how == "sum") {
      out.val[b_idx] = (n == 0) ? kNaN : ksum;
    } else if (how == "mean") {
      out.val[b_idx] = (n == 0) ? kNaN : (lo == hi ? lo : ksum / static_cast<double>(n));
    } else if (how == "std") {
      out.val[b_idx] = (n < 2) ? kNaN : (lo == hi ? 0.0 : std::sqrt(std::max(0.0, wm2 / static_cast<double>(n - 1))));
    } else if (how == "min") {
      out.val[b_idx] = (n == 0) ? kNaN : lo;
    } else if (how == "max") {
      out.val[b_idx] = (n == 0) ? kNaN : hi;
    } else if (how == "first") {
      out.val[b_idx] = first;
    } else if (how == "last") {
      out.val[b_idx] = last;
    } else {
      out.val[b_idx] = kNaN;
    }
  }
  return out;
}

inline double slice_agg(const double* data, std::size_t len, std::string_view how,
                        std::optional<std::size_t> min_count) {
  if (how == "count") {
    std::size_t n = 0;
    for (std::size_t i = 0; i < len; ++i) {
      if (!is_nan(data[i])) ++n;
    }
    return (min_count && n < *min_count) ? kNaN : static_cast<double>(n);
  }
  if (how == "first") {
    std::size_t n = 0;
    double first = kNaN;
    for (std::size_t i = 0; i < len; ++i) {
      if (!is_nan(data[i])) {
        if (n == 0) first = data[i];
        ++n;
      }
    }
    return (n == 0 || (min_count && n < *min_count)) ? kNaN : first;
  }
  if (how == "last") {
    std::size_t n = 0;
    double last = kNaN;
    for (std::size_t i = 0; i < len; ++i) {
      if (!is_nan(data[i])) {
        last = data[i];
        ++n;
      }
    }
    return (n == 0 || (min_count && n < *min_count)) ? kNaN : last;
  }
  std::size_t n = 0;
  double sum = 0.0, lo = kInf, hi = -kInf;
  for (std::size_t i = 0; i < len; ++i) {
    const double v = data[i];
    if (!is_nan(v)) {
      ++n;
      sum += v;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
  }
  if (n == 0 || (min_count && n < *min_count)) return kNaN;
  if (how == "min") return lo;
  if (how == "max") return hi;
  if (how == "sum") return sum;
  if (how == "mean") return lo == hi ? lo : sum / static_cast<double>(n);
  if (how == "std") {
    if (n < 2) return kNaN;
    if (lo == hi) return 0.0;
    const double mean = sum / static_cast<double>(n);
    double ss = 0.0;
    for (std::size_t i = 0; i < len; ++i) {
      const double v = data[i];
      if (!is_nan(v)) {
        const double d = v - mean;
        ss += d * d;
      }
    }
    return std::sqrt(std::max(0.0, ss / static_cast<double>(n - 1)));
  }
  return kNaN;
}

inline Stream rolling_own_rows(const Stream& s, std::int64_t width_ns, std::string_view how,
                               std::optional<std::size_t> min_count) {
  const std::size_t n_rows = s.size();
  if (n_rows == 0) return Stream::empty();
  const std::size_t least = min_count.value_or(1);

  Stream out;
  out.ts = s.ts;
  out.val.reserve(n_rows);

  std::vector<std::size_t> prev_count_b;
  std::vector<std::size_t> prev_up_b;
  std::vector<std::size_t> prev_down_b;
  std::vector<double> prev_sum_b;
  std::vector<double> prev_qb;
  std::vector<double> prev_min_b;
  std::vector<double> prev_max_b;
  double prev_c_b = 0.0;

  bool has_prev = false;
  bool prev_has_inf = false;
  std::size_t prev_start = 0;
  std::size_t prev_end = 0;
  std::size_t left = 0;

  const bool is_sum = (how == "sum");
  const bool is_mean = (how == "mean");

  std::size_t b_start = 0;
  while (b_start < n_rows) {
    const std::int64_t cur_blk = block_of(s.ts[b_start], width_ns);
    std::size_t b_end = b_start + 1;
    while (b_end < n_rows && block_of(s.ts[b_end], width_ns) == cur_blk) ++b_end;

    const bool need_prev = has_prev && (s.ts[b_start] - width_ns < s.ts[prev_end - 1]);
    if (need_prev) {
      const std::size_t m = prev_end - prev_start;
      prev_count_b.resize(m);
      prev_sum_b.resize(m);
      if (prev_has_inf) {
        prev_up_b.resize(m);
        prev_down_b.resize(m);
      }
      if (is_sum) {
        std::size_t nb = 0, upb = 0, dnb = 0;
        double sb = 0.0, csb = 0.0;
        for (std::size_t k = m; k-- > 0;) {
          const double v = s.val[prev_start + k];
          double x = 0.0;
          if (std::isfinite(v)) {
            ++nb;
            x = v;
          } else if (v == kInf) {
            ++upb;
          } else if (v == -kInf) {
            ++dnb;
          }
          prev_sum_b[k] = kahan_step(sb, csb, x);
          prev_count_b[k] = nb;
          if (prev_has_inf) {
            prev_up_b[k] = upb;
            prev_down_b[k] = dnb;
          }
        }
      } else if (is_mean) {
        prev_min_b.resize(m);
        prev_max_b.resize(m);
        std::size_t nb = 0, upb = 0, dnb = 0;
        double sb = 0.0, csb = 0.0, lo = kInf, hi = -kInf;
        for (std::size_t k = m; k-- > 0;) {
          const double v = s.val[prev_start + k];
          double x = 0.0;
          if (std::isfinite(v)) {
            ++nb;
            if (v < lo) lo = v;
            if (v > hi) hi = v;
            x = v;
          } else if (v == kInf) {
            ++upb;
          } else if (v == -kInf) {
            ++dnb;
          }
          prev_sum_b[k] = kahan_step(sb, csb, x);
          prev_count_b[k] = nb;
          prev_min_b[k] = lo;
          prev_max_b[k] = hi;
          if (prev_has_inf) {
            prev_up_b[k] = upb;
            prev_down_b[k] = dnb;
          }
        }
      } else {
        prev_qb.resize(m);
        prev_min_b.resize(m);
        prev_max_b.resize(m);
        bool has_cb = false;
        double c_b = 0.0;
        std::size_t nb = 0, upb = 0, dnb = 0;
        double sb = 0.0, csb = 0.0, qb = 0.0, cqb = 0.0, lo = kInf, hi = -kInf;
        for (std::size_t k = m; k-- > 0;) {
          const double v = s.val[prev_start + k];
          double yb = 0.0, yb2 = 0.0;
          if (std::isfinite(v)) {
            if (!has_cb) {
              c_b = v;
              has_cb = true;
            }
            ++nb;
            if (v < lo) lo = v;
            if (v > hi) hi = v;
            yb = v - c_b;
            yb2 = yb * yb;
          } else if (v == kInf) {
            ++upb;
          } else if (v == -kInf) {
            ++dnb;
          }
          prev_sum_b[k] = kahan_step(sb, csb, yb);
          prev_qb[k] = kahan_step(qb, cqb, yb2);
          prev_count_b[k] = nb;
          prev_min_b[k] = lo;
          prev_max_b[k] = hi;
          if (prev_has_inf) {
            prev_up_b[k] = upb;
            prev_down_b[k] = dnb;
          }
        }
        prev_c_b = c_b;
      }
    }

    std::size_t cur_up = 0, cur_down = 0;

    if (is_sum) {
      std::size_t n2 = 0;
      double s2_acc = 0.0, cs2 = 0.0;
      for (std::size_t i = b_start; i < b_end; ++i) {
        const std::int64_t cutoff = s.ts[i] - width_ns;
        while (left <= i && s.ts[left] <= cutoff) ++left;
        const double v = s.val[i];
        double x = 0.0;
        if (std::isfinite(v)) {
          ++n2;
          x = v;
        } else if (v == kInf) {
          ++cur_up;
        } else if (v == -kInf) {
          ++cur_down;
        }
        const double sum_f = kahan_step(s2_acc, cs2, x);
        std::size_t n1 = 0, up1 = 0, dn1 = 0;
        double part1 = 0.0;
        if (left < b_start) {
          const std::size_t k = left - prev_start;
          n1 = prev_count_b[k];
          part1 = prev_sum_b[k];
          if (prev_has_inf) {
            up1 = prev_up_b[k];
            dn1 = prev_down_b[k];
          }
        }
        const std::size_t n = n1 + n2;
        const std::size_t up = up1 + cur_up;
        const std::size_t down = dn1 + cur_down;
        const std::size_t present = n + up + down;
        double res = kNaN;
        if (present >= least) {
          if (up > 0 && down > 0) res = kNaN;
          else if (up > 0) res = kInf;
          else if (down > 0) res = -kInf;
          else res = part1 + sum_f;
        }
        out.val.push_back(res);
      }
    } else if (is_mean) {
      std::size_t n2 = 0;
      double s2_acc = 0.0, cs2 = 0.0, lo_f = kInf, hi_f = -kInf;
      for (std::size_t i = b_start; i < b_end; ++i) {
        const std::int64_t cutoff = s.ts[i] - width_ns;
        while (left <= i && s.ts[left] <= cutoff) ++left;
        const double v = s.val[i];
        double x = 0.0;
        if (std::isfinite(v)) {
          ++n2;
          if (v < lo_f) lo_f = v;
          if (v >= hi_f) hi_f = v;
          x = v;
        } else if (v == kInf) {
          ++cur_up;
        } else if (v == -kInf) {
          ++cur_down;
        }
        const double sum_f = kahan_step(s2_acc, cs2, x);
        std::size_t n1 = 0, up1 = 0, dn1 = 0;
        double part1 = 0.0, lo = lo_f, hi = hi_f;
        if (left < b_start) {
          const std::size_t k = left - prev_start;
          n1 = prev_count_b[k];
          part1 = prev_sum_b[k];
          if (prev_min_b[k] < lo) lo = prev_min_b[k];
          if (prev_max_b[k] > hi) hi = prev_max_b[k];
          if (prev_has_inf) {
            up1 = prev_up_b[k];
            dn1 = prev_down_b[k];
          }
        }
        const std::size_t n = n1 + n2;
        const std::size_t up = up1 + cur_up;
        const std::size_t down = dn1 + cur_down;
        const std::size_t present = n + up + down;
        double res = kNaN;
        if (present >= least) {
          if (up > 0 && down > 0) res = kNaN;
          else if (up > 0) res = kInf;
          else if (down > 0) res = -kInf;
          else if (present == 0) res = kNaN;
          else if (lo == hi) res = hi;
          else res = (part1 + sum_f) / static_cast<double>(present);
        }
        out.val.push_back(res);
      }
    } else {
      bool has_cf = false;
      double c_f = 0.0;
      std::size_t n2 = 0;
      double s2_acc = 0.0, cs2 = 0.0, q2_acc = 0.0, cq2 = 0.0, lo_f = kInf, hi_f = -kInf;
      for (std::size_t i = b_start; i < b_end; ++i) {
        const std::int64_t cutoff = s.ts[i] - width_ns;
        while (left <= i && s.ts[left] <= cutoff) ++left;
        const double v = s.val[i];
        double yf = 0.0, yf2 = 0.0;
        if (std::isfinite(v)) {
          if (!has_cf) {
            c_f = v;
            has_cf = true;
          }
          ++n2;
          if (v < lo_f) lo_f = v;
          if (v > hi_f) hi_f = v;
          yf = v - c_f;
          yf2 = yf * yf;
        } else if (v == kInf) {
          ++cur_up;
        } else if (v == -kInf) {
          ++cur_down;
        }
        const double s2 = kahan_step(s2_acc, cs2, yf);
        const double q2 = kahan_step(q2_acc, cq2, yf2);
        std::size_t n1 = 0, up1 = 0, dn1 = 0;
        double s1 = 0.0, q1 = 0.0, lo = lo_f, hi = hi_f;
        if (left < b_start) {
          const std::size_t k = left - prev_start;
          n1 = prev_count_b[k];
          s1 = prev_sum_b[k];
          q1 = prev_qb[k];
          if (prev_min_b[k] < lo) lo = prev_min_b[k];
          if (prev_max_b[k] > hi) hi = prev_max_b[k];
          if (prev_has_inf) {
            up1 = prev_up_b[k];
            dn1 = prev_down_b[k];
          }
        }
        const std::size_t n = n1 + n2;
        const std::size_t up = up1 + cur_up;
        const std::size_t down = dn1 + cur_down;
        const std::size_t present = n + up + down;
        double res = kNaN;
        if (present >= least) {
          if (up + down > 0) {
            if (n == 0 && ((up >= 2 && down == 0) || (down >= 2 && up == 0))) {
              res = 0.0;
            }
          } else if (n >= 2) {
            if (lo == hi) {
              res = 0.0;
            } else {
              const double n1f = static_cast<double>(n1);
              const double n2f = static_cast<double>(n2);
              const double nf = static_cast<double>(n);
              const double m2_1 = (n1 > 0) ? (q1 - (s1 * s1) / n1f) : 0.0;
              const double m2_2 = (n2 > 0) ? (q2 - (s2 * s2) / n2f) : 0.0;
              double term = 0.0;
              if (n1 > 0 && n2 > 0) {
                const double delta = (c_f - prev_c_b) + (s2 / n2f - s1 / n1f);
                term = (((delta * delta) * n1f) * n2f) / nf;
              }
              const double joined = (m2_1 + m2_2) + term;
              const double clamped = (joined <= 0.0) ? 0.0 : joined;
              res = std::sqrt(clamped / static_cast<double>(n - 1));
            }
          }
        }
        out.val.push_back(res);
      }
    }

    has_prev = true;
    prev_has_inf = (cur_up + cur_down) > 0;
    prev_start = b_start;
    prev_end = b_end;
    b_start = b_end;
  }

  return out;
}

inline Stream rolling(const Stream& s, std::int64_t width_ns, std::string_view mode,
                      std::string_view how, std::optional<std::size_t> min_count) {
  const std::size_t n_rows = s.size();
  Stream out;
  out.ts = s.ts;
  out.val.reserve(n_rows);

  if (mode == "trailing") {
    if (how == "sum" || how == "mean" || how == "std") {
      return rolling_own_rows(s, width_ns, how, min_count);
    }
    if (how == "count") {
      std::size_t left = 0, n_valid = 0;
      for (std::size_t i = 0; i < n_rows; ++i) {
        const std::int64_t t = s.ts[i];
        if (!is_nan(s.val[i])) ++n_valid;
        const std::int64_t cutoff = t - width_ns;
        while (left <= i && s.ts[left] <= cutoff) {
          if (!is_nan(s.val[left])) --n_valid;
          ++left;
        }
        out.val.push_back((min_count && n_valid < *min_count) ? kNaN : static_cast<double>(n_valid));
      }
      return out;
    }
    if (how == "min" || how == "max") {
      const bool is_min = (how == "min");
      std::size_t left = 0, n_valid = 0;
      std::deque<std::size_t> dq;
      for (std::size_t i = 0; i < n_rows; ++i) {
        const std::int64_t t = s.ts[i];
        const double v_in = s.val[i];
        if (!is_nan(v_in)) {
          ++n_valid;
          while (!dq.empty()) {
            const double vb = s.val[dq.back()];
            if ((is_min && vb >= v_in) || (!is_min && vb <= v_in)) {
              dq.pop_back();
            } else {
              break;
            }
          }
          dq.push_back(i);
        }
        const std::int64_t cutoff = t - width_ns;
        while (left <= i && s.ts[left] <= cutoff) {
          if (!is_nan(s.val[left])) --n_valid;
          if (!dq.empty() && dq.front() == left) dq.pop_front();
          ++left;
        }
        if (n_valid == 0 || (min_count && n_valid < *min_count)) {
          out.val.push_back(kNaN);
        } else {
          out.val.push_back(s.val[dq.front()]);
        }
      }
      return out;
    }
    std::size_t left = 0;
    for (std::size_t i = 0; i < n_rows; ++i) {
      const std::int64_t cutoff = s.ts[i] - width_ns;
      while (left <= i && s.ts[left] <= cutoff) ++left;
      out.val.push_back(slice_agg(s.val.data() + left, i - left + 1, how, min_count));
    }
    return out;
  }

  const std::int64_t half = width_ns / 2;
  std::size_t left = 0, right = 0;
  for (std::size_t i = 0; i < n_rows; ++i) {
    const std::int64_t t = s.ts[i];
    const std::int64_t lo_t = t - half;
    const std::int64_t hi_t = t + half;
    while (left < n_rows && s.ts[left] < lo_t) ++left;
    while (right < n_rows && s.ts[right] <= hi_t) ++right;
    out.val.push_back(slice_agg(s.val.data() + left, right - left, how, min_count));
  }
  return out;
}

enum class PairedAgg { Cov, Beta, Corr, Other };

inline PairedAgg parse_paired_agg(std::string_view how) noexcept {
  if (how == "cov") return PairedAgg::Cov;
  if (how == "beta") return PairedAgg::Beta;
  if (how == "corr") return PairedAgg::Corr;
  return PairedAgg::Other;
}

inline double paired_finalize(std::size_t n, double cxy_in, double cxx_in, double cyy_in,
                              bool flat_x, bool flat_y, PairedAgg agg) noexcept {
  const double cxx = flat_x ? 0.0 : cxx_in;
  const double cyy = flat_y ? 0.0 : cyy_in;
  const double cxy = (flat_x || flat_y) ? 0.0 : cxy_in;
  if (agg == PairedAgg::Cov) {
    return cxy / static_cast<double>(n - 1);
  }
  if (agg == PairedAgg::Beta) {
    return (cyy > 0.0) ? (cxy / cyy) : kNaN;
  }
  if (agg == PairedAgg::Corr) {
    if (cxx > 0.0 && cyy > 0.0) {
      const double r = cxy / std::sqrt(cxx * cyy);
      if (n == 2) {
        if (r > 0.0) return 1.0;
        if (r < 0.0) return -1.0;
        if (r == 0.0) return 0.0;
        return kNaN;
      }
      if (r < -1.0) return -1.0;
      if (r > 1.0) return 1.0;
      return r;
    }
    return kNaN;
  }
  return kNaN;
}

struct AlignedPair {
  std::vector<std::int64_t> ts;
  std::vector<double> xs;
  std::vector<double> ys;
};

inline AlignedPair align_outer(const Stream& a, const Stream& b) {
  AlignedPair ap;
  const std::size_t cap = std::max(a.size(), b.size());
  ap.ts.reserve(cap);
  ap.xs.reserve(cap);
  ap.ys.reserve(cap);
  std::size_t i = 0, j = 0;
  while (i < a.size() && j < b.size()) {
    if (a.ts[i] == b.ts[j]) {
      ap.ts.push_back(a.ts[i]);
      ap.xs.push_back(a.val[i]);
      ap.ys.push_back(b.val[j]);
      ++i;
      ++j;
    } else if (a.ts[i] < b.ts[j]) {
      ap.ts.push_back(a.ts[i]);
      ap.xs.push_back(a.val[i]);
      ap.ys.push_back(kNaN);
      ++i;
    } else {
      ap.ts.push_back(b.ts[j]);
      ap.xs.push_back(kNaN);
      ap.ys.push_back(b.val[j]);
      ++j;
    }
  }
  while (i < a.size()) {
    ap.ts.push_back(a.ts[i]);
    ap.xs.push_back(a.val[i]);
    ap.ys.push_back(kNaN);
    ++i;
  }
  while (j < b.size()) {
    ap.ts.push_back(b.ts[j]);
    ap.xs.push_back(kNaN);
    ap.ys.push_back(b.val[j]);
    ++j;
  }
  return ap;
}

inline Stream paired_trailing(AlignedPair ap, std::int64_t width_ns, PairedAgg agg,
                              std::optional<std::size_t> min_count) {
  const std::size_t n_rows = ap.ts.size();
  if (n_rows == 0) return Stream::empty();
  const std::size_t least = std::max<std::size_t>(2, min_count.value_or(2));
  const bool need_xx = (agg == PairedAgg::Corr);
  const bool need_yy = (agg == PairedAgg::Beta || agg == PairedAgg::Corr);

  Stream out;
  out.ts = std::move(ap.ts);
  out.val.reserve(n_rows);
  const auto& ts = out.ts;
  const auto& xs = ap.xs;
  const auto& ys = ap.ys;

  std::vector<std::size_t> prev_n_b;
  std::vector<std::size_t> prev_inf_b;
  std::vector<double> prev_sx_b, prev_sy_b, prev_qxy_b, prev_qxx_b, prev_qyy_b;
  std::vector<double> prev_minx_b, prev_maxx_b, prev_miny_b, prev_maxy_b;
  double prev_cx_b = 0.0, prev_cy_b = 0.0;

  bool has_prev = false;
  bool prev_has_inf = false;
  std::size_t prev_start = 0, prev_end = 0, left = 0;

  std::size_t b_start = 0;
  while (b_start < n_rows) {
    const std::int64_t cur_blk = block_of(ts[b_start], width_ns);
    std::size_t b_end = b_start + 1;
    while (b_end < n_rows && block_of(ts[b_end], width_ns) == cur_blk) ++b_end;

    const bool need_prev = has_prev && (ts[b_start] - width_ns < ts[prev_end - 1]);
    if (need_prev) {
      const std::size_t m = prev_end - prev_start;
      prev_n_b.resize(m);
      prev_sx_b.resize(m);
      prev_sy_b.resize(m);
      prev_qxy_b.resize(m);
      if (need_xx) prev_qxx_b.resize(m);
      if (need_yy) prev_qyy_b.resize(m);
      prev_minx_b.resize(m);
      prev_maxx_b.resize(m);
      prev_miny_b.resize(m);
      prev_maxy_b.resize(m);
      if (prev_has_inf) prev_inf_b.resize(m);

      bool has_cb = false;
      double cx_b = 0.0, cy_b = 0.0;
      std::size_t nb = 0, infb = 0;
      double sxb = 0.0, csxb = 0.0, syb = 0.0, csyb = 0.0;
      double qxyb = 0.0, cqxyb = 0.0, qxxb = 0.0, cqxxb = 0.0, qyyb = 0.0, cqyyb = 0.0;
      double lox = kInf, hix = -kInf, loy = kInf, hiy = -kInf;

      for (std::size_t k = m; k-- > 0;) {
        const double x = xs[prev_start + k];
        const double y = ys[prev_start + k];
        double ub = 0.0, vb = 0.0, uvb = 0.0, uub = 0.0, vvb = 0.0;
        if (std::isfinite(x) && std::isfinite(y)) {
          if (!has_cb) {
            cx_b = x;
            cy_b = y;
            has_cb = true;
          }
          ++nb;
          if (x < lox) lox = x;
          if (x > hix) hix = x;
          if (y < loy) loy = y;
          if (y > hiy) hiy = y;
          ub = x - cx_b;
          vb = y - cy_b;
          uvb = ub * vb;
          uub = ub * ub;
          vvb = vb * vb;
        } else if (!std::isnan(x) && !std::isnan(y)) {
          ++infb;
        }
        prev_sx_b[k] = kahan_step(sxb, csxb, ub);
        prev_sy_b[k] = kahan_step(syb, csyb, vb);
        prev_qxy_b[k] = kahan_step(qxyb, cqxyb, uvb);
        if (need_xx) prev_qxx_b[k] = kahan_step(qxxb, cqxxb, uub);
        if (need_yy) prev_qyy_b[k] = kahan_step(qyyb, cqyyb, vvb);
        prev_n_b[k] = nb;
        prev_minx_b[k] = lox;
        prev_maxx_b[k] = hix;
        prev_miny_b[k] = loy;
        prev_maxy_b[k] = hiy;
        if (prev_has_inf) prev_inf_b[k] = infb;
      }
      prev_cx_b = cx_b;
      prev_cy_b = cy_b;
    }

    std::size_t cur_inf = 0;
    bool has_cf = false;
    double cx_f = 0.0, cy_f = 0.0;
    std::size_t n2 = 0;
    double sx2_acc = 0.0, csx2 = 0.0, sy2_acc = 0.0, csy2 = 0.0;
    double qxy2_acc = 0.0, cqxy2 = 0.0, qxx2_acc = 0.0, cqxx2 = 0.0, qyy2_acc = 0.0, cqyy2 = 0.0;
    double lox_f = kInf, hix_f = -kInf, loy_f = kInf, hiy_f = -kInf;

    for (std::size_t i = b_start; i < b_end; ++i) {
      const std::int64_t cutoff = ts[i] - width_ns;
      while (left <= i && ts[left] <= cutoff) ++left;
      const double x = xs[i];
      const double y = ys[i];
      double uf = 0.0, vf = 0.0, uvf = 0.0, uuf = 0.0, vvf = 0.0;
      if (std::isfinite(x) && std::isfinite(y)) {
        if (!has_cf) {
          cx_f = x;
          cy_f = y;
          has_cf = true;
        }
        ++n2;
        if (x < lox_f) lox_f = x;
        if (x > hix_f) hix_f = x;
        if (y < loy_f) loy_f = y;
        if (y > hiy_f) hiy_f = y;
        uf = x - cx_f;
        vf = y - cy_f;
        uvf = uf * vf;
        uuf = uf * uf;
        vvf = vf * vf;
      } else if (!std::isnan(x) && !std::isnan(y)) {
        ++cur_inf;
      }
      const double sx2 = kahan_step(sx2_acc, csx2, uf);
      const double sy2 = kahan_step(sy2_acc, csy2, vf);
      const double qxy2 = kahan_step(qxy2_acc, cqxy2, uvf);
      const double qxx2 = need_xx ? kahan_step(qxx2_acc, cqxx2, uuf) : 0.0;
      const double qyy2 = need_yy ? kahan_step(qyy2_acc, cqyy2, vvf) : 0.0;

      std::size_t n1 = 0, inf1 = 0;
      double sx1 = 0.0, sy1 = 0.0, qxy1 = 0.0, qxx1 = 0.0, qyy1 = 0.0;
      double lox = lox_f, hix = hix_f, loy = loy_f, hiy = hiy_f;
      if (left < b_start) {
        const std::size_t k = left - prev_start;
        n1 = prev_n_b[k];
        if (prev_has_inf) inf1 = prev_inf_b[k];
        sx1 = prev_sx_b[k];
        sy1 = prev_sy_b[k];
        qxy1 = prev_qxy_b[k];
        if (need_xx) qxx1 = prev_qxx_b[k];
        if (need_yy) qyy1 = prev_qyy_b[k];
        if (prev_minx_b[k] < lox) lox = prev_minx_b[k];
        if (prev_maxx_b[k] > hix) hix = prev_maxx_b[k];
        if (prev_miny_b[k] < loy) loy = prev_miny_b[k];
        if (prev_maxy_b[k] > hiy) hiy = prev_maxy_b[k];
      }

      const std::size_t n = n1 + n2;
      const std::size_t inf_cnt = inf1 + cur_inf;
      if (inf_cnt > 0 || n < least) {
        out.val.push_back(kNaN);
        continue;
      }
      const double n1f = static_cast<double>(n1);
      const double n2f = static_cast<double>(n2);
      const double nf = static_cast<double>(n);
      const bool both = (n1 > 0 && n2 > 0);
      const double du = both ? ((cx_f - prev_cx_b) + (sx2 / n2f - sx1 / n1f)) : 0.0;
      const double dv = both ? ((cy_f - prev_cy_b) + (sy2 / n2f - sy1 / n1f)) : 0.0;

      const double mxy_1 = (n1 > 0) ? (qxy1 - (sx1 * sy1) / n1f) : 0.0;
      const double mxy_2 = (n2 > 0) ? (qxy2 - (sx2 * sy2) / n2f) : 0.0;
      const double term_xy = both ? ((((du * dv) * n1f) * n2f) / nf) : 0.0;
      const double cxy = (mxy_1 + mxy_2) + term_xy;

      double cxx = 0.0;
      if (need_xx) {
        const double mxx_1 = (n1 > 0) ? (qxx1 - (sx1 * sx1) / n1f) : 0.0;
        const double mxx_2 = (n2 > 0) ? (qxx2 - (sx2 * sx2) / n2f) : 0.0;
        const double term_xx = both ? ((((du * du) * n1f) * n2f) / nf) : 0.0;
        cxx = (mxx_1 + mxx_2) + term_xx;
      }

      double cyy = 0.0;
      if (need_yy) {
        const double myy_1 = (n1 > 0) ? (qyy1 - (sy1 * sy1) / n1f) : 0.0;
        const double myy_2 = (n2 > 0) ? (qyy2 - (sy2 * sy2) / n2f) : 0.0;
        const double term_yy = both ? ((((dv * dv) * n1f) * n2f) / nf) : 0.0;
        cyy = (myy_1 + myy_2) + term_yy;
      }

      out.val.push_back(paired_finalize(n, cxy, cxx, cyy, lox == hix, loy == hiy, agg));
    }

    has_prev = true;
    prev_has_inf = (cur_inf > 0);
    prev_start = b_start;
    prev_end = b_end;
    b_start = b_end;
  }

  return out;
}

inline Stream paired_centred(AlignedPair ap, std::int64_t width_ns, PairedAgg agg,
                             std::optional<std::size_t> min_count) {
  const std::size_t n_rows = ap.ts.size();
  if (n_rows == 0) return Stream::empty();
  const std::size_t least = std::max<std::size_t>(2, min_count.value_or(2));
  const std::int64_t left_half = (width_ns / 2) + (width_ns & 1);
  const std::int64_t right_half = width_ns / 2;

  Stream out;
  out.ts = std::move(ap.ts);
  out.val.reserve(n_rows);
  const auto& ts = out.ts;
  const auto& xs = ap.xs;
  const auto& ys = ap.ys;

  std::size_t left = 0, right = 0;
  for (std::size_t i = 0; i < n_rows; ++i) {
    const std::int64_t t = ts[i];
    const std::int64_t lo_excl = t - left_half;
    const std::int64_t hi_incl = t + right_half;
    while (left < n_rows && ts[left] <= lo_excl) ++left;
    while (right < n_rows && ts[right] <= hi_incl) ++right;

    std::size_t n = 0;
    bool has_inf = false;
    double x0 = 0.0, y0 = 0.0, sx = 0.0, sy = 0.0;
    double lox = kInf, hix = -kInf, loy = kInf, hiy = -kInf;
    for (std::size_t k = left; k < right; ++k) {
      const double x = xs[k];
      const double y = ys[k];
      if (std::isfinite(x) && std::isfinite(y)) {
        if (n == 0) {
          x0 = x;
          y0 = y;
        }
        ++n;
        sx += x - x0;
        sy += y - y0;
        if (x < lox) lox = x;
        if (x > hix) hix = x;
        if (y < loy) loy = y;
        if (y > hiy) hiy = y;
      } else if (!std::isnan(x) && !std::isnan(y)) {
        has_inf = true;
        break;
      }
    }
    if (has_inf || n < least) {
      out.val.push_back(kNaN);
      continue;
    }
    const double nf = static_cast<double>(n);
    const double dmx = sx / nf;
    const double dmy = sy / nf;
    double cxy = 0.0, cxx = 0.0, cyy = 0.0;
    for (std::size_t k = left; k < right; ++k) {
      const double x = xs[k];
      const double y = ys[k];
      if (std::isfinite(x) && std::isfinite(y)) {
        const double dx = (x - x0) - dmx;
        const double dy = (y - y0) - dmy;
        cxy += dx * dy;
        cxx += dx * dx;
        cyy += dy * dy;
      }
    }
    out.val.push_back(paired_finalize(n, cxy, cxx, cyy, lox == hix, loy == hiy, agg));
  }
  return out;
}

inline Stream paired(const Stream& a, const Stream& b, std::int64_t width_ns,
                     std::string_view mode, std::string_view how,
                     std::optional<std::size_t> min_count) {
  auto ap = align_outer(a, b);
  if (ap.ts.empty()) return Stream::empty();
  const PairedAgg agg = parse_paired_agg(how);
  if (mode == "trailing") {
    return paired_trailing(std::move(ap), width_ns, agg, min_count);
  }
  return paired_centred(std::move(ap), width_ns, agg, min_count);
}

inline Stream zscore(const Stream& s, std::string_view mode) {
  Stream out;
  out.ts = s.ts;
  out.val.assign(s.size(), kNaN);
  if (mode == "expanding") {
    std::size_t n = 0;
    double mean = 0.0, m2 = 0.0, lo = kInf, hi = -kInf;
    for (std::size_t i = 0; i < s.size(); ++i) {
      const double v = s.val[i];
      if (is_nan(v)) continue;
      ++n;
      const double before = mean;
      mean = before + (v - before) / static_cast<double>(n);
      m2 += (v - mean) * (v - before);
      if (v < lo) lo = v;
      if (v > hi) hi = v;
      if (n >= 2 && lo != hi) {
        const double sd = std::sqrt(std::max(0.0, m2 / static_cast<double>(n - 1)));
        if (sd > 0.0) out.val[i] = (v - mean) / sd;
      }
    }
  } else {
    std::vector<double> valid;
    valid.reserve(s.size());
    double lo = kInf, hi = -kInf, sum = 0.0;
    for (double v : s.val) {
      if (!is_nan(v)) {
        valid.push_back(v);
        sum += v;
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
    }
    if (valid.size() >= 2 && lo != hi) {
      const double mean = sum / static_cast<double>(valid.size());
      double ss = 0.0;
      for (double v : valid) {
        const double d = v - mean;
        ss += d * d;
      }
      const double sd = std::sqrt(ss / static_cast<double>(valid.size() - 1));
      for (std::size_t i = 0; i < s.size(); ++i) {
        if (!is_nan(s.val[i])) out.val[i] = (s.val[i] - mean) / sd;
      }
    }
  }
  return out;
}

inline Stream minmax(const Stream& s, std::string_view mode) {
  Stream out;
  out.ts = s.ts;
  out.val.assign(s.size(), kNaN);
  if (mode == "expanding") {
    double lo = kInf, hi = -kInf;
    for (std::size_t i = 0; i < s.size(); ++i) {
      const double v = s.val[i];
      if (is_nan(v)) continue;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
      if (lo != hi) out.val[i] = (v - lo) / (hi - lo);
    }
  } else {
    double lo = kInf, hi = -kInf;
    for (double v : s.val) {
      if (!is_nan(v)) {
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
    }
    if (lo < hi) {
      for (std::size_t i = 0; i < s.size(); ++i) {
        if (!is_nan(s.val[i])) out.val[i] = (s.val[i] - lo) / (hi - lo);
      }
    }
  }
  return out;
}

inline Stream ewm(const Stream& s, std::int64_t halflife_ns, std::string_view how) {
  const double ln2_over_h = std::log(2.0) / static_cast<double>(halflife_ns);
  Stream out;
  out.ts = s.ts;
  out.val.assign(s.size(), kNaN);
  std::size_t count = 0;
  double w = 0.0, w2 = 0.0, mean = 0.0, m2 = 0.0, lo = 0.0, hi = 0.0;
  std::int64_t last_t = 0;
  for (std::size_t i = 0; i < s.size(); ++i) {
    const std::int64_t t = s.ts[i];
    const double v = s.val[i];
    if (count > 0 && t > last_t) {
      const double d = std::exp(-ln2_over_h * static_cast<double>(t - last_t));
      w *= d;
      w2 *= d * d;
      m2 *= d;
      last_t = t;
    }
    if (!is_nan(v)) {
      if (count == 0) {
        count = 1; w = 1.0; w2 = 1.0; mean = v; m2 = 0.0; lo = v; hi = v; last_t = t;
      } else {
        ++count;
        const double w_prev = w;
        w = w_prev + 1.0;
        w2 += 1.0;
        const double delta = v - mean;
        mean += delta / w;
        m2 += (w_prev / w) * delta * delta;
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
    }
    if (count > 0) {
      if (how == "mean") {
        out.val[i] = (lo == hi) ? lo : mean;
      } else if (count >= 2) {
        if (lo == hi) {
          out.val[i] = 0.0;
        } else {
          const double denom = w - (w2 / w);
          if (denom > 0.0) out.val[i] = std::sqrt(std::max(0.0, m2 / denom));
        }
      }
    }
  }
  return out;
}

template <typename F>
inline Panel each(const Panel& p, F&& f) {
  Panel out;
  for (const auto& [k, s] : p) out.emplace(k, f(s));
  return out;
}

inline std::optional<std::int64_t> end_of_sample(
    const std::vector<const Stream*>& streams,
    const std::vector<const Panel*>& panels) {
  std::optional<std::int64_t> latest;
  for (const Stream* s : streams) {
    if (!s->is_empty()) {
      const std::int64_t t = s->ts.back();
      latest = latest ? std::max(*latest, t) : t;
    }
  }
  for (const Panel* p : panels) {
    for (const auto& [_, s] : *p) {
      if (!s.is_empty()) {
        const std::int64_t t = s.ts.back();
        latest = latest ? std::max(*latest, t) : t;
      }
    }
  }
  return latest;
}

inline Stream bar_until(const Stream& s, std::int64_t width_ns, std::string_view how,
                        std::string_view stamp, std::optional<std::int64_t> until) {
  Stream b = bar(s, width_ns, how, stamp);
  if (b.is_empty() || !until) return b;
  const std::int64_t offset = (stamp == "at_start") ? -width_ns : 0;
  const std::int64_t last_end = ceil_div_mul(*until, width_ns) + offset;
  const double empty_val = (how == "count") ? 0.0 : kNaN;
  for (std::int64_t next_ts = b.ts.back() + width_ns; next_ts <= last_end; next_ts += width_ns) {
    b.ts.push_back(next_ts);
    b.val.push_back(empty_val);
  }
  return b;
}

inline Panel bar_panel(const Panel& p, std::int64_t width_ns, std::string_view how,
                       std::string_view stamp, std::optional<std::int64_t> until) {
  Panel out;
  for (const auto& [k, s] : p) out.emplace(k, bar_until(s, width_ns, how, stamp, until));
  return out;
}

inline Stream since(const Stream& stream, const Stream& other) {
  if (other.is_empty()) return Stream::empty();
  const std::int64_t first_t = other.ts.front();
  const auto it = std::lower_bound(stream.ts.begin(), stream.ts.end(), first_t);
  const auto pos = static_cast<std::size_t>(it - stream.ts.begin());
  Stream out;
  out.ts.assign(stream.ts.begin() + static_cast<std::ptrdiff_t>(pos), stream.ts.end());
  out.val.assign(stream.val.begin() + static_cast<std::ptrdiff_t>(pos), stream.val.end());
  return out;
}

template <typename F>
inline Panel pair_pp(const Panel& a, const Panel& b, F&& f) {
  std::set<std::string> keys;
  for (const auto& [k, _] : a) keys.insert(k);
  for (const auto& [k, _] : b) keys.insert(k);
  const Stream empty;
  Panel out;
  for (const auto& k : keys) {
    auto ia = a.find(k);
    auto ib = b.find(k);
    const Stream& sa = (ia != a.end()) ? ia->second : empty;
    const Stream& sb = (ib != b.end()) ? ib->second : empty;
    out.emplace(k, f(sa, sb));
  }
  return out;
}

template <typename F>
inline Panel pair_ps(const Panel& a, const Stream& b, F&& f) {
  Panel out;
  for (const auto& [k, sa] : a) out.emplace(k, f(sa, since(b, sa)));
  return out;
}

template <typename F>
inline Panel pair_sp(const Stream& a, const Panel& b, F&& f) {
  Panel out;
  for (const auto& [k, sb] : b) out.emplace(k, f(since(a, sb), sb));
  return out;
}

template <typename F>
inline Panel beside(const Panel& a, const Stream& b, F&& f) {
  Panel out;
  for (const auto& [k, sa] : a) out.emplace(k, f(sa, b));
  return out;
}

inline Universe present(const Panel& p) {
  Universe out;
  for (const auto& [k, s] : p) {
    std::vector<std::int64_t> mem;
    mem.reserve(s.size());
    for (std::size_t i = 0; i < s.size(); ++i) {
      if (!is_nan(s.val[i])) mem.push_back(s.ts[i]);
    }
    out.emplace(k, std::move(mem));
  }
  return out;
}

inline std::vector<std::int64_t> union_ts(const Panel& p) {
  std::size_t total = 0;
  for (const auto& [_, s] : p) total += s.size();
  std::vector<std::int64_t> all;
  all.reserve(total);
  for (const auto& [_, s] : p) {
    all.insert(all.end(), s.ts.begin(), s.ts.end());
  }
  std::sort(all.begin(), all.end());
  all.erase(std::unique(all.begin(), all.end()), all.end());
  return all;
}

inline Universe ever(const Panel& p) {
  const auto bars = union_ts(p);
  Universe out;
  for (const auto& [k, s] : p) {
    bool has = false;
    for (double v : s.val) {
      if (!is_nan(v)) { has = true; break; }
    }
    out.emplace(k, has ? bars : std::vector<std::int64_t>{});
  }
  return out;
}

inline Universe top(const Panel& p, std::size_t n) {
  const auto all_ts = union_ts(p);
  std::vector<std::string> syms;
  std::vector<const Stream*> streams;
  syms.reserve(p.size());
  streams.reserve(p.size());
  for (const auto& [k, s] : p) {
    syms.push_back(k);
    streams.push_back(&s);
  }
  const std::size_t ncols = syms.size();
  Universe out;
  if (n == 0 || all_ts.empty()) {
    for (const auto& k : syms) out.emplace(k, std::vector<std::int64_t>{});
    return out;
  }
  std::vector<std::vector<std::int64_t>> out_ts(ncols);
  std::vector<std::size_t> s_pos(ncols, 0);
  std::vector<std::pair<std::size_t, double>> row;
  row.reserve(ncols);
  for (std::int64_t t : all_ts) {
    row.clear();
    for (std::size_t k = 0; k < ncols; ++k) {
      const Stream* s = streams[k];
      std::size_t pos = s_pos[k];
      while (pos < s->size() && s->ts[pos] < t) ++pos;
      s_pos[k] = pos;
      if (pos < s->size() && s->ts[pos] == t && !is_nan(s->val[pos])) {
        row.emplace_back(k, s->val[pos]);
      }
    }
    if (row.size() > n) {
      auto cmp = [](const auto& a, const auto& b) {
        if (a.second != b.second) return a.second > b.second;
        return a.first < b.first;
      };
      std::nth_element(row.begin(), row.begin() + static_cast<std::ptrdiff_t>(n), row.end(), cmp);
      row.resize(n);
    }
    for (const auto& [k, _] : row) out_ts[k].push_back(t);
  }
  for (std::size_t k = 0; k < ncols; ++k) {
    out.emplace(syms[k], std::move(out_ts[k]));
  }
  return out;
}

inline Universe move_universe(const Universe& u, std::int64_t by_ns) {
  Universe out;
  for (const auto& [k, ts] : u) {
    std::vector<std::int64_t> shifted(ts.size());
    for (std::size_t i = 0; i < ts.size(); ++i) shifted[i] = ts[i] + by_ns;
    out.emplace(k, std::move(shifted));
  }
  return out;
}

inline Stream across_stream(const Panel& p, const Universe& u, std::string_view how) {
  const auto ts = union_ts(p);
  const std::size_t ncols = p.size();
  std::vector<const Stream*> streams;
  std::vector<const std::vector<std::int64_t>*> u_slices;
  streams.reserve(ncols);
  u_slices.reserve(ncols);
  const std::vector<std::int64_t> empty_u;
  for (const auto& [k, s] : p) {
    streams.push_back(&s);
    auto it = u.find(k);
    u_slices.push_back(it != u.end() ? &it->second : &empty_u);
  }
  std::vector<std::size_t> s_pos(ncols, 0), u_pos(ncols, 0);
  Stream out;
  out.ts = ts;
  out.val.reserve(ts.size());
  for (std::int64_t t : ts) {
    std::size_t n = 0;
    double sum = 0.0, lo = kInf, hi = -kInf;
    for (std::size_t k = 0; k < ncols; ++k) {
      const auto& us = *u_slices[k];
      std::size_t up = u_pos[k];
      while (up < us.size() && us[up] < t) ++up;
      u_pos[k] = up;
      const bool in_u = (up < us.size() && us[up] == t);

      const Stream* s = streams[k];
      std::size_t sp = s_pos[k];
      while (sp < s->size() && s->ts[sp] < t) ++sp;
      s_pos[k] = sp;

      if (in_u && sp < s->size() && s->ts[sp] == t) {
        const double v = s->val[sp];
        if (!is_nan(v)) {
          ++n;
          sum += v;
          if (v < lo) lo = v;
          if (v > hi) hi = v;
        }
      }
    }
    if (how == "count") {
      out.val.push_back(static_cast<double>(n));
    } else if (how == "sum") {
      out.val.push_back(n == 0 ? kNaN : sum);
    } else if (how == "mean") {
      out.val.push_back(n == 0 ? kNaN : (lo == hi ? lo : sum / static_cast<double>(n)));
    } else {
      out.val.push_back(kNaN);
    }
  }
  return out;
}

inline Panel across_panel(const Panel& p, const Universe& u, std::string_view how) {
  const auto all_ts = union_ts(p);
  const std::size_t ncols = p.size();
  std::vector<std::string> syms;
  std::vector<const Stream*> streams;
  std::vector<const std::vector<std::int64_t>*> u_slices;
  syms.reserve(ncols);
  streams.reserve(ncols);
  u_slices.reserve(ncols);
  const std::vector<std::int64_t> empty_u;
  for (const auto& [k, s] : p) {
    syms.push_back(k);
    streams.push_back(&s);
    auto it = u.find(k);
    u_slices.push_back(it != u.end() ? &it->second : &empty_u);
  }
  std::vector<std::vector<double>> out_vals(ncols);
  for (std::size_t k = 0; k < ncols; ++k) out_vals[k].assign(streams[k]->size(), kNaN);
  std::vector<std::size_t> s_pos(ncols, 0), u_pos(ncols, 0);
  struct Entry { std::size_t k; std::size_t idx; double v; };
  std::vector<Entry> group;
  group.reserve(ncols);

  for (std::int64_t t : all_ts) {
    group.clear();
    for (std::size_t k = 0; k < ncols; ++k) {
      const auto& us = *u_slices[k];
      std::size_t up = u_pos[k];
      while (up < us.size() && us[up] < t) ++up;
      u_pos[k] = up;
      const bool in_u = (up < us.size() && us[up] == t);

      const Stream* s = streams[k];
      std::size_t sp = s_pos[k];
      while (sp < s->size() && s->ts[sp] < t) ++sp;
      s_pos[k] = sp;

      if (in_u && sp < s->size() && s->ts[sp] == t && !is_nan(s->val[sp])) {
        group.push_back({k, sp, s->val[sp]});
      }
    }
    const std::size_t n = group.size();
    if (n == 0) continue;
    if (how == "rank") {
      if (n == 1) {
        out_vals[group[0].k][group[0].idx] = 0.5;
      } else {
        std::sort(group.begin(), group.end(), [](const Entry& a, const Entry& b) { return a.v < b.v; });
        std::size_t i = 0;
        while (i < n) {
          std::size_t j = i;
          while (j + 1 < n && group[j + 1].v == group[i].v) ++j;
          const double r = 0.5 * static_cast<double>(i + j) / static_cast<double>(n - 1);
          for (std::size_t m = i; m <= j; ++m) out_vals[group[m].k][group[m].idx] = r;
          i = j + 1;
        }
      }
    } else {
      double sum = 0.0, lo = kInf, hi = -kInf;
      for (const auto& e : group) {
        sum += e.v;
        if (e.v < lo) lo = e.v;
        if (e.v > hi) hi = e.v;
      }
      const double mean = (lo == hi) ? lo : sum / static_cast<double>(n);
      if (how == "demean") {
        for (const auto& e : group) out_vals[e.k][e.idx] = e.v - mean;
      } else if (how == "zscore" && n >= 2) {
        double sd = 0.0;
        if (lo != hi) {
          double ss = 0.0;
          for (const auto& e : group) {
            const double d = e.v - mean;
            ss += d * d;
          }
          sd = std::sqrt(std::max(0.0, ss / static_cast<double>(n - 1)));
        }
        for (const auto& e : group) out_vals[e.k][e.idx] = (e.v - mean) / sd;
      }
    }
  }
  Panel out;
  for (std::size_t k = 0; k < ncols; ++k) {
    out.emplace(syms[k], Stream{streams[k]->ts, std::move(out_vals[k])});
  }
  return out;
}

inline Stream as_of(const Stream& clock, const Bitemporal& bt) {
  const std::size_t m = bt.known_ts.size();
  std::vector<std::size_t> order(m);
  std::iota(order.begin(), order.end(), 0);
  std::stable_sort(order.begin(), order.end(), [&](std::size_t i, std::size_t j) {
    return bt.known_ts[i] < bt.known_ts[j];
  });
  std::map<std::int64_t, std::pair<std::int64_t, double>> known_by_event;
  Stream out;
  out.ts = clock.ts;
  out.val.assign(clock.size(), kNaN);
  std::size_t j = 0;
  for (std::size_t i = 0; i < clock.size(); ++i) {
    const std::int64_t t = clock.ts[i];
    while (j < m && bt.known_ts[order[j]] <= t) {
      const std::size_t idx = order[j++];
      const std::int64_t et = bt.event_ts[idx];
      const std::int64_t kt = bt.known_ts[idx];
      const double v = bt.val[idx];
      auto it = known_by_event.find(et);
      if (it == known_by_event.end() || kt >= it->second.first) {
        known_by_event[et] = {kt, v};
      }
    }
    auto ub = known_by_event.upper_bound(t);
    if (ub != known_by_event.begin()) {
      --ub;
      out.val[i] = ub->second.second;
    }
  }
  return out;
}

inline Stream latest_revision(const Bitemporal& bt) {
  std::map<std::int64_t, std::pair<std::int64_t, double>> by_event;
  for (std::size_t i = 0; i < bt.event_ts.size(); ++i) {
    const std::int64_t et = bt.event_ts[i];
    const std::int64_t kt = bt.known_ts[i];
    const double v = bt.val[i];
    auto it = by_event.find(et);
    if (it == by_event.end() || kt >= it->second.first) {
      by_event[et] = {kt, v};
    }
  }
  Stream out;
  out.ts.reserve(by_event.size());
  out.val.reserve(by_event.size());
  for (const auto& [et, kv] : by_event) {
    out.ts.push_back(et);
    out.val.push_back(kv.second);
  }
  return out;
}

inline double unary_math_scalar(double v, std::string_view op) noexcept {
  if (is_nan(v)) return kNaN;
  if (op == "abs") return std::fabs(v);
  if (op == "log") return v > 0.0 ? std::log(v) : kNaN;
  if (op == "exp") return std::exp(v);
  if (op == "sqrt") return v >= 0.0 ? std::sqrt(v) : kNaN;
  if (op == "sign") return v > 0.0 ? 1.0 : (v < 0.0 ? -1.0 : 0.0);
  return kNaN;
}

inline Stream unary_math(const Stream& s, std::string_view op) {
  Stream out;
  out.ts = s.ts;
  out.val.resize(s.val.size());
  for (std::size_t i = 0; i < s.val.size(); ++i) out.val[i] = unary_math_scalar(s.val[i], op);
  return out;
}

inline Stream clip_scalar(const Stream& s, double lo, double hi) {
  Stream out;
  out.ts = s.ts;
  out.val.resize(s.val.size());
  for (std::size_t i = 0; i < s.val.size(); ++i) {
    const double v = s.val[i];
    out.val[i] = (is_nan(v) || is_nan(lo) || is_nan(hi)) ? kNaN : std::min(hi, std::max(lo, v));
  }
  return out;
}

inline double cmp_scalar(double a, double b, std::string_view op) noexcept {
  if (is_nan(a) || is_nan(b)) return kNaN;
  bool ok = false;
  if (op == "gt") ok = a > b;
  else if (op == "ge") ok = a >= b;
  else if (op == "lt") ok = a < b;
  else if (op == "le") ok = a <= b;
  else if (op == "eq") ok = a == b;
  else if (op == "ne") ok = a != b;
  else return kNaN;
  return ok ? 1.0 : 0.0;
}

inline Stream cmp_stream_scalar(const Stream& s, double c, std::string_view op, bool scalar_left) {
  Stream out;
  out.ts = s.ts;
  out.val.resize(s.val.size());
  for (std::size_t i = 0; i < s.val.size(); ++i) {
    out.val[i] = scalar_left ? cmp_scalar(c, s.val[i], op) : cmp_scalar(s.val[i], c, op);
  }
  return out;
}

inline Stream cmp_op(const Stream& a, const Stream& b, std::string_view op) {
  Stream out;
  const std::size_t cap = std::max(a.size(), b.size());
  out.ts.reserve(cap);
  out.val.reserve(cap);
  std::size_t i = 0, j = 0;
  while (i < a.size() && j < b.size()) {
    if (a.ts[i] == b.ts[j]) {
      out.ts.push_back(a.ts[i]);
      out.val.push_back(cmp_scalar(a.val[i], b.val[j], op));
      ++i;
      ++j;
    } else if (a.ts[i] < b.ts[j]) {
      out.ts.push_back(a.ts[i]);
      out.val.push_back(kNaN);
      ++i;
    } else {
      out.ts.push_back(b.ts[j]);
      out.val.push_back(kNaN);
      ++j;
    }
  }
  while (i < a.size()) { out.ts.push_back(a.ts[i++]); out.val.push_back(kNaN); }
  while (j < b.size()) { out.ts.push_back(b.ts[j++]); out.val.push_back(kNaN); }
  return out;
}

inline Stream where_scalar(const Stream& cond, double a, double b) {
  Stream out;
  out.ts = cond.ts;
  out.val.resize(cond.val.size());
  for (std::size_t i = 0; i < cond.val.size(); ++i) {
    const double c = cond.val[i];
    out.val[i] = is_nan(c) ? kNaN : (c != 0.0 ? a : b);
  }
  return out;
}

inline Stream where_stream(const Stream& cond, const Stream& a, const Stream& b) {
  std::set<std::int64_t> all_ts;
  all_ts.insert(cond.ts.begin(), cond.ts.end());
  all_ts.insert(a.ts.begin(), a.ts.end());
  all_ts.insert(b.ts.begin(), b.ts.end());
  Stream out;
  out.ts.assign(all_ts.begin(), all_ts.end());
  out.val.reserve(out.ts.size());
  auto lookup = [](const Stream& s, std::int64_t t) -> double {
    auto it = std::lower_bound(s.ts.begin(), s.ts.end(), t);
    if (it != s.ts.end() && *it == t) return s.val[static_cast<std::size_t>(it - s.ts.begin())];
    return kNaN;
  };
  for (std::int64_t t : out.ts) {
    const double vc = lookup(cond, t);
    if (is_nan(vc)) out.val.push_back(kNaN);
    else if (vc != 0.0) out.val.push_back(lookup(a, t));
    else out.val.push_back(lookup(b, t));
  }
  return out;
}

// ============================================================================
// Online tick-by-tick causal streaming runtime (`hto_rt::stream`)
// ============================================================================
namespace stream {

struct Event {
  std::int64_t ts;
  double value;
};

using Batch = std::vector<Event>;

class OnlineBar {
 public:
  OnlineBar(std::int64_t width_ns, std::string how, std::string stamp)
      : width_ns_(width_ns),
        how_(std::move(how)),
        offset_(stamp == "at_start" ? -width_ns : 0),
        empty_val_(how_ == "count" ? 0.0 : kNaN) {}

  void step(const Batch& in, bool flush, Batch& out) {
    out.clear();
    for (const Event& e : in) {
      const std::int64_t b_end = ceil_div_mul(e.ts, width_ns_);
      if (!has_bar_) {
        has_bar_ = true;
        cur_end_ = b_end;
        reset_bar();
        add_val(e.value);
      } else if (b_end == cur_end_) {
        add_val(e.value);
      } else {
        out.push_back({cur_end_ + offset_, finalize_bar()});
        for (std::int64_t nb = cur_end_ + width_ns_; nb < b_end; nb += width_ns_) {
          out.push_back({nb + offset_, empty_val_});
        }
        cur_end_ = b_end;
        reset_bar();
        add_val(e.value);
      }
    }
    if (flush && has_bar_) {
      out.push_back({cur_end_ + offset_, finalize_bar()});
      has_bar_ = false;
      reset_bar();
    }
  }

 private:
  void reset_bar() noexcept {
    n_ = 0; ksum_ = 0.0; kc_ = 0.0; wmean_ = 0.0; wm2_ = 0.0;
    lo_ = kInf; hi_ = -kInf; first_ = kNaN; last_ = kNaN;
  }

  void add_val(double v) noexcept {
    if (is_nan(v)) return;
    if (n_ == 0) {
      n_ = 1; ksum_ = v; kc_ = 0.0; wmean_ = v; wm2_ = 0.0;
      lo_ = v; hi_ = v; first_ = v; last_ = v;
    } else {
      ++n_;
      const double y = v - kc_;
      const double t = ksum_ + y;
      const double c = t - ksum_ - y;
      kc_ = is_nan(c) ? 0.0 : c;
      ksum_ = t;
      const double before = wmean_;
      const double after = before + (v - before) / static_cast<double>(n_);
      wm2_ += (v - after) * (v - before);
      wmean_ = after;
      if (v < lo_) lo_ = v;
      if (v > hi_) hi_ = v;
      last_ = v;
    }
  }

  [[nodiscard]] double finalize_bar() const noexcept {
    if (how_ == "count") return static_cast<double>(n_);
    if (how_ == "sum") return n_ == 0 ? kNaN : ksum_;
    if (how_ == "mean") return n_ == 0 ? kNaN : (lo_ == hi_ ? lo_ : ksum_ / static_cast<double>(n_));
    if (how_ == "std") return n_ < 2 ? kNaN : (lo_ == hi_ ? 0.0 : std::sqrt(std::max(0.0, wm2_ / static_cast<double>(n_ - 1))));
    if (how_ == "min") return n_ == 0 ? kNaN : lo_;
    if (how_ == "max") return n_ == 0 ? kNaN : hi_;
    if (how_ == "first") return first_;
    if (how_ == "last") return last_;
    return kNaN;
  }

  std::int64_t width_ns_;
  std::string how_;
  std::int64_t offset_;
  double empty_val_;
  bool has_bar_ = false;
  std::int64_t cur_end_ = 0;
  std::size_t n_ = 0;
  double ksum_ = 0.0, kc_ = 0.0, wmean_ = 0.0, wm2_ = 0.0;
  double lo_ = kInf, hi_ = -kInf, first_ = kNaN, last_ = kNaN;
};

class OnlineAsof {
 public:
  void step(const Batch& clock, const Batch& b, Batch& out) {
    out.clear();
    for (const Event& e : b) qb_.push_back(e);
    if (clock.empty()) return;
    out.reserve(clock.size());
    for (const Event& c : clock) {
      while (!qb_.empty() && qb_.front().ts <= c.ts) {
        last_val_ = qb_.front().value;
        has_last_ = true;
        qb_.pop_front();
      }
      out.push_back({c.ts, has_last_ ? last_val_ : kNaN});
    }
  }

 private:
  std::deque<Event> qb_;
  bool has_last_ = false;
  double last_val_ = kNaN;
};

class OnlineBinop {
 public:
  explicit OnlineBinop(char op) : op_(op) {}

  void step(const Batch& ea, const Batch& eb, bool flush, Batch& out) {
    out.clear();
    for (const Event& e : ea) {
      if (e.ts > max_a_) max_a_ = e.ts;
      qa_.push_back(e);
    }
    for (const Event& e : eb) {
      if (e.ts > max_b_) max_b_ = e.ts;
      qb_.push_back(e);
    }
    while (true) {
      if (!qa_.empty() && !qb_.empty()) {
        const Event& x = qa_.front();
        const Event& y = qb_.front();
        if (x.ts == y.ts) {
          out.push_back({x.ts, apply_binop(x.value, y.value, op_)});
          qa_.pop_front();
          qb_.pop_front();
        } else if (x.ts < y.ts) {
          out.push_back({x.ts, kNaN});
          qa_.pop_front();
        } else {
          out.push_back({y.ts, kNaN});
          qb_.pop_front();
        }
      } else if (!qa_.empty() && (flush || qa_.front().ts < max_b_)) {
        out.push_back({qa_.front().ts, kNaN});
        qa_.pop_front();
      } else if (!qb_.empty() && (flush || qb_.front().ts < max_a_)) {
        out.push_back({qb_.front().ts, kNaN});
        qb_.pop_front();
      } else {
        break;
      }
    }
  }

 private:
  char op_;
  std::deque<Event> qa_, qb_;
  std::int64_t max_a_ = std::numeric_limits<std::int64_t>::min();
  std::int64_t max_b_ = std::numeric_limits<std::int64_t>::min();
};

class OnlineFillStream {
 public:
  void step(const Batch& es, const Batch& eb, bool flush, Batch& out) {
    out.clear();
    for (const Event& e : es) qs_.push_back(e);
    for (const Event& e : eb) {
      if (e.ts > max_b_) max_b_ = e.ts;
      qb_.push_back(e);
    }
    while (!qs_.empty()) {
      const Event& x = qs_.front();
      if (!is_nan(x.value)) {
        out.push_back(x);
        qs_.pop_front();
      } else {
        while (!qb_.empty() && qb_.front().ts < x.ts) qb_.pop_front();
        if (!qb_.empty() && qb_.front().ts == x.ts) {
          out.push_back({x.ts, qb_.front().value});
          qs_.pop_front();
        } else if (!qb_.empty() || flush || x.ts <= max_b_) {
          out.push_back({x.ts, kNaN});
          qs_.pop_front();
        } else {
          break;
        }
      }
    }
  }

 private:
  std::deque<Event> qs_, qb_;
  std::int64_t max_b_ = std::numeric_limits<std::int64_t>::min();
};

class OnlineRolling {
 public:
  OnlineRolling(std::int64_t width_ns, std::string how, std::optional<std::size_t> min_count)
      : width_ns_(width_ns),
        how_(std::move(how)),
        min_count_(min_count),
        least_(min_count.value_or(1)),
        agg_(parse_agg(how_)) {}

  void step(const Batch& in, Batch& out) {
    out.clear();
    if (in.empty()) return;
    out.reserve(in.size());
    if (agg_ == Agg::Sum || agg_ == Agg::Mean || agg_ == Agg::Std) {
      step_own_rows(in, out);
      return;
    }
    for (const Event& e : in) {
      win_.push_back(e);
      if (!is_nan(e.value)) ++n_valid_;
      const std::int64_t cutoff = e.ts - width_ns_;
      while (!win_.empty() && win_.front().ts <= cutoff) {
        if (!is_nan(win_.front().value)) --n_valid_;
        win_.pop_front();
      }
      double res = kNaN;
      if (agg_ == Agg::Count) {
        res = (min_count_ && n_valid_ < *min_count_) ? kNaN : static_cast<double>(n_valid_);
      } else if (n_valid_ > 0 && !(min_count_ && n_valid_ < *min_count_)) {
        if (agg_ == Agg::Min) {
          double lo = kInf;
          for (const Event& x : win_) {
            if (!is_nan(x.value) && x.value < lo) lo = x.value;
          }
          res = lo;
        } else if (agg_ == Agg::Max) {
          double hi = -kInf;
          for (const Event& x : win_) {
            if (!is_nan(x.value) && x.value > hi) hi = x.value;
          }
          res = hi;
        } else if (agg_ == Agg::First) {
          for (const Event& x : win_) {
            if (!is_nan(x.value)) { res = x.value; break; }
          }
        } else if (agg_ == Agg::Last) {
          for (auto it = win_.rbegin(); it != win_.rend(); ++it) {
            if (!is_nan(it->value)) { res = it->value; break; }
          }
        }
      }
      out.push_back({e.ts, res});
    }
  }

 private:
  enum class Agg { Sum, Mean, Std, Count, Min, Max, First, Last, Other };

  static Agg parse_agg(std::string_view how) noexcept {
    if (how == "sum") return Agg::Sum;
    if (how == "mean") return Agg::Mean;
    if (how == "std") return Agg::Std;
    if (how == "count") return Agg::Count;
    if (how == "min") return Agg::Min;
    if (how == "max") return Agg::Max;
    if (how == "first") return Agg::First;
    if (how == "last") return Agg::Last;
    return Agg::Other;
  }

  void build_prev_from_cur() {
    const std::size_t m = cur_block_.size();
    prev_has_inf_ = (cur_up_ + cur_down_) > 0;
    prev_ts_.resize(m);
    prev_count_b_.resize(m);
    prev_sum_b_.resize(m);
    if (prev_has_inf_) {
      prev_up_b_.resize(m);
      prev_down_b_.resize(m);
    }
    if (agg_ == Agg::Sum) {
      std::size_t nb = 0, upb = 0, dnb = 0;
      double sb = 0.0, csb = 0.0;
      for (std::size_t k = m; k-- > 0;) {
        prev_ts_[k] = cur_block_[k].ts;
        const double v = cur_block_[k].value;
        double x = 0.0;
        if (std::isfinite(v)) {
          ++nb;
          x = v;
        } else if (v == kInf) {
          ++upb;
        } else if (v == -kInf) {
          ++dnb;
        }
        prev_sum_b_[k] = kahan_step(sb, csb, x);
        prev_count_b_[k] = nb;
        if (prev_has_inf_) {
          prev_up_b_[k] = upb;
          prev_down_b_[k] = dnb;
        }
      }
    } else if (agg_ == Agg::Mean) {
      prev_min_b_.resize(m);
      prev_max_b_.resize(m);
      std::size_t nb = 0, upb = 0, dnb = 0;
      double sb = 0.0, csb = 0.0, lo = kInf, hi = -kInf;
      for (std::size_t k = m; k-- > 0;) {
        prev_ts_[k] = cur_block_[k].ts;
        const double v = cur_block_[k].value;
        double x = 0.0;
        if (std::isfinite(v)) {
          ++nb;
          if (v < lo) lo = v;
          if (v > hi) hi = v;
          x = v;
        } else if (v == kInf) {
          ++upb;
        } else if (v == -kInf) {
          ++dnb;
        }
        prev_sum_b_[k] = kahan_step(sb, csb, x);
        prev_count_b_[k] = nb;
        prev_min_b_[k] = lo;
        prev_max_b_[k] = hi;
        if (prev_has_inf_) {
          prev_up_b_[k] = upb;
          prev_down_b_[k] = dnb;
        }
      }
    } else {
      prev_qb_.resize(m);
      prev_min_b_.resize(m);
      prev_max_b_.resize(m);
      bool has_cb = false;
      double c_b = 0.0;
      std::size_t nb = 0, upb = 0, dnb = 0;
      double sb = 0.0, csb = 0.0, qb = 0.0, cqb = 0.0, lo = kInf, hi = -kInf;
      for (std::size_t k = m; k-- > 0;) {
        prev_ts_[k] = cur_block_[k].ts;
        const double v = cur_block_[k].value;
        double yb = 0.0, yb2 = 0.0;
        if (std::isfinite(v)) {
          if (!has_cb) {
            c_b = v;
            has_cb = true;
          }
          ++nb;
          if (v < lo) lo = v;
          if (v > hi) hi = v;
          yb = v - c_b;
          yb2 = yb * yb;
        } else if (v == kInf) {
          ++upb;
        } else if (v == -kInf) {
          ++dnb;
        }
        prev_sum_b_[k] = kahan_step(sb, csb, yb);
        prev_qb_[k] = kahan_step(qb, cqb, yb2);
        prev_count_b_[k] = nb;
        prev_min_b_[k] = lo;
        prev_max_b_[k] = hi;
        if (prev_has_inf_) {
          prev_up_b_[k] = upb;
          prev_down_b_[k] = dnb;
        }
      }
      prev_c_b_ = c_b;
    }
    prev_valid_ = true;
    prev_pos_ = 0;
  }

  void reset_cur_block(std::int64_t blk) noexcept {
    has_block_ = true;
    cur_blk_ = blk;
    cur_block_.clear();
    has_cf_ = false;
    c_f_ = 0.0;
    n2_ = 0;
    cur_up_ = 0;
    cur_down_ = 0;
    s2_acc_ = 0.0;
    cs2_ = 0.0;
    q2_acc_ = 0.0;
    cq2_ = 0.0;
    lo_f_ = kInf;
    hi_f_ = -kInf;
  }

  void step_own_rows(const Batch& in, Batch& out) {
    for (const Event& e : in) {
      const std::int64_t blk = block_of(e.ts, width_ns_);
      if (!has_block_ || blk != cur_blk_) {
        if (has_block_ && blk == cur_blk_ + 1 && !cur_block_.empty() &&
            (e.ts - width_ns_ < cur_block_.back().ts)) {
          build_prev_from_cur();
        } else {
          prev_valid_ = false;
          prev_pos_ = 0;
          prev_ts_.clear();
        }
        reset_cur_block(blk);
      }
      cur_block_.push_back(e);

      const std::int64_t cutoff = e.ts - width_ns_;
      if (prev_valid_) {
        while (prev_pos_ < prev_ts_.size() && prev_ts_[prev_pos_] <= cutoff) ++prev_pos_;
        if (prev_pos_ >= prev_ts_.size()) prev_valid_ = false;
      }
      const bool earlier = prev_valid_;

      const double v = e.value;
      double res = kNaN;

      if (agg_ == Agg::Sum) {
        double x = 0.0;
        if (std::isfinite(v)) {
          ++n2_;
          x = v;
        } else if (v == kInf) {
          ++cur_up_;
        } else if (v == -kInf) {
          ++cur_down_;
        }
        const double sum_f = kahan_step(s2_acc_, cs2_, x);
        std::size_t n1 = 0, up1 = 0, dn1 = 0;
        double part1 = 0.0;
        if (earlier) {
          const std::size_t k = prev_pos_;
          n1 = prev_count_b_[k];
          part1 = prev_sum_b_[k];
          if (prev_has_inf_) {
            up1 = prev_up_b_[k];
            dn1 = prev_down_b_[k];
          }
        }
        const std::size_t n = n1 + n2_;
        const std::size_t up = up1 + cur_up_;
        const std::size_t down = dn1 + cur_down_;
        const std::size_t present = n + up + down;
        if (present >= least_) {
          if (up > 0 && down > 0) res = kNaN;
          else if (up > 0) res = kInf;
          else if (down > 0) res = -kInf;
          else res = part1 + sum_f;
        }
      } else if (agg_ == Agg::Mean) {
        double x = 0.0;
        if (std::isfinite(v)) {
          ++n2_;
          if (v < lo_f_) lo_f_ = v;
          if (v >= hi_f_) hi_f_ = v;
          x = v;
        } else if (v == kInf) {
          ++cur_up_;
        } else if (v == -kInf) {
          ++cur_down_;
        }
        const double sum_f = kahan_step(s2_acc_, cs2_, x);
        std::size_t n1 = 0, up1 = 0, dn1 = 0;
        double part1 = 0.0, lo = lo_f_, hi = hi_f_;
        if (earlier) {
          const std::size_t k = prev_pos_;
          n1 = prev_count_b_[k];
          part1 = prev_sum_b_[k];
          if (prev_min_b_[k] < lo) lo = prev_min_b_[k];
          if (prev_max_b_[k] > hi) hi = prev_max_b_[k];
          if (prev_has_inf_) {
            up1 = prev_up_b_[k];
            dn1 = prev_down_b_[k];
          }
        }
        const std::size_t n = n1 + n2_;
        const std::size_t up = up1 + cur_up_;
        const std::size_t down = dn1 + cur_down_;
        const std::size_t present = n + up + down;
        if (present >= least_) {
          if (up > 0 && down > 0) res = kNaN;
          else if (up > 0) res = kInf;
          else if (down > 0) res = -kInf;
          else if (present == 0) res = kNaN;
          else if (lo == hi) res = hi;
          else res = (part1 + sum_f) / static_cast<double>(present);
        }
      } else {
        double yf = 0.0, yf2 = 0.0;
        if (std::isfinite(v)) {
          if (!has_cf_) {
            c_f_ = v;
            has_cf_ = true;
          }
          ++n2_;
          if (v < lo_f_) lo_f_ = v;
          if (v > hi_f_) hi_f_ = v;
          yf = v - c_f_;
          yf2 = yf * yf;
        } else if (v == kInf) {
          ++cur_up_;
        } else if (v == -kInf) {
          ++cur_down_;
        }
        const double s2 = kahan_step(s2_acc_, cs2_, yf);
        const double q2 = kahan_step(q2_acc_, cq2_, yf2);
        std::size_t n1 = 0, up1 = 0, dn1 = 0;
        double s1 = 0.0, q1 = 0.0, lo = lo_f_, hi = hi_f_;
        if (earlier) {
          const std::size_t k = prev_pos_;
          n1 = prev_count_b_[k];
          s1 = prev_sum_b_[k];
          q1 = prev_qb_[k];
          if (prev_min_b_[k] < lo) lo = prev_min_b_[k];
          if (prev_max_b_[k] > hi) hi = prev_max_b_[k];
          if (prev_has_inf_) {
            up1 = prev_up_b_[k];
            dn1 = prev_down_b_[k];
          }
        }
        const std::size_t n = n1 + n2_;
        const std::size_t up = up1 + cur_up_;
        const std::size_t down = dn1 + cur_down_;
        const std::size_t present = n + up + down;
        if (present >= least_) {
          if (up + down > 0) {
            if (n == 0 && ((up >= 2 && down == 0) || (down >= 2 && up == 0))) {
              res = 0.0;
            }
          } else if (n >= 2) {
            if (lo == hi) {
              res = 0.0;
            } else {
              const double n1f = static_cast<double>(n1);
              const double n2f = static_cast<double>(n2_);
              const double nf = static_cast<double>(n);
              const double m2_1 = (n1 > 0) ? (q1 - (s1 * s1) / n1f) : 0.0;
              const double m2_2 = (n2_ > 0) ? (q2 - (s2 * s2) / n2f) : 0.0;
              double term = 0.0;
              if (n1 > 0 && n2_ > 0) {
                const double delta = (c_f_ - prev_c_b_) + (s2 / n2f - s1 / n1f);
                term = (((delta * delta) * n1f) * n2f) / nf;
              }
              const double joined = (m2_1 + m2_2) + term;
              const double clamped = (joined <= 0.0) ? 0.0 : joined;
              res = std::sqrt(clamped / static_cast<double>(n - 1));
            }
          }
        }
      }
      out.push_back({e.ts, res});
    }
  }

  std::int64_t width_ns_;
  std::string how_;
  std::optional<std::size_t> min_count_;
  std::size_t least_;
  Agg agg_;

  // State for count/min/max/first/last
  std::deque<Event> win_;
  std::size_t n_valid_ = 0;

  // State for block-based own-rows sum/mean/std
  bool has_block_ = false;
  std::int64_t cur_blk_ = 0;
  std::vector<Event> cur_block_;
  bool has_cf_ = false;
  double c_f_ = 0.0;
  std::size_t n2_ = 0;
  std::size_t cur_up_ = 0;
  std::size_t cur_down_ = 0;
  double s2_acc_ = 0.0;
  double cs2_ = 0.0;
  double q2_acc_ = 0.0;
  double cq2_ = 0.0;
  double lo_f_ = kInf;
  double hi_f_ = -kInf;

  bool prev_valid_ = false;
  bool prev_has_inf_ = false;
  std::size_t prev_pos_ = 0;
  double prev_c_b_ = 0.0;
  std::vector<std::int64_t> prev_ts_;
  std::vector<std::size_t> prev_count_b_;
  std::vector<std::size_t> prev_up_b_;
  std::vector<std::size_t> prev_down_b_;
  std::vector<double> prev_sum_b_;
  std::vector<double> prev_qb_;
  std::vector<double> prev_min_b_;
  std::vector<double> prev_max_b_;
};

class OnlinePaired {
 public:
  OnlinePaired(std::int64_t width_ns, std::string how, std::optional<std::size_t> min_count)
      : width_ns_(width_ns),
        least_(std::max<std::size_t>(2, min_count.value_or(2))),
        agg_(parse_paired_agg(how)),
        need_xx_(agg_ == PairedAgg::Corr),
        need_yy_(agg_ == PairedAgg::Beta || agg_ == PairedAgg::Corr) {}

  void step(const Batch& ea, const Batch& eb, bool flush, Batch& out) {
    out.clear();
    for (const Event& e : ea) {
      if (!has_max_a_ || e.ts > max_a_) {
        max_a_ = e.ts;
        has_max_a_ = true;
      }
      qa_.push_back(e);
    }
    for (const Event& e : eb) {
      if (!has_max_b_ || e.ts > max_b_) {
        max_b_ = e.ts;
        has_max_b_ = true;
      }
      qb_.push_back(e);
    }
    while (true) {
      if (!qa_.empty() && !qb_.empty()) {
        const Event& x = qa_.front();
        const Event& y = qb_.front();
        if (x.ts == y.ts) {
          push_pair(x.ts, x.value, y.value, out);
          qa_.pop_front();
          qb_.pop_front();
        } else if (x.ts < y.ts) {
          push_pair(x.ts, x.value, kNaN, out);
          qa_.pop_front();
        } else {
          push_pair(y.ts, kNaN, y.value, out);
          qb_.pop_front();
        }
      } else if (!qa_.empty() && (flush || (has_max_b_ && qa_.front().ts < max_b_))) {
        push_pair(qa_.front().ts, qa_.front().value, kNaN, out);
        qa_.pop_front();
      } else if (!qb_.empty() && (flush || (has_max_a_ && qb_.front().ts < max_a_))) {
        push_pair(qb_.front().ts, kNaN, qb_.front().value, out);
        qb_.pop_front();
      } else {
        break;
      }
    }
  }

 private:
  struct PairEvent {
    std::int64_t ts;
    double x;
    double y;
  };

  void build_prev_from_cur() {
    const std::size_t m = cur_block_.size();
    prev_has_inf_ = (cur_inf_ > 0);
    prev_ts_.resize(m);
    prev_n_b_.resize(m);
    prev_sx_b_.resize(m);
    prev_sy_b_.resize(m);
    prev_qxy_b_.resize(m);
    if (need_xx_) prev_qxx_b_.resize(m);
    if (need_yy_) prev_qyy_b_.resize(m);
    prev_minx_b_.resize(m);
    prev_maxx_b_.resize(m);
    prev_miny_b_.resize(m);
    prev_maxy_b_.resize(m);
    if (prev_has_inf_) prev_inf_b_.resize(m);

    bool has_cb = false;
    double cx_b = 0.0, cy_b = 0.0;
    std::size_t nb = 0, infb = 0;
    double sxb = 0.0, csxb = 0.0, syb = 0.0, csyb = 0.0;
    double qxyb = 0.0, cqxyb = 0.0, qxxb = 0.0, cqxxb = 0.0, qyyb = 0.0, cqyyb = 0.0;
    double lox = kInf, hix = -kInf, loy = kInf, hiy = -kInf;

    for (std::size_t k = m; k-- > 0;) {
      prev_ts_[k] = cur_block_[k].ts;
      const double x = cur_block_[k].x;
      const double y = cur_block_[k].y;
      double ub = 0.0, vb = 0.0, uvb = 0.0, uub = 0.0, vvb = 0.0;
      if (std::isfinite(x) && std::isfinite(y)) {
        if (!has_cb) {
          cx_b = x;
          cy_b = y;
          has_cb = true;
        }
        ++nb;
        if (x < lox) lox = x;
        if (x > hix) hix = x;
        if (y < loy) loy = y;
        if (y > hiy) hiy = y;
        ub = x - cx_b;
        vb = y - cy_b;
        uvb = ub * vb;
        uub = ub * ub;
        vvb = vb * vb;
      } else if (!std::isnan(x) && !std::isnan(y)) {
        ++infb;
      }
      prev_sx_b_[k] = kahan_step(sxb, csxb, ub);
      prev_sy_b_[k] = kahan_step(syb, csyb, vb);
      prev_qxy_b_[k] = kahan_step(qxyb, cqxyb, uvb);
      if (need_xx_) prev_qxx_b_[k] = kahan_step(qxxb, cqxxb, uub);
      if (need_yy_) prev_qyy_b_[k] = kahan_step(qyyb, cqyyb, vvb);
      prev_n_b_[k] = nb;
      prev_minx_b_[k] = lox;
      prev_maxx_b_[k] = hix;
      prev_miny_b_[k] = loy;
      prev_maxy_b_[k] = hiy;
      if (prev_has_inf_) prev_inf_b_[k] = infb;
    }
    prev_cx_b_ = cx_b;
    prev_cy_b_ = cy_b;
    prev_valid_ = true;
    prev_pos_ = 0;
  }

  void reset_cur_block(std::int64_t blk) noexcept {
    has_block_ = true;
    cur_blk_ = blk;
    cur_block_.clear();
    has_cf_ = false;
    cx_f_ = 0.0;
    cy_f_ = 0.0;
    n2_ = 0;
    cur_inf_ = 0;
    sx2_acc_ = 0.0;
    csx2_ = 0.0;
    sy2_acc_ = 0.0;
    csy2_ = 0.0;
    qxy2_acc_ = 0.0;
    cqxy2_ = 0.0;
    qxx2_acc_ = 0.0;
    cqxx2_ = 0.0;
    qyy2_acc_ = 0.0;
    cqyy2_ = 0.0;
    lox_f_ = kInf;
    hix_f_ = -kInf;
    loy_f_ = kInf;
    hiy_f_ = -kInf;
  }

  void push_pair(std::int64_t ts, double x, double y, Batch& out) {
    const std::int64_t blk = block_of(ts, width_ns_);
    if (!has_block_ || blk != cur_blk_) {
      if (has_block_ && blk == cur_blk_ + 1 && !cur_block_.empty() &&
          (ts - width_ns_ < cur_block_.back().ts)) {
        build_prev_from_cur();
      } else {
        prev_valid_ = false;
        prev_pos_ = 0;
        prev_ts_.clear();
      }
      reset_cur_block(blk);
    }
    cur_block_.push_back({ts, x, y});

    const std::int64_t cutoff = ts - width_ns_;
    if (prev_valid_) {
      while (prev_pos_ < prev_ts_.size() && prev_ts_[prev_pos_] <= cutoff) ++prev_pos_;
      if (prev_pos_ >= prev_ts_.size()) prev_valid_ = false;
    }

    double uf = 0.0, vf = 0.0, uvf = 0.0, uuf = 0.0, vvf = 0.0;
    if (std::isfinite(x) && std::isfinite(y)) {
      if (!has_cf_) {
        cx_f_ = x;
        cy_f_ = y;
        has_cf_ = true;
      }
      ++n2_;
      if (x < lox_f_) lox_f_ = x;
      if (x > hix_f_) hix_f_ = x;
      if (y < loy_f_) loy_f_ = y;
      if (y > hiy_f_) hiy_f_ = y;
      uf = x - cx_f_;
      vf = y - cy_f_;
      uvf = uf * vf;
      uuf = uf * uf;
      vvf = vf * vf;
    } else if (!std::isnan(x) && !std::isnan(y)) {
      ++cur_inf_;
    }

    const double sx2 = kahan_step(sx2_acc_, csx2_, uf);
    const double sy2 = kahan_step(sy2_acc_, csy2_, vf);
    const double qxy2 = kahan_step(qxy2_acc_, cqxy2_, uvf);
    const double qxx2 = need_xx_ ? kahan_step(qxx2_acc_, cqxx2_, uuf) : 0.0;
    const double qyy2 = need_yy_ ? kahan_step(qyy2_acc_, cqyy2_, vvf) : 0.0;

    std::size_t n1 = 0, inf1 = 0;
    double sx1 = 0.0, sy1 = 0.0, qxy1 = 0.0, qxx1 = 0.0, qyy1 = 0.0;
    double lox = lox_f_, hix = hix_f_, loy = loy_f_, hiy = hiy_f_;
    if (prev_valid_) {
      const std::size_t k = prev_pos_;
      n1 = prev_n_b_[k];
      if (prev_has_inf_) inf1 = prev_inf_b_[k];
      sx1 = prev_sx_b_[k];
      sy1 = prev_sy_b_[k];
      qxy1 = prev_qxy_b_[k];
      if (need_xx_) qxx1 = prev_qxx_b_[k];
      if (need_yy_) qyy1 = prev_qyy_b_[k];
      if (prev_minx_b_[k] < lox) lox = prev_minx_b_[k];
      if (prev_maxx_b_[k] > hix) hix = prev_maxx_b_[k];
      if (prev_miny_b_[k] < loy) loy = prev_miny_b_[k];
      if (prev_maxy_b_[k] > hiy) hiy = prev_maxy_b_[k];
    }

    const std::size_t n = n1 + n2_;
    const std::size_t inf_cnt = inf1 + cur_inf_;
    if (inf_cnt > 0 || n < least_) {
      out.push_back({ts, kNaN});
      return;
    }
    const double n1f = static_cast<double>(n1);
    const double n2f = static_cast<double>(n2_);
    const double nf = static_cast<double>(n);
    const bool both = (n1 > 0 && n2_ > 0);
    const double du = both ? ((cx_f_ - prev_cx_b_) + (sx2 / n2f - sx1 / n1f)) : 0.0;
    const double dv = both ? ((cy_f_ - prev_cy_b_) + (sy2 / n2f - sy1 / n1f)) : 0.0;

    const double mxy_1 = (n1 > 0) ? (qxy1 - (sx1 * sy1) / n1f) : 0.0;
    const double mxy_2 = (n2_ > 0) ? (qxy2 - (sx2 * sy2) / n2f) : 0.0;
    const double term_xy = both ? ((((du * dv) * n1f) * n2f) / nf) : 0.0;
    const double cxy = (mxy_1 + mxy_2) + term_xy;

    double cxx = 0.0;
    if (need_xx_) {
      const double mxx_1 = (n1 > 0) ? (qxx1 - (sx1 * sx1) / n1f) : 0.0;
      const double mxx_2 = (n2_ > 0) ? (qxx2 - (sx2 * sx2) / n2f) : 0.0;
      const double term_xx = both ? ((((du * du) * n1f) * n2f) / nf) : 0.0;
      cxx = (mxx_1 + mxx_2) + term_xx;
    }

    double cyy = 0.0;
    if (need_yy_) {
      const double myy_1 = (n1 > 0) ? (qyy1 - (sy1 * sy1) / n1f) : 0.0;
      const double myy_2 = (n2_ > 0) ? (qyy2 - (sy2 * sy2) / n2f) : 0.0;
      const double term_yy = both ? ((((dv * dv) * n1f) * n2f) / nf) : 0.0;
      cyy = (myy_1 + myy_2) + term_yy;
    }

    out.push_back({ts, paired_finalize(n, cxy, cxx, cyy, lox == hix, loy == hiy, agg_)});
  }

  std::int64_t width_ns_;
  std::size_t least_;
  PairedAgg agg_;
  bool need_xx_;
  bool need_yy_;

  std::deque<Event> qa_, qb_;
  bool has_max_a_ = false;
  bool has_max_b_ = false;
  std::int64_t max_a_ = 0;
  std::int64_t max_b_ = 0;

  bool has_block_ = false;
  std::int64_t cur_blk_ = 0;
  std::vector<PairEvent> cur_block_;
  bool has_cf_ = false;
  double cx_f_ = 0.0, cy_f_ = 0.0;
  std::size_t n2_ = 0;
  std::size_t cur_inf_ = 0;
  double sx2_acc_ = 0.0, csx2_ = 0.0, sy2_acc_ = 0.0, csy2_ = 0.0;
  double qxy2_acc_ = 0.0, cqxy2_ = 0.0, qxx2_acc_ = 0.0, cqxx2_ = 0.0, qyy2_acc_ = 0.0, cqyy2_ = 0.0;
  double lox_f_ = kInf, hix_f_ = -kInf, loy_f_ = kInf, hiy_f_ = -kInf;

  bool prev_valid_ = false;
  bool prev_has_inf_ = false;
  std::size_t prev_pos_ = 0;
  double prev_cx_b_ = 0.0, prev_cy_b_ = 0.0;
  std::vector<std::int64_t> prev_ts_;
  std::vector<std::size_t> prev_n_b_;
  std::vector<std::size_t> prev_inf_b_;
  std::vector<double> prev_sx_b_, prev_sy_b_, prev_qxy_b_, prev_qxx_b_, prev_qyy_b_;
  std::vector<double> prev_minx_b_, prev_maxx_b_, prev_miny_b_, prev_maxy_b_;
};

class OnlineEwm {
 public:
  OnlineEwm(std::int64_t halflife_ns, std::string how)
      : ln2_over_h_(std::log(2.0) / static_cast<double>(halflife_ns)), how_(std::move(how)) {}

  void step(const Batch& in, Batch& out) {
    out.clear();
    if (in.empty()) return;
    out.reserve(in.size());
    for (const Event& e : in) {
      if (count_ > 0 && e.ts > last_t_) {
        const double d = std::exp(-ln2_over_h_ * static_cast<double>(e.ts - last_t_));
        w_ *= d;
        w2_ *= d * d;
        m2_ *= d;
        last_t_ = e.ts;
      }
      if (!is_nan(e.value)) {
        if (count_ == 0) {
          count_ = 1; w_ = 1.0; w2_ = 1.0; mean_ = e.value; m2_ = 0.0;
          lo_ = e.value; hi_ = e.value; last_t_ = e.ts;
        } else {
          ++count_;
          const double w_prev = w_;
          w_ = w_prev + 1.0;
          w2_ += 1.0;
          const double delta = e.value - mean_;
          mean_ += delta / w_;
          m2_ += (w_prev / w_) * delta * delta;
          if (e.value < lo_) lo_ = e.value;
          if (e.value > hi_) hi_ = e.value;
        }
      }
      double res = kNaN;
      if (count_ > 0) {
        if (how_ == "mean") {
          res = (lo_ == hi_) ? lo_ : mean_;
        } else if (count_ >= 2) {
          if (lo_ == hi_) res = 0.0;
          else {
            const double denom = w_ - (w2_ / w_);
            if (denom > 0.0) res = std::sqrt(std::max(0.0, m2_ / denom));
          }
        }
      }
      out.push_back({e.ts, res});
    }
  }

 private:
  double ln2_over_h_;
  std::string how_;
  std::size_t count_ = 0;
  double w_ = 0.0, w2_ = 0.0, mean_ = 0.0, m2_ = 0.0, lo_ = 0.0, hi_ = 0.0;
  std::int64_t last_t_ = 0;
};

class OnlineZscore {
 public:
  void step(const Batch& in, Batch& out) {
    out.clear();
    if (in.empty()) return;
    out.reserve(in.size());
    for (const Event& e : in) {
      if (is_nan(e.value)) { out.push_back(e); continue; }
      ++n_;
      const double before = mean_;
      mean_ = before + (e.value - before) / static_cast<double>(n_);
      m2_ += (e.value - mean_) * (e.value - before);
      if (e.value < lo_) lo_ = e.value;
      if (e.value > hi_) hi_ = e.value;
      double res = kNaN;
      if (n_ >= 2 && lo_ != hi_) {
        const double sd = std::sqrt(std::max(0.0, m2_ / static_cast<double>(n_ - 1)));
        if (sd > 0.0) res = (e.value - mean_) / sd;
      }
      out.push_back({e.ts, res});
    }
  }

 private:
  std::size_t n_ = 0;
  double mean_ = 0.0, m2_ = 0.0, lo_ = kInf, hi_ = -kInf;
};

class OnlineMinmax {
 public:
  void step(const Batch& in, Batch& out) {
    out.clear();
    if (in.empty()) return;
    out.reserve(in.size());
    for (const Event& e : in) {
      if (is_nan(e.value)) { out.push_back(e); continue; }
      if (e.value < lo_) lo_ = e.value;
      if (e.value > hi_) hi_ = e.value;
      out.push_back({e.ts, lo_ != hi_ ? (e.value - lo_) / (hi_ - lo_) : kNaN});
    }
  }

 private:
  double lo_ = kInf, hi_ = -kInf;
};

inline void map_neg(const Batch& in, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) out.push_back({e.ts, -e.value});
}

inline void map_binop_scalar(const Batch& in, double c, char op, bool scalar_left, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) {
    out.push_back({e.ts, scalar_left ? apply_binop(c, e.value, op) : apply_binop(e.value, c, op)});
  }
}

inline void map_shift(const Batch& in, std::int64_t by_ns, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) out.push_back({e.ts + by_ns, e.value});
}

inline void map_fill_scalar(const Batch& in, double c, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) out.push_back({e.ts, is_nan(e.value) ? c : e.value});
}

inline void map_unary_math(const Batch& in, std::string_view op, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) out.push_back({e.ts, unary_math_scalar(e.value, op)});
}

inline void map_clip_scalar(const Batch& in, double lo, double hi, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) {
    const double v = e.value;
    out.push_back({e.ts, (is_nan(v) || is_nan(lo) || is_nan(hi)) ? kNaN : std::min(hi, std::max(lo, v))});
  }
}

inline void map_cmp_scalar(const Batch& in, double c, std::string_view op, bool scalar_left, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) {
    out.push_back({e.ts, scalar_left ? cmp_scalar(c, e.value, op) : cmp_scalar(e.value, c, op)});
  }
}

inline void map_where_scalar(const Batch& in, double a, double b, Batch& out) {
  out.clear();
  out.reserve(in.size());
  for (const Event& e : in) {
    out.push_back({e.ts, is_nan(e.value) ? kNaN : (e.value != 0.0 ? a : b)});
  }
}

}  // namespace stream
}  // namespace hto_rt
