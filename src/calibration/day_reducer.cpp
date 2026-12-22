#include "quantMicrostructure/calibration/day_reducer.hpp"

#include <algorithm>
#include <stdexcept>

namespace quantMicrostructure
{

    namespace
    {

        constexpr Timestamp Second = 1'000'000'000;

        // e_n of Cont, Kukanov & Stoikov (2014), section 2.1: what one change of
        // the best quotes says about supply and demand, in lots.
        double imbalanceStep(const Quote &before, const Quote &after)
        {
            Quantity e = 0;
            if (after.bid >= before.bid)
            {
                e += after.bid_qty;
            }
            if (after.bid <= before.bid)
            {
                e -= before.bid_qty;
            }
            if (after.ask <= before.ask)
            {
                e -= after.ask_qty;
            }
            if (after.ask >= before.ask)
            {
                e += before.ask_qty;
            }
            return static_cast<double>(e);
        }

    } // namespace

    DayReducer::DayReducer(Timestamp start, std::size_t seconds, Timestamp grid)
        : start_(start), end_(start + static_cast<Timestamp>(seconds) * Second), grid_(grid), at_(start), seconds_(seconds)
    {
        if (seconds == 0 || grid <= 0 || Second % grid != 0)
        {
            throw std::invalid_argument("DayReducer: at least one second, and a grid that divides it");
        }
        mids_.assign(seconds * static_cast<std::size_t>(Second / grid) + 1, NoMid);
    }

    SecondSummary *DayReducer::secondOf(Timestamp ts)
    {
        if (ts < start_ || ts >= end_)
        {
            return nullptr;
        }
        return &seconds_[static_cast<std::size_t>((ts - start_) / Second)];
    }

    void DayReducer::holdUntil(Timestamp ts)
    {
        // Grid points strictly before `ts` still see the quote in force; the
        // one at `ts` belongs to the events of that time.
        const std::int64_t mid = twiceMidNow();
        while (next_mid_ < mids_.size() && start_ + static_cast<Timestamp>(next_mid_) * grid_ < ts)
        {
            mids_[next_mid_++] = mid;
        }

        const Timestamp until = std::min(ts, end_);
        const bool quoted = trusted();
        const bool crossed = known_ && top_.twoSided() && top_.ask <= top_.bid;
        while (at_ < until)
        {
            const Timestamp boundary = start_ + ((at_ - start_) / Second + 1) * Second;
            const Timestamp to = std::min(until, boundary);
            const Timestamp held = to - at_;
            if (quoted)
            {
                SecondSummary &second = *secondOf(at_);
                second.quoted += held;
                const double weight = static_cast<double>(held);
                second.spread_time += top_.spread() * weight;
                second.depth_time += 0.5 * static_cast<double>(top_.bid_qty + top_.ask_qty) * weight;
                if (top_.ask - top_.bid == 1)
                {
                    second.at_one_tick += held;
                }
            }
            quality_.crossed += crossed ? held : 0;
            quality_.unknown += known_ ? 0 : held;
            at_ = to;
        }
    }

    void DayReducer::recordTrade(const Event &event)
    {
        const std::int8_t sign = event.side == Side::Buy ? std::int8_t{1} : std::int8_t{-1};
        if (!orders_.empty() && orders_.back().ts == event.ts && orders_.back().sign == sign)
        {
            AggressiveOrder &order = orders_.back();
            order.qty += event.qty;
            order.farthest = sign > 0 ? std::max(order.farthest, event.price) : std::min(order.farthest, event.price);
        }
        else
        {
            orders_.push_back(AggressiveOrder{event.ts, sign, event.qty, twiceMidNow(), event.price, event.price});
        }
        secondOf(event.ts)->signed_volume += sign * static_cast<double>(event.qty);
    }

    void DayReducer::updateTop(Timestamp ts)
    {
        Quote top;
        top.ts = ts;
        if (const auto bid = book_.bestBid())
        {
            top.bid = *bid;
            top.bid_qty = book_.levelQuantity(Side::Buy, *bid);
        }
        if (const auto ask = book_.bestAsk())
        {
            top.ask = *ask;
            top.ask_qty = book_.levelQuantity(Side::Sell, *ask);
        }
        const bool changed = top.bid != top_.bid || top.ask != top_.ask || top.bid_qty != top_.bid_qty || top.ask_qty != top_.ask_qty;
        if (changed && known_ && top_.twoSided() && top.twoSided())
        {
            if (SecondSummary *second = secondOf(ts))
            {
                second->order_flow_imbalance += imbalanceStep(top_, top);
            }
        }
        top_ = top;
    }

    void DayReducer::push(const Event &event)
    {
        ++quality_.events;
        if (started_ && event.ts < last_ts_)
        {
            ++quality_.backwards;
        }
        last_ts_ = event.ts;

        if (sequence_.observe(event.seq) == SequenceStatus::Gap)
        {
            // Something was missed after the last event: from there on the
            // book is not known.
            known_ = false;
            loading_ = false;
        }
        if (loading_ && event.ts_recv != loading_recv_)
        {
            // The fresh book is complete: it is trusted from this event on.
            holdUntil(event.ts);
            loading_ = false;
            known_ = true;
        }
        holdUntil(event.ts);

        if (event.type == EventType::Clear)
        {
            quality_.resets += started_ ? 1 : 0;
            known_ = false;
            loading_ = true;
            loading_recv_ = event.ts_recv;
        }
        started_ = true;

        // Measured against the quote in force before it. A trade that comes
        // through an untrusted book is kept, without a mid.
        const bool inside = event.ts >= start_ && event.ts < end_;
        const bool is_trade = event.type == EventType::Trade;
        try
        {
            if (is_trade && inside)
            {
                const auto resting = book_.find(event.order_id);
                if (resting && event.qty > 0 && event.qty <= resting->qty)
                {
                    recordTrade(event);
                }
            }
            book_.apply(event);
        }
        catch (const std::invalid_argument &)
        {
            ++quality_.refused;
            return;
        }
        updateTop(event.ts);
    }

    void DayReducer::finish(Timestamp end)
    {
        if (loading_)
        {
            loading_ = false;
            known_ = true;
        }
        holdUntil(std::min(end, end_));
        // The grid point at the end itself sees the last quote.
        const Timestamp last = std::min(end, end_);
        const std::int64_t mid = twiceMidNow();
        while (next_mid_ < mids_.size() && start_ + static_cast<Timestamp>(next_mid_) * grid_ <= last)
        {
            mids_[next_mid_++] = mid;
        }
        quality_.gaps = sequence_.gaps();
        quality_.missing = sequence_.missing();
    }

} // namespace quantMicrostructure
