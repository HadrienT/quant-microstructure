#include "quantMicrostructure/mm/maker_session.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>

namespace quantMicrostructure
{

    MakerSession::MakerSession(const MakerSessionConfig &config)
        : config_(config),
          maker_([this](Quantity inventory, Timestamp now)
                 {
                     constexpr double None = std::numeric_limits<double>::infinity();
                     return policy_ ? (*policy_)(inventory, now) : Quotes{None, None}; },
                 config.maker),
          replay_(StreamKind::OrderByOrder, maker_, config.backtest),
          next_(config.horizons.size(), 0)
    {
        if (std::any_of(config.horizons.begin(), config.horizons.end(), [](Timestamp h)
                        { return h <= 0; }))
        {
            throw std::invalid_argument("MakerSession: a markout horizon must be positive");
        }
    }

    void MakerSession::schedule(Timestamp at, const std::optional<QuotingParams> &params)
    {
        if (!changes_.empty() && at < changes_.back().at)
        {
            throw std::invalid_argument("MakerSession: parameters must be scheduled in time order");
        }
        Change change{at, std::nullopt};
        if (params)
        {
            change.policy = glftPolicy(*params, config_.maker.order_size, config_.skew);
            // Refuses invalid parameters now rather than in the middle of a day.
            (*change.policy)(0, at);
        }
        changes_.push_back(std::move(change));
    }

    void MakerSession::settle(Timestamp until, bool known)
    {
        // The book as it stands holds up to `until`, excluded.
        std::optional<Quote> quote;
        for (std::size_t h = 0; h < next_.size(); ++h)
        {
            for (; next_[h] < fills_.size(); ++next_[h])
            {
                MakerFill &fill = fills_[next_[h]];
                if (fill.fill.ts + config_.horizons[h] >= until)
                {
                    break;
                }
                if (!known)
                {
                    continue;
                }
                if (!quote)
                {
                    quote = replay_.quote();
                }
                if (quote->twoSided())
                {
                    fill.mid_after[h] = quote->mid();
                }
            }
        }
    }

    void MakerSession::push(const Event &event)
    {
        if (started_ && event.ts > now_)
        {
            const bool hole = event.seq != last_seq_ + 1;
            if (hole)
            {
                // The last book known held at its own instant; after it, nobody
                // knows.
                settle(now_ + 1, true);
                settle(event.ts, false);
                unknown_ += event.ts - now_;
            }
            else
            {
                settle(event.ts, true);
            }
            before_ = replay_.quote();
        }
        holes_ += started_ && event.seq != last_seq_ + 1 ? 1 : 0;

        while (!changes_.empty() && changes_.front().at <= event.ts)
        {
            policy_ = std::move(changes_.front().policy);
            changes_.pop_front();
        }

        replay_.push(event);
        started_ = true;
        now_ = event.ts;
        last_seq_ = event.seq;

        const std::vector<Fill> &all = replay_.result().fills;
        for (std::size_t i = fills_.size(); i < all.size(); ++i)
        {
            MakerFill fill{all[i], std::nullopt, std::vector<std::optional<double>>(config_.horizons.size())};
            if (before_.twoSided())
            {
                const double sign = fill.fill.side == Side::Buy ? 1.0 : -1.0;
                fill.mid_before = before_.mid();
                spread_ += sign * static_cast<double>(fill.fill.qty) * (before_.mid() - static_cast<double>(fill.fill.price));
                ++quoted_fills_;
            }
            fills_.push_back(std::move(fill));
        }
    }

    void MakerSession::finish()
    {
        settle(now_ + 1, true);
    }

    MakerPnl MakerSession::pnl() const
    {
        const BacktestResult &account = replay_.result();
        MakerPnl out;
        out.spread = spread_;
        out.fees = account.fees;
        out.total = account.pnl;
        // What is left of the account: the moves of the price after each fill.
        out.inventory = account.pnl + account.fees - spread_;
        out.fills = quoted_fills_;
        return out;
    }

} // namespace quantMicrostructure
