#include "bank.hpp"
#include "cfcore/task_pool.hpp"
#include <iostream>
#include <stdexcept>

namespace {
void require(bool condition) {
    if (!condition) throw std::runtime_error("bank validation mismatch");
}

void validate(size_t i) {
    using namespace bank;
    Input input;
    auto& x = input.cells;
    x[col("deal_id")] = "00012";
    x[col("report_dttm")] = "29.02.2024";
    x[col("deal_dttm")] = "2024-01-31";
    x[col("maturity_dttm")] = "2025-03-31";
    x[col("discriminator")] = "ann";
    x[col("currency_id")] = "rub";
    x[col("current_principal_amt")] = "-1 250,75";
    x[col("day_convention_cd")] = "ACT / ACT";
    x[col("rate_type_cd")] = "FLOAT";
    x[col("base_indicator")] = "CBKEY1M";
    x[col("interest_rate")] = "-0.012345678901234567890123456789012345%";
    x[col("repricing_dttm_schedule")] = "2024-06-01 2024-04-01";
    if (i%2) x[col("regular_payment_rule_period_cd")] = "0M";
    Output out;
    try {
        normalize(input,out,{},false);
        require(i%2==0);
        require(out.cells[col("side")]=="LIABILITY");
        require(out.cells[col("current_principal_amt")]=="1250.75");
        require(out.cells[col("interest_rate")]=="-0.00012345678901234567890123456789012345");
        require(out.cells[col("report_dttm")]=="2024-02-29");
        require(out.cells[col("repricing_dttm_schedule")]=="2024-04-01 2024-06-01");
    } catch (const Invalid& error) {
        require(i%2==1 && error.code=="INVALID_RULE");
    }
}
}

int main() {
    cfcore::TaskPool pool(4);
    pool.parallel_for(4096,validate);
    std::cout << "4096 checks passed\n";
}
