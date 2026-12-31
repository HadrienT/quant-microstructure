// The market maker fed event after event (mm/maker_session.hpp): the same
// fills and the same account as the replay of the whole stream, whatever the
// cuts, and what a hole of the recording does to it.
#include <gtest/gtest.h>

#include "quantMicrostructure/measures/tape.hpp"
#include "quantMicrostructure/mm/maker_session.hpp"
#include "quantMicrostructure/replay/backtest.hpp"
#include "quantMicrostructure/sim/zero_intelligence.hpp"

#include <cstddef>
#include <optional>
#include <span>
#include <stdexcept>
#include <vector>

namespace quantMicrostructure
{

    namespace
    {

        constexpr Timestamp Second = 1'000'000'000;
        constexpr QuotingParams Params{0.3, 0.5, 4.0, 0.2};

        std::vector<Event> recording(Timestamp duration = 900 * Second)
        {
            ZeroIntelligenceParams p;
            p.limit_rate = 2.0;
            p.market_rate = 1.5;
            p.cancel_rate = 0.2;
            p.window = 10;
            p.initial_price = 10'000;
            ZeroIntelligenceSimulator sim(p, 11);
            std::vector<Event> events;
            sim.runUntil(duration, events);
            return events;
        }

        /// The same recording with a feed lost for `length` after the event
        /// `at`: a number is missing, then a Clear and the whole book.
        std::vector<Event> withHole(const std::vector<Event> &events, std::size_t at, Timestamp length)
        {
            std::vector<Event> out(events.begin(), events.begin() + static_cast<std::ptrdiff_t>(at));
            OrderBook book;
            for (const Event &event : out)
            {
                book.apply(event);
            }
            const Timestamp back = out.back().ts + length;
            std::size_t next = at;
            for (; next < events.size() && events[next].ts <= back; ++next)
            {
                book.apply(events[next]);
            }
            SequenceNumber seq = out.back().seq + 1;
            const auto push = [&](Event event)
            {
                event.seq = ++seq;
                out.push_back(event);
            };
            Event clear;
            clear.type = EventType::Clear;
            clear.ts = back;
            clear.ts_recv = back;
            push(clear);
            for (const Side side : {Side::Buy, Side::Sell})
            {
                for (const OrderView &order : book.orders(side))
                {
                    Event add = clear;
                    add.type = EventType::Add;
                    add.order_id = order.id;
                    add.side = order.side;
                    add.price = order.price;
                    add.qty = order.qty;
                    push(add);
                }
            }
            for (; next < events.size(); ++next)
            {
                push(events[next]);
            }
            return out;
        }

        MakerSessionConfig config()
        {
            MakerSessionConfig c;
            c.maker = MarketMakerConfig{1, 5};
            c.backtest.latency = Second / 20;
            c.backtest.fees.maker = 0.0001;
            c.horizons = {Second, 10 * Second, 60 * Second};
            return c;
        }

        /// The session gives what the replay of the whole and its tape give.
        void expectSameAsWhole(const std::vector<Event> &events, const MakerSession &session, bool holes)
        {
            const MakerSessionConfig c = config();
            MarketMaker maker(glftPolicy(Params, 1), c.maker);
            const BacktestResult whole = runReplay(events, StreamKind::OrderByOrder, maker, c.backtest);
            ASSERT_GT(whole.fills.size(), 20u);
            EXPECT_EQ(session.result().fills, whole.fills);
            EXPECT_EQ(session.result().position, whole.position);
            EXPECT_EQ(session.result().orders_sent, whole.orders_sent);
            EXPECT_EQ(session.result().post_only_rejected, whole.post_only_rejected);
            EXPECT_DOUBLE_EQ(session.result().pnl, whole.pnl);
            EXPECT_DOUBLE_EQ(session.result().mark, whole.mark);

            const Tape tape = buildTape(events, StreamKind::OrderByOrder);
            const MakerPnl expected = makerPnl(whole, tape);
            const MakerPnl pnl = session.pnl();
            EXPECT_EQ(pnl.fills, expected.fills);
            EXPECT_NEAR(pnl.spread, expected.spread, 1e-6);
            EXPECT_NEAR(pnl.inventory, expected.inventory, 1e-6);
            EXPECT_NEAR(pnl.fees, expected.fees, 1e-9);
            EXPECT_NEAR(pnl.total, expected.total, 1e-6);
            if (holes)
            {
                return;
            }
            const std::vector<Markout> marks = markouts(whole.fills, tape, c.horizons);
            for (std::size_t h = 0; h < c.horizons.size(); ++h)
            {
                double sum = 0.0;
                Quantity lots = 0;
                for (const MakerFill &f : session.fills())
                {
                    if (f.mid_after[h])
                    {
                        const double sign = f.fill.side == Side::Buy ? 1.0 : -1.0;
                        sum += sign * static_cast<double>(f.fill.qty) * (*f.mid_after[h] - static_cast<double>(f.fill.price));
                        lots += f.fill.qty;
                    }
                }
                EXPECT_EQ(lots, marks[h].lots);
                EXPECT_NEAR(sum / static_cast<double>(lots), marks[h].mean, 1e-9);
            }
        }

    } // namespace

    TEST(MakerSession, GivesWhatTheWholeReplayGives)
    {
        const std::vector<Event> events = recording();
        MakerSession session(config());
        session.schedule(0, Params);
        for (const Event &event : events)
        {
            session.push(event);
            // Reading the state changes nothing to what follows.
            const MakerPnl now = session.pnl();
            ASSERT_NEAR(now.spread + now.inventory - now.fees, now.total, 1e-6);
        }
        session.finish();
        EXPECT_EQ(session.holes(), 0u);
        expectSameAsWhole(events, session, false);
    }

    TEST(MakerSession, AHoleIsCountedAndItsMarkoutsAreUnknown)
    {
        const std::vector<Event> plain = recording();
        const Timestamp length = 30 * Second;
        const std::vector<Event> events = withHole(plain, plain.size() / 2, length);
        const Timestamp from = plain[plain.size() / 2 - 1].ts;

        MakerSession session(config());
        session.schedule(0, Params);
        for (const Event &event : events)
        {
            session.push(event);
        }
        session.finish();
        EXPECT_EQ(session.holes(), 1u);
        EXPECT_EQ(session.unknown(), length);
        expectSameAsWhole(events, session, true);

        std::size_t lost = 0;
        for (const MakerFill &fill : session.fills())
        {
            EXPECT_FALSE(fill.fill.ts > from && fill.fill.ts < from + length);
            for (std::size_t h = 0; h < 3; ++h)
            {
                const Timestamp at = fill.fill.ts + config().horizons[h];
                const bool inside = at > from && at < from + length;
                EXPECT_EQ(fill.mid_after[h].has_value(), !inside && at <= events.back().ts);
                lost += inside ? 1 : 0;
            }
        }
        EXPECT_GT(lost, 0u);
    }

    // Parameters change at a time of the stream, and nothing is quoted without.
    TEST(MakerSession, ParametersChangeAtTheirTime)
    {
        const std::vector<Event> events = recording();
        const Timestamp start = 300 * Second;
        const Timestamp stop = 600 * Second;
        MakerSession session(config());
        session.schedule(start, Params);
        session.schedule(stop, std::nullopt);
        Quantity held = 0;
        for (const Event &event : events)
        {
            session.push(event);
            if (event.ts < start || event.ts >= stop)
            {
                EXPECT_EQ(session.bid().id, 0u);
                EXPECT_EQ(session.ask().id, 0u);
            }
            if (event.ts < stop + Second)
            {
                held = session.result().position;
            }
        }
        ASSERT_GT(session.fills().size(), 5u);
        EXPECT_GE(session.fills().front().fill.ts, start);
        // Cancels take the latency to arrive.
        EXPECT_LE(session.fills().back().fill.ts, stop + config().backtest.latency + Second);
        EXPECT_EQ(session.result().position, held);

        EXPECT_THROW(session.schedule(0, QuotingParams{-1.0, 0.5, 4.0, 0.2}), std::invalid_argument);
        MakerSession other(config());
        other.schedule(10, Params);
        EXPECT_THROW(other.schedule(5, Params), std::invalid_argument);
        MakerSessionConfig bad = config();
        bad.horizons = {0};
        EXPECT_THROW(MakerSession{bad}, std::invalid_argument);
    }

} // namespace quantMicrostructure
