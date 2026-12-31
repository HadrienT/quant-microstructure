#ifndef QUANTMICROSTRUCTURE_MM_MARKET_MAKER_HPP
#define QUANTMICROSTRUCTURE_MM_MARKET_MAKER_HPP

#include "quantMicrostructure/core/types.hpp"
#include "quantMicrostructure/measures/tape.hpp"
#include "quantMicrostructure/mm/quoting.hpp"
#include "quantMicrostructure/replay/backtest.hpp"

#include <cstddef>
#include <functional>
#include <span>
#include <vector>

namespace quantMicrostructure
{

    struct MarketMakerConfig
    {
        /// Lots of each quote.
        Quantity order_size{1};
        /// No quote is posted that could take the inventory beyond this, in
        /// absolute value. The test is on the inventory alone: with latency, the
        /// orders sent before a fill is known can be filled too, and take the
        /// inventory beyond the limit, where it stays until the other side is
        /// filled (up to twice the limit on recorded days, ADR-017).
        Quantity inventory_limit{10};
    };

    /// The distances, in ticks, at which to quote given the inventory in lots
    /// and the time in nanoseconds. An infinite distance is no quote.
    using TickQuotePolicy = std::function<Quotes(Quantity inventory, Timestamp now)>;

    /// The stationary quotes of Guéant, Lehalle & Fernandez-Tapia
    /// (glftApproximateQuotes), for an inventory in lots. Their q counts orders
    /// of unit size, so the inventory is divided by `order_size`; gamma is then
    /// per tick and per order, and the quotes do not depend on what a lot is.
    /// Without `skew` they are those of an empty inventory, always.
    TickQuotePolicy glftPolicy(const QuotingParams &params, Quantity order_size, bool skew = true);

    /// A market maker for the book-level backtest: one bid and one ask of
    /// `order_size` lots, at the distances the policy gives around the mid
    /// price, moved to whole ticks away from the mid (bid down, ask up) and
    /// never through the other side of the book. Its orders are post-only: it
    /// only ever provides liquidity, and quotes again when one is refused. A
    /// quote is cancelled and replaced when its price changes.
    ///
    /// It quotes around the mid price of the book: the reference price of the
    /// models, which they take as given and as a martingale.
    class MarketMaker : public Strategy
    {
      public:
        MarketMaker(TickQuotePolicy policy, const MarketMakerConfig &config);

        void onMarket(const MarketView &view, Gateway &gateway) override;
        void onFill(const Fill &fill, const MarketView &view, Gateway &gateway) override;
        void onReject(OrderId order, const MarketView &view, Gateway &gateway) override;

        /// A quote as decided: it reaches the venue `latency` later.
        struct Working
        {
            /// 0 when there is no quote on that side.
            OrderId id{0};
            Price price{0};
            Quantity remaining{0};

            friend bool operator==(const Working &, const Working &) = default;
        };

        const Working &bid() const noexcept { return bid_; }
        const Working &ask() const noexcept { return ask_; }

      private:
        void requote(const MarketView &view, Gateway &gateway);
        void update(Working &working, Side side, bool wanted, Price price, Gateway &gateway);

        TickQuotePolicy policy_;
        MarketMakerConfig config_;
        Working bid_;
        Working ask_;
    };

    /// Where the P&L of a market maker comes from (section 9.3 of the
    /// companion), in ticks times lots. With s = +1 for a buy and -1 for a
    /// sell, p the fill price, m the mid just before the fill and M the final
    /// mark:
    ///
    ///     spread    = sum of s q (m - p)     earned at the moment of each fill
    ///     inventory = sum of s q (M - m)     what the price did afterwards
    ///
    /// and total = spread + inventory - fees. The inventory term holds both
    /// the luck of the price and the adverse selection; markouts tell them
    /// apart.
    struct MakerPnl
    {
        double spread{};
        double inventory{};
        double fees{};
        double total{};
        /// Fills that had a two-sided quote before them; the others count for
        /// nothing in `spread` and wholly in `inventory`, at their fill price.
        std::size_t fills{};
    };

    MakerPnl makerPnl(const BacktestResult &result, const Tape &tape);

    struct Markout
    {
        Timestamp horizon{};
        /// Mean over lots of s (m(t + horizon) - p), in ticks: what a lot
        /// bought or sold is worth `horizon` later. It is the realized
        /// half-spread of section 4.5, seen from the maker.
        double mean{};
        /// Lots averaged: those of fills with a mid `horizon` later, not
        /// beyond the end of the tape.
        Quantity lots{};
    };

    /// Markouts of a list of fills at several horizons. A markout that falls
    /// as the horizon grows is adverse selection: the price moves against the
    /// side that was filled.
    std::vector<Markout> markouts(std::span<const Fill> fills, const Tape &tape, std::span<const Timestamp> horizons);

} // namespace quantMicrostructure

#endif
