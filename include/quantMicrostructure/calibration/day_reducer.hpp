#ifndef QUANTMICROSTRUCTURE_CALIBRATION_DAY_REDUCER_HPP
#define QUANTMICROSTRUCTURE_CALIBRATION_DAY_REDUCER_HPP

#include "quantMicrostructure/book/order_book.hpp"
#include "quantMicrostructure/core/event.hpp"
#include "quantMicrostructure/core/types.hpp"
#include "quantMicrostructure/feed/sequence_tracker.hpp"
#include "quantMicrostructure/measures/tape.hpp"

#include <cstddef>
#include <cstdint>
#include <vector>

namespace quantMicrostructure
{

    /// One aggressive order: Trade events with the same timestamp and the same
    /// aggressor side, as in measures/tape.hpp. Distances are signed so that
    /// positive is the direction the aggressor pays.
    struct AggressiveOrder
    {
        Timestamp ts{};
        /// +1 for a buyer, -1 for a seller.
        std::int8_t sign{};
        Quantity qty{};
        /// Twice the mid just before the first fill, in ticks: an integer.
        /// `NoMid` when the book was unknown, one-sided or crossed.
        std::int64_t twice_mid{};
        /// Price of the first fill, and of the one farthest from it in the
        /// direction of the aggressor: how deep the order reached.
        Price first{};
        Price farthest{};

        friend bool operator==(const AggressiveOrder &, const AggressiveOrder &) = default;
    };

    inline constexpr std::int64_t NoMid = -1;

    /// What one second of the venue's clock held. Durations are in nanoseconds,
    /// and the averages they serve are left to the reader: sums add up across
    /// seconds, averages do not.
    struct SecondSummary
    {
        /// Time during which the book was known, two-sided and not crossed; the
        /// two sums below run over it.
        std::int64_t quoted{};
        std::int64_t at_one_tick{};
        /// Spread in ticks x ns, and mean of the two best quantities x ns.
        double spread_time{};
        double depth_time{};
        /// Order flow imbalance: the sum of the e_n of Cont, Kukanov & Stoikov
        /// (2014), section 2.1, over the changes of the best quotes, in lots.
        double order_flow_imbalance{};
        /// Lots bought by aggressors minus lots sold.
        double signed_volume{};
    };

    /// What the recording was like. A day whose counts are not zero measures
    /// less of the day than it says.
    struct RecordingQuality
    {
        std::uint64_t events{};
        /// Holes in the numbering, and events missing in them.
        std::uint64_t gaps{};
        std::uint64_t missing{};
        /// Clear events after the first event: the book was rebuilt.
        std::uint64_t resets{};
        /// Events a strict book refuses (unknown order, too large a reduction).
        std::uint64_t refused{};
        /// Events dated before the one that precedes them.
        std::uint64_t backwards{};
        /// Time with a crossed book, and time from a gap to the fresh book.
        std::int64_t crossed{};
        std::int64_t unknown{};
    };

    /// Reads one day of an order-by-order stream, event after event, and keeps
    /// what the daily calibration needs: the mid price on a regular grid, sums
    /// per second, and the aggressive orders. Its memory does not depend on the
    /// number of events, apart from the aggressive orders (about 40 bytes each)
    /// and the resting orders of the book.
    ///
    /// From the last event before a gap to the Clear and the fresh book that follow it, the book is
    /// not trusted: nothing is sampled, no imbalance is counted, and orders have
    /// no mid. The Add events received at the same time as a Clear are that
    /// fresh book, not activity. Differences with buildTape(), which trusts
    /// every quote: those, and crossed books, which count as unquoted here.
    class DayReducer
    {
      public:
        /// The period [start, start + seconds). Events outside it move the book
        /// but are not measured. `grid` is the sampling step of the mid price;
        /// it must divide one second.
        DayReducer(Timestamp start, std::size_t seconds, Timestamp grid);

        void push(const Event &event);

        /// Closes the period: the last quote holds until `end` (bounded by the
        /// end of the period). Call once, after the last event.
        void finish(Timestamp end);

        /// Twice the mid at start + i * grid, i = 0..seconds * 1 s / grid: the
        /// last quote at or before that time, NoMid if it is not trusted.
        const std::vector<std::int64_t> &twiceMid() const noexcept { return mids_; }
        const std::vector<SecondSummary> &seconds() const noexcept { return seconds_; }
        const std::vector<AggressiveOrder> &orders() const noexcept { return orders_; }
        const RecordingQuality &quality() const noexcept { return quality_; }

      private:
        bool trusted() const noexcept { return known_ && top_.twoSided() && top_.ask > top_.bid; }
        std::int64_t twiceMidNow() const noexcept { return trusted() ? top_.bid + top_.ask : NoMid; }
        SecondSummary *secondOf(Timestamp ts);
        void holdUntil(Timestamp ts);
        void recordTrade(const Event &event);
        void updateTop(Timestamp ts);

        Timestamp start_;
        Timestamp end_;
        Timestamp grid_;

        OrderBook book_;
        Quote top_;
        SequenceTracker sequence_;
        bool known_{true};
        bool loading_{false};
        bool started_{false};
        Timestamp loading_recv_{};
        /// The state `top_` has been accounted for up to here.
        Timestamp at_;
        Timestamp last_ts_{};

        std::vector<std::int64_t> mids_;
        std::size_t next_mid_{0};
        std::vector<SecondSummary> seconds_;
        std::vector<AggressiveOrder> orders_;
        RecordingQuality quality_;
    };

} // namespace quantMicrostructure

#endif
