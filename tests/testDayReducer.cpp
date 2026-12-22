#include <gtest/gtest.h>

#include "quantMicrostructure/calibration/day_reducer.hpp"
#include "quantMicrostructure/measures/tape.hpp"
#include "quantMicrostructure/measures/volatility.hpp"
#include "quantMicrostructure/sim/zero_intelligence.hpp"

#include <algorithm>
#include <cmath>
#include <vector>

namespace quantMicrostructure
{

    namespace
    {

        constexpr Timestamp S = 1'000'000'000;

        Event event(Timestamp ts, SequenceNumber seq, OrderId id, EventType type, Side side, Price price, Quantity qty)
        {
            return Event{ts, ts, seq, id, price, qty, type, side};
        }

        DayReducer reduce(const std::vector<Event> &events, Timestamp start, std::size_t seconds, Timestamp grid)
        {
            DayReducer reducer(start, seconds, grid);
            for (const Event &e : events)
            {
                reducer.push(e);
            }
            reducer.finish(start + static_cast<Timestamp>(seconds) * S);
            return reducer;
        }

        std::vector<Event> zeroIntelligence(double seconds)
        {
            ZeroIntelligenceParams params;
            params.limit_rate = 2.0;
            params.market_rate = 3.0;
            params.cancel_rate = 0.3;
            params.window = 10;
            params.initial_price = 10'000;
            ZeroIntelligenceSimulator sim(params, 7);
            std::vector<Event> events;
            sim.runUntil(static_cast<Timestamp>(seconds) * S, events);
            return events;
        }

    } // namespace

    TEST(DayReducer, MeasuresAMarketWrittenByHand)
    {
        const std::vector<Event> events{
            event(0, 1, 1, EventType::Add, Side::Buy, 99, 5),
            event(0, 2, 2, EventType::Add, Side::Sell, 100, 3),
            event(0, 3, 3, EventType::Add, Side::Sell, 104, 4),
            // A buyer takes the first level and one lot of the second.
            event(S + S / 2, 4, 2, EventType::Trade, Side::Buy, 100, 3),
            event(S + S / 2, 5, 3, EventType::Trade, Side::Buy, 104, 1),
        };
        const DayReducer r = reduce(events, 0, 3, S / 2);

        EXPECT_EQ(r.twiceMid(), (std::vector<std::int64_t>{199, 199, 199, 203, 203, 203, 203}));
        ASSERT_EQ(r.orders().size(), 1u);
        EXPECT_EQ(r.orders()[0], (AggressiveOrder{S + S / 2, 1, 4, 199, 100, 104}));
        // The spread is 1 for 1.5 s, then 5.
        EXPECT_EQ(r.seconds()[0].at_one_tick, S);
        EXPECT_EQ(r.seconds()[1].at_one_tick, S / 2);
        EXPECT_DOUBLE_EQ(r.seconds()[1].spread_time, 3.0 * S);
        EXPECT_DOUBLE_EQ(r.seconds()[2].spread_time, 5.0 * S);
        // The ask goes from 3 at 100 to 4 at 104 (+3), then loses 1 (+4 - 3).
        EXPECT_DOUBLE_EQ(r.seconds()[1].order_flow_imbalance, 4.0);
        EXPECT_DOUBLE_EQ(r.seconds()[1].signed_volume, 4.0);
    }

    TEST(DayReducer, AgreesWithTheTapeOnASimulatedMarket)
    {
        const std::vector<Event> events = zeroIntelligence(600.0);
        const Tape tape = buildTape(events, StreamKind::OrderByOrder);
        const DayReducer r = reduce(events, 0, 600, S / 10);

        ASSERT_EQ(r.orders().size(), tape.trades.size());
        double volume = 0.0;
        for (std::size_t i = 0; i < tape.trades.size(); ++i)
        {
            const Trade &trade = tape.trades[i];
            EXPECT_EQ(r.orders()[i].ts, trade.ts);
            EXPECT_EQ(r.orders()[i].qty, trade.qty);
            const bool quoted = trade.quote != Trade::NoQuote && tape.quotes[trade.quote].twoSided();
            EXPECT_EQ(r.orders()[i].twice_mid, quoted ? tape.quotes[trade.quote].bid + tape.quotes[trade.quote].ask : NoMid);
            volume += trade.sign() * static_cast<double>(trade.qty);
        }

        double spread_time = 0.0;
        double signed_volume = 0.0;
        for (const Quote &q : tape.quotes)
        {
            const Timestamp to = &q == &tape.quotes.back() ? 600 * S : (&q)[1].ts;
            spread_time += q.twoSided() ? q.spread() * static_cast<double>(std::min(to, 600 * S) - q.ts) : 0.0;
        }
        double measured = 0.0;
        for (const SecondSummary &s : r.seconds())
        {
            measured += s.spread_time;
            signed_volume += s.signed_volume;
        }
        EXPECT_NEAR(measured / spread_time, 1.0, 1e-9);
        EXPECT_DOUBLE_EQ(signed_volume, volume);

        // The grid holds the last quote at or before each time.
        std::size_t q = 0;
        for (std::size_t i = 0; i < r.twiceMid().size(); ++i)
        {
            const Timestamp t = static_cast<Timestamp>(i) * S / 10;
            while (q + 1 < tape.quotes.size() && tape.quotes[q + 1].ts <= t)
            {
                ++q;
            }
            const Quote &quote = tape.quotes[q];
            const bool known = quote.ts <= t && quote.twoSided();
            ASSERT_EQ(r.twiceMid()[i], known ? quote.bid + quote.ask : NoMid) << i;
        }
        EXPECT_EQ(r.quality().events, events.size());
        EXPECT_EQ(r.quality().refused + r.quality().gaps + r.quality().resets, 0u);
    }

    TEST(DayReducer, TrustsNothingFromAHoleToTheFreshBook)
    {
        std::vector<Event> events{
            event(0, 1, 0, EventType::Clear, Side::Buy, 0, 0),
            event(0, 2, 1, EventType::Add, Side::Buy, 99, 5),
            event(0, 3, 2, EventType::Add, Side::Sell, 101, 5),
            event(S, 4, 3, EventType::Add, Side::Buy, 100, 1),
            // One event missing before this one, dated 2 s.
            event(2 * S, 6, 0, EventType::Clear, Side::Buy, 0, 0),
            event(2 * S, 7, 10, EventType::Add, Side::Buy, 89, 2),
            event(2 * S, 8, 11, EventType::Add, Side::Sell, 91, 2),
            event(4 * S, 9, 11, EventType::Cancel, Side::Sell, 91, 1),
            event(4 * S, 10, 77, EventType::Cancel, Side::Sell, 91, 1),
        };
        const DayReducer r = reduce(events, 0, 5, S);
        EXPECT_EQ(r.quality().gaps, 1u);
        EXPECT_EQ(r.quality().missing, 1u);
        EXPECT_EQ(r.quality().resets, 1u);
        EXPECT_EQ(r.quality().refused, 1u);
        // Loading the fresh book is not order flow: only the improved bid of
        // second 1 (+1) and the cancelled ask of second 4 (+1) are.
        double total = 0.0;
        for (const SecondSummary &s : r.seconds())
        {
            total += s.order_flow_imbalance;
        }
        EXPECT_DOUBLE_EQ(total, 2.0);
        // A fresh book is known to be complete when the next event arrives: at
        // 1 s for the one that opens the file, at 4 s for the second. The hole
        // starts at the last event before it, at 1 s.
        EXPECT_EQ(r.quality().unknown, 4 * S);
        EXPECT_EQ(r.twiceMid(), (std::vector<std::int64_t>{NoMid, NoMid, NoMid, NoMid, 180, 180}));
    }

} // namespace quantMicrostructure
