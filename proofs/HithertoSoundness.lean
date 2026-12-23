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

/-- On a bar grid the last row a centred window holds is a whole number of bars
    ahead, so the reach is the whole bars that fit in `hi`, as the checker says. -/
theorem reach_semRollingBar {V : Type} (grid : List Int) (g lo hi : Int) (hg : 0 < g)
    (hhi : 0 <= hi) (hgrid : ∀ u ∈ grid, g ∣ u) (agg : Rows V -> Option V) :
    ReachBounded (g * (hi / g)) (semRollingBar grid g lo hi agg) := by
  intro s1 s2 t h
  unfold semRollingBar
  by_cases ht : g ∣ t
  · have hk : 0 <= g * (hi / g) := Int.mul_nonneg (by omega) (Int.ediv_nonneg hhi (by omega))
    have hle : g * (hi / g) <= hi := Int.mul_ediv_self_le (by omega)
    have cut : forall s : Stream V,
        window (t - lo) (t + hi) (rowsOf grid s)
          = window (t - lo) (t + g * (hi / g)) (rowsOf grid s) := by
      intro s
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
    simp only [ht, ↓reduceIte, semRolling]
    rw [h t (by omega), cut s1, cut s2, window_eq, window_eq, upTo_rowsOf grid h]
  · simp [ht]

end Hitherto
