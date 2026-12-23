# 57. Proving the operators

The Lean proof in `proofs/HithertoSoundness.lean` shows that a program with a lag of zero or less cannot see the future, provided each operator looks only as far as its rule says. For `asof` and the windowed operators that condition is an assumption, written `CausalAsof` and `ReachBounded`. The runtimes are tested against it, not proved to meet it.

This page is about proving it for the algorithms the runtimes use.
