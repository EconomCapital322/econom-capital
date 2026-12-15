#include "internal/schedule.hpp"

#include <algorithm>
#include <cmath>

#include "cfcore/date.hpp"

namespace cfcore::internal {
namespace {

// Кривая сценария — ступенчатые значения на даты фиксации. История всегда
// обрезается отчётной датой, даже когда в файле есть более поздние строки.
struct Coupon {
    Date from;
    double rate = 0;
    std::optional<double> spread;
    double due = 0;
    double fraction = 0;
    RateSource source = RateSource::None;
    ForecastWarning forecast = ForecastWarning::None;
    std::optional<Date> reset;

    explicit Coupon(Date start) : from(start) {}

    double advance(Date until, double balance, DayCount basis, bool plain, bool subsidy) {
        if (until <= from) return 0;
        // Выбор границ (from, until] используется для расширенных условий.
        const double part = plain
            ? (until - from) / (subsidy && is_leap_year(to_ymd(until).year) ? 366.0 : 365.0)
            : year_fraction(from + 1, until + 1, basis);
        const double change = interest_amount(balance, rate, part);
        due += change;
        fraction += part;
        from = until;
        return change;
    }
};

ErrorCode set_coupon(const Deal& d, const DealArena& arena, Coupon& c, Date reset,
                     std::optional<double> agreed, bool opening, const Subsidy* sub = nullptr) {
    const auto& terms = *d.terms;
    const auto type = sub ? sub->type : d.rate_type;
    const auto lag = sub ? sub->lag : FixingLag{terms.lag_months, d.indicator_lag_days.value_or(0)};
    const auto cap = sub ? sub->cap : d.cap;
    const auto floor = sub ? sub->floor : d.floor;
    if (!sub && type == RateType::Float && agreed && !d.final_rate_schedule.length) {
        c.spread = agreed;
        agreed.reset();
    }
    double rate = sub ? sub->rate : c.spread.value_or(d.rate);
    if (!sub && terms.model == PrepaymentModel::Mr8Credit) {
        c.rate = effective_rate(d.rate, floor, cap);
        c.source = RateSource::ContractRate;
        c.reset = reset;
        return ErrorCode::Ok;
    }
    const auto margin = sub ? sub->current_margin : terms.current_margin;
    const auto current = sub ? sub->current_index : terms.current_index;
    const auto indicator = sub ? sub->indicator : d.indicator_rate;
    c.reset = reset;
    c.source = RateSource::ContractRate;
    if (agreed) {
        rate = *agreed;
        c.source = RateSource::ContractSchedule;
    } else if (opening && (current || (margin && type == RateType::Fixed))) {
        rate = margin.value_or(rate) + current.value_or(0);
        c.source = RateSource::CurrentPeriod;
    } else if (type == RateType::Float) {
        // Если передана только маржа, индекс всё равно обязателен.
        if (opening && margin) rate = *margin;
        const Date fixing = add_months(reset, -lag.months) - lag.days;
        std::optional<double> index;
        const bool use_projection = !arena.projection.empty() && (sub || terms.key_monthly);
        if (fixing > d.report_date && arena.require_projection && !use_projection)
            return ErrorCode::MissingScenarioProjection;
        if (fixing > d.report_date && use_projection) {
            index = last_known_rate(arena.projection, fixing);
            if (!index && arena.require_projection) return ErrorCode::MissingScenarioProjection;
            c.source = RateSource::Projection;
            if (fixing > arena.projection.back().date) c.forecast = ForecastWarning::LastPoint;
        } else if (!arena.external_fixings && indicator && !lag.months && !lag.days) {
            index = indicator;
            c.source = RateSource::DealIndicator;
        } else {
            if (arena.fallback_fixings && (arena.indicator_fixings.empty() ||
                d.report_date > arena.indicator_fixings.back().date)) return ErrorCode::MissingRate;
            index = last_known_rate(arena.indicator_fixings, std::min(d.report_date, fixing));
            c.source = RateSource::FixingHistory;
        }
        if (!index) return ErrorCode::MissingRate;
        if (fixing > d.report_date && !use_projection) {
            c.source = RateSource::FlatIndex;
            c.forecast = ForecastWarning::FlatIndex;
        }
        // Коэффициент применяется при пересмотре. Текущий индикатор в строке
        // договора относится к уже установленному купону.
        const bool established = opening || (reset <= d.report_date && c.source == RateSource::DealIndicator);
        const double factor = sub ? sub->multiplier : established ? 1.0 : terms.multiplier;
        rate += factor * *index;
    }
    if (!std::isfinite(rate)) return ErrorCode::NonFiniteResult;
    c.rate = effective_rate(rate, floor, cap);
    return ErrorCode::Ok;
}

}  // namespace

ErrorCode settle_v3(const Deal& d, const DealArena& arena, const std::vector<Event>& events,
                    const ScheduleInfo& info, std::vector<CashFlow>& out,
                    DealSummary& summary, EventTrace* trace) {
    const auto& terms = *d.terms;
    const auto* sub = terms.subsidy ? &*terms.subsidy : nullptr;
    Coupon loan(info.accrual_start), benefit(info.subsidy_start);
    auto initial = info.initial_reset.value_or(ResetItem{info.accrual_start, std::nullopt});
    auto code = set_coupon(d, arena, loan, initial.date, initial.fixed_rate, true);
    if (code != ErrorCode::Ok) return code;
    if (sub) {
        code = set_coupon(d, arena, benefit, info.subsidy_fixing, {}, true, sub);
        if (code != ErrorCode::Ok) return code;
    }
    if (sub) benefit.due = sub->accrued.value_or(0);
    loan.due = d.accrued_interest.value_or(0);
    summary.instrument_id = d.instrument_id;
    summary.report_date = d.report_date;
    summary.opening_principal = d.outstanding_principal;
    summary.current_interest = d.accrued_interest;
    if (d.accrued_interest) summary.current_interest_source = InterestSource::Reported;
    double balance = d.outstanding_principal;
    int left = info.principal_events;
    const bool annuity = d.amortization == AmortizationType::ANN;
    double installment = 0;
    auto recalculate = [&] {
        if (left > 0) installment = annuity ? annuity_payment(balance, loan.rate, left) : balance / left;
    };
    recalculate();
    double interest_share = 0;
    const auto first = out.size();
    NeumaierSum principal, interest, subsidy;
    auto post = [&](Date t, FlowType type, double amount, const Coupon* coupon = nullptr) {
        if (!amount) return;
        out.push_back({d.instrument_id, t, type, amount, coupon ? coupon->rate : 0,
                       coupon ? coupon->fraction : 0});
        if (type == FlowType::Interest) interest.add(amount);
        else if (type == FlowType::Subsidy) subsidy.add(amount);
        else principal.add(amount);
    };
    bool first_coupon = true;
    for (const Event& e : events) {
        const bool extra = e.type == EventType::SubsidyPayment || e.type == EventType::SubsidyReset;
        const bool reset = e.type == EventType::RateReset || e.type == EventType::SubsidyReset;
        Coupon& active = extra ? benefit : loan;
        const auto prior = active;
        const auto before = balance;
        const auto old_pmt = installment;
        if (reset && e.date <= d.report_date && !e.amount &&
            (extra ? sub->current_index.has_value() : terms.current_index.has_value())) continue;
        if (!summary.current_interest && e.date > d.report_date && loan.from <= d.report_date) {
            auto snapshot = loan;
            snapshot.advance(d.report_date, balance, d.day_count, terms.plain_act_act, false);
            summary.current_interest = snapshot.due;
            summary.current_interest_source = InterestSource::Computed;
        }
        // Начисление каждой части ведётся до её события или изменения базы.
        // События другой части сами по себе не дробят процентный период.
        const bool changes_balance = e.type == EventType::PrincipalPayment ||
            e.type == EventType::Prepayment || (e.type == EventType::InterestPayment && terms.capitalize);
        if (!extra) loan.advance(e.date, balance, d.day_count, terms.plain_act_act, false);
        if (sub && (extra || changes_balance))
            benefit.advance(e.date, balance, sub->basis, sub->plain_act_act, true);
        const double accrued = active.due - prior.due;
        const double fraction = active.fraction - prior.fraction;
        double paid = 0, amortized = 0;
        std::optional<double> included;
        switch (e.type) {
            case EventType::SubsidyReset:
            case EventType::RateReset:
                code = set_coupon(d, arena, active, e.date, e.amount, false, extra ? sub : nullptr);
                if (code != ErrorCode::Ok) return code;
                if (!extra && annuity && loan.rate != prior.rate) recalculate();
                break;
            case EventType::SubsidyPayment:
                paid = benefit.due;
                post(e.date, FlowType::Subsidy, paid, &benefit);
                benefit.due = benefit.fraction = 0;
                break;
            case EventType::InterestPayment:
                if (loan.due < 0) return ErrorCode::Unsupported;
                if (first_coupon) included = d.accrued_interest;
                first_coupon = false;
                paid = loan.due;
                // MR8 plans principal on the remaining balance over the full coupon
                // period. Interest paid still includes accrual before each prepayment.
                interest_share = terms.model == PrepaymentModel::Mr8Credit
                    ? interest_amount(balance, loan.rate, loan.fraction) : paid;
                post(e.date, FlowType::Interest, paid, &loan);
                if (terms.capitalize) {
                    amortized = -paid;
                    post(e.date, FlowType::Capitalization, amortized);
                    balance += paid;
                    interest_share = 0;
                }
                loan.due = loan.fraction = 0;
                break;
            case EventType::Prepayment: {
                double amount = *e.amount;
                if (terms.model != PrepaymentModel::None) {
                    amount = std::min(balance, round_money(amount * balance));
                } else if (amount > balance) {
                    return ErrorCode::ScheduleSumMismatch;
                }
                amortized = apply_principal(balance, amount);
                post(e.date, FlowType::Prepayment, amortized);
                if (amortized > 0) recalculate();
                break;
            }
            case EventType::PrincipalPayment: {
                --left;
                const bool closing = e.date == d.maturity_date;
                double amount = balance;
                if (!closing) {
                    if (annuity) amount = installment - interest_share;
                    else if (d.amortization == AmortizationType::RGM) amount = installment;
                    else amount = e.amount.value_or(balance);
                }
                amortized = apply_principal(balance, amount);
                post(e.date, closing ? FlowType::Close : FlowType::Principal, amortized);
                if (terms.model == PrepaymentModel::Mr8Credit) recalculate();
                break;
            }
        }
        if (!std::isfinite(balance) || !std::isfinite(accrued) || !std::isfinite(installment) ||
            !std::isfinite(loan.due) || !std::isfinite(benefit.due)) return ErrorCode::NonFiniteResult;
        if (trace && (!trace->repricing_only || (reset && e.date > d.report_date))) {
            trace->rows.push_back({d.instrument_id, e.date, e.type, prior.from, e.date, fraction,
                                   before, balance, prior.rate, active.rate, reset ? active.source : RateSource::None,
                                   accrued, paid, amortized, prior.source, prior.reset, included,
                                   annuity ? std::optional<double>(old_pmt) : std::nullopt,
                                   annuity ? std::optional<double>(installment) : std::nullopt});
        }
    }
    summary.loan_forecast = loan.forecast;
    summary.subsidy_forecast = benefit.forecast;
    summary.flow_count = static_cast<int>(out.size() - first);
    summary.total_principal = principal.value();
    summary.total_interest = interest.value();
    summary.total_subsidy = subsidy.value();
    summary.closing_balance = balance;
    if (!std::isfinite(summary.total_principal) || !std::isfinite(summary.total_interest) ||
        !std::isfinite(summary.total_subsidy) || !std::isfinite(summary.current_interest.value_or(0)))
        return ErrorCode::NonFiniteResult;
    return balance == 0 ? ErrorCode::Ok : ErrorCode::ScheduleEndsEarly;
}

}  // namespace cfcore::internal
