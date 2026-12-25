#pragma once

#include <string>
#include "cfcore/engine.hpp"

namespace cfcore::detail {
inline constexpr const char* kRequiredColumns[] = {
    "deal_id", "report_dttm", "discriminator", "currency_id", "side", "portfolio_key",
    "current_principal_amt", "deal_dttm", "maturity_dttm", "rate_type_cd", "interest_rate",
    "base_indicator_rate", "cap_limit_interest_rate", "floor_limit_interest_rate",
    "accrued_interest", "day_convention_cd",
    "interest_payment_rule_start_dttm", "interest_payment_rule_period_cd", "interest_payment_rule_day_num",
    "regular_payment_rule_start_dttm", "regular_payment_rule_period_cd", "regular_payment_rule_day_num",
    "repricing_rule_start_dttm", "repricing_rule_period_cd", "repricing_rule_day_num",
    "interest_payment", "principal_payment", "repricing_dttm_schedule",
    "repricing_dttm_rate_schedule_fixed",
};

enum class Field {
    deal_id,
    report_dttm,
    discriminator,
    currency_id,
    side,
    portfolio_key,
    current_principal_amt,
    deal_dttm,
    maturity_dttm,
    rate_type_cd,
    interest_rate,
    base_indicator_rate,
    cap_limit_interest_rate,
    floor_limit_interest_rate,
    accrued_interest,
    day_convention_cd,
    interest_payment_rule_start_dttm,
    interest_payment_rule_period_cd,
    interest_payment_rule_day_num,
    regular_payment_rule_start_dttm,
    regular_payment_rule_period_cd,
    regular_payment_rule_day_num,
    repricing_rule_start_dttm,
    repricing_rule_period_cd,
    repricing_rule_day_num,
    interest_payment,
    principal_payment,
    repricing_dttm_schedule,
    repricing_dttm_rate_schedule_fixed,
    indicator_lag_days,
    indicator_lag_cd,
    repricing_final_rate_schedule,
    v3_terms,
    base_indicator,
    current_period_interest_rate,
    current_period_base_indicator_rate,
    coeff_index,
    capitalization_flg,
    lag_months,
    plain_act_act,
    prepayment_schedule,
    sub_rate_type_cd,
    sub_interest_rate,
    sub_float_indicator,
    sub_coeff_index,
    sub_payment_rule_start_dttm,
    sub_payment_rule_period_cd,
    sub_payment_rule_day_num,
    sub_repricing_rule_start_dttm,
    sub_repricing_rule_period_cd,
    sub_repricing_rule_day_num,
    sub_cap_limit_interest_rate,
    sub_floor_limit_interest_rate,
    sub_lag_months,
    sub_lag_days,
    prepayment_model,
    prepayment_rate,
    prepayment_rates,
    prepayment_dates,
    sub_accrued_interest,
    sub_base_indicator_rate,
    sub_current_period_interest_rate,
    sub_current_period_base_indicator_rate,
    sub_day_convention_cd,
    count
};

inline constexpr const char* kOptionalColumns[] = {
    "indicator_lag_days", "indicator_lag_cd", "repricing_final_rate_schedule",
    "v3_terms",
    "base_indicator",
    "current_period_interest_rate",
    "current_period_base_indicator_rate",
    "coeff_index",
    "capitalization_flg",
    "lag_months",
    "plain_act_act",
    "prepayment_schedule",
    "sub_rate_type_cd",
    "sub_interest_rate",
    "sub_float_indicator",
    "sub_coeff_index",
    "sub_payment_rule_start_dttm",
    "sub_payment_rule_period_cd",
    "sub_payment_rule_day_num",
    "sub_repricing_rule_start_dttm",
    "sub_repricing_rule_period_cd",
    "sub_repricing_rule_day_num",
    "sub_cap_limit_interest_rate",
    "sub_floor_limit_interest_rate",
    "sub_lag_months",
    "sub_lag_days",
    "prepayment_model",
    "prepayment_rate",
    "prepayment_rates",
    "prepayment_dates",
    "sub_accrued_interest",
    "sub_base_indicator_rate",
    "sub_current_period_interest_rate",
    "sub_current_period_base_indicator_rate",
    "sub_day_convention_cd",
};

struct RowError {};
double require_double(const std::string&);
int64_t require_int(const std::string&);
int32_t require_int32(const std::string&);
std::optional<double> optional_double(const std::string&);
Date require_date(const std::string&);
PaymentRule parse_rule(const std::string&, const std::string&, const std::string&, Date);
Span parse_dates(const std::string&, std::vector<Date>&);
Span parse_principal(const std::string&, std::vector<PrincipalItem>&);
Span parse_resets(const std::string&, const std::string&, std::vector<ResetItem>&);
AmortizationType parse_amortization(const std::string&);
RateType parse_rate_type(const std::string&);
DayCount parse_day_count(const std::string&);
Side parse_side(const std::string&);

template<class Cell>
void read_terms(Deal& deal, DealArena& arena, Cell cell) {
    if (cell(Field::v3_terms).empty()) return;
    if (cell(Field::v3_terms) != "1") throw RowError{};
    auto terms = std::make_shared<ContractTerms>();
    const auto flag = [&](Field f) {
        const auto value = cell(f);
        if (!value.empty() && value != "0" && value != "1") throw RowError{};
        return value == "1";
    };
    const auto lag = [&](Field f) {
        return cell(f).empty() ? 0 : require_int32(cell(f));
    };
    terms->lag_months = lag(Field::lag_months);
    terms->current_margin = optional_double(cell(Field::current_period_interest_rate));
    terms->current_index = optional_double(cell(Field::current_period_base_indicator_rate));
    terms->multiplier = optional_double(cell(Field::coeff_index)).value_or(1.0);
    terms->capitalize = flag(Field::capitalization_flg);
    terms->plain_act_act = flag(Field::plain_act_act);
    terms->key_monthly = cell(Field::base_indicator) == "CBKEY1M";
    if (!terms->key_monthly && !cell(Field::base_indicator).empty()) throw RowError{};
    terms->prepayments = parse_principal(cell(Field::prepayment_schedule), arena.principal_items);
    const auto model = cell(Field::prepayment_model);
    if (model == "MONTHLY_PERCENT") terms->model = PrepaymentModel::MonthlyPercent;
    else if (model == "ANNUALIZED_PERCENT") terms->model = PrepaymentModel::AnnualizedPercent;
    else if (model == "MR8_CRED") terms->model = PrepaymentModel::Mr8Credit;
    else if (!model.empty()) throw RowError{};
    terms->prepayment_rate = optional_double(cell(Field::prepayment_rate));
    terms->monthly_rates = parse_principal(cell(Field::prepayment_rates), arena.principal_items);
    terms->prepayment_dates = parse_dates(cell(Field::prepayment_dates), arena.interest_dates);
    if (!cell(Field::sub_rate_type_cd).empty()) {
        auto& sub = terms->subsidy.emplace();
        sub.type = parse_rate_type(cell(Field::sub_rate_type_cd));
        if (sub.type == RateType::Float && cell(Field::sub_float_indicator) != "CBKEY1M") throw RowError{};
        sub.current_margin = optional_double(cell(Field::sub_current_period_interest_rate));
        sub.current_index = optional_double(cell(Field::sub_current_period_base_indicator_rate));
        sub.indicator = optional_double(cell(Field::sub_base_indicator_rate));
        sub.accrued = optional_double(cell(Field::sub_accrued_interest));
        const auto basis = cell(Field::sub_day_convention_cd);
        sub.plain_act_act = basis.empty() ? terms->plain_act_act : basis == "ACT_ACT";
        sub.basis = basis.empty() ? deal.day_count :
            sub.plain_act_act ? DayCount::ActActIsda : parse_day_count(basis);
        sub.rate = require_double(cell(Field::sub_interest_rate));
        sub.multiplier = optional_double(cell(Field::sub_coeff_index)).value_or(1.0);
        sub.cap = optional_double(cell(Field::sub_cap_limit_interest_rate));
        sub.floor = optional_double(cell(Field::sub_floor_limit_interest_rate));
        sub.payment = parse_rule(cell(Field::sub_payment_rule_start_dttm),
                                 cell(Field::sub_payment_rule_period_cd),
                                 cell(Field::sub_payment_rule_day_num), deal.start_date);
        sub.reset = parse_rule(cell(Field::sub_repricing_rule_start_dttm),
                               cell(Field::sub_repricing_rule_period_cd),
                               cell(Field::sub_repricing_rule_day_num), deal.start_date);
        sub.lag = {lag(Field::sub_lag_months), lag(Field::sub_lag_days)};
    }
    deal.terms = terms;
}
}  // namespace cfcore::detail
