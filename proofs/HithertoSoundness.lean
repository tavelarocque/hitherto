/-
  Hitherto Core Calculus: Temporal Non-Interference Proof in Lean 4
  Zero external dependencies (pure Lean 4 Init + omega).

  Models Hitherto's availability-lag type system for streams, panels, and
  universes, and proves `feature_noninterference`: any expression typed
  with `lag <= 0` (a valid Hitherto `feature`) evaluated at time `t <= T`
  cannot depend on any input event whose availability time exceeds `T`.

  Covers:
    - Lag lattice: finite integer nanosecond lags + `future` top element
    - Arithmetic / pointwise binary operations (`lagMax`)
    - `shift(s, d)` (lag - d) and `lead(s, d)` (lag + d)
    - `rolling(s, w, trailing)` (lag unchanged) and `rolling(s, w, centred)` (+ half)
    - `bar(s, w, at_end)` (lag unchanged) and `bar(s, w, at_start)` (+ w)
    - `asof(a, b, backward)` (`lagMax`) and `fill(s, b)` (`lagMax`)
    - Expanding prefix operators (`zscore(expanding)`, `minmax(expanding)`, `ewm`)
    - Panel/Universe operators (`present`, `top`, `move`, `across`)
    - End-to-end structural soundness (`expr_sound`) and `feature_noninterference`
-/

namespace Hitherto

abbrev Sym := Nat

/-- Availability lag: either a finite nanosecond offset or unbounded `future`. -/
inductive Lag where
  | finite : Int -> Lag
  | future : Lag
  deriving DecidableEq, Repr

/-- Partial order on lags: `future` is top. -/
@[simp] def lagLe : Lag -> Lag -> Prop
  | _, Lag.future => True
  | Lag.future, Lag.finite _ => False
  | Lag.finite a, Lag.finite b => a <= b

/-- Least upper bound of two lags. -/
@[simp] def lagMax : Lag -> Lag -> Lag
  | Lag.future, _ => Lag.future
  | _, Lag.future => Lag.future
  | Lag.finite a, Lag.finite b => Lag.finite (max a b)

/-- Shifting a lag by a finite offset (`+d` for lead/at_start/centred, `-d` for shift). -/
@[simp] def lagAdd : Lag -> Int -> Lag
  | Lag.future, _ => Lag.future
  | Lag.finite a, d => Lag.finite (a + d)

/-- Whether a row stamped at `t` with availability lag `l` is known by cut time `T`. -/
@[simp] def KnownBy (T : Int) : Lag -> Int -> Prop
  | Lag.future, _ => False
  | Lag.finite d, t => t + d <= T

theorem knownBy_mono {T t : Int} {l1 l2 : Lag}
    (hle : lagLe l1 l2) (hk : KnownBy T l2 t) : KnownBy T l1 t := by
  cases l1 with
  | future =>
    cases l2 with
    | future => exact hk
    | finite _ => exact False.elim hle
  | finite a =>
    cases l2 with
    | future => exact False.elim hk
    | finite b =>
      simp only [KnownBy, lagLe] at hle hk ⊢
      omega

theorem lagLe_max_left (l1 l2 : Lag) : lagLe l1 (lagMax l1 l2) := by
  cases l1 <;> cases l2 <;> simp [lagLe, lagMax] <;> omega

theorem lagLe_max_right (l1 l2 : Lag) : lagLe l2 (lagMax l1 l2) := by
  cases l1 <;> cases l2 <;> simp [lagLe, lagMax] <;> omega

theorem knownBy_zero {T t : Int} {l : Lag}
    (hle : lagLe l (Lag.finite 0)) (ht : t <= T) : KnownBy T l t := by
  apply knownBy_mono hle
  simp only [KnownBy]
  omega

/-- Semantic domains: streams, panels, and universes. -/
abbrev Stream (V : Type) := Int -> Option V
abbrev Panel (V : Type) := Sym -> Stream V
abbrev Universe := Sym -> Int -> Bool

/-- Two streams agree on every row known by cut time `T` at lag `l`. -/
def StreamAgree (T : Int) (l : Lag) {V : Type} (s1 s2 : Stream V) : Prop :=
  forall t : Int, KnownBy T l t -> s1 t = s2 t

/-- Two panels agree on every symbol's stream up to cut time `T` at lag `l`. -/
def PanelAgree (T : Int) (l : Lag) {V : Type} (p1 p2 : Panel V) : Prop :=
  forall sym : Sym, StreamAgree T l (p1 sym) (p2 sym)

/-- Two universes agree on membership for every bar known by `T` at lag `l`. -/
def UniverseAgree (T : Int) (l : Lag) (u1 u2 : Universe) : Prop :=
  forall sym : Sym, forall t : Int, KnownBy T l t -> u1 sym t = u2 sym t

theorem streamAgree_mono {T : Int} {l1 l2 : Lag} {V : Type} {s1 s2 : Stream V}
    (hle : lagLe l1 l2) (ha : StreamAgree T l1 s1 s2) : StreamAgree T l2 s1 s2 := by
  intro t hk
  exact ha t (knownBy_mono hle hk)

-- ---------------------------------------------------------------------------
-- Semantic operator definitions and per-operator soundness lemmas
-- ---------------------------------------------------------------------------

/-- Pointwise binary operation (arithmetic or `fill`). -/
def semBinop {V : Type} (op : Option V -> Option V -> Option V)
    (a b : Stream V) : Stream V :=
  fun t => op (a t) (b t)

theorem sound_binop {T : Int} {l1 l2 : Lag} {V : Type}
    (op : Option V -> Option V -> Option V)
    {a1 a2 b1 b2 : Stream V}
    (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (lagMax l1 l2) (semBinop op a1 b1) (semBinop op a2 b2) := by
  intro t hk
  have hka : KnownBy T l1 t := knownBy_mono (lagLe_max_left l1 l2) hk
  have hkb : KnownBy T l2 t := knownBy_mono (lagLe_max_right l1 l2) hk
  simp [semBinop, ha t hka, hb t hkb]

/-- `shift(s, d)` moves every row later by `d` (value at `t` comes from `t - d`). -/
def semShift {V : Type} (d : Int) (s : Stream V) : Stream V :=
  fun t => s (t - d)

theorem sound_shift {T : Int} {l : Lag} {V : Type} (d : Int) {s1 s2 : Stream V}
    (hs : StreamAgree T l s1 s2) :
    StreamAgree T (lagAdd l (-d)) (semShift d s1) (semShift d s2) := by
  intro t hk
  cases l with
  | future => exact False.elim hk
  | finite a =>
    apply hs (t - d)
    simp only [KnownBy, lagAdd] at hk ⊢
    omega

/-- `lead(s, d)` moves every row earlier by `d` (value at `t` comes from `t + d`). -/
def semLead {V : Type} (d : Int) (s : Stream V) : Stream V :=
  fun t => s (t + d)

theorem sound_lead {T : Int} {l : Lag} {V : Type} (d : Int) {s1 s2 : Stream V}
    (hs : StreamAgree T l s1 s2) :
    StreamAgree T (lagAdd l d) (semLead d s1) (semLead d s2) := by
  intro t hk
  cases l with
  | future => exact False.elim hk
  | finite a =>
    apply hs (t + d)
    simp only [KnownBy, lagAdd] at hk ⊢
    omega

/-- Any operator whose output at `t` depends only on input timestamps `u <= t + reach`.
    Covers:
      - `rolling(..., trailing)` (`reach = 0`)
      - `rolling(..., centred)` (`reach = half`)
      - `bar(..., at_end)` (`reach = 0`)
      - `bar(..., at_start)` (`reach = width`)
      - `zscore(..., expanding)`, `minmax(..., expanding)`, `ewm(...)` (`reach = 0`)
-/
def ReachBounded {V : Type} (reach : Int) (F : Stream V -> Stream V) : Prop :=
  forall (s1 s2 : Stream V) (t : Int),
    (forall u : Int, u <= t + reach -> s1 u = s2 u) -> F s1 t = F s2 t

theorem sound_reach_bounded {T : Int} {l : Lag} {V : Type}
    (reach : Int) (F : Stream V -> Stream V) (hF : ReachBounded reach F)
    {s1 s2 : Stream V} (hs : StreamAgree T l s1 s2) :
    StreamAgree T (lagAdd l reach) (F s1) (F s2) := by
  intro t hk
  cases l with
  | future => exact False.elim hk
  | finite a =>
    apply hF s1 s2 t
    intro u hu
    apply hs u
    simp only [KnownBy, lagAdd] at hk ⊢
    omega

/-- Corollary: any causal prefix operator (`reach = 0`) preserves lag `l` unchanged. -/
theorem sound_causal_prefix {T : Int} {l : Lag} {V : Type}
    (F : Stream V -> Stream V) (hF : ReachBounded 0 F)
    {s1 s2 : Stream V} (hs : StreamAgree T l s1 s2) :
    StreamAgree T l (F s1) (F s2) := by
  have h := sound_reach_bounded 0 F hF hs
  cases l with
  | future => exact h
  | finite a =>
    intro t hk
    apply h t
    simp only [KnownBy, lagAdd] at hk ⊢
    omega

/-- Backward `asof(a, b)`: at each `t`, depends only on `a t` and `b u` for `u <= t`. -/
def CausalAsof {V : Type} (F : Stream V -> Stream V -> Stream V) : Prop :=
  forall (a1 a2 b1 b2 : Stream V) (t : Int),
    a1 t = a2 t ->
    (forall u : Int, u <= t -> b1 u = b2 u) ->
    F a1 b1 t = F a2 b2 t

theorem sound_asof_backward {T : Int} {l1 l2 : Lag} {V : Type}
    (F : Stream V -> Stream V -> Stream V) (hF : CausalAsof F)
    {a1 a2 b1 b2 : Stream V}
    (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (lagMax l1 l2) (F a1 b1) (F a2 b2) := by
  intro t hk
  have hka : KnownBy T l1 t := knownBy_mono (lagLe_max_left l1 l2) hk
  have hkb : KnownBy T l2 t := knownBy_mono (lagLe_max_right l1 l2) hk
  apply hF a1 a2 b1 b2 t (ha t hka)
  intro u hu
  cases l2 with
  | future => exact False.elim hkb
  | finite d2 =>
    apply hb u
    simp only [KnownBy] at hkb ⊢
    omega

-- ---------------------------------------------------------------------------
-- Panel and Universe operators (`present`, `top`, `move`, `across`)
-- ---------------------------------------------------------------------------

/-- `present(p)`: symbol is a member at `t` iff `p sym t` is present. -/
def semPresent {V : Type} (p : Panel V) : Universe :=
  fun sym t => (p sym t).isSome

theorem sound_present {T : Int} {l : Lag} {V : Type} {p1 p2 : Panel V}
    (hp : PanelAgree T l p1 p2) :
    UniverseAgree T l (semPresent p1) (semPresent p2) := by
  intro sym t hk
  simp [semPresent, hp sym t hk]

/-- Any cross-sectional universe constructor depending only on the slice at `t` (e.g., `top(p, n)`). -/
def PointwisePanelToUniverse {V : Type} (G : Panel V -> Universe) : Prop :=
  forall (p1 p2 : Panel V) (t : Int),
    (forall sym : Sym, p1 sym t = p2 sym t) ->
    forall sym : Sym, G p1 sym t = G p2 sym t

theorem sound_top {T : Int} {l : Lag} {V : Type}
    (G : Panel V -> Universe) (hG : PointwisePanelToUniverse G)
    {p1 p2 : Panel V} (hp : PanelAgree T l p1 p2) :
    UniverseAgree T l (G p1) (G p2) := by
  intro sym t hk
  exact hG p1 p2 t (fun s => hp s t hk) sym

/-- `shift(u, d)` on a universe moves membership later by `d`. -/
def semMoveUniverse (d : Int) (u : Universe) : Universe :=
  fun sym t => u sym (t - d)

theorem sound_move_universe {T : Int} {l : Lag} (d : Int) {u1 u2 : Universe}
    (hu : UniverseAgree T l u1 u2) :
    UniverseAgree T (lagAdd l (-d)) (semMoveUniverse d u1) (semMoveUniverse d u2) := by
  intro sym t hk
  cases l with
  | future => exact False.elim hk
  | finite a =>
    apply hu sym (t - d)
    simp only [KnownBy, lagAdd] at hk ⊢
    omega

/-- Cross-sectional `across(p, u, mode)` into a stream (`mean`, `sum`, `count`) or panel (`demean`, `zscore`, `rank`). -/
def PointwiseAcrossStream {V : Type} (H : Panel V -> Universe -> Stream V) : Prop :=
  forall (p1 p2 : Panel V) (u1 u2 : Universe) (t : Int),
    (forall sym : Sym, p1 sym t = p2 sym t) ->
    (forall sym : Sym, u1 sym t = u2 sym t) ->
    H p1 u1 t = H p2 u2 t

theorem sound_across_stream {T : Int} {lp lu : Lag} {V : Type}
    (H : Panel V -> Universe -> Stream V) (hH : PointwiseAcrossStream H)
    {p1 p2 : Panel V} {u1 u2 : Universe}
    (hp : PanelAgree T lp p1 p2) (hu : UniverseAgree T lu u1 u2) :
    StreamAgree T (lagMax lp lu) (H p1 u1) (H p2 u2) := by
  intro t hk
  have hkp : KnownBy T lp t := knownBy_mono (lagLe_max_left lp lu) hk
  have hku : KnownBy T lu t := knownBy_mono (lagLe_max_right lp lu) hk
  exact hH p1 p2 u1 u2 t (fun s => hp s t hkp) (fun s => hu s t hku)

def PointwiseAcrossPanel {V : Type} (H : Panel V -> Universe -> Panel V) : Prop :=
  forall (p1 p2 : Panel V) (u1 u2 : Universe) (t : Int),
    (forall sym : Sym, p1 sym t = p2 sym t) ->
    (forall sym : Sym, u1 sym t = u2 sym t) ->
    forall sym : Sym, H p1 u1 sym t = H p2 u2 sym t

theorem sound_across_panel {T : Int} {lp lu : Lag} {V : Type}
    (H : Panel V -> Universe -> Panel V) (hH : PointwiseAcrossPanel H)
    {p1 p2 : Panel V} {u1 u2 : Universe}
    (hp : PanelAgree T lp p1 p2) (hu : UniverseAgree T lu u1 u2) :
    PanelAgree T (lagMax lp lu) (H p1 u1) (H p2 u2) := by
  intro sym t hk
  have hkp : KnownBy T lp t := knownBy_mono (lagLe_max_left lp lu) hk
  have hku : KnownBy T lu t := knownBy_mono (lagLe_max_right lp lu) hk
  exact hH p1 p2 u1 u2 t (fun s => hp s t hkp) (fun s => hu s t hku) sym

-- ---------------------------------------------------------------------------
-- Core Hitherto Stream Expression Calculus & End-to-End Soundness
-- ---------------------------------------------------------------------------

/-- Core typed stream expressions with abstract causal / bounded-reach primitives. -/
inductive Expr (V : Type) where
  | var     : Nat -> Expr V
  | binop   : (Option V -> Option V -> Option V) -> Expr V -> Expr V -> Expr V
  | shift   : Int -> Expr V -> Expr V
  | lead    : Int -> Expr V -> Expr V
  | bounded : (reach : Int) -> (F : Stream V -> Stream V) -> ReachBounded reach F -> Expr V -> Expr V
  | asof    : (F : Stream V -> Stream V -> Stream V) -> CausalAsof F -> Expr V -> Expr V -> Expr V
  | full    : (Stream V -> Stream V) -> Expr V -> Expr V

/-- Typing judgment: `HasLag Γ e l` means `e` has availability lag `l` under context `Γ`. -/
inductive HasLag {V : Type} (Γ : Nat -> Lag) : Expr V -> Lag -> Prop where
  | var (x : Nat) :
      HasLag Γ (Expr.var x) (Γ x)
  | binop {op e1 e2 l1 l2} :
      HasLag Γ e1 l1 -> HasLag Γ e2 l2 ->
      HasLag Γ (Expr.binop op e1 e2) (lagMax l1 l2)
  | shift {d e l} :
      HasLag Γ e l ->
      HasLag Γ (Expr.shift d e) (lagAdd l (-d))
  | lead {d e l} :
      HasLag Γ e l ->
      HasLag Γ (Expr.lead d e) (lagAdd l d)
  | bounded {reach F hF e l} :
      HasLag Γ e l ->
      HasLag Γ (Expr.bounded reach F hF e) (lagAdd l reach)
  | asof {F hF a b l1 l2} :
      HasLag Γ a l1 -> HasLag Γ b l2 ->
      HasLag Γ (Expr.asof F hF a b) (lagMax l1 l2)
  | full {F e l} :
      HasLag Γ e l ->
      HasLag Γ (Expr.full F e) Lag.future
  | sub {e l1 l2} :
      HasLag Γ e l1 -> lagLe l1 l2 ->
      HasLag Γ e l2

/-- Denotational evaluator for core stream expressions. -/
def eval {V : Type} (ρ : Nat -> Stream V) : Expr V -> Stream V
  | Expr.var x => ρ x
  | Expr.binop op e1 e2 => semBinop op (eval ρ e1) (eval ρ e2)
  | Expr.shift d e => semShift d (eval ρ e)
  | Expr.lead d e => semLead d (eval ρ e)
  | Expr.bounded _ F _ e => F (eval ρ e)
  | Expr.asof F _ a b => F (eval ρ a) (eval ρ b)
  | Expr.full F e => F (eval ρ e)

/-- Two input environments agree on every input available by cut time `T`. -/
def EnvAgree {V : Type} (T : Int) (Γ : Nat -> Lag) (ρ1 ρ2 : Nat -> Stream V) : Prop :=
  forall x : Nat, StreamAgree T (Γ x) (ρ1 x) (ρ2 x)

/-- Structural soundness: every well-typed expression respects its inferred lag `l`. -/
theorem expr_sound {V : Type} {T : Int} {Γ : Nat -> Lag} {ρ1 ρ2 : Nat -> Stream V}
    {e : Expr V} {l : Lag}
    (ht : HasLag Γ e l) (henv : EnvAgree T Γ ρ1 ρ2) :
    StreamAgree T l (eval ρ1 e) (eval ρ2 e) := by
  induction ht with
  | var x =>
    exact henv x
  | binop _ _ ih1 ih2 =>
    exact sound_binop _ ih1 ih2
  | shift _ ih =>
    exact sound_shift _ ih
  | lead _ ih =>
    exact sound_lead _ ih
  | @bounded reach F hF _ _ _ ih =>
    exact sound_reach_bounded reach F hF ih
  | @asof F hF _ _ _ _ _ _ ih1 ih2 =>
    exact sound_asof_backward F hF ih1 ih2
  | full _ _ =>
    intro _ hk
    exact False.elim hk
  | sub _ hle ih =>
    exact streamAgree_mono hle ih

/-- Main Theorem: Feature Temporal Non-Interference.
    If `e` is accepted as a Hitherto `feature` (its checked lag satisfies `l <= 0`),
    then for any cut time `T` and any two input histories that agree on all data
    available by `T`, `e` produces the exact same output at every timestamp `t <= T`. -/
theorem feature_noninterference {V : Type} {T : Int} {Γ : Nat -> Lag}
    {ρ1 ρ2 : Nat -> Stream V} {e : Expr V} {l : Lag}
    (ht : HasLag Γ e l)
    (hfeat : lagLe l (Lag.finite 0))
    (henv : EnvAgree T Γ ρ1 ρ2) :
    forall t : Int, t <= T -> eval ρ1 e t = eval ρ2 e t := by
  intro t ht_le
  exact expr_sound ht henv t (knownBy_zero hfeat ht_le)

-- ---------------------------------------------------------------------------
-- Bitemporal / Point-in-Time Soundness (Restatement Non-Interference)
-- ---------------------------------------------------------------------------

/-- A bitemporal series maps `(event_ts, known_ts)` to an optional published value. -/
abbrev Bitemporal (V : Type) := Int -> Int -> Option V

/-- Two bitemporal series agree up to cut time `T` iff every revision
    published at or before `T` (`known_ts <= T`) is identical. -/
def BitemporalAgree (T : Int) {V : Type} (b1 b2 : Bitemporal V) : Prop :=
  forall (ev kn : Int), kn <= T -> b1 ev kn = b2 ev kn

/-- Point-in-time `as_of(clock, bt)` reads only `clock t` and revisions with `kn <= t`. -/
def PointInTimeAsOf {V : Type} (F : Stream V -> Bitemporal V -> Stream V) : Prop :=
  forall (c1 c2 : Stream V) (b1 b2 : Bitemporal V) (t : Int),
    c1 t = c2 t ->
    (forall ev kn : Int, kn <= t -> b1 ev kn = b2 ev kn) ->
    F c1 b1 t = F c2 b2 t

/-- Theorem: Restatement Non-Interference for `as_of`.
    If `clock` has lag `l <= 0` (so `t <= T` implies `KnownBy T l t`) and two
    bitemporal histories agree on all revisions published by `T`, then late
    revisions (`known_ts > T`) cannot alter `as_of(clock, bt)` at any `t <= T`. -/
theorem sound_as_of_bitemporal {T : Int} {l : Lag} {V : Type}
    (F : Stream V -> Bitemporal V -> Stream V) (hF : PointInTimeAsOf F)
    {c1 c2 : Stream V} {b1 b2 : Bitemporal V}
    (hc : StreamAgree T l c1 c2)
    (hl : lagLe l (Lag.finite 0))
    (hb : BitemporalAgree T b1 b2) :
    forall t : Int, t <= T -> F c1 b1 t = F c2 b2 t := by
  intro t ht_le
  apply hF c1 c2 b1 b2 t (hc t (knownBy_zero hl ht_le))
  intro ev kn hkn
  apply hb ev kn
  omega

-- ---------------------------------------------------------------------------
-- Pointwise Unary & Ternary Operators (`abs`, `log`, `exp`, `sqrt`, `sign`, `clip`)
-- ---------------------------------------------------------------------------

/-- Pointwise unary map preserves lag `l` unchanged. -/
def semUnary {V : Type} (f : Option V -> Option V) (s : Stream V) : Stream V :=
  fun t => f (s t)

theorem sound_unary_pointwise {T : Int} {l : Lag} {V : Type}
    (f : Option V -> Option V) {s1 s2 : Stream V}
    (hs : StreamAgree T l s1 s2) :
    StreamAgree T l (semUnary f s1) (semUnary f s2) := by
  intro t hk
  simp [semUnary, hs t hk]

/-- Pointwise ternary map (`clip` or elementwise `where`) has lag `max(l1, max(l2, l3))`. -/
def semTernary {V : Type} (f : Option V -> Option V -> Option V -> Option V)
    (a b c : Stream V) : Stream V :=
  fun t => f (a t) (b t) (c t)

theorem sound_ternary_pointwise {T : Int} {l1 l2 l3 : Lag} {V : Type}
    (f : Option V -> Option V -> Option V -> Option V)
    {a1 a2 b1 b2 c1 c2 : Stream V}
    (ha : StreamAgree T l1 a1 a2)
    (hb : StreamAgree T l2 b1 b2)
    (hc : StreamAgree T l3 c1 c2) :
    StreamAgree T (lagMax l1 (lagMax l2 l3)) (semTernary f a1 b1 c1) (semTernary f a2 b2 c2) := by
  intro t hk
  have hka : KnownBy T l1 t := knownBy_mono (lagLe_max_left l1 (lagMax l2 l3)) hk
  have hbc : KnownBy T (lagMax l2 l3) t := knownBy_mono (lagLe_max_right l1 (lagMax l2 l3)) hk
  have hkb : KnownBy T l2 t := knownBy_mono (lagLe_max_left l2 l3) hbc
  have hkc : KnownBy T l3 t := knownBy_mono (lagLe_max_right l2 l3) hbc
  simp [semTernary, ha t hka, hb t hkb, hc t hkc]

-- ---------------------------------------------------------------------------
-- The backward `asof` loop of runtime/hto_rt.rs, as an algorithm
--
-- `sound_asof_backward` takes `CausalAsof` as a hypothesis. This section models
-- the loop the Rust runtime runs, proves what it computes, and proves that the
-- operator it computes satisfies `CausalAsof`. It is a proof about this model,
-- not about the compiled Rust.
-- ---------------------------------------------------------------------------

/-- One row of a stream as the runtime holds it: a stamp and a value. -/
abbrev Rows (V : Type) := List (Int × V)

/-- Rows in stamp order. Equal stamps are allowed. -/
def SortedRows {V : Type} (b : Rows V) : Prop := b.Pairwise (fun x y => x.1 <= y.1)

/-- The rows stamped at or before `t`. -/
def upTo {V : Type} (t : Int) (b : Rows V) : Rows V := b.filter (fun r => decide (r.1 <= t))

/-- The meaning of backward `asof`: the value of the last row at or before `t`. -/
def latest {V : Type} (t : Int) (b : Rows V) : Option V := (upTo t b).getLast?.map (·.2)

/-- The inner `while` of `asof`: take rows while they are stamped at or before `t`. -/
def drain {V : Type} (t : Int) : Rows V -> Option V -> Rows V × Option V
  | [], last => ([], last)
  | r :: rest, last => if r.1 <= t then drain t rest (some r.2) else (r :: rest, last)

/-- The outer `for` of `asof`: one pass over the clock, never going back in `b`. -/
def asofLoop {V : Type} : List Int -> Rows V -> Option V -> List (Option V)
  | [], _, _ => []
  | t :: ts, b, last =>
    (drain t b last).2 :: asofLoop ts (drain t b last).1 (drain t b last).2

theorem latest_cons_le {V : Type} {t : Int} {r : Int × V} {b : Rows V} (h : r.1 <= t) :
    latest t (r :: b) = (latest t b).or (some r.2) := by
  unfold latest upTo
  rw [List.filter_cons_of_pos (by simpa using h), List.getLast?_cons]
  cases (List.filter (fun r => decide (r.1 <= t)) b).getLast? <;> simp

/-- `latest` by recursion on the rows, which is how `proofs/rattle/specs/Lib.antt` says it. -/
theorem latest_cons {V : Type} (t : Int) (r : Int × V) (b : Rows V) :
    latest t (r :: b) = (latest t b).or (if r.1 <= t then some r.2 else none) := by
  by_cases h : r.1 <= t
  · rw [latest_cons_le h]; simp [h]
  · have : upTo t (r :: b) = upTo t b := by simp [upTo, h]
    simp [latest, this, h]

theorem latest_none_of_gt {V : Type} {t : Int} {b : Rows V} (h : ∀ r ∈ b, t < r.1) :
    latest t b = none := by
  have : upTo t b = [] := by
    unfold upTo
    rw [List.filter_eq_nil_iff]
    intro r hr
    have := h r hr
    simp; omega
  simp [latest, this]

/-- The inner loop leaves a sorted remainder, and holds the latest value. A later
    tick reads the same answer from the remainder as it would from all the rows. -/
theorem drain_spec {V : Type} {t : Int} : forall (b : Rows V) (last : Option V), SortedRows b ->
    (drain t b last).2 = (latest t b).or last ∧
    SortedRows (drain t b last).1 ∧
    forall t', t <= t' ->
      (latest t' (drain t b last).1).or (drain t b last).2 = (latest t' b).or last := by
  intro b
  induction b with
  | nil => intro last _; simp [drain, latest, upTo, SortedRows]
  | cons r rest ih =>
    intro last hs
    have hs' := List.pairwise_cons.mp hs
    by_cases h : r.1 <= t
    · have hi := ih (some r.2) hs'.2
      simp only [drain, h, ↓reduceIte]
      refine ⟨?_, hi.2.1, ?_⟩
      · rw [hi.1, latest_cons_le h]; cases latest t rest <;> simp
      · intro t' ht
        rw [hi.2.2 t' ht, latest_cons_le (by omega)]; cases latest t' rest <;> simp
    · simp only [drain, h, ↓reduceIte]
      have hn : latest t (r :: rest) = none := by
        apply latest_none_of_gt
        intro q hq
        cases List.mem_cons.mp hq with
        | inl e => subst e; omega
        | inr m => have := hs'.1 q m; omega
      exact ⟨by simp [hn], hs, by intros; trivial⟩

theorem asofLoop_spec {V : Type} : forall (ts : List Int) (b : Rows V) (last : Option V),
    ts.Pairwise (· <= ·) -> SortedRows b ->
    asofLoop ts b last = ts.map (fun t => (latest t b).or last) := by
  intro ts
  induction ts with
  | nil => intros; rfl
  | cons t ts ih =>
    intro b last hts hb
    have ht := List.pairwise_cons.mp hts
    have hd := drain_spec (t := t) b last hb
    simp only [asofLoop, List.map_cons]
    rw [ih _ _ ht.2 hd.2.1, hd.1]
    congr 1
    apply List.map_congr_left
    intro t' ht'
    rw [← hd.1]; exact hd.2.2 t' (ht.1 t' ht')

/-- On a sorted clock and sorted rows the loop computes `latest` at every tick. -/
theorem asofLoop_correct {V : Type} (ts : List Int) (b : Rows V)
    (hts : ts.Pairwise (· <= ·)) (hb : SortedRows b) :
    asofLoop ts b none = ts.map (fun t => latest t b) := by
  rw [asofLoop_spec ts b none hts hb]; simp

/-- Rows after `t` cannot change `latest` at `t`. -/
theorem latest_causal {V : Type} {T t : Int} {b1 b2 : Rows V} (ht : t <= T)
    (h : upTo T b1 = upTo T b2) : latest t b1 = latest t b2 := by
  have key : forall b : Rows V, upTo t b = upTo t (upTo T b) := by
    intro b
    unfold upTo
    rw [List.filter_filter]
    apply List.filter_congr
    intro r _
    by_cases h1 : r.1 <= t
    · have h2 : r.1 <= T := by omega
      simp [h1, h2]
    · simp [h1]
  unfold latest
  rw [key b1, key b2, h]

/-- An unsorted clock breaks it: the tick at 1 is given the value stamped 5. -/
theorem unsorted_clock_leaks : asofLoop [5, 1] [(5, "later")] none = [some "later", some "later"]
    ∧ latest 1 [((5 : Int), "later")] = none := by decide

/-- Unsorted rows only go missing here: the loop stops at the first late stamp. -/
theorem unsorted_rows_go_missing : asofLoop [1] [(5, "later"), (1, "now")] none = [none]
    ∧ latest 1 [((5 : Int), "later"), (1, "now")] = some "now" := by decide

/-- The rows of a stream whose stamps all lie in `grid`, in the grid's order. -/
def rowsOf {V : Type} (grid : List Int) (s : Stream V) : Rows V :=
  grid.filterMap (fun u => (s u).map (fun v => (u, v)))

theorem sorted_rowsOf {V : Type} {grid : List Int} (hg : grid.Pairwise (· <= ·))
    (s : Stream V) : SortedRows (rowsOf grid s) := by
  unfold SortedRows rowsOf
  rw [List.pairwise_filterMap]
  refine hg.imp ?_
  intro x y hxy r hr q hq
  simp only [Option.map_eq_some_iff] at hr hq
  obtain ⟨_, _, rfl⟩ := hr
  obtain ⟨_, _, rfl⟩ := hq
  exact hxy

/-- Streams that agree up to `T` have the same rows up to `T`. -/
theorem upTo_rowsOf {V : Type} {T : Int} {s1 s2 : Stream V} (grid : List Int)
    (h : forall u : Int, u <= T -> s1 u = s2 u) :
    upTo T (rowsOf grid s1) = upTo T (rowsOf grid s2) := by
  unfold upTo rowsOf
  rw [List.filter_filterMap, List.filter_filterMap]
  congr 1
  funext u
  by_cases hu : u <= T
  · rw [h u hu]
  · cases s1 u <;> cases s2 u <;> simp [Option.filter, hu]

/-- `asof(a, b)` as a stream: a row wherever `a` has one, holding the latest of `b`. -/
def semAsof {V : Type} (grid : List Int) (a b : Stream V) : Stream V :=
  fun t => (a t).bind (fun _ => latest t (rowsOf grid b))

/-- The hypothesis of `sound_asof_backward`, now proved. -/
theorem causal_semAsof {V : Type} (grid : List Int) :
    CausalAsof (semAsof (V := V) grid) := by
  intro a1 a2 b1 b2 t ha hb
  unfold semAsof
  rw [ha, latest_causal (Int.le_refl t) (upTo_rowsOf grid hb)]

/-- On a sorted grid the runtime's loop, given the stamps of `a` as its clock and
    the rows of `b`, returns the values of `semAsof` at those stamps. -/
theorem asofLoop_eq_semAsof {V : Type} (grid : List Int) (hg : grid.Pairwise (· <= ·))
    (a b : Stream V) :
    asofLoop ((rowsOf grid a).map (·.1)) (rowsOf grid b) none
      = ((rowsOf grid a).map (·.1)).map (semAsof grid a b) := by
  have hc : ((rowsOf grid a).map (·.1)).Pairwise (· <= ·) :=
    List.pairwise_map.mpr (sorted_rowsOf hg a)
  rw [asofLoop_correct _ _ hc (sorted_rowsOf hg b)]
  apply List.map_congr_left
  intro t ht
  simp only [rowsOf, List.mem_map, List.mem_filterMap, Option.map_eq_some_iff] at ht
  obtain ⟨_, ⟨u, _, v, hv, rfl⟩, rfl⟩ := ht
  simp [semAsof, hv]

/-- `sound_asof_backward` with no assumption left about the operator. -/
theorem sound_semAsof {T : Int} {l1 l2 : Lag} {V : Type} (grid : List Int)
    {a1 a2 b1 b2 : Stream V}
    (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (lagMax l1 l2) (semAsof grid a1 b1) (semAsof grid a2 b2) :=
  sound_asof_backward (semAsof grid) (causal_semAsof grid) ha hb

-- ---------------------------------------------------------------------------
-- The `rolling` loops of runtime/hto_rt.rs, as algorithms
--
-- What is modelled is which rows a window holds. What is then done with them is
-- any function `agg`, so no floating point enters. Trailing sum, mean and std
-- are added up in blocks by `rolling_own_rows`, which is not modelled here.
-- ---------------------------------------------------------------------------

/-- Rows whose stamps strictly increase, as every input's must. -/
def StrictRows {V : Type} (b : Rows V) : Prop := b.Pairwise (fun x y => x.1 < y.1)

/-- The rows stamped after `lo` and at or before `hi`, which is a window `(lo, hi]`. -/
def window {V : Type} (lo hi : Int) (b : Rows V) : Rows V :=
  b.filter (fun r => decide (lo < r.1) && decide (r.1 <= hi))

/-- The rows stamped after `lo`. -/
def after {V : Type} (lo : Int) (b : Rows V) : Rows V := b.filter (fun r => decide (lo < r.1))

/-- The inner `while`: drop rows from the left while they are at or before `lo`. -/
def dropOld {V : Type} (lo : Int) (b : Rows V) : Rows V := b.dropWhile (fun r => decide (r.1 <= lo))

/-- Trailing `rolling`: take in the next row, then drop from the left. The list is
    the rows between the runtime's `left` and `i`. -/
def trailLoop {V : Type} (w : Int) : Rows V -> Rows V -> List (Rows V)
  | [], _ => []
  | r :: rest, win =>
    dropOld (r.1 - w) (win ++ [r]) :: trailLoop w rest (dropOld (r.1 - w) (win ++ [r]))

/-- Centred `rolling`, window `(t - lo, t + hi]`: `right` moves over the rows ahead,
    then `left` drops. The list is the rows between `left` and `right`. -/
def centreLoop {V : Type} (lo hi : Int) : List Int -> Rows V -> Rows V -> List (Rows V)
  | [], _, _ => []
  | t :: ts, win, ahead =>
    let took := win ++ ahead.takeWhile (fun r => decide (r.1 <= t + hi))
    dropOld (t - lo) took ::
      centreLoop lo hi ts (dropOld (t - lo) took) (ahead.dropWhile (fun r => decide (r.1 <= t + hi)))

theorem sorted_of_strict {V : Type} {b : Rows V} (h : StrictRows b) : SortedRows b :=
  h.imp (fun h => Int.le_of_lt h)

theorem dropOld_eq_after {V : Type} {lo : Int} : forall {b : Rows V}, SortedRows b ->
    dropOld lo b = after lo b := by
  intro b
  induction b with
  | nil => intro _; rfl
  | cons r rest ih =>
    intro hs
    have hs' := List.pairwise_cons.mp hs
    by_cases h : r.1 <= lo
    · have h2 : ¬ lo < r.1 := by omega
      have := ih hs'.2
      simp only [dropOld, after] at this ⊢
      simp [List.dropWhile, h, h2, this]
    · have hall : after lo (r :: rest) = r :: rest := by
        unfold after
        rw [List.filter_eq_self]
        intro q hq
        cases List.mem_cons.mp hq with
        | inl e => subst e; simp; omega
        | inr m => have := hs'.1 q m; simp; omega
      rw [hall]
      simp [dropOld, List.dropWhile, h]

theorem after_after {V : Type} {c d : Int} (h : c <= d) (b : Rows V) :
    after d (after c b) = after d b := by
  unfold after
  rw [List.filter_filter]
  apply List.filter_congr
  intro r _
  by_cases h1 : d < r.1
  · have : c < r.1 := by omega
    simp [h1, this]
  · simp [h1]

theorem after_append {V : Type} (c : Int) (a b : Rows V) :
    after c (a ++ b) = after c a ++ after c b := by simp [after]

theorem sorted_after {V : Type} {c : Int} {b : Rows V} (h : SortedRows b) :
    SortedRows (after c b) := List.Pairwise.filter _ h

/-- What the trailing loop has when rows `seen` are behind it and `rest` ahead. -/
theorem trailLoop_spec {V : Type} (w : Int) : forall (rest seen win : Rows V),
    StrictRows (seen ++ rest) -> SortedRows (win ++ rest) ->
    (∀ r ∈ rest, after (r.1 - w) win = after (r.1 - w) seen) ->
    trailLoop w rest win = rest.map (fun r => window (r.1 - w) r.1 (seen ++ rest)) := by
  intro rest
  induction rest with
  | nil => intros; rfl
  | cons r rest ih =>
    intro seen win hs hw hinv
    have hw1 : SortedRows (win ++ [r]) := by
      have : SortedRows ((win ++ [r]) ++ rest) := by simpa using hw
      exact (List.pairwise_append.mp this).1
    have e1 : dropOld (r.1 - w) (win ++ [r]) = after (r.1 - w) (seen ++ [r]) := by
      rw [dropOld_eq_after hw1, after_append, after_append, hinv r (by simp)]
    have hs2 := List.pairwise_append.mp hs
    have hr := List.pairwise_cons.mp hs2.2.1
    have e2 : window (r.1 - w) r.1 (seen ++ r :: rest) = after (r.1 - w) (seen ++ [r]) := by
      unfold window after
      rw [show seen ++ r :: rest = (seen ++ [r]) ++ rest by simp, List.filter_append]
      have : rest.filter (fun q => decide (r.1 - w < q.1) && decide (q.1 <= r.1)) = [] := by
        rw [List.filter_eq_nil_iff]
        intro q hq
        have := hr.1 q hq
        simp; omega
      rw [this, List.append_nil]
      apply List.filter_congr
      intro q hq
      have : q.1 <= r.1 := by
        cases List.mem_append.mp hq with
        | inl m => have := hs2.2.2 q m r (by simp); omega
        | inr m => simp at m; subst m; omega
      simp [this]
    simp only [trailLoop, List.map_cons]
    rw [e2, e1]
    congr 1
    have key := ih (seen ++ [r]) (after (r.1 - w) (seen ++ [r])) (by simpa using hs) ?_ ?_
    · simpa using key
    · have : SortedRows (seen ++ [r] ++ rest) := by simpa using sorted_of_strict hs
      have p := List.pairwise_append.mp this
      exact List.pairwise_append.mpr ⟨sorted_after p.1, p.2.1,
        fun a ha b hb => p.2.2 a (List.mem_filter.mp ha).1 b hb⟩
    · intro q hq
      have := hr.1 q hq
      exact after_after (by omega) _

/-- Trailing `rolling` looks at the rows in `(t - w, t]` and no others. -/
theorem trailLoop_correct {V : Type} (w : Int) (b : Rows V) (hb : StrictRows b) :
    trailLoop w b [] = b.map (fun r => window (r.1 - w) r.1 b) := by
  have := trailLoop_spec w b [] [] (by simpa using hb) (by simpa using sorted_of_strict hb) (by simp)
  simpa using this

theorem takeWhile_eq_upTo {V : Type} {t : Int} : forall {b : Rows V}, SortedRows b ->
    b.takeWhile (fun r => decide (r.1 <= t)) = upTo t b := by
  intro b
  induction b with
  | nil => intro _; rfl
  | cons r rest ih =>
    intro hs
    have hs' := List.pairwise_cons.mp hs
    by_cases h : r.1 <= t
    · have := ih hs'.2
      simp only [upTo] at this ⊢
      simp [List.takeWhile, h, this]
    · have hn : upTo t (r :: rest) = [] := by
        unfold upTo
        rw [List.filter_eq_nil_iff]
        intro q hq
        cases List.mem_cons.mp hq with
        | inl e => subst e; simp; omega
        | inr m => have := hs'.1 q m; simp; omega
      rw [hn]
      simp [List.takeWhile, h]

theorem upTo_append_after {V : Type} {t : Int} {b : Rows V} (hs : SortedRows b) :
    upTo t b ++ after t b = b := by
  rw [← takeWhile_eq_upTo hs, ← dropOld_eq_after hs]
  exact List.takeWhile_append_dropWhile

theorem window_eq {V : Type} (lo hi : Int) (b : Rows V) : window lo hi b = after lo (upTo hi b) := by
  unfold window after upTo
  rw [List.filter_filter]

/-- `seen` is every row that `right` has passed and `ahead` every row it has not. -/
theorem centreLoop_spec {V : Type} (lo hi : Int) : forall (ts : List Int) (seen win ahead : Rows V),
    ts.Pairwise (· <= ·) -> SortedRows (seen ++ ahead) -> SortedRows (win ++ ahead) ->
    (∀ t ∈ ts, after (t - lo) win = after (t - lo) seen) ->
    (∀ t ∈ ts, upTo (t + hi) seen = seen) ->
    centreLoop lo hi ts win ahead
      = ts.map (fun t => window (t - lo) (t + hi) (seen ++ ahead)) := by
  intro ts
  induction ts with
  | nil => intros; rfl
  | cons t ts ih =>
    intro seen win ahead hts hs hw hinv hup
    have ht := List.pairwise_cons.mp hts
    have ps := List.pairwise_append.mp hs
    have pw := List.pairwise_append.mp hw
    have eT := takeWhile_eq_upTo (t := t + hi) ps.2.1
    have eD : ahead.dropWhile (fun r => decide (r.1 <= t + hi)) = after (t + hi) ahead :=
      dropOld_eq_after ps.2.1
    have hw1 : SortedRows (win ++ upTo (t + hi) ahead) :=
      List.pairwise_append.mpr ⟨pw.1, List.Pairwise.filter _ pw.2.1,
        fun a ha b hb => pw.2.2 a ha b (List.mem_filter.mp hb).1⟩
    have e1 : dropOld (t - lo) (win ++ upTo (t + hi) ahead)
        = after (t - lo) (seen ++ upTo (t + hi) ahead) := by
      rw [dropOld_eq_after hw1, after_append, after_append, hinv t (by simp)]
    have e2 : window (t - lo) (t + hi) (seen ++ ahead)
        = after (t - lo) (seen ++ upTo (t + hi) ahead) := by
      rw [window_eq]
      congr 1
      have := hup t (by simp)
      simp only [upTo, List.filter_append] at this ⊢
      rw [this]
    simp only [centreLoop, List.map_cons]
    rw [eT, eD, e2, e1]
    congr 1
    have split : (seen ++ upTo (t + hi) ahead) ++ after (t + hi) ahead = seen ++ ahead := by
      rw [List.append_assoc, upTo_append_after ps.2.1]
    have key := ih (seen ++ upTo (t + hi) ahead) (after (t - lo) (seen ++ upTo (t + hi) ahead))
      (after (t + hi) ahead) ht.2 (by rw [split]; exact hs) ?_ ?_ ?_
    · rw [key, split]
    · have p := List.pairwise_append.mp (by rw [split]; exact hs :
        SortedRows ((seen ++ upTo (t + hi) ahead) ++ after (t + hi) ahead))
      exact List.pairwise_append.mpr ⟨sorted_after p.1, p.2.1,
        fun a ha b hb => p.2.2 a (List.mem_filter.mp ha).1 b hb⟩
    · intro t' h'
      have := ht.1 t' h'
      exact after_after (by omega) _
    · intro t' h'
      have h1 := ht.1 t' h'
      have h2 := hup t' (by simp [h'])
      simp only [upTo, List.filter_append] at h2 ⊢
      rw [h2, List.filter_filter]
      congr 1
      apply List.filter_congr
      intro r _
      by_cases h3 : r.1 <= t + hi
      · have : r.1 <= t' + hi := by omega
        simp [h3, this]
      · simp [h3]

/-- Centred `rolling` looks at the rows in `(t - lo, t + hi]` and no others. -/
theorem centreLoop_correct {V : Type} (lo hi : Int) (ts : List Int) (b : Rows V)
    (hts : ts.Pairwise (· <= ·)) (hb : SortedRows b) :
    centreLoop lo hi ts [] b = ts.map (fun t => window (t - lo) (t + hi) b) := by
  have := centreLoop_spec lo hi ts [] [] b hts (by simpa using hb) (by simpa using hb)
    (by simp) (by simp [upTo])
  simpa using this

/-- `rolling` as a stream: a row wherever `s` has one, holding `agg` of the window
    `(t - lo, t + hi]`. `agg` is any function of the rows in the window. -/
def semRolling {V : Type} (grid : List Int) (lo hi : Int) (agg : Rows V -> Option V)
    (s : Stream V) : Stream V :=
  fun t => (s t).bind (fun _ => agg (window (t - lo) (t + hi) (rowsOf grid s)))

/-- A window that ends `hi` after its row has a reach of `hi`, whatever is done with it. -/
theorem reach_semRolling {V : Type} (grid : List Int) (lo hi : Int) (hhi : 0 <= hi)
    (agg : Rows V -> Option V) : ReachBounded hi (semRolling grid lo hi agg) := by
  intro s1 s2 t h
  unfold semRolling
  rw [h t (by omega), window_eq, window_eq, upTo_rowsOf grid h]

/-- Trailing `rolling` keeps its input's lag, with nothing assumed about it. -/
theorem sound_trailing {T : Int} {l : Lag} {V : Type} (grid : List Int) (w : Int)
    (agg : Rows V -> Option V) {s1 s2 : Stream V} (hs : StreamAgree T l s1 s2) :
    StreamAgree T l (semRolling grid w 0 agg s1) (semRolling grid w 0 agg s2) :=
  sound_causal_prefix _ (reach_semRolling grid w 0 (Int.le_refl 0) agg) hs

/-- Centred `rolling` adds the part of its window that lies ahead, or more. The
    runtime looks ahead by half the width rounded down and the checker adds half
    rounded up, so `reach` may be larger than `hi`. -/
theorem sound_centred {T : Int} {l : Lag} {V : Type} (grid : List Int) (lo hi reach : Int)
    (hhi : 0 <= hi) (hr : hi <= reach) (agg : Rows V -> Option V) {s1 s2 : Stream V}
    (hs : StreamAgree T l s1 s2) :
    StreamAgree T (lagAdd l reach) (semRolling grid lo hi agg s1) (semRolling grid lo hi agg s2) :=
  sound_reach_bounded reach _
    (fun a b t h => reach_semRolling grid lo hi hhi agg a b t (fun u hu => h u (by omega))) hs

/-- Centred `rolling` on a bar grid: rows only at whole multiples of `g`. -/
def semRollingBar {V : Type} (grid : List Int) (g lo hi : Int) (agg : Rows V -> Option V)
    (s : Stream V) : Stream V :=
  fun t => if g ∣ t then semRolling grid lo hi agg s t else none

/-- With rows only at whole multiples of `g`, a window that ends `hi` after such a
    moment holds the same rows as one that ends at the last whole bar before that. -/
theorem window_whole_bars {V : Type} (grid : List Int) (g lo hi t : Int) (hg : 0 < g)
    (hhi : 0 <= hi) (hgrid : ∀ u ∈ grid, g ∣ u) (ht : g ∣ t) (s : Stream V) :
    window (t - lo) (t + hi) (rowsOf grid s)
      = window (t - lo) (t + g * (hi / g)) (rowsOf grid s) := by
  have hk : 0 <= g * (hi / g) := Int.mul_nonneg (by omega) (Int.ediv_nonneg hhi (by omega))
  have hle : g * (hi / g) <= hi := Int.mul_ediv_self_le (by omega)
  unfold window
  apply List.filter_congr
  intro r hr
  simp only [rowsOf, List.mem_filterMap, Option.map_eq_some_iff] at hr
  obtain ⟨u, hu, v, _, rfl⟩ := hr
  obtain ⟨a, ha⟩ := hgrid u hu
  obtain ⟨b, hb⟩ := ht
  have : (u <= t + hi) ↔ (u <= t + g * (hi / g)) := by
    constructor
    · intro h1
      have h2 : (a - b) * g <= hi := by
        rw [Int.sub_mul, Int.mul_comm a g, Int.mul_comm b g]; omega
      have h3 : a - b <= hi / g := (Int.le_ediv_iff_mul_le hg).mpr h2
      have h4 := Int.mul_le_mul_of_nonneg_left h3 (Int.le_of_lt hg)
      rw [Int.mul_sub] at h4
      omega
    · intro h1; omega
  simp [this]

/-- On a bar grid the last row a centred window holds is a whole number of bars
    ahead, so the reach is the whole bars that fit in `hi`, as the checker says. -/
theorem reach_semRollingBar {V : Type} (grid : List Int) (g lo hi : Int) (hg : 0 < g)
    (hhi : 0 <= hi) (hgrid : ∀ u ∈ grid, g ∣ u) (agg : Rows V -> Option V) :
    ReachBounded (g * (hi / g)) (semRollingBar grid g lo hi agg) := by
  intro s1 s2 t h
  unfold semRollingBar
  by_cases ht : g ∣ t
  · have hk : 0 <= g * (hi / g) := Int.mul_nonneg (by omega) (Int.ediv_nonneg hhi (by omega))
    have h' := reach_semRolling grid lo (g * (hi / g)) hk agg s1 s2 t (fun u hu => h u hu)
    simp only [ht, ↓reduceIte]
    unfold semRolling at h' ⊢
    rw [window_whole_bars grid g lo hi t hg hhi hgrid ht s1, window_whole_bars grid g lo hi t hg hhi hgrid ht s2]
    exact h'
  · simp [ht]

-- ---------------------------------------------------------------------------
-- `bar` in runtime/hto_rt.rs, as an algorithm
--
-- As with `rolling`, what is modelled is which rows a bar holds and which bars
-- exist, and `agg` is any function of the rows.
-- ---------------------------------------------------------------------------

/-- The first whole multiple of `w` at or after `t`: `ceil_div_mul` in the runtime. -/
def barEnd (w t : Int) : Int := -((-t) / w) * w

theorem barEnd_eq_iff {w t e : Int} (hw : 0 < w) (he : w ∣ e) :
    barEnd w t = e ↔ e - w < t ∧ t <= e := by
  obtain ⟨k, rfl⟩ := he
  unfold barEnd
  have h1 := Int.mul_ediv_add_emod (-t) w
  have h2 := Int.emod_nonneg (-t) (by omega : w ≠ 0)
  have h3 := Int.emod_lt_of_pos (-t) hw
  rw [Int.neg_mul, Int.mul_comm (-t / w) w]
  constructor
  · intro h; constructor <;> omega
  · intro ⟨a, b⟩
    have h4 : w * (-t / w + k) < w * 1 := by rw [Int.mul_add]; omega
    have h5 : w * (-1) < w * (-t / w + k) := by rw [Int.mul_add]; omega
    have h6 := Int.lt_of_mul_lt_mul_left h4 (Int.le_of_lt hw)
    have h7 := Int.lt_of_mul_lt_mul_left h5 (Int.le_of_lt hw)
    have h8 : -t / w + k = 0 := by omega
    have h9 : w * (-t / w + k) = 0 := by rw [h8]; simp
    rw [Int.mul_add] at h9
    omega

theorem dvd_barEnd (w t : Int) : w ∣ barEnd w t := Int.dvd_mul_left _ _

theorem barEnd_mono {w s t : Int} (hw : 0 < w) (h : s <= t) : barEnd w s <= barEnd w t := by
  unfold barEnd
  apply Int.mul_le_mul_of_nonneg_right _ (Int.le_of_lt hw)
  have := Int.ediv_le_ediv hw (by omega : -t <= -s)
  omega

/-- The runtime's pass over the rows: gather rows while they fall in the same bar. -/
def barGroups {V : Type} (w : Int) : Int -> Rows V -> Rows V -> List (Int × Rows V)
  | cur, acc, [] => [(cur, acc)]
  | cur, acc, r :: rest =>
    if barEnd w r.1 = cur then barGroups w cur (acc ++ [r]) rest
    else (cur, acc) :: barGroups w (barEnd w r.1) [r] rest

/-- What the output holds for the bar that ends at `e`: nothing unless a group was put there. -/
def groupAt {V : Type} (e : Int) (gs : List (Int × Rows V)) : Rows V :=
  match gs.find? (fun g => g.1 == e) with
  | some g => g.2
  | none => []

/-- Bars from the one that holds the first row to the one that holds `stop`. -/
def barLoop {V : Type} (w stop : Int) : Rows V -> List (Int × Rows V)
  | [] => []
  | r :: rest =>
    (List.range ((barEnd w stop - barEnd w r.1) / w + 1).toNat).map (fun (k : Nat) =>
      let e := barEnd w r.1 + k * w
      (e, groupAt e (barGroups w (barEnd w r.1) [r] rest)))

theorem groupAt_barGroups {V : Type} {w : Int} (hw : 0 < w) (e : Int) :
    forall (rest : Rows V) (cur : Int) (acc : Rows V), SortedRows rest ->
    (∀ r ∈ rest, cur <= barEnd w r.1) ->
    groupAt e (barGroups w cur acc rest)
      = (if cur = e then acc else []) ++ rest.filter (fun r => decide (barEnd w r.1 = e)) := by
  intro rest
  induction rest with
  | nil =>
    intro cur acc _ _
    by_cases h : cur = e <;> simp [barGroups, groupAt, h]
  | cons r rest ih =>
    intro cur acc hs hc
    have hs' := List.pairwise_cons.mp hs
    have hr := hc r (by simp)
    have hrest : ∀ q ∈ rest, barEnd w r.1 <= barEnd w q.1 :=
      fun q hq => barEnd_mono hw (hs'.1 q hq)
    unfold barGroups
    by_cases h : barEnd w r.1 = cur
    · simp only [h, ↓reduceIte]
      rw [ih cur (acc ++ [r]) hs'.2 (fun q hq => by have := hrest q hq; omega)]
      by_cases h2 : cur = e
      · simp [h, h2]
      · simp [h, h2]
    · simp only [h, ↓reduceIte]
      by_cases h2 : cur = e
      · have hn : (r :: rest).filter (fun r => decide (barEnd w r.1 = e)) = [] := by
          rw [List.filter_eq_nil_iff]
          intro q hq
          have : barEnd w r.1 <= barEnd w q.1 := by
            cases List.mem_cons.mp hq with
            | inl e => subst e; exact Int.le_refl _
            | inr m => exact hrest q m
          simp; omega
        rw [hn]; simp [groupAt, h2]
      · have := ih (barEnd w r.1) [r] hs'.2 hrest
        have skip : groupAt e ((cur, acc) :: barGroups w (barEnd w r.1) [r] rest)
            = groupAt e (barGroups w (barEnd w r.1) [r] rest) := by simp [groupAt, h2]
        rw [skip, this]
        by_cases h3 : barEnd w r.1 = e <;> simp [h2, h3]

/-- The bar that ends at `e` holds the rows in `(e - w, e]` and no others. -/
theorem barLoop_correct {V : Type} {w : Int} (hw : 0 < w) (stop : Int) (r : Int × V)
    (rest : Rows V) (hs : SortedRows (r :: rest)) :
    barLoop w stop (r :: rest)
      = (List.range ((barEnd w stop - barEnd w r.1) / w + 1).toNat).map (fun (k : Nat) =>
          let e := barEnd w r.1 + k * w
          (e, window (e - w) e (r :: rest))) := by
  have hs' := List.pairwise_cons.mp hs
  unfold barLoop
  apply List.map_congr_left
  intro k _
  simp only
  congr 1
  rw [groupAt_barGroups hw _ rest _ _ hs'.2 (fun q hq => barEnd_mono hw (hs'.1 q hq))]
  have hd : w ∣ barEnd w r.1 + k * w := Int.dvd_add (dvd_barEnd w _) (Int.dvd_mul_left _ _)
  generalize barEnd w r.1 + (k : Int) * w = e at hd ⊢
  have : window (e - w) e (r :: rest) = (r :: rest).filter (fun q => decide (barEnd w q.1 = e)) := by
    unfold window
    apply List.filter_congr
    intro q _
    rw [← Bool.decide_and, decide_eq_decide]
    exact (barEnd_eq_iff hw hd).symm
  rw [this]
  by_cases h : barEnd w r.1 = e <;> simp [h]

/-- `bar(s, w, agg)` as a stream, stamped at the end. A bar has a row if it ends on a
    multiple of `w`, no earlier than the first row's bar and no later than the bar that
    holds `stop`. `agg` gives a value for no rows too: a count of 0, or a missing value. -/
def semBar {V W : Type} (grid : List Int) (w stop : Int) (agg : Rows V -> W) (s : Stream V) :
    Stream W :=
  fun e => if w ∣ e ∧ upTo e (rowsOf grid s) ≠ [] ∧ e <= barEnd w stop
    then some (agg (window (e - w) e (rowsOf grid s))) else none

/-- The bars `barLoop` lays out are the ones at which `semBar` has a row. -/
theorem barLoop_ends {V : Type} {w : Int} (hw : 0 < w) (stop : Int) (r : Int × V)
    (rest : Rows V) (hs : SortedRows (r :: rest)) (e : Int) :
    e ∈ (barLoop w stop (r :: rest)).map (·.1)
      ↔ w ∣ e ∧ upTo e (r :: rest) ≠ [] ∧ e <= barEnd w stop := by
  have hs' := List.pairwise_cons.mp hs
  have first : w ∣ e -> (upTo e (r :: rest) ≠ [] ↔ barEnd w r.1 <= e) := by
    intro hd
    have hb := (barEnd_eq_iff (t := r.1) hw (dvd_barEnd w r.1)).mp rfl
    constructor
    · intro hne
      obtain ⟨q, hq⟩ := List.exists_mem_of_ne_nil _ hne
      simp only [upTo, List.mem_filter, decide_eq_true_eq] at hq
      have : r.1 <= q.1 := by
        cases List.mem_cons.mp hq.1 with
        | inl e => subst e; exact Int.le_refl _
        | inr m => exact hs'.1 q m
      have h1 := barEnd_mono (w := w) hw (by omega : r.1 <= e)
      have h2 := (barEnd_eq_iff (t := e) hw hd).mpr ⟨by omega, Int.le_refl _⟩
      omega
    · intro h
      apply List.ne_nil_of_mem (a := r)
      simp only [upTo, List.mem_filter, decide_eq_true_eq]
      exact ⟨by simp, by omega⟩
  have hdr := dvd_barEnd w r.1
  have hds := dvd_barEnd w stop
  simp only [barLoop, List.map_map, List.mem_map, List.mem_range, Function.comp]
  constructor
  · rintro ⟨k, hk, rfl⟩
    have hd : w ∣ barEnd w r.1 + k * w := Int.dvd_add hdr (Int.dvd_mul_left _ _)
    have hk0 : (0 : Int) <= k * w := Int.mul_nonneg (by omega) (by omega)
    refine ⟨hd, (first hd).mpr (by omega), ?_⟩
    have : (k : Int) <= (barEnd w stop - barEnd w r.1) / w := by omega
    have := (Int.le_ediv_iff_mul_le hw).mp this
    omega
  · intro ⟨hd, hne, hle⟩
    have h1 := (first hd).mp hne
    obtain ⟨a, ha⟩ := Int.dvd_sub hd hdr
    have ha0 : 0 <= a := by
      have : w * 0 <= w * a := by omega
      exact Int.le_of_mul_le_mul_left this hw
    have ha1 : a <= (barEnd w stop - barEnd w r.1) / w := by
      rw [Int.le_ediv_iff_mul_le hw, Int.mul_comm]; omega
    refine ⟨a.toNat, by omega, ?_⟩
    rw [Int.toNat_of_nonneg ha0, Int.mul_comm]; omega

/-- A bar stamped at its end has a reach of 0. `stop`, the moment the bars run to, is the
    same in both samples: it is worked out from the end of the whole sample. -/
theorem reach_semBar {V W : Type} (grid : List Int) (w stop : Int) (agg : Rows V -> W)
    (s1 s2 : Stream V) (t : Int) (h : forall u : Int, u <= t -> s1 u = s2 u) :
    semBar grid w stop agg s1 t = semBar grid w stop agg s2 t := by
  unfold semBar
  rw [window_eq, window_eq, upTo_rowsOf grid h]

/-- A bar stamped at its start has a reach of its width. -/
def semBarStart {V W : Type} (grid : List Int) (w stop : Int) (agg : Rows V -> W)
    (s : Stream V) : Stream W := fun t => semBar grid w stop agg s (t + w)

theorem reach_semBarStart {V W : Type} (grid : List Int) (w stop : Int) (agg : Rows V -> W)
    (s1 s2 : Stream V) (t : Int) (h : forall u : Int, u <= t + w -> s1 u = s2 u) :
    semBarStart grid w stop agg s1 t = semBarStart grid w stop agg s2 t :=
  reach_semBar grid w stop agg s1 s2 (t + w) h

/-- `bar` keeps its input's lag, and stamped at the start it adds its width. -/
theorem sound_bar {T : Int} {l : Lag} {V : Type} (grid : List Int) (w stop : Int)
    (agg : Rows V -> V) {s1 s2 : Stream V} (hs : StreamAgree T l s1 s2) :
    StreamAgree T l (semBar grid w stop agg s1) (semBar grid w stop agg s2) :=
  sound_causal_prefix _
    (fun a b t h => reach_semBar grid w stop agg a b t (fun u hu => h u (by omega))) hs

theorem sound_bar_start {T : Int} {l : Lag} {V : Type} (grid : List Int) (w stop : Int)
    (agg : Rows V -> V) {s1 s2 : Stream V} (hs : StreamAgree T l s1 s2) :
    StreamAgree T (lagAdd l w) (semBarStart grid w stop agg s1) (semBarStart grid w stop agg s2) :=
  sound_reach_bounded w _ (reach_semBarStart grid w stop agg) hs

/-- The rule before docs/53: bars run to the stream's own last row. -/
def semBarOwnEnd {V W : Type} (grid : List Int) (w : Int) (agg : Rows V -> W) (s : Stream V) :
    Stream W :=
  fun e => match (rowsOf grid s).getLast? with
    | none => none
    | some last => semBar grid w last.1 agg s e

/-- That rule reads the future. The two streams agree up to 5, and only the one that has
    another row at 9 has a bar at 4. -/
theorem own_end_leaks : ∃ s1 s2 : Stream Nat, (forall u : Int, u <= 5 -> s1 u = s2 u) ∧
    semBarOwnEnd [1, 9] 2 List.length s1 4 ≠ semBarOwnEnd [1, 9] 2 List.length s2 4 := by
  refine ⟨fun u => if u = 1 then some 0 else none,
    fun u => if u = 1 ∨ u = 9 then some 0 else none, ?_, by decide⟩
  intro u hu
  have : u ≠ 9 := by omega
  simp [this]

-- ---------------------------------------------------------------------------
-- The queue of trailing `min` and `max` in runtime/hto_rt.rs
--
-- `key` puts the values in order: itself for min, its negative for max. Only
-- comparisons are used, so doubles are covered too, NaN being a missing value
-- here, `none`. Two values with one key, as 0.0 and -0.0, are not told apart.
-- ---------------------------------------------------------------------------

/-- The rows that have a value. -/
def valid {V : Type} (b : Rows (Option V)) : Rows V :=
  b.filterMap (fun r => r.2.map (fun v => (r.1, v)))

/-- Drop from the back of the queue the values the new one makes useless. -/
def popBack {V : Type} (key : V -> Int) (v : V) (dq : Rows V) : Rows V :=
  (dq.reverse.dropWhile (fun q => decide (key v <= key q.2))).reverse

/-- A new row joins the queue at the back, unless it is missing. -/
def push {V : Type} (key : V -> Int) (r : Int × Option V) (dq : Rows V) : Rows V :=
  match r.2 with
  | some v => popBack key v dq ++ [(r.1, v)]
  | none => dq

/-- The loop: push, drop what has left the window from the front, read the front. The
    runtime drops a row from the queue as `left` passes it, and this by its stamp, which
    is the same thing when the stamps are in order. -/
def queueLoop {V : Type} (key : V -> Int) (w : Int) : Rows (Option V) -> Rows V -> List (Option V)
  | [], _ => []
  | r :: rest, dq =>
    let dq := dropOld (r.1 - w) (push key r dq)
    dq.head?.map (·.2) :: queueLoop key w rest dq

/-- What the queue holds: each row that comes before every later row in the order. -/
def leaders {V : Type} (key : V -> Int) : Rows V -> Rows V
  | [] => []
  | x :: xs => if xs.all (fun y => decide (key x.2 < key y.2)) then x :: leaders key xs else leaders key xs

theorem leaders_sublist {V : Type} (key : V -> Int) (b : Rows V) :
    (leaders key b).Sublist b := by
  induction b with
  | nil => simp [leaders]
  | cons x xs ih =>
    unfold leaders
    split
    · exact ih.cons_cons x
    · exact ih.cons x

theorem leaders_increase {V : Type} (key : V -> Int) (b : Rows V) :
    (leaders key b).Pairwise (fun x y => key x.2 < key y.2) := by
  induction b with
  | nil => simp [leaders]
  | cons x xs ih =>
    unfold leaders
    split
    · next h =>
      refine List.pairwise_cons.mpr ⟨fun y hy => ?_, ih⟩
      have := List.all_eq_true.mp h y ((leaders_sublist key xs).subset hy)
      simpa using this
    · exact ih

theorem leaders_append {V : Type} (key : V -> Int) (r : Int × V) (b : Rows V) :
    leaders key (b ++ [r]) = (leaders key b).filter (fun q => decide (key q.2 < key r.2)) ++ [r] := by
  induction b with
  | nil => simp [leaders]
  | cons x xs ih =>
    simp only [List.cons_append, leaders, List.all_append, List.all_cons, List.all_nil, Bool.and_true]
    by_cases h1 : xs.all (fun y => decide (key x.2 < key y.2)) = true
    · by_cases h2 : key x.2 < key r.2 <;> simp [h1, h2, ih]
    · simp [h1, ih]

/-- On a queue whose values increase, popping from the back is a filter. -/
theorem popBack_eq {V : Type} (key : V -> Int) (v : V) (dq : Rows V)
    (h : dq.Pairwise (fun x y => key x.2 < key y.2)) :
    popBack key v dq = dq.filter (fun q => decide (key q.2 < key v)) := by
  unfold popBack
  have hr : dq.reverse.Pairwise (fun x y => key y.2 < key x.2) := List.pairwise_reverse.mpr h
  have gen : ∀ l : Rows V, l.Pairwise (fun x y => key y.2 < key x.2) ->
      l.dropWhile (fun q => decide (key v <= key q.2)) = l.filter (fun q => decide (key q.2 < key v)) := by
    intro l
    induction l with
    | nil => intro _; rfl
    | cons x xs ih =>
      intro hl
      have hl' := List.pairwise_cons.mp hl
      by_cases hx : key v <= key x.2
      · have h2 : ¬ key x.2 < key v := by omega
        simp [List.dropWhile, hx, h2, ih hl'.2]
      · have hall : (x :: xs).filter (fun q => decide (key q.2 < key v)) = x :: xs := by
          rw [List.filter_eq_self]
          intro q hq
          cases List.mem_cons.mp hq with
          | inl e => subst e; simp; omega
          | inr m => have := hl'.1 q m; simp; omega
        rw [hall]; simp [List.dropWhile, hx]
  rw [gen _ hr, List.filter_reverse, List.reverse_reverse]

theorem push_eq {V : Type} (key : V -> Int) (r : Int × Option V) (b : Rows (Option V)) :
    push key r (leaders key (valid b)) = leaders key (valid (b ++ [r])) := by
  obtain ⟨t, o⟩ := r
  cases o with
  | none => simp [push, valid]
  | some v =>
    simp only [push, valid, List.filterMap_append]
    rw [popBack_eq key v _ (leaders_increase key _)]
    simpa using (leaders_append key (t, v) _).symm

/-- Rows that leave the window leave the queue from the front, and nothing else changes. -/
theorem leaders_after {V : Type} (key : V -> Int) (c : Int) : ∀ b : Rows V, SortedRows b ->
    after c (leaders key b) = leaders key (after c b) := by
  intro b
  induction b with
  | nil => intro _; rfl
  | cons x xs ih =>
    intro hs
    have hs' := List.pairwise_cons.mp hs
    by_cases hx : c < x.1
    · have keep : ∀ l : Rows V, (∀ q ∈ l, c < q.1) -> after c l = l := by
        intro l hl
        unfold after
        rw [List.filter_eq_self]
        intro q hq
        simpa using hl q hq
      have hall : ∀ q ∈ x :: xs, c < q.1 := by
        intro q hq
        cases List.mem_cons.mp hq with
        | inl e => subst e; exact hx
        | inr m => have := hs'.1 q m; omega
      rw [keep _ hall, keep _ (fun q hq => hall q ((leaders_sublist key _).subset hq))]
    · have h1 : after c (x :: xs) = after c xs := by simp [after, hx]
      rw [h1, ← ih hs'.2]
      have h2 : leaders key (x :: xs) = if xs.all (fun y => decide (key x.2 < key y.2))
        then x :: leaders key xs else leaders key xs := rfl
      rw [h2]
      split
      · simp [after, hx]
      · rfl

theorem valid_after {V : Type} (c : Int) (b : Rows (Option V)) :
    valid (after c b) = after c (valid b) := by
  unfold valid after
  rw [List.filterMap_filter, List.filter_filterMap]
  congr 1
  funext r
  obtain ⟨t, o⟩ := r
  cases o <;> by_cases h : c < t <;> simp [Option.filter, h]

theorem sorted_valid {V : Type} {b : Rows (Option V)} (h : SortedRows b) : SortedRows (valid b) := by
  unfold SortedRows valid
  rw [List.pairwise_filterMap]
  refine h.imp ?_
  intro x y hxy r hr q hq
  simp only [Option.map_eq_some_iff] at hr hq
  obtain ⟨_, _, rfl⟩ := hr
  obtain ⟨_, _, rfl⟩ := hq
  exact hxy

/-- The value at the front of the queue for a window. -/
def least {V : Type} (key : V -> Int) (b : Rows (Option V)) : Option V :=
  (leaders key (valid b)).head?.map (·.2)

theorem queueLoop_spec {V : Type} (key : V -> Int) (w : Int) : ∀ (rest win : Rows (Option V)),
    SortedRows (win ++ rest) ->
    queueLoop key w rest (leaders key (valid win)) = (trailLoop w rest win).map (least key) := by
  intro rest
  induction rest with
  | nil => intros; rfl
  | cons r rest ih =>
    intro win hw
    have hw2 : SortedRows ((win ++ [r]) ++ rest) := by simpa using hw
    have p := List.pairwise_append.mp hw2
    have step : dropOld (r.1 - w) (push key r (leaders key (valid win)))
        = leaders key (valid (dropOld (r.1 - w) (win ++ [r]))) := by
      rw [push_eq, dropOld_eq_after p.1, valid_after, ← leaders_after key _ _ (sorted_valid p.1)]
      exact dropOld_eq_after ((sorted_valid p.1).sublist (leaders_sublist key _))
    simp only [queueLoop, trailLoop, List.map_cons]
    rw [step, ih _ ?_]
    · rfl
    · rw [dropOld_eq_after p.1]
      exact List.pairwise_append.mpr ⟨sorted_after p.1, p.2.1,
        fun a ha b hb => p.2.2 a (List.mem_filter.mp ha).1 b hb⟩

/-- At each row the front of the queue is `least` of the window `(t - w, t]`. -/
theorem queueLoop_correct {V : Type} (key : V -> Int) (w : Int) (b : Rows (Option V))
    (hb : StrictRows b) :
    queueLoop key w b [] = b.map (fun r => least key (window (r.1 - w) r.1 b)) := by
  have := queueLoop_spec key w b [] (by simpa using sorted_of_strict hb)
  rw [trailLoop_correct w b hb] at this
  simpa [valid, leaders, List.map_map, Function.comp_def] using this

/-- `least` is missing exactly when no row has a value. -/
theorem least_eq_none {V : Type} (key : V -> Int) (b : Rows (Option V)) :
    least key b = none ↔ valid b = [] := by
  unfold least
  generalize valid b = l
  cases h : l with
  | nil => simp [leaders]
  | cons x xs =>
    have : leaders key (x :: xs) ≠ [] := by
      clear h
      induction xs generalizing x with
      | nil => simp [leaders]
      | cons y ys ih =>
        unfold leaders
        split
        · simp
        · exact ih y
    simp [this]

/-- `least` is a value of the window, and no value of the window comes before it. -/
theorem least_spec {V : Type} (key : V -> Int) (b : Rows (Option V)) (v : V)
    (h : least key b = some v) :
    (∃ t, (t, v) ∈ valid b) ∧ ∀ q ∈ valid b, key v <= key q.2 := by
  unfold least at h
  generalize valid b = l at h ⊢
  induction l with
  | nil => simp [leaders] at h
  | cons x xs ih =>
    unfold leaders at h
    split at h
    · next hall =>
      simp at h
      subst h
      refine ⟨⟨x.1, by simp⟩, ?_⟩
      intro q hq
      cases List.mem_cons.mp hq with
      | inl e => subst e; exact Int.le_refl _
      | inr m =>
        have := List.all_eq_true.mp hall q m
        simp at this; omega
    · next hall =>
      obtain ⟨⟨t, ht⟩, hle⟩ := ih h
      refine ⟨⟨t, by simp [ht]⟩, ?_⟩
      intro q hq
      cases List.mem_cons.mp hq with
      | inr m => exact hle q m
      | inl e =>
        subst e
        have : ∃ y ∈ xs, ¬ key q.2 < key y.2 := by
          simpa using hall
        obtain ⟨y, hy, hlt⟩ := this
        have := hle y hy
        omega

-- ---------------------------------------------------------------------------
-- The one-pass loops of runtime/hto_rt.rs: expanding zscore and minmax, and ewm
--
-- Each keeps a few numbers, changes them at every row, and gives an answer from
-- them. `step` and `emit` stand for the body of the loop and may be any functions,
-- so what is proved holds for the floating point the body does, digit for digit.
-- ---------------------------------------------------------------------------

/-- One pass over the rows with a state `S`. -/
def scanLoop {V W S : Type} (step : S -> Int × V -> S) (emit : S -> Int × V -> W) :
    S -> Rows V -> List W
  | _, [] => []
  | s, r :: rest => emit (step s r) r :: scanLoop step emit (step s r) rest

theorem scanLoop_spec {V W S : Type} (step : S -> Int × V -> S) (emit : S -> Int × V -> W)
    (init : S) : ∀ (rest seen : Rows V), StrictRows (seen ++ rest) ->
    scanLoop step emit (seen.foldl step init) rest
      = rest.map (fun r => emit ((upTo r.1 (seen ++ rest)).foldl step init) r) := by
  intro rest
  induction rest with
  | nil => intros; rfl
  | cons r rest ih =>
    intro seen hs
    have p := List.pairwise_append.mp hs
    have hr := List.pairwise_cons.mp p.2.1
    have e : upTo r.1 (seen ++ r :: rest) = seen ++ [r] := by
      unfold upTo
      rw [show seen ++ r :: rest = (seen ++ [r]) ++ rest by simp, List.filter_append]
      have h1 : rest.filter (fun q => decide (q.1 <= r.1)) = [] := by
        rw [List.filter_eq_nil_iff]
        intro q hq
        have := hr.1 q hq
        simp; omega
      have h2 : (seen ++ [r]).filter (fun q => decide (q.1 <= r.1)) = seen ++ [r] := by
        rw [List.filter_eq_self]
        intro q hq
        cases List.mem_append.mp hq with
        | inl m => have := p.2.2 q m r (by simp); simp; omega
        | inr m => simp at m; subst m; simp
      rw [h1, h2, List.append_nil]
    have key := ih (seen ++ [r]) (by simpa using hs)
    simp only [List.foldl_append, List.foldl_cons, List.foldl_nil] at key
    simp only [scanLoop, List.map_cons]
    rw [key, e]
    simp [List.foldl_append]

/-- The answer at `t` is worked out from the rows stamped at or before `t`, in order,
    and from nothing else. -/
theorem scanLoop_correct {V W S : Type} (step : S -> Int × V -> S) (emit : S -> Int × V -> W)
    (init : S) (b : Rows V) (hb : StrictRows b) :
    scanLoop step emit init b = b.map (fun r => emit ((upTo r.1 b).foldl step init) r) := by
  simpa using scanLoop_spec step emit init b [] (by simpa using hb)

/-- A one-pass operator as a stream. -/
def semScan {V W S : Type} (grid : List Int) (step : S -> Int × V -> S)
    (emit : S -> Int × V -> W) (init : S) (s : Stream V) : Stream W :=
  fun t => (s t).map (fun v => emit ((upTo t (rowsOf grid s)).foldl step init) (t, v))

theorem reach_semScan {V S : Type} (grid : List Int) (step : S -> Int × V -> S)
    (emit : S -> Int × V -> V) (init : S) : ReachBounded 0 (semScan grid step emit init) := by
  intro s1 s2 t h
  unfold semScan
  rw [h t (by omega), upTo_rowsOf grid (fun u hu => h u (by omega))]

/-- Expanding zscore: count, mean, sum of squares, least and greatest. -/
structure ZState where
  (n : Nat) (mean m2 lo hi : Float)

def zInit : ZState := ⟨0, 0, 0, 1 / 0, -1 / 0⟩

def zStep (s : ZState) (r : Int × Float) : ZState :=
  if r.2.isNaN then s else
    let mean := s.mean + (r.2 - s.mean) / (s.n + 1).toFloat
    ⟨s.n + 1, mean, s.m2 + (r.2 - mean) * (r.2 - s.mean),
      if r.2 < s.lo then r.2 else s.lo, if r.2 > s.hi then r.2 else s.hi⟩

def nan : Float := 0 / 0

/-- `max x 0`, as Rust's `f64::max` gives it. -/
def atLeast0 (x : Float) : Float := if x > 0 then x else 0

def zEmit (s : ZState) (r : Int × Float) : Float :=
  if r.2.isNaN || s.n < 2 || s.lo == s.hi then nan else
    let sd := (atLeast0 (s.m2 / (s.n - 1).toFloat)).sqrt
    if sd > 0 then (r.2 - s.mean) / sd else nan

/-- Expanding minmax: the least and the greatest so far. -/
def mStep (s : Float × Float) (r : Int × Float) : Float × Float :=
  if r.2.isNaN then s else (if r.2 < s.1 then r.2 else s.1, if r.2 > s.2 then r.2 else s.2)

def mEmit (s : Float × Float) (r : Int × Float) : Float :=
  if r.2.isNaN || s.1 == s.2 then nan else (r.2 - s.1) / (s.2 - s.1)

/-- Exponentially weighted mean and spread. -/
structure EState where
  (n : Nat) (w w2 mean m2 lo hi : Float) (last : Int)

def eInit : EState := ⟨0, 0, 0, 0, 0, 0, 0, 0⟩

def eStep (rate : Float) (s : EState) (r : Int × Float) : EState :=
  let s := if s.n > 0 && s.last < r.1 then
      let d := (-rate * Float.ofInt (r.1 - s.last)).exp
      { s with w := s.w * d, w2 := s.w2 * (d * d), m2 := s.m2 * d, last := r.1 }
    else s
  if r.2.isNaN then s
  else if s.n = 0 then ⟨1, 1, 1, r.2, 0, r.2, r.2, r.1⟩
  else
    let w := s.w + 1
    let delta := r.2 - s.mean
    { s with
      n := s.n + 1, w := w, w2 := s.w2 + 1, mean := s.mean + delta / w,
      m2 := s.m2 + s.w / w * delta * delta,
      lo := if r.2 < s.lo then r.2 else s.lo, hi := if r.2 > s.hi then r.2 else s.hi }

def eMean (s : EState) (_ : Int × Float) : Float :=
  if s.n = 0 then nan else if s.lo == s.hi then s.lo else s.mean

def eStd (s : EState) (_ : Int × Float) : Float :=
  if s.n < 2 then nan else if s.lo == s.hi then 0 else
    let denom := s.w - s.w2 / s.w
    if denom > 0 then (atLeast0 (s.m2 / denom)).sqrt else nan

-- ---------------------------------------------------------------------------
-- `paired` in runtime/hto_rt.rs: two series put side by side, then a window
--
-- `align_outer` is modelled. The windows over its rows are the two of `rolling`.
-- What `paired` adds up over them, in blocks, is any function here.
-- ---------------------------------------------------------------------------

/-- `align_outer`: a merge that keeps every stamp of either side. -/
def alignLoop {V W : Type} : Rows V -> Rows W -> Rows (Option V × Option W)
  | [], b => b.map (fun q => (q.1, none, some q.2))
  | a, [] => a.map (fun p => (p.1, some p.2, none))
  | p :: a, q :: b =>
    if p.1 = q.1 then (p.1, some p.2, some q.2) :: alignLoop a b
    else if p.1 < q.1 then (p.1, some p.2, none) :: alignLoop a (q :: b)
    else (q.1, none, some q.2) :: alignLoop (p :: a) b
termination_by a b => a.length + b.length

/-- Two streams side by side, with a row wherever either has one. -/
def semPair {V W : Type} (a : Stream V) (b : Stream W) : Stream (Option V × Option W) :=
  fun t => match a t, b t with
    | none, none => none
    | x, y => some (x, y)

theorem stamp_of_rowsOf {V : Type} {grid : List Int} {s : Stream V} {r : Int × V}
    (h : r ∈ rowsOf grid s) : r.1 ∈ grid := by
  simp only [rowsOf, List.mem_filterMap, Option.map_eq_some_iff] at h
  obtain ⟨u, hu, v, _, rfl⟩ := h
  exact hu

theorem alignLoop_nil {V W : Type} (a : Rows V) :
    alignLoop a ([] : Rows W) = a.map (fun p => (p.1, some p.2, none)) := by
  cases a <;> simp [alignLoop]

/-- The merge gives the rows of the two streams side by side. -/
theorem alignLoop_correct {V W : Type} (a : Stream V) (b : Stream W) :
    ∀ grid : List Int, grid.Pairwise (· < ·) ->
    alignLoop (rowsOf grid a) (rowsOf grid b) = rowsOf grid (semPair a b) := by
  intro grid
  induction grid with
  | nil => intro _; simp [rowsOf, alignLoop]
  | cons g gs ih =>
    intro hg
    have hg' := List.pairwise_cons.mp hg
    have ih := ih hg'.2
    have cut : ∀ {X : Type} (s : Stream X), rowsOf (g :: gs) s
        = (match s g with | some v => [(g, v)] | none => []) ++ rowsOf gs s := by
      intro X s
      unfold rowsOf
      cases h : s g <;> simp [h]
    rw [cut a, cut b, cut (semPair a b), ← ih]
    cases ha : a g with
    | none =>
      cases hb : b g with
      | none => simp [semPair, ha, hb]
      | some w =>
        simp only [semPair, ha, hb, List.nil_append, List.singleton_append]
        cases hr : rowsOf gs a with
        | nil => simp [alignLoop]
        | cons p ra =>
          have : g < p.1 := hg'.1 _ (stamp_of_rowsOf (s := a) (by rw [hr]; simp))
          have h1 : ¬ p.1 = g := by omega
          have h2 : ¬ p.1 < g := by omega
          rw [alignLoop]
          simp [h1, h2]
    | some v =>
      cases hb : b g with
      | some w =>
        simp only [semPair, ha, hb, List.singleton_append]
        rw [alignLoop]
        simp
      | none =>
        simp only [semPair, ha, hb, List.nil_append, List.singleton_append]
        cases hr : rowsOf gs b with
        | nil => simp [alignLoop_nil]
        | cons q rb =>
          have : g < q.1 := hg'.1 _ (stamp_of_rowsOf (s := b) (by rw [hr]; simp))
          have h1 : ¬ g = q.1 := by omega
          rw [alignLoop]
          simp [h1, this]

/-- `paired` as a stream, window `(t - lo, t + hi]`. -/
def semPaired {V W : Type} (grid : List Int) (lo hi : Int)
    (agg : Rows (Option V × Option V) -> Option W) (a b : Stream V) : Stream W :=
  fun t => (semPair a b t).bind (fun _ =>
    agg (window (t - lo) (t + hi) (rowsOf grid (semPair a b))))

/-- `paired` is known once both its inputs are, and a centred window adds what lies ahead. -/
theorem sound_paired {T : Int} {l1 l2 : Lag} {V W : Type} (grid : List Int) (lo hi reach : Int)
    (hhi : 0 <= hi) (hr : hi <= reach) (agg : Rows (Option V × Option V) -> Option W)
    {a1 a2 b1 b2 : Stream V} (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (lagAdd (lagMax l1 l2) reach)
      (semPaired grid lo hi agg a1 b1) (semPaired grid lo hi agg a2 b2) := by
  intro t hk
  have same : forall u : Int, u <= t + hi -> semPair a1 b1 u = semPair a2 b2 u := by
    intro u hu
    have hu' : KnownBy T (lagMax l1 l2) u := by
      cases h : lagMax l1 l2 with
      | future => rw [h] at hk; exact False.elim hk
      | finite d =>
        rw [h] at hk
        simp only [lagAdd, KnownBy] at hk ⊢
        omega
    unfold semPair
    rw [ha u (knownBy_mono (lagLe_max_left l1 l2) hu'), hb u (knownBy_mono (lagLe_max_right l1 l2) hu')]
  unfold semPaired
  rw [same t (by omega), window_eq, window_eq, upTo_rowsOf grid same]

-- ---------------------------------------------------------------------------
-- `across`, `top` and `present` in runtime/hto_rt.rs
--
-- They go through the moments at which any symbol has a row, with one position in
-- the rows of each symbol. `seekLoop` is that walk for one symbol, and it is the same
-- for the bars at which a symbol is a member. What is done with the values of one
-- moment is any function of them.
-- ---------------------------------------------------------------------------

/-- The value of the first row, if it is stamped `t`. -/
def headAt {V : Type} (t : Int) : Rows V -> Option V
  | r :: _ => if r.1 = t then some r.2 else none
  | [] => none

/-- For each moment, pass the rows before it, and read the next if it is at the moment. -/
def seekLoop {V : Type} : List Int -> Rows V -> List (Option V)
  | [], _ => []
  | t :: ts, b =>
    let b := b.dropWhile (fun r => decide (r.1 < t))
    headAt t b :: seekLoop ts b

/-- The value of the row stamped `t`, if there is one. -/
def valueAt {V : Type} (t : Int) (b : Rows V) : Option V :=
  (b.find? (fun r => decide (r.1 = t))).map (·.2)

theorem valueAt_drop {V : Type} {t t' : Int} (h : t <= t') : ∀ b : Rows V,
    valueAt t' (b.dropWhile (fun r => decide (r.1 < t))) = valueAt t' b := by
  intro b
  induction b with
  | nil => rfl
  | cons r rest ih =>
    by_cases hr : r.1 < t
    · have h2 : ¬ r.1 = t' := by omega
      simp only [List.dropWhile, hr, decide_true]
      rw [ih]
      simp [valueAt, h2]
    · simp [List.dropWhile, hr]

theorem head_valueAt {V : Type} (t : Int) (b : Rows V) (hb : StrictRows b)
    (hge : ∀ r ∈ b, t <= r.1) :
    headAt t b = valueAt t b := by
  cases b with
  | nil => rfl
  | cons r rest =>
    by_cases h : r.1 = t
    · simp [headAt, valueAt, h]
    · have hr := List.pairwise_cons.mp hb
      have : rest.find? (fun q => decide (q.1 = t)) = none := by
        rw [List.find?_eq_none]
        intro q hq
        have h1 := hr.1 q hq
        have h2 := hge r (by simp)
        simp; omega
      simp [headAt, valueAt, h, this]

/-- At each moment the walk reads the row stamped then, and nothing else. -/
theorem seekLoop_correct {V : Type} : ∀ (ts : List Int) (b : Rows V),
    ts.Pairwise (· <= ·) -> StrictRows b -> seekLoop ts b = ts.map (fun t => valueAt t b) := by
  intro ts
  induction ts with
  | nil => intros; rfl
  | cons t ts ih =>
    intro b hts hb
    have ht := List.pairwise_cons.mp hts
    have hs : StrictRows (b.dropWhile (fun r => decide (r.1 < t))) :=
      hb.sublist (List.dropWhile_sublist _)
    have hge : ∀ r ∈ b.dropWhile (fun r => decide (r.1 < t)), t <= r.1 := by
      have gen : ∀ l : Rows V, StrictRows l ->
          ∀ r ∈ l.dropWhile (fun r => decide (r.1 < t)), t <= r.1 := by
        intro l
        induction l with
        | nil => intro _ r hr; simp at hr
        | cons x xs ihx =>
          intro hl r hr
          have hl' := List.pairwise_cons.mp hl
          by_cases hx : x.1 < t
          · simp only [List.dropWhile, hx, decide_true] at hr
            exact ihx hl'.2 r hr
          · simp only [List.dropWhile, hx, decide_false] at hr
            cases List.mem_cons.mp hr with
            | inl e => subst e; omega
            | inr m => have := hl'.1 r m; omega
      exact gen b hb
    simp only [seekLoop, List.map_cons]
    rw [head_valueAt t _ hs hge, valueAt_drop (Int.le_refl t), ih _ ht.2 hs]
    congr 1
    apply List.map_congr_left
    intro t' ht'
    exact valueAt_drop (ht.1 t' ht') b

/-- For the rows of a stream, that is the stream. -/
theorem valueAt_rowsOf {V : Type} (s : Stream V) (t : Int) : ∀ grid : List Int, t ∈ grid ->
    valueAt t (rowsOf grid s) = s t := by
  intro grid
  induction grid with
  | nil => intro h; simp at h
  | cons g gs ih =>
    intro h
    by_cases hg : g = t
    · subst hg
      cases hs : s g with
      | some v => simp [valueAt, rowsOf, hs]
      | none =>
        by_cases hm : g ∈ gs
        · have := ih hm
          simpa [valueAt, rowsOf, hs] using this
        · have : ∀ r ∈ rowsOf gs s, ¬ r.1 = g :=
            fun r hr e => hm (e ▸ stamp_of_rowsOf hr)
          have : (rowsOf gs s).find? (fun q => decide (q.1 = g)) = none := by
            rw [List.find?_eq_none]; intro q hq; simpa using this q hq
          simp only [valueAt, rowsOf, List.filterMap_cons, hs, Option.map_none] at this ⊢
          simp [this]
    · have hm : t ∈ gs := by
        cases List.mem_cons.mp h with
        | inl e => exact absurd e.symm hg
        | inr m => exact m
      have := ih hm
      cases hs : s g <;> simpa [valueAt, rowsOf, hs, hg] using this

/-- The values at `t` of the symbols that are members then. A symbol with no row at `t`
    is not in it, so nothing can be read off about which symbols there are. -/
def slice {V : Type} (syms : List Sym) (p : Panel V) (u : Universe) (t : Int) :
    List (Sym × V) :=
  syms.filterMap (fun k => if u k t then (p k t).map (fun v => (k, v)) else none)

/-- `across` to a stream: a row wherever any symbol has one. -/
def semAcrossStream {V : Type} (syms : List Sym) (agg : List (Sym × V) -> V)
    (p : Panel V) (u : Universe) : Stream V :=
  fun t => if syms.any (fun k => (p k t).isSome) then some (agg (slice syms p u t)) else none

/-- `across` to a panel: a row wherever the symbol has one. -/
def semAcrossPanel {V : Type} (syms : List Sym) (agg : List (Sym × V) -> Sym -> V)
    (p : Panel V) (u : Universe) : Panel V :=
  fun k t => (p k t).map (fun _ => agg (slice syms p u t) k)

/-- `top`, or any other choice of symbols made from the values of one moment. -/
def semChoose {V : Type} (syms : List Sym) (pick : List (Sym × V) -> Sym -> Bool)
    (p : Panel V) : Universe :=
  fun k t => pick (slice syms p (fun _ _ => true) t) k

theorem pointwise_acrossStream {V : Type} (syms : List Sym) (agg : List (Sym × V) -> V) :
    PointwiseAcrossStream (semAcrossStream syms agg) := by
  intro p1 p2 u1 u2 t hp hu
  simp only [semAcrossStream, slice, hp, hu]

theorem pointwise_acrossPanel {V : Type} (syms : List Sym)
    (agg : List (Sym × V) -> Sym -> V) : PointwiseAcrossPanel (semAcrossPanel syms agg) := by
  intro p1 p2 u1 u2 t hp hu k
  simp only [semAcrossPanel, slice, hp, hu]

theorem pointwise_choose {V : Type} (syms : List Sym)
    (pick : List (Sym × V) -> Sym -> Bool) : PointwisePanelToUniverse (semChoose syms pick) := by
  intro p1 p2 t hp k
  simp only [semChoose, slice, hp]

-- ---------------------------------------------------------------------------
-- `as_of` in runtime/hto_rt.rs
--
-- A revision is a row stamped with the moment it was published, holding the moment it
-- is about and a value. They are in order of publishing, which the runtime sorts them
-- into first. That sort is not modelled.
-- ---------------------------------------------------------------------------

abbrev Revisions (V : Type) := Rows (Int × V)

/-- One pass over a clock and over rows that are let in as the clock reaches them. -/
def replayLoop {R S W : Type} (step : S -> Int × R -> S) (emit : Int -> S -> W) :
    List Int -> Rows R -> S -> List W
  | [], _, _ => []
  | t :: ts, b, s =>
    let s := (b.takeWhile (fun r => decide (r.1 <= t))).foldl step s
    emit t s :: replayLoop step emit ts (b.dropWhile (fun r => decide (r.1 <= t))) s

theorem replayLoop_spec {R S W : Type} (step : S -> Int × R -> S) (emit : Int -> S -> W)
    (init : S) : ∀ (ts : List Int) (seen ahead : Rows R), ts.Pairwise (· <= ·) ->
    SortedRows ahead -> (∀ t ∈ ts, upTo t seen = seen) ->
    replayLoop step emit ts ahead (seen.foldl step init)
      = ts.map (fun t => emit t ((upTo t (seen ++ ahead)).foldl step init)) := by
  intro ts
  induction ts with
  | nil => intros; rfl
  | cons t ts ih =>
    intro seen ahead hts ha hup
    have ht := List.pairwise_cons.mp hts
    have e : upTo t (seen ++ ahead) = seen ++ upTo t ahead := by
      have := hup t (by simp)
      simp only [upTo, List.filter_append] at this ⊢
      rw [this]
    have drop : ahead.dropWhile (fun r => decide (r.1 <= t)) = after t ahead := dropOld_eq_after ha
    have key := ih (seen ++ upTo t ahead) (after t ahead) ht.2 (sorted_after ha) ?_
    · simp only [replayLoop, List.map_cons]
      rw [takeWhile_eq_upTo ha, drop, ← List.foldl_append, key, e, List.append_assoc,
        upTo_append_after ha]
    · intro t' h'
      have h1 := ht.1 t' h'
      have h2 := hup t' (by simp [h'])
      simp only [upTo, List.filter_append] at h2 ⊢
      rw [h2, List.filter_filter]
      congr 1
      apply List.filter_congr
      intro r _
      by_cases h3 : r.1 <= t
      · have : r.1 <= t' := by omega
        simp [h3, this]
      · simp [h3]

/-- The runtime's map from a moment to the last value published about it, in order. -/
def upsert {V : Type} (e : Int) (v : V) : Rows V -> Rows V
  | [] => [(e, v)]
  | r :: rest =>
    if e < r.1 then (e, v) :: r :: rest
    else if e = r.1 then (e, v) :: rest
    else r :: upsert e v rest

def learn {V : Type} (s : Rows V) (r : Int × (Int × V)) : Rows V := upsert r.2.1 r.2.2 s

/-- `as_of` at `t`, from the revisions published by `t`: the last value published about
    the latest moment at or before `t`. -/
def asOfAt {V : Type} (t : Int) (b : Revisions V) : Option V := latest t ((upTo t b).foldl learn [])

/-- The runtime's loop gives `asOfAt` at every tick. -/
theorem asOfLoop_correct {V : Type} (clock : List Int) (b : Revisions V)
    (hc : clock.Pairwise (· <= ·)) (hb : SortedRows b) :
    replayLoop learn latest clock b [] = clock.map (fun t => asOfAt t b) := by
  simpa [asOfAt] using replayLoop_spec learn latest [] clock [] b hc hb (by simp [upTo])

theorem valueAt_upsert {V : Type} (e : Int) (v : V) (e' : Int) : ∀ s : Rows V,
    valueAt e' (upsert e v s) = if e' = e then some v else valueAt e' s := by
  intro s
  induction s with
  | nil => by_cases h : e' = e <;> simp [upsert, valueAt, h, eq_comm]
  | cons r rest ih =>
    unfold upsert
    by_cases h1 : e < r.1
    · by_cases h : e' = e
      · simp [h1, valueAt, h]
      · have : ¬ e = e' := fun x => h x.symm
        simp [h1, valueAt, h, this]
    · by_cases h2 : e = r.1
      · by_cases h : e' = e
        · simp [h2, valueAt, h]
        · have h3 : ¬ r.1 = e' := by omega
          have h4 : ¬ e' = r.1 := by omega
          simp [h2, valueAt, h3, h4]
      · simp only [h1, h2, ↓reduceIte]
        by_cases h : r.1 = e'
        · have : ¬ e' = e := by omega
          simp [valueAt, h, this]
        · have : valueAt e' (r :: upsert e v rest) = valueAt e' (upsert e v rest) := by
            simp [valueAt, h]
          rw [this, ih]
          simp [valueAt, h]

theorem mem_upsert {V : Type} {e : Int} {v : V} {q : Int × V} : ∀ {s : Rows V},
    q ∈ upsert e v s -> q = (e, v) ∨ q ∈ s := by
  intro s
  induction s with
  | nil => intro h; simpa [upsert] using h
  | cons r rest ih =>
    intro h
    unfold upsert at h
    split at h
    · cases List.mem_cons.mp h with
      | inl x => exact Or.inl x
      | inr x => exact Or.inr x
    · split at h
      · cases List.mem_cons.mp h with
        | inl x => exact Or.inl x
        | inr x => exact Or.inr (by simp [x])
      · cases List.mem_cons.mp h with
        | inl x => exact Or.inr (by simp [x])
        | inr x => exact (ih x).imp id (fun y => by simp [y])

/-- The map stays in order, so the last row `latest` finds is the latest moment. -/
theorem strict_upsert {V : Type} (e : Int) (v : V) : ∀ s : Rows V, StrictRows s ->
    StrictRows (upsert e v s) := by
  intro s
  induction s with
  | nil => intro _; simp [upsert, StrictRows]
  | cons r rest ih =>
    intro hs
    have h := List.pairwise_cons.mp hs
    unfold upsert
    split
    · next h1 =>
      refine List.pairwise_cons.mpr ⟨fun q hq => ?_, hs⟩
      cases List.mem_cons.mp hq with
      | inl x => subst x; exact h1
      | inr x => have := h.1 q x; simp only; omega
    · split
      · next h2 => exact List.pairwise_cons.mpr ⟨fun q hq => by have := h.1 q hq; simp only; omega, h.2⟩
      · next h1 h2 =>
        refine List.pairwise_cons.mpr ⟨fun q hq => ?_, ih h.2⟩
        cases mem_upsert hq with
        | inl x => subst x; simp only; omega
        | inr x => exact h.1 q x

theorem strict_learned {V : Type} (b : Revisions V) : StrictRows (b.foldl learn []) := by
  have gen : ∀ (b : Revisions V) (s : Rows V), StrictRows s -> StrictRows (b.foldl learn s) := by
    intro b
    induction b with
    | nil => intro s h; exact h
    | cons r rest ih => intro s h; exact ih _ (strict_upsert _ _ s h)
  exact gen b [] List.Pairwise.nil

/-- After the revisions `b`, the map holds for each moment the last value published about it. -/
theorem learned {V : Type} (e : Int) : ∀ (b : Revisions V) (s : Rows V),
    valueAt e (b.foldl learn s)
      = ((b.filter (fun r => decide (r.2.1 = e))).getLast?.map (·.2.2)).or (valueAt e s) := by
  intro b
  induction b with
  | nil => intro s; simp
  | cons r rest ih =>
    intro s
    rw [List.foldl_cons, ih, learn, valueAt_upsert]
    by_cases h : r.2.1 = e
    · simp only [h, ↓reduceIte, decide_true, List.filter_cons, List.getLast?_cons]
      cases (rest.filter (fun r => decide (r.2.1 = e))).getLast? <;> simp
    · have : ¬ e = r.2.1 := fun x => h x.symm
      simp [h, this]

/-- `as_of` as a stream. -/
def semAsOf {V : Type} (b : Revisions V) (c : Stream V) : Stream V :=
  fun t => (c t).bind (fun _ => asOfAt t b)

/-- The rule of the checker: the later of the clock's lag and zero. -/
theorem sound_semAsOf {T : Int} {l : Lag} {V : Type} {c1 c2 : Stream V} {b1 b2 : Revisions V}
    (hc : StreamAgree T l c1 c2) (hb : upTo T b1 = upTo T b2) :
    StreamAgree T (lagMax l (Lag.finite 0)) (semAsOf b1 c1) (semAsOf b2 c2) := by
  intro t hk
  have h0 : KnownBy T (Lag.finite 0) t := knownBy_mono (lagLe_max_right l _) hk
  have ht : t <= T := by simpa [KnownBy] using h0
  have cut : ∀ b : Revisions V, upTo t b = upTo t (upTo T b) := by
    intro b
    unfold upTo
    rw [List.filter_filter]
    apply List.filter_congr
    intro r _
    by_cases h1 : r.1 <= t
    · have : r.1 <= T := by omega
      simp [h1, this]
    · simp [h1]
  unfold semAsOf asOfAt
  rw [hc t (knownBy_mono (lagLe_max_left l _) hk), cut b1, cut b2, hb]

/-- The rule it replaced, the clock's lag alone, is wrong. The clock was moved five later,
    so its row at 12 is known by 7. A revision published at 12 is not, and shows there. -/
theorem as_of_clock_lag_leaks : ∃ (c : Stream Nat) (b1 b2 : Revisions Nat),
    upTo 7 b1 = upTo 7 b2 ∧
    ¬ StreamAgree 7 (Lag.finite (-5)) (semAsOf b1 c) (semAsOf b2 c) := by
  refine ⟨fun _ => some 0, [(1, (0, 100))], [(1, (0, 100)), (12, (0, 999))], by decide, ?_⟩
  intro h
  exact absurd (h 12 (by simp [KnownBy])) (by decide)

-- ---------------------------------------------------------------------------
-- Whole programs, with nothing assumed about an operator
--
-- `Expr` takes any function that comes with a proof of its reach. `Prog` has only
-- operators defined in this file, and the theorem at the end has no such proof
-- among its hypotheses.
-- ---------------------------------------------------------------------------

/-- The stamps of `grid` that are whole bars of width `g`. -/
def wholeBars (g : Int) (grid : List Int) : List Int := grid.filter (fun u => decide (g ∣ u))

theorem mem_wholeBars {g : Int} {grid : List Int} : ∀ u ∈ wholeBars g grid, g ∣ u := by
  intro u hu
  simpa using (List.mem_filter.mp hu).2

/-- Centred `paired` on a bar grid: rows only at whole multiples of `g`. -/
def semPairedBar {V W : Type} (grid : List Int) (g lo hi : Int)
    (agg : Rows (Option V × Option V) -> Option W) (a b : Stream V) : Stream W :=
  fun t => if g ∣ t then semPaired grid lo hi agg a b t else none

theorem sound_paired_bar {T : Int} {l1 l2 : Lag} {V W : Type} (grid : List Int) (g lo hi : Int)
    (hg : 0 < g) (hhi : 0 <= hi) (hgrid : ∀ u ∈ grid, g ∣ u)
    (agg : Rows (Option V × Option V) -> Option W) {a1 a2 b1 b2 : Stream V}
    (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (lagAdd (lagMax l1 l2) (g * (hi / g)))
      (semPairedBar grid g lo hi agg a1 b1) (semPairedBar grid g lo hi agg a2 b2) := by
  intro t hk
  unfold semPairedBar
  by_cases ht : g ∣ t
  · have hk0 : 0 <= g * (hi / g) := Int.mul_nonneg (by omega) (Int.ediv_nonneg hhi (by omega))
    have h := sound_paired grid lo (g * (hi / g)) _ hk0 (Int.le_refl _) agg ha hb t hk
    simp only [ht, ↓reduceIte]
    unfold semPaired at h ⊢
    rw [window_whole_bars grid g lo hi t hg hhi hgrid ht, window_whole_bars grid g lo hi t hg hhi hgrid ht]
    exact h
  · simp [ht]

/-- The operators on one series. -/
inductive Op1 (V : Type) : Type 1 where
  | map      : (V -> V) -> Op1 V
  | shift    : Int -> Op1 V
  | lead     : Int -> Op1 V
  | trailing : (w : Int) -> (Rows V -> Option V) -> Op1 V
  | centred  : (w : Nat) -> (Rows V -> Option V) -> Op1 V
  | centredBar : (g : Int) -> 0 < g -> (w : Nat) -> (Rows V -> Option V) -> Op1 V
  | bar      : (w stop : Int) -> (Rows V -> V) -> Op1 V
  | barStart : (w stop : Int) -> (Rows V -> V) -> Op1 V
  | scan     : (S : Type) -> (S -> Int × V -> S) -> (S -> Int × V -> V) -> S -> Op1 V
  | full     : (Rows V -> Int × V -> V) -> Op1 V

/-- The operators on two series. -/
inductive Op2 (V : Type) where
  | binop         : (Option V -> Option V -> Option V) -> Op2 V
  | asof          : Op2 V
  | forward       : (Int -> Rows V -> Option V) -> Op2 V
  | paired        : (w : Int) -> (Rows (Option V × Option V) -> Option V) -> Op2 V
  | pairedCentred : (w : Nat) -> (Rows (Option V × Option V) -> Option V) -> Op2 V
  | pairedCentredBar : (g : Int) -> 0 < g -> (w : Nat) -> (Rows (Option V × Option V) -> Option V) -> Op2 V

def Op1.run {V : Type} (grid : List Int) : Op1 V -> Stream V -> Stream V
  | .map f => semUnary (Option.map f)
  | .shift d => semShift d
  | .lead d => semLead d
  | .trailing w agg => semRolling grid w 0 agg
  | .centred w agg => semRolling grid ((w + 1) / 2 : Nat) (w / 2 : Nat) agg
  | .centredBar g _ w agg => semRollingBar (wholeBars g grid) g ((w + 1) / 2 : Nat) (w / 2 : Nat) agg
  | .bar w stop agg => semBar grid w stop agg
  | .barStart w stop agg => semBarStart grid w stop agg
  | .scan _ step emit init => semScan grid step emit init
  | .full f => fun s t => (s t).map (fun v => f (rowsOf grid s) (t, v))

def Op1.lag {V : Type} : Op1 V -> Lag -> Lag
  | .shift d, l => lagAdd l (-d)
  | .lead d, l => lagAdd l d
  | .centred w _, l => lagAdd l ((w + 1) / 2 : Nat)
  | .centredBar g _ w _, l => lagAdd l (g * (((w / 2 : Nat) : Int) / g))
  | .barStart w _ _, l => lagAdd l w
  | .full _, _ => Lag.future
  | _, l => l

/-- Where neither side has a row there is none. -/
def rowwise {V : Type} (f : Option V -> Option V -> Option V) : Option V -> Option V -> Option V
  | none, none => none
  | x, y => f x y

def Op2.run {V : Type} (grid : List Int) : Op2 V -> Stream V -> Stream V -> Stream V
  | .binop f => semBinop (rowwise f)
  | .asof => semAsof grid
  | .forward f => fun a b t => (a t).bind (fun _ => f t (rowsOf grid b))
  | .paired w agg => semPaired grid w 0 agg
  | .pairedCentred w agg => semPaired grid ((w + 1) / 2 : Nat) (w / 2 : Nat) agg
  | .pairedCentredBar g _ w agg => semPairedBar (wholeBars g grid) g ((w + 1) / 2 : Nat) (w / 2 : Nat) agg

def Op2.lag {V : Type} : Op2 V -> Lag -> Lag -> Lag
  | .pairedCentred w _, a, b => lagAdd (lagMax a b) ((w + 1) / 2 : Nat)
  | .pairedCentredBar g _ w _, a, b => lagAdd (lagMax a b) (g * (((w / 2 : Nat) : Int) / g))
  | .forward _, _, _ => Lag.future
  | _, a, b => lagMax a b

/-- A stream beside a panel, for a symbol: its rows from the symbol's own first row on.
    `_since` in the runtime. -/
def semSince {V W : Type} (grid : List Int) (own : Stream W) (s : Stream V) : Stream V :=
  fun t => if (upTo t (rowsOf grid own)).isEmpty then none else s t

theorem sound_since {T : Int} {l1 l2 : Lag} {V W : Type} (grid : List Int) {o1 o2 : Stream W}
    {s1 s2 : Stream V} (ho : StreamAgree T l1 o1 o2) (hs : StreamAgree T l2 s1 s2) :
    StreamAgree T (lagMax l1 l2) (semSince grid o1 s1) (semSince grid o2 s2) := by
  intro t hk
  have h1 := knownBy_mono (lagLe_max_left l1 l2) hk
  have same : ∀ u : Int, u <= t -> o1 u = o2 u := by
    intro u hu
    apply ho
    cases l1 with
    | future => exact h1
    | finite d => simp only [KnownBy] at h1 ⊢; omega
  unfold semSince
  rw [upTo_rowsOf grid same, hs t (knownBy_mono (lagLe_max_right l1 l2) hk)]

/-- What an operator with a panel on the left is given for a stream on the right. Asof only
    looks things up in it, and may read what it said before the symbol's first row. -/
def Op2.right {V : Type} (grid : List Int) : Op2 V -> Stream V -> Stream V -> Stream V
  | .asof, _, s => s
  | .forward _, _, s => s
  | _, own, s => semSince grid own s

theorem lagMax_absorb (a b : Lag) : lagMax a (lagMax a b) = lagMax a b := by
  cases a <;> cases b <;> simp [lagMax] <;> omega

theorem lagMax_absorb_right (a b : Lag) : lagMax (lagMax b a) b = lagMax a b := by
  cases a <;> cases b <;> simp [lagMax] <;> omega

theorem Op1.sound {V : Type} {T : Int} {l : Lag} (grid : List Int) (op : Op1 V)
    {s1 s2 : Stream V} (hs : StreamAgree T l s1 s2) :
    StreamAgree T (op.lag l) (op.run grid s1) (op.run grid s2) := by
  cases op with
  | map f => exact sound_unary_pointwise _ hs
  | shift d => exact sound_shift d hs
  | lead d => exact sound_lead d hs
  | trailing w agg => exact sound_trailing grid w agg hs
  | centred w agg => exact sound_centred grid _ _ _ (by omega) (by omega) agg hs
  | centredBar g hg w agg =>
    exact sound_reach_bounded _ _ (reach_semRollingBar _ g _ _ hg (by omega) mem_wholeBars agg) hs
  | bar w stop agg => exact sound_bar grid w stop agg hs
  | barStart w stop agg => exact sound_bar_start grid w stop agg hs
  | scan S step emit init => exact sound_causal_prefix _ (reach_semScan grid step emit init) hs
  | full f => intro _ hk; exact False.elim hk

theorem Op2.sound {V : Type} {T : Int} {l1 l2 : Lag} (grid : List Int) (op : Op2 V)
    {a1 a2 b1 b2 : Stream V} (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (op.lag l1 l2) (op.run grid a1 b1) (op.run grid a2 b2) := by
  cases op with
  | binop f => exact sound_binop _ ha hb
  | forward f => intro _ hk; exact False.elim hk
  | asof => exact sound_semAsof grid ha hb
  | paired w agg =>
    have h := sound_paired grid w 0 0 (Int.le_refl 0) (Int.le_refl 0) agg ha hb
    intro t hk
    apply h t
    simp only [Op2.lag] at hk
    cases hl : lagMax l1 l2 with
    | future => rw [hl] at hk; exact hk
    | finite d => rw [hl] at hk; simp only [lagAdd, KnownBy] at hk ⊢; omega
  | pairedCentred w agg => exact sound_paired grid _ _ _ (by omega) (by omega) agg ha hb
  | pairedCentredBar g hg w agg => exact sound_paired_bar _ g _ _ hg (by omega) mem_wholeBars agg ha hb

/-- An operator whose lag depends on the later of its inputs' lags alone, as all but the
    look-ahead ones do, gives the same lag for a stream that was cut. -/
theorem Op2.lag_cut_right {V : Type} (op : Op2 V) (a b : Lag) :
    op.lag a (lagMax a b) = op.lag a b := by
  cases op <;> simp only [Op2.lag, lagMax_absorb]

theorem Op2.lag_cut_left {V : Type} (op : Op2 V) (a b : Lag) :
    op.lag (lagMax b a) b = op.lag a b := by
  cases op <;> simp only [Op2.lag, lagMax_absorb_right]

theorem Op2.sound_beside {V : Type} {T : Int} {l1 l2 : Lag} (grid : List Int) (op : Op2 V)
    {a1 a2 b1 b2 : Stream V} (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (op.lag l1 l2) (op.run grid a1 (op.right grid a1 b1))
      (op.run grid a2 (op.right grid a2 b2)) := by
  have cut := op.sound grid ha (sound_since grid ha hb)
  rw [Op2.lag_cut_right] at cut
  cases op with
  | asof => exact Op2.sound grid .asof ha hb
  | forward f => exact Op2.sound grid (.forward f) ha hb
  | binop f => exact cut
  | paired w agg => exact cut
  | pairedCentred w agg => exact cut
  | pairedCentredBar g hg w agg => exact cut

theorem Op2.sound_besideL {V : Type} {T : Int} {l1 l2 : Lag} (grid : List Int) (op : Op2 V)
    {a1 a2 b1 b2 : Stream V} (ha : StreamAgree T l1 a1 a2) (hb : StreamAgree T l2 b1 b2) :
    StreamAgree T (op.lag l1 l2) (op.run grid (semSince grid b1 a1) b1)
      (op.run grid (semSince grid b2 a2) b2) := by
  have cut := op.sound grid (sound_since grid hb ha) hb
  rwa [Op2.lag_cut_left] at cut


inductive Kind where
  | stream | panel | universe

/-- A program that gives a stream, a panel or a universe. An operator on streams works on
    a panel symbol by symbol, and with a panel and a stream it uses the stream for each,
    from that symbol's first row on. -/
inductive Prog (V : Type) : Kind -> Type 1 where
  | input    : (k : Kind) -> Nat -> Prog V k
  | op1      : Op1 V -> Prog V .stream -> Prog V .stream
  | each     : Op1 V -> Prog V .panel -> Prog V .panel
  | op2      : Op2 V -> Prog V .stream -> Prog V .stream -> Prog V .stream
  | each2    : Op2 V -> Prog V .panel -> Prog V .panel -> Prog V .panel
  | beside   : Op2 V -> Prog V .panel -> Prog V .stream -> Prog V .panel
  | besideL  : Op2 V -> Prog V .stream -> Prog V .panel -> Prog V .panel
  | asOf     : Nat -> Prog V .stream -> Prog V .stream
  | asOfEach : Nat -> Prog V .panel -> Prog V .panel
  | across   : (List (Sym × V) -> V) -> Prog V .panel -> Prog V .universe -> Prog V .stream
  | acrossP  : (List (Sym × V) -> Sym -> V) -> Prog V .panel -> Prog V .universe -> Prog V .panel
  | present  : Prog V .panel -> Prog V .universe
  | choose   : (List (Sym × V) -> Sym -> Bool) -> Prog V .panel -> Prog V .universe
  | moveU    : Int -> Prog V .universe -> Prog V .universe
  | ever     : (V -> Bool) -> Prog V .panel -> Prog V .universe
  | revised  : (Revisions V -> Stream V) -> Nat -> Prog V .stream

/-- What a program of each kind gives. -/
@[reducible] def Den (V : Type) : Kind -> Type
  | .stream => Stream V
  | .panel => Panel V
  | .universe => Universe

def Agree (T : Int) (l : Lag) {V : Type} : (k : Kind) -> Den V k -> Den V k -> Prop
  | .stream => StreamAgree T l
  | .panel => PanelAgree T l
  | .universe => UniverseAgree T l

/-- `ever`: a symbol with a value at any time is a member at all times. -/
def semEver {V : Type} (grid : List Int) (has : V -> Bool) (p : Panel V) : Universe :=
  fun k _ => grid.any (fun u => (p k u).any has)

/-- What a program computes. `grid` holds every stamp a row may have, `syms` every symbol,
    and `β` the revisions of each `Bitemporal` input. -/
def run {V : Type} (grid : List Int) (syms : List Sym) (ρ : (k : Kind) -> Nat -> Den V k)
    (β : Nat -> Revisions V) : {k : Kind} -> Prog V k -> Den V k
  | _, .input k x => ρ k x
  | _, .op1 op e => op.run grid (run grid syms ρ β e)
  | _, .each op e => fun s => op.run grid (run grid syms ρ β e s)
  | _, .op2 op a b => op.run grid (run grid syms ρ β a) (run grid syms ρ β b)
  | _, .each2 op a b => fun s => op.run grid (run grid syms ρ β a s) (run grid syms ρ β b s)
  | _, .beside op a b => fun s =>
    op.run grid (run grid syms ρ β a s) (op.right grid (run grid syms ρ β a s) (run grid syms ρ β b))
  | _, .besideL op a b => fun s =>
    op.run grid (semSince grid (run grid syms ρ β b s) (run grid syms ρ β a)) (run grid syms ρ β b s)
  | _, .asOf x e => semAsOf (β x) (run grid syms ρ β e)
  | _, .asOfEach x e => fun s => semAsOf (β x) (run grid syms ρ β e s)
  | _, .across agg p u => semAcrossStream syms agg (run grid syms ρ β p) (run grid syms ρ β u)
  | _, .acrossP agg p u => semAcrossPanel syms agg (run grid syms ρ β p) (run grid syms ρ β u)
  | _, .present p => semPresent (run grid syms ρ β p)
  | _, .choose pick p => semChoose syms pick (run grid syms ρ β p)
  | _, .moveU d u => semMoveUniverse d (run grid syms ρ β u)
  | _, .ever has p => semEver grid has (run grid syms ρ β p)
  | _, .revised F x => F (β x)

/-- The lag the checker works out. -/
def lagOf {V : Type} (Γ : Kind -> Nat -> Lag) : {k : Kind} -> Prog V k -> Lag
  | _, .input k x => Γ k x
  | _, .op1 op e => op.lag (lagOf Γ e)
  | _, .each op e => op.lag (lagOf Γ e)
  | _, .op2 op a b => op.lag (lagOf Γ a) (lagOf Γ b)
  | _, .each2 op a b => op.lag (lagOf Γ a) (lagOf Γ b)
  | _, .beside op a b => op.lag (lagOf Γ a) (lagOf Γ b)
  | _, .besideL op a b => op.lag (lagOf Γ a) (lagOf Γ b)
  | _, .asOf _ e => lagMax (lagOf Γ e) (Lag.finite 0)
  | _, .asOfEach _ e => lagMax (lagOf Γ e) (Lag.finite 0)
  | _, .across _ p u => lagMax (lagOf Γ p) (lagOf Γ u)
  | _, .acrossP _ p u => lagMax (lagOf Γ p) (lagOf Γ u)
  | _, .present p => lagOf Γ p
  | _, .choose _ p => lagOf Γ p
  | _, .moveU d u => lagAdd (lagOf Γ u) (-d)
  | _, .ever _ _ => Lag.future
  | _, .revised _ _ => Lag.future

theorem run_sound {V : Type} {T : Int} {Γ : Kind -> Nat -> Lag}
    {ρ1 ρ2 : (k : Kind) -> Nat -> Den V k} {β1 β2 : Nat -> Revisions V} (grid : List Int) (syms : List Sym)
    (henv : ∀ k x, Agree T (Γ k x) k (ρ1 k x) (ρ2 k x))
    (hrev : ∀ x, upTo T (β1 x) = upTo T (β2 x)) {k : Kind} (p : Prog V k) :
    Agree T (lagOf Γ p) k (run grid syms ρ1 β1 p) (run grid syms ρ2 β2 p) := by
  induction p with
  | input k x => exact henv k x
  | op1 op e ih => exact op.sound grid ih
  | each op e ih => exact fun s => op.sound grid (ih s)
  | op2 op a b iha ihb => exact op.sound grid iha ihb
  | each2 op a b iha ihb => exact fun s => op.sound grid (iha s) (ihb s)
  | beside op a b iha ihb => exact fun s => op.sound_beside grid (iha s) ihb
  | besideL op a b iha ihb => exact fun s => op.sound_besideL grid iha (ihb s)
  | asOf x e ih => exact sound_semAsOf ih (hrev x)
  | asOfEach x e ih => exact fun s => sound_semAsOf (ih s) (hrev x)
  | across agg p u ihp ihu => exact sound_across_stream _ (pointwise_acrossStream syms agg) ihp ihu
  | acrossP agg p u ihp ihu => exact sound_across_panel _ (pointwise_acrossPanel syms agg) ihp ihu
  | present p ih => exact sound_present ih
  | choose pick p ih => exact sound_top _ (pointwise_choose syms pick) ih
  | moveU d u ih => exact sound_move_universe d ih
  | ever has p _ => intro _ _ hk; exact False.elim hk
  | revised F x => intro _ hk; exact False.elim hk

/-- A feature, a program that gives a stream with a lag of zero or less, is the same at
    every `t <= T` on any two samples that agree on what is known by `T`. -/
theorem program_noninterference {V : Type} {T : Int} {Γ : Kind -> Nat -> Lag}
    {ρ1 ρ2 : (k : Kind) -> Nat -> Den V k} {β1 β2 : Nat -> Revisions V} (grid : List Int) (syms : List Sym)
    (p : Prog V .stream) (hfeat : lagLe (lagOf Γ p) (Lag.finite 0))
    (henv : ∀ k x, Agree T (Γ k x) k (ρ1 k x) (ρ2 k x))
    (hrev : ∀ x, upTo T (β1 x) = upTo T (β2 x)) :
    ∀ t : Int, t <= T -> run grid syms ρ1 β1 p t = run grid syms ρ2 β2 p t :=
  fun t ht => run_sound grid syms henv hrev p t (knownBy_zero hfeat ht)

/-- The same for a feature that is a panel. -/
theorem panel_noninterference {V : Type} {T : Int} {Γ : Kind -> Nat -> Lag}
    {ρ1 ρ2 : (k : Kind) -> Nat -> Den V k} {β1 β2 : Nat -> Revisions V} (grid : List Int) (syms : List Sym)
    (p : Prog V .panel) (hfeat : lagLe (lagOf Γ p) (Lag.finite 0))
    (henv : ∀ k x, Agree T (Γ k x) k (ρ1 k x) (ρ2 k x))
    (hrev : ∀ x, upTo T (β1 x) = upTo T (β2 x)) :
    ∀ (s : Sym) (t : Int), t <= T -> run grid syms ρ1 β1 p s t = run grid syms ρ2 β2 p s t :=
  fun s t ht => run_sound grid syms henv hrev p s t (knownBy_zero hfeat ht)

-- ---------------------------------------------------------------------------
-- Which symbols there are
--
-- A runtime knows the symbols it is handed, and a stock that lists after `T` is among
-- them in one sample and not in the other. So `syms` may not be taken as the same for
-- both. It need not be: a symbol with no rows is silent, and silent symbols can be
-- added to the list or left out without changing anything.
-- ---------------------------------------------------------------------------

/-- A series with no rows. -/
def Silent {V : Type} (s : Stream V) : Prop := ∀ t : Int, s t = none

theorem rowsOf_silent {V : Type} {s : Stream V} (h : Silent s) (grid : List Int) :
    rowsOf grid s = [] := by
  unfold rowsOf
  rw [List.filterMap_eq_nil_iff]
  intro u _
  simp [h u]

theorem silent_since {V W : Type} {own : Stream W} (h : Silent own) (grid : List Int) (s : Stream V) :
    Silent (semSince grid own s) := by
  intro t
  simp [semSince, rowsOf_silent h, upTo]

theorem Op1.silent {V : Type} (grid : List Int) (op : Op1 V) {s : Stream V} (h : Silent s) :
    Silent (op.run grid s) := by
  intro t
  cases op with
  | map f => simp [Op1.run, semUnary, h t]
  | shift d => exact h _
  | lead d => exact h _
  | trailing w agg => simp [Op1.run, semRolling, h t]
  | centred w agg => simp [Op1.run, semRolling, h t]
  | centredBar g hg w agg => simp [Op1.run, semRollingBar, semRolling, h t]
  | bar w stop agg => simp [Op1.run, semBar, rowsOf_silent h, upTo]
  | barStart w stop agg => simp [Op1.run, semBarStart, semBar, rowsOf_silent h, upTo]
  | scan S step emit init => simp [Op1.run, semScan, h t]
  | full f => simp [Op1.run, h t]

theorem Op2.silent {V : Type} (grid : List Int) (op : Op2 V) {a b : Stream V} (ha : Silent a)
    (hb : Silent b) : Silent (op.run grid a b) := by
  intro t
  cases op with
  | binop f => simp [Op2.run, semBinop, rowwise, ha t, hb t]
  | asof => simp [Op2.run, semAsof, ha t]
  | forward f => simp [Op2.run, ha t]
  | paired w agg => simp [Op2.run, semPaired, semPair, ha t, hb t]
  | pairedCentred w agg => simp [Op2.run, semPaired, semPair, ha t, hb t]
  | pairedCentredBar g hg w agg => simp [Op2.run, semPairedBar, semPaired, semPair, ha t, hb t]

theorem Op2.silent_beside {V : Type} (grid : List Int) (op : Op2 V) {a : Stream V} (ha : Silent a)
    (b : Stream V) : Silent (op.run grid a (op.right grid a b)) := by
  have cut := op.silent grid ha (silent_since ha grid b)
  intro t
  cases op with
  | asof => simp [Op2.run, semAsof, ha t]
  | forward f => simp [Op2.run, ha t]
  | binop f => exact cut t
  | paired w agg => exact cut t
  | pairedCentred w agg => exact cut t
  | pairedCentredBar g hg w agg => exact cut t

/-- A symbol with no row in any input has none in any panel a program gives. -/
theorem run_silent {V : Type} {ρ : (k : Kind) -> Nat -> Den V k} {β : Nat -> Revisions V}
    (grid : List Int) (syms : List Sym) {s : Sym} (h : ∀ x, Silent (ρ .panel x s)) :
    {k : Kind} -> (p : Prog V k) ->
      match k, run grid syms ρ β p with
      | .panel, q => Silent (q s)
      | _, _ => True
  | _, .input .stream _ => trivial
  | _, .input .universe _ => trivial
  | _, .input .panel x => h x
  | _, .op1 _ _ => trivial
  | _, .each op e => op.silent grid (run_silent grid syms h e)
  | _, .op2 _ _ _ => trivial
  | _, .each2 op a b => op.silent grid (run_silent grid syms h a) (run_silent grid syms h b)
  | _, .beside op a _ => op.silent_beside grid (run_silent grid syms h a) _
  | _, .besideL op _ b =>
    op.silent grid (silent_since (run_silent grid syms h b) grid _) (run_silent grid syms h b)
  | _, .asOf _ _ => trivial
  | _, .asOfEach _ e => fun t => by
      have := run_silent (β := β) grid syms h e t
      simp only [run, semAsOf, this, Option.bind_none]
  | _, .across _ _ _ => trivial
  | _, .acrossP _ p _ => fun t => by
      have := run_silent (β := β) grid syms h p t
      simp only [run, semAcrossPanel, this, Option.map_none]
  | _, .present _ => trivial
  | _, .choose _ _ => trivial
  | _, .moveU _ _ => trivial
  | _, .ever _ _ => trivial
  | _, .revised _ _ => trivial

theorem slice_filter {V : Type} {p : Panel V} (u : Universe) (t : Int) (keep : Sym -> Bool) :
    ∀ syms : List Sym, (∀ s ∈ syms, keep s = false -> Silent (p s)) ->
      slice (syms.filter keep) p u t = slice syms p u t := by
  intro syms
  induction syms with
  | nil => intro _; rfl
  | cons a rest ih =>
    intro h
    have ih' := ih (fun s hs => h s (by simp [hs]))
    unfold slice at ih' ⊢
    by_cases hk : keep a
    · simp only [List.filter_cons, hk, ↓reduceIte, List.filterMap_cons, ih']
    · have hs := h a (by simp) (by simpa using hk) t
      simp [hk, ih', hs]

theorem any_filter {V : Type} {p : Panel V} (t : Int) (keep : Sym -> Bool) :
    ∀ syms : List Sym, (∀ s ∈ syms, keep s = false -> Silent (p s)) ->
      (syms.filter keep).any (fun k => (p k t).isSome) = syms.any (fun k => (p k t).isSome) := by
  intro syms
  induction syms with
  | nil => intro _; rfl
  | cons a rest ih =>
    intro h
    have ih' := ih (fun s hs => h s (by simp [hs]))
    by_cases hk : keep a
    · simp only [List.filter_cons, hk, ↓reduceIte, List.any_cons, ih']
    · have hs := h a (by simp) (by simpa using hk) t
      simp only [List.filter_cons, hk, List.any_cons, hs, Option.isSome_none, Bool.false_or]
      exact ih'

/-- Symbols with no rows can be left out of the list, and nothing changes. -/
theorem run_filter {V : Type} {ρ : (k : Kind) -> Nat -> Den V k} {β : Nat -> Revisions V}
    (grid : List Int) (syms : List Sym) (keep : Sym -> Bool)
    (h : ∀ s ∈ syms, keep s = false -> ∀ x, Silent (ρ .panel x s)) {k : Kind} (p : Prog V k) :
    run grid (syms.filter keep) ρ β p = run grid syms ρ β p := by
  induction p with
  | input k x => rfl
  | op1 op e ih => simp only [run, ih]
  | each op e ih => simp only [run, ih]
  | op2 op a b iha ihb => simp only [run, iha, ihb]
  | each2 op a b iha ihb => simp only [run, iha, ihb]
  | beside op a b iha ihb => simp only [run, iha, ihb]
  | besideL op a b iha ihb => simp only [run, iha, ihb]
  | asOf x e ih => simp only [run, ih]
  | asOfEach x e ih => simp only [run, ih]
  | across agg p u ihp ihu =>
    have q : ∀ s ∈ syms, keep s = false -> Silent (run grid syms ρ β p s) :=
      fun s hs hk => run_silent grid syms (h s hs hk) p
    simp only [run, ihp, ihu]
    funext t
    simp only [semAcrossStream, slice_filter _ t keep syms q, any_filter t keep syms q]
  | acrossP agg p u ihp ihu =>
    have q : ∀ s ∈ syms, keep s = false -> Silent (run grid syms ρ β p s) :=
      fun s hs hk => run_silent grid syms (h s hs hk) p
    simp only [run, ihp, ihu]
    funext s t
    simp only [semAcrossPanel, slice_filter _ t keep syms q]
  | present p ih => simp only [run, ih]
  | choose pick p ih =>
    have q : ∀ s ∈ syms, keep s = false -> Silent (run grid syms ρ β p s) :=
      fun s hs hk => run_silent grid syms (h s hs hk) p
    simp only [run, ih]
    funext s t
    simp only [semChoose, slice_filter _ t keep syms q]
  | moveU d u ih => simp only [run, ih]
  | ever has p ih => simp only [run, ih]
  | revised F x => rfl

/-- The main theorem without the assumption that both samples have the same symbols. `all`
    holds every symbol of either, and each sample is run on its own symbols, `in1` and `in2`,
    a symbol outside them having no rows there. -/
theorem noninterference_any_symbols {V : Type} {T : Int} {Γ : Kind -> Nat -> Lag}
    {ρ1 ρ2 : (k : Kind) -> Nat -> Den V k} {β1 β2 : Nat -> Revisions V} (grid : List Int)
    (all : List Sym) (in1 in2 : Sym -> Bool)
    (h1 : ∀ s ∈ all, in1 s = false -> ∀ x, Silent (ρ1 .panel x s))
    (h2 : ∀ s ∈ all, in2 s = false -> ∀ x, Silent (ρ2 .panel x s))
    (henv : ∀ k x, Agree T (Γ k x) k (ρ1 k x) (ρ2 k x))
    (hrev : ∀ x, upTo T (β1 x) = upTo T (β2 x)) {k : Kind} (p : Prog V k) :
    Agree T (lagOf Γ p) k (run grid (all.filter in1) ρ1 β1 p) (run grid (all.filter in2) ρ2 β2 p) := by
  rw [run_filter grid all in1 h1 p, run_filter grid all in2 h2 p]
  exact run_sound grid all henv hrev p

/-- A symbol of which nothing is known by `T` shows nothing in a feature up to `T`. -/
theorem unlisted_symbol_is_silent {V : Type} {T : Int} {Γ : Kind -> Nat -> Lag}
    {ρ : (k : Kind) -> Nat -> Den V k} {β : Nat -> Revisions V} (grid : List Int) (syms : List Sym)
    (p : Prog V .panel) (hfeat : lagLe (lagOf Γ p) (Lag.finite 0)) {s : Sym}
    (hs : ∀ x t, KnownBy T (Γ .panel x) t -> ρ .panel x s t = none) :
    ∀ t : Int, t <= T -> run grid syms ρ β p s t = none := by
  intro t ht
  let ρ' : (k : Kind) -> Nat -> Den V k := fun k x =>
    match k with
    | .stream => ρ .stream x
    | .panel => fun j u => if j = s then none else ρ .panel x j u
    | .universe => ρ .universe x
  have henv : ∀ k x, Agree T (Γ k x) k (ρ k x) (ρ' k x) := by
    intro k x
    cases k with
    | stream => intro _ _; rfl
    | «universe» => intro _ _ _; rfl
    | panel =>
      intro j u hu
      by_cases hj : j = s
      · subst hj; simp [ρ', hs x u hu]
      · simp [ρ', hj]
  have e := panel_noninterference (β1 := β) (β2 := β) grid syms p hfeat henv (fun _ => rfl) s t ht
  rw [e]
  exact run_silent (ρ := ρ') (β := β) grid syms (fun x u => by simp [ρ']) p t

/-- Without the cut the last two theorems fail, as `where` and `clip` did. The panels agree
    up to 3, and symbol 1 comes at 4. The operator gives it the stream's row at 1 in the
    sample that has it, and a count over the symbols at 1 is 2 and not 1. -/
theorem uncut_stream_shows_a_later_symbol :
    ∃ (a : Stream Nat) (p1 p2 : Panel Nat), PanelAgree 3 (Lag.finite 0) p1 p2 ∧ Silent (p1 1) ∧
      let count := fun (syms : List Sym) (p : Panel Nat) =>
        semAcrossStream syms List.length (fun s => semBinop (fun x _ => x) a (p s)) (fun _ _ => true) 1
      count [0] p1 = some 1 ∧ count [0, 1] p2 = some 2 := by
  refine ⟨fun _ => some 7, fun s _ => if s = 0 then some 5 else none,
    fun s t => if s = 0 then some 5 else if t = 4 then some 5 else none, ?_, ?_, ?_⟩
  · intro s t hk
    have : ¬ t = 4 := by simp only [KnownBy] at hk; omega
    simp [this]
  · intro t; simp
  · decide

/-- `across(bar(p, w, last), present(bar(p, w, last)), agg)` with an input of lag zero is a
    feature, and with the centred window of `rolling` before it, it is not. -/
example {V : Type} (w stop : Int) (last : Rows V -> V) (agg : List (Sym × V) -> Sym -> V)
    (mean : Rows V -> Option V) :
    let b : Prog V .panel := .each (.bar w stop last) (.input .panel 0)
    let c : Prog V .panel := .each (.centred 10 mean) b
    lagOf (fun _ _ => Lag.finite 0) (.acrossP agg b (.present b)) = Lag.finite 0
      ∧ lagOf (fun _ _ => Lag.finite 0) (.acrossP agg c (.present b)) = Lag.finite 5 := by
  constructor <;> rfl

end Hitherto
