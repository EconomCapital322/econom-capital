#pragma once

#include <array>
#include <cstdint>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <unordered_set>
#include <vector>

namespace bank {
// Order mirrors processor.OUTPUT_COLUMNS_V3. Extra input fields follow the contract.
inline constexpr std::string_view fields[] = {
    "deal_id", "report_dttm", "discriminator", "currency_id", "side", "portfolio_key",
    "current_principal_amt", "deal_dttm", "maturity_dttm", "rate_type_cd", "interest_rate",
    "base_indicator_rate", "cap_limit_interest_rate", "floor_limit_interest_rate",
    "accrued_interest", "day_convention_cd",
    "interest_payment_rule_start_dttm", "interest_payment_rule_period_cd", "interest_payment_rule_day_num",
    "regular_payment_rule_start_dttm", "regular_payment_rule_period_cd", "regular_payment_rule_day_num",
    "repricing_rule_start_dttm", "repricing_rule_period_cd", "repricing_rule_day_num",
    "interest_payment", "principal_payment", "repricing_dttm_schedule",
    "repricing_dttm_rate_schedule_fixed", "repricing_final_rate_schedule", "indicator_lag_days",
    "v3_terms", "base_indicator", "current_period_interest_rate", "current_period_base_indicator_rate",
    "coeff_index", "capitalization_flg", "lag_months", "plain_act_act", "prepayment_schedule",
    "sub_rate_type_cd", "sub_interest_rate", "sub_float_indicator", "sub_coeff_index",
    "sub_payment_rule_start_dttm", "sub_payment_rule_period_cd", "sub_payment_rule_day_num",
    "sub_repricing_rule_start_dttm", "sub_repricing_rule_period_cd", "sub_repricing_rule_day_num",
    "sub_cap_limit_interest_rate", "sub_floor_limit_interest_rate", "sub_lag_months", "sub_lag_days",
    "prepayment_model", "prepayment_rate", "prepayment_rates", "prepayment_dates",
    "sub_accrued_interest", "sub_base_indicator_rate", "sub_current_period_interest_rate",
    "sub_current_period_base_indicator_rate", "sub_day_convention_cd",
    "product", "account_cd", "evr_product", "behavior_model_cd", "behavior_model_params",
    "indicator_lag_cd", "repricing_dttm_rate_schedule", "sub_indicator_lag_cd", "sub_base_indicator",
    "sub_interest_payment_rule_start_dttm", "sub_interest_payment_rule_period_cd", "sub_interest_payment_rule_day_num"
};

consteval size_t col(std::string_view key) {
    for (size_t i = 0; i < std::size(fields); ++i)
        if (fields[i] == key) return i;
    throw "unknown column";
}
constexpr auto width = col("product");
using View = std::string_view;
struct Input {
    std::array<View, std::size(fields)> cells{};
    bool subsidy = false;
};
struct Output {
    std::array<std::string, width> cells;
    std::vector<std::pair<View, View>> warnings;
    View error;
};
struct Invalid { View code; };
View trim(View value);
int64_t integer(View value, View code, int64_t lo = INT64_MIN, int64_t hi = INT64_MAX);
void normalize(const Input&, Output&, const std::unordered_set<int64_t>& duplicates, bool profile);
int run(std::span<const std::string> args);
} // namespace bank
