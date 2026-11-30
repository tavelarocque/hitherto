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

end Hitherto
