#ifndef QUANTMICROSTRUCTURE_IMPACT_ROUND_TRIP_HPP
#define QUANTMICROSTRUCTURE_IMPACT_ROUND_TRIP_HPP

#include <span>

namespace quantMicrostructure
{

    /// Cash spent by a sequence of trades in a transient impact model, in
    /// excess of the price at which it started (docs/companion.md, section
    /// 5.5). Trade n, of signed size q_n, is made at the initial price plus
    ///
    ///     P_n = sum over k <= n of G(n - k) * sign(q_k) * |q_k|^exponent
    ///
    /// and the cost is the sum of q_n P_n. `kernel` holds G(0), G(1), ...; the
    /// impact of a trade has vanished beyond its last entry.
    ///
    /// For a round trip (sizes that add up to zero) the cost is what the
    /// strategy loses. A model in which some round trip has a negative
    /// expected cost can be manipulated for a profit: that is the dynamic
    /// arbitrage of Gatheral (2010). This is the discrete form of his price
    /// process, S_t = S_0 + int f(x'_s) G(t - s) ds + noise, and of his cost,
    /// int x'_t dt int_0^t f(x'_s) G(t - s) ds, with f(v) = sign(v)|v|^exponent.
    /// His result: "If temporary market impact decays exponentially, price
    /// manipulation is possible unless f(v) is proportional to v".
    ///
    /// Read in the author's slides of the same title (5 January 2009) and in
    /// Schneider & Lillo (arXiv:1612.07742, equations (1) and (6), and
    /// corollary 3.6, which extends his lemma 4.1); the journal text itself was
    /// not read. For a power-law kernel t^-gamma, both give two necessary
    /// conditions: gamma + exponent >= 1 and gamma >= 2 - log 3 / log 2.
    ///
    /// With a linear impact the cost is the quadratic form of the matrix
    /// G(|i - j|), half of it plus half of G(0) times the sum of squares, so
    /// that no round trip is profitable when that matrix is positive
    /// semi-definite, which holds for a non-negative, non-increasing and
    /// convex kernel.
    double impactTradingCost(std::span<const double> trades, std::span<const double> kernel, double exponent);

} // namespace quantMicrostructure

#endif
