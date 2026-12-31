#ifndef QUANTMICROSTRUCTURE_MM_MAKER_SESSION_HPP
#define QUANTMICROSTRUCTURE_MM_MAKER_SESSION_HPP

#include "quantMicrostructure/core/event.hpp"
#include "quantMicrostructure/core/types.hpp"
#include "quantMicrostructure/mm/market_maker.hpp"
#include "quantMicrostructure/mm/quoting.hpp"
#include "quantMicrostructure/replay/backtest.hpp"

#include <cstddef>
#include <deque>
#include <optional>
#include <vector>

namespace quantMicrostructure
{

    struct MakerSessionConfig
    {
        MarketMakerConfig maker;
        BacktestConfig backtest;
        /// Without skew the quotes are those of an empty inventory.
        bool skew{true};
        /// Horizons of the markouts, in nanoseconds, positive.
        std::vector<Timestamp> horizons;
    };

    /// A fill of the market maker and what the market did around it.
    struct MakerFill
    {
        Fill fill;
        /// Mid just before the fill, in ticks: the last one strictly before its
        /// time. Empty if the book had no two sides.
        std::optional<double> mid_before;
        /// For each horizon, the mid that much later, in ticks. Empty until it
        /// is known, and for good if it falls in a hole of the recording or on
        /// a one-sided book.
        std::vector<std::optional<double>> mid_after;
    };

    /// The market maker with stationary quotes (glftPolicy) on an
    /// order-by-order stream fed event after event, with the account of
    /// makerPnl and the markouts of `markouts` kept as it goes: the same
    /// figures, without the tape of the whole day. Memory: the recorded book and
    /// the fills.
    ///
    /// One difference with `markouts`: a horizon that ends inside a hole of the
    /// recording (a number missing in the sequence) has no markout, where the
    /// tape would give the last mid before the hole.
    ///
    /// It does not quote before its first parameters.
    class MakerSession
    {
      public:
        explicit MakerSession(const MakerSessionConfig &config);
        // The strategy's policy refers to this object.
        MakerSession(const MakerSession &) = delete;
        MakerSession &operator=(const MakerSession &) = delete;

        /// From the first event at or after `at`, quotes with these parameters;
        /// without parameters, quotes nothing (the inventory is kept). Changes
        /// must be scheduled in time order.
        void schedule(Timestamp at, const std::optional<QuotingParams> &params);

        void push(const Event &event);

        /// The recording is over: settles the horizons that end at its very last
        /// event, which `push` cannot do as another event may share its time.
        void finish();

        const BacktestResult &result() const { return replay_.result(); }
        MakerPnl pnl() const;
        const std::vector<MakerFill> &fills() const noexcept { return fills_; }
        const std::vector<Timestamp> &horizons() const noexcept { return config_.horizons; }
        /// The quotes last decided; id 0 when there is none.
        const MarketMaker::Working &bid() const noexcept { return maker_.bid(); }
        const MarketMaker::Working &ask() const noexcept { return maker_.ask(); }
        /// Time of the last event, 0 before the first.
        Timestamp now() const noexcept { return now_; }
        /// Time covered by holes of the recording, in nanoseconds, and their
        /// number.
        Timestamp unknown() const noexcept { return unknown_; }
        std::size_t holes() const noexcept { return holes_; }

      private:
        struct Change
        {
            Timestamp at{};
            std::optional<TickQuotePolicy> policy;
        };

        void settle(Timestamp until, bool known);

        MakerSessionConfig config_;
        std::optional<TickQuotePolicy> policy_;
        std::deque<Change> changes_;
        MarketMaker maker_;
        ReplaySession replay_;

        bool started_{false};
        Timestamp now_{};
        SequenceNumber last_seq_{};
        /// The quote in force at the end of the last instant before `now_`.
        Quote before_;
        Timestamp unknown_{};
        std::size_t holes_{0};

        std::vector<MakerFill> fills_;
        /// Per horizon, the first fill whose markout is not settled. Fills are in
        /// time order, so each horizon is settled in order.
        std::vector<std::size_t> next_;
        double spread_{};
        std::size_t quoted_fills_{0};
    };

} // namespace quantMicrostructure

#endif
