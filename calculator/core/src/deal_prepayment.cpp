#include "internal/schedule.hpp"

#include <cmath>
#include <span>

#include "cfcore/date.hpp"

namespace cfcore::internal {

// Для модели в событии передаётся доля. Остаток известен только в момент расчёта.
ErrorCode prepayment_events(const Deal& deal, const DealArena& arena, std::vector<Event>& events) {
    const auto& t = *deal.terms;
    Date last = deal.report_date;
    int count = 0;
    auto append = [&](Date date, double value) {
        if (date <= deal.report_date || date < deal.start_date || date >= deal.maturity_date ||
            date < last || !std::isfinite(value) || value < 0) return false;
        if (month_key(last) != month_key(date)) count = 0;
        if (++count > 2 || events.size() >= kMaxEvents) return false;
        if (t.model == PrepaymentModel::AnnualizedPercent || t.model == PrepaymentModel::Mr8Credit) {
            if (date == last) return false;
            value *= (date - last) / 360.0;
        }
        if (t.model != PrepaymentModel::None && value > 1) return false;
        if (value > 0) events.push_back({date, EventType::Prepayment, value});
        last = date;
        return true;
    };
    if (t.model == PrepaymentModel::None) {
        for (auto item : std::span(arena.principal_items).subspan(t.prepayments.offset, t.prepayments.length)) {
            if (item.amount <= 0 || !append(item.date, item.amount)) return ErrorCode::InvalidSchedule;
        }
        return ErrorCode::Ok;
    }
    if (t.prepayment_dates.length) {
        for (Date date : std::span(arena.interest_dates).subspan(t.prepayment_dates.offset, t.prepayment_dates.length))
            if (!append(date, *t.prepayment_rate)) return ErrorCode::InvalidSchedule;
        return ErrorCode::Ok;
    }

    if (t.model == PrepaymentModel::Mr8Credit) {
        // Indicative first-year horizons in elapsed days. Explicit dates above take precedence.
        constexpr int horizons[] = {1, 30, 90, 180, 270, 365};
        for (int days : horizons) {
            const Date date = deal.report_date + days;
            if (date >= deal.maturity_date) break;
            if (!append(date, *t.prepayment_rate)) return ErrorCode::InvalidSchedule;
        }
        return ErrorCode::Ok;
    }

    auto rates = std::span(arena.principal_items).subspan(t.monthly_rates.offset, t.monthly_rates.length);
    const auto n = events.size();
    for (size_t i = 0; i < n; ++i) {
        if (events[i].type != EventType::PrincipalPayment || events[i].date == deal.maturity_date ||
            (deal.amortization == AmortizationType::SIMPLE && events[i].amount == 0)) continue;
        const Date date = events[i].date;
        if (t.prepayment_rate) {
            if (!append(date, *t.prepayment_rate)) return ErrorCode::InvalidSchedule;
        } else {
            while (!rates.empty() && month_key(rates.front().date) == month_key(date)) {
                if (!append(date, rates.front().amount)) return ErrorCode::InvalidSchedule;
                rates = rates.subspan(1);
            }
        }
    }
    // Не теряем параметры месяца, в котором нет планового погашения.
    return rates.empty() ? ErrorCode::Ok : ErrorCode::InvalidSchedule;
}

}  // namespace cfcore::internal
