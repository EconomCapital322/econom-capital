#pragma once

#include <vector>

#include "cfcore/engine.hpp"
#include "cfcore/date.hpp"

namespace cfcore::internal {

inline constexpr int kMaxEvents = 3600;

inline int month_key(Date date) {
    const auto ymd = to_ymd(date);
    return 12 * ymd.year + ymd.month;
}

ErrorCode prepayment_events(const Deal&, const DealArena&, std::vector<Event>&);

// Что нужно расчётному циклу кроме списка событий.
struct ScheduleInfo {
    Date accrual_start = 0;       // откуда начисляются проценты первого периода
    Date last_interest_date = 0;  // последняя процентная дата не позже отчёта
    bool has_past_interest = false;  // такая дата есть в графике
    int principal_events = 0;
    std::optional<ResetItem> initial_reset;
    Date subsidy_start = 0;
    Date subsidy_fixing = 0;
    double rate_component = 0.0;  // ставка сделки на начало начисления
};

// Строит будущие события сделки, отсортированные по дате и типу.
ErrorCode build_events(const Deal& deal, const DealArena& arena, const Policy& policy,
                       std::vector<Event>& events, ScheduleInfo& info);

ErrorCode settle_v3(const Deal&, const DealArena&, const std::vector<Event>&, const ScheduleInfo&,
                    std::vector<CashFlow>&, DealSummary&, EventTrace*);

// Contractual planned schedule, independent of the accrual cutoff.
ErrorCode next_planned_reset(const Deal& deal, const DealArena& arena, std::optional<Date>& next);

}  // namespace cfcore::internal
