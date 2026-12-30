#include "bank.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <decimal.hh>

namespace bank {
using decimal::Decimal;
using std::string;
using std::to_string;

namespace {
size_t space(View s) {
    if (s.empty()) return 0;
    if (s[0] == ' ' || (s[0] >= '\t' && s[0] <= '\r') || (s[0] >= 28 && s[0] <= 31)) return 1;
    if (s.starts_with("\xc2\xa0") || s.starts_with("\xc2\x85")) return 2;
    if (s.size() >= 3 && s.starts_with("\xe2\x80") &&
        ((uint8_t(s[2]) >= 128 && uint8_t(s[2]) <= 138) || s[2] == '\xa8' ||
         s[2] == '\xa9' || s[2] == '\xaf')) return 3;
    return s.starts_with("\xe3\x80\x80") || s.starts_with("\xe2\x81\x9f") ||
           s.starts_with("\xe1\x9a\x80") ? 3 : 0;
}
}

View trim(View s) {
    while (auto n = space(s)) s.remove_prefix(n);
    while (!s.empty()) {
        size_t i = s.size()-1;
        while (i && (uint8_t(s[i]) & 192) == 128) --i;
        if (!space(s.substr(i))) break;
        s = s.substr(0, i);
    }
    return s;
}

int64_t integer(View s, View code, int64_t lo, int64_t hi) {
    if (s.starts_with('+')) {
        s.remove_prefix(1);
        if (s.starts_with('-')) throw Invalid{code};
    }
    if (s.empty() || s.size() > 19 + size_t(s.starts_with('-'))) throw Invalid{code};
    int64_t n;
    auto [end, ec] = std::from_chars(s.data(), s.data()+s.size(), n);
    if (ec != std::errc{} || end != s.data()+s.size() || n < lo || n > hi) throw Invalid{code};
    return n;
}

namespace {
string upper(View v) {
    string s(v);
    for (auto& c : s) if (c >= 'a' && c <= 'z') c -= 32;
    return s;
}

string basis(View v) {
    string s;
    bool separator = false;
    while (!v.empty()) {
        auto n = space(v);
        if (n || v.front() == '/' || v.front() == '_') {
            if (!separator) s += '_';
            separator = true;
        } else {
            s += v.front();
            separator = false;
        }
        v.remove_prefix(n ? n : 1);
    }
    s = upper(s);
    if (!s.empty() && s != "ACT_365" && s != "ACT_ACT" && s != "ACT_ACT_ISDA")
        throw Invalid{"INVALID_ENUM"};
    return s;
}

string date(View s) {
    if (s.empty()) return {};
    constexpr Invalid bad{"INVALID_DATE"};
    auto digits = [&](View part, bool year) {
        if (part.empty() || (year ? part.size()!=4 : part.size()>2)) throw bad;
        int n = 0;
        for (char c : part) {
            if (c < '0' || c > '9') throw bad;
            n = n*10 + c-'0';
        }
        return n;
    };
    auto i = s.find_first_of("/.-");
    if (i == View::npos) throw bad;
    auto j = s.find(s[i], i+1);
    if (j == View::npos) throw bad;
    bool iso = i == 4;
    int a = digits(s.substr(0,i), iso), m = digits(s.substr(i+1,j-i-1), false);
    int b = digits(s.substr(j+1), !iso);
    int y = iso ? a : b, d = iso ? b : a;
    if (s[i] == (iso ? '.' : '-')) throw bad;
    if (!iso && s[i] == '/' && d <= 12) {
        if (m > 12) std::swap(d,m);
        else if (d != m) throw bad;
    }
    using namespace std::chrono;
    if (y < 1900 || y > 2200 || (y == 2200 && (m != 1 || d != 1)) ||
        !(year(y)/month(m)/day(d)).ok()) throw bad;
    if (iso && s.size() == 10 && s[i] == '-') return string(s);
    return to_string(y)+"-"+(m<10?"0":"")+to_string(m)+"-"+(d<10?"0":"")+to_string(d);
}

// Decimal is exact. Check binary64 representability only at the existing INP-14 boundary.
Decimal number(View v, bool rates = true) {
    constexpr Invalid bad{"INVALID_NUMBER"};
    bool percent = rates && v.ends_with('%');
    if (percent) v = trim(v.substr(0,v.size()-1));
    string s;
    size_t group = 0;
    bool grouped = false, integral = true;
    while (!v.empty()) {
        if (v.starts_with("\xe2\x88\x92")) {
            v.remove_prefix(3);
            s += '-';
            continue;
        }
        if (size_t n = space(v)) {
            if (!integral || !group || group > 3 || (grouped && group != 3) ||
                !(v.starts_with(' ') || v.starts_with("\xc2\xa0") || v.starts_with("\xe2\x80\xaf"))) throw bad;
            grouped = true;
            group = 0;
            v.remove_prefix(n);
            continue;
        }
        char c = v.front();
        v.remove_prefix(1);
        if (c == '_') {
            if (grouped) throw bad;
            continue;
        }
        if (c == ',') c = '.';
        if (c >= '0' && c <= '9') {
            if (integral) ++group;
        } else if (c == '.' || c == 'e' || c == 'E') {
            if (grouped && integral && (group != 3 || (c == '.' && (v.empty() || v.front()<'0' || v.front()>'9')))) throw bad;
            integral = false;
        } else if (c != '-' && c != '+') throw bad;
        s += c;
    }
    if (grouped && integral && group != 3) throw bad;
    try {
        Decimal x(s);
        if (!x.isfinite()) throw bad;
        if (percent) {
            // Moving the exponent preserves all coefficient digits, including trailing zeros.
            auto e = s.find_first_of("eE");
            s.resize(e == string::npos ? s.size() : e);
            auto dot = s.find('.');
            auto places = dot == string::npos ? 0 : s.size()-dot-1;
            x = Decimal(s+"e"+to_string(x.exponent()+int64_t(places)-2));
        }
        if (x.exponent() < -1048576) throw bad; // bound expansion before fixed formatting
        if (!x.iszero()) {
            double check;
            auto str = x.to_sci();
            auto [end, ec] = std::from_chars(str.data(), str.data()+str.size(), check);
            if (ec != std::errc{} || end != str.data()+str.size() || !std::isfinite(check) || !check) throw bad;
        }
        return x;
    } catch (const decimal::DecimalException&) { throw bad; }
}

string optional_rate(View v) { return v.empty() ? "" : number(v).format("f"); }

string rule(View v, size_t kind) {
    if (v.empty()) return {};
    if (kind == 0) return date(v);
    if (kind == 2) return to_string(integer(v,"INVALID_RULE",-1,31));
    auto s = upper(v);
    if (s == "ENDDATE" || (s.starts_with("END") && trim(View(s).substr(3)) == "DATE")) return "ENDDATE";
    if (s.back() != 'M' && s.back() != 'D') throw Invalid{"INVALID_RULE"};
    auto n = trim(View(s).substr(0,s.size()-1));
    if (n.empty() || n[0] < '1' || n[0] > '9') throw Invalid{"INVALID_RULE"};
    return to_string(integer(n,"INVALID_RULE",1,INT32_MAX)) + s.back();
}

enum class Series { dates, amounts, rates, monthly };
string prepayment(View value) {
    auto x = number(value);
    if (x < 0 || x > 1) throw Invalid{"INVALID_PREPAYMENT_RATE"};
    return x.format("f");
}

string schedule(View s, Series type = Series::dates) {
    if (s.empty()) return {};
    std::vector<std::pair<string,string>> entries;
    try {
        while (!s.empty()) {
            size_t i = 0;
            while (i < s.size() && !space(s.substr(i))) ++i;
            auto token = s.substr(0,i);
            s.remove_prefix(i);
            while (auto n = space(s)) s.remove_prefix(n);
            if (type == Series::dates) entries.emplace_back(date(token),"");
            else if (type == Series::monthly) {
                if (token.size()<7 || token[4]!='-' || (token.size()>7 && token[7]!='='))
                    throw Invalid{"INVALID_PREPAYMENT_MONTH"};
                auto day = date(string(token.substr(0,7))+"-01");
                entries.emplace_back(day, prepayment(token.size()>7 ? token.substr(8) : View{}));
            } else {
                auto p = token.find(',');
                if (!p || p == View::npos) throw Invalid{"INVALID_SCHEDULE"};
                auto x = number(token.substr(p+1), type == Series::rates);
                if (type == Series::amounts && x < 0) throw Invalid{"INVALID_SCHEDULE"};
                entries.emplace_back(date(token.substr(0,p)),x.format("f"));
            }
        }
    } catch (Invalid&) {
        if (type == Series::monthly) throw;
        throw Invalid{"INVALID_SCHEDULE"};
    }
    std::stable_sort(entries.begin(),entries.end(),[](auto& a, auto& b){return a.first < b.first;});
    string out;
    for (auto& [day,value] : entries) {
        if (!out.empty()) out += ' ';
        out += day;
        if (!value.empty()) out += ","+value;
    }
    return out;
}

void lag(View v, string& months, string& days) {
    if (v.empty()) return;
    if (v.size()<3 || v.size()>7 || v[0]!='-' || View("mMdD").find(v.back())==View::npos)
        throw Invalid{"UNSUPPORTED_INDICATOR_LAG"};
    auto digits = v.substr(1,v.size()-2);
    if (digits.find_first_not_of("0123456789")!=View::npos) throw Invalid{"UNSUPPORTED_INDICATOR_LAG"};
    if (v.back()=='m' || v.back()=='M') {
        integer(digits,"INVALID_INDICATOR_LAG",0,3600);
        months = digits;
    } else days = digits;
}

// Resolve field names at compile time, including in the validation hot path.
#define IN(key) in.cells[col(key)]
#define OUT(key) out.cells[col(key)]
#define HAS(key) (!IN(key).empty())
#define SET(key) (!OUT(key).empty())

string accrued(View v, View name, Output& out) {
    if (v.empty()) return {};
    try {
        auto x = number(v,false);
        if (x >= 0) return x.format("f");
    } catch (Invalid&) {}
    out.warnings.emplace_back(name,"INVALID_ACCRUED_RECOMPUTED");
    return {};
}

bool independent(const Input& in) {
    return !HAS("product") && !HAS("evr_product") && !HAS("account_cd") &&
        upper(IN("base_indicator"))=="CBKEY1M" && HAS("interest_payment") &&
        upper(IN("sub_rate_type_cd"))=="FLOAT" && HAS("sub_repricing_rule_period_cd") &&
        !HAS("base_indicator_rate") && !HAS("current_period_interest_rate") &&
        !HAS("current_period_base_indicator_rate") && !HAS("coeff_index") &&
        !HAS("indicator_lag_cd") && !HAS("indicator_lag_days") && !HAS("repricing_rule_start_dttm") &&
        !HAS("repricing_rule_period_cd") && !HAS("repricing_rule_day_num") &&
        !HAS("repricing_dttm_schedule") && !HAS("repricing_dttm_rate_schedule") &&
        !HAS("repricing_dttm_rate_schedule_fixed") && !HAS("repricing_final_rate_schedule");
}

void prepayments(const Input& in, Output& out) {
    auto model = upper(IN("behavior_model_cd"));
    auto params = IN("behavior_model_params");
    auto dates = schedule(IN("prepayment_dates"));
    OUT("prepayment_schedule") = schedule(IN("prepayment_schedule"),Series::amounts);
    if (SET("prepayment_schedule")) {
        if (!model.empty() || !dates.empty() || !params.empty()) throw Invalid{"CONFLICTING_PREPAYMENT_INPUT"};
        return;
    }
    if (model.empty() && !params.empty() && upper(IN("account_cd"))=="B_A_MR8_CRED") {
        model = "MR8_CRED";
        out.warnings.emplace_back("account_cd","MR8_MODEL_FROM_ACCOUNT");
    }
    if (model.empty()) {
        if (!dates.empty()) throw Invalid{"MISSING_PREPAYMENT_MODEL"};
        if (!params.empty()) out.warnings.emplace_back("behavior_model_params","MISSING_PREPAYMENT_MODEL");
        return;
    }
    if (model!="MR8_CRED" && model!="MONTHLY_PERCENT" && model!="ANNUALIZED_PERCENT") {
        if (!params.empty() || !dates.empty()) throw Invalid{"UNSUPPORTED_PREPAYMENT_MODEL"};
        out.warnings.emplace_back("behavior_model_cd","GROUPING_ONLY");
        return;
    }
    OUT("prepayment_model") = model;
    if (params.empty()) throw Invalid{"MISSING_PREPAYMENT_RATE"};
    if (model=="MR8_CRED") {
        if (OUT("discriminator")!="ANN" || OUT("rate_type_cd")!="FIXED" || OUT("capitalization_flg")=="1" ||
            SET("repricing_rule_period_cd") || SET("repricing_dttm_schedule") ||
            SET("repricing_dttm_rate_schedule_fixed") || SET("repricing_final_rate_schedule"))
            throw Invalid{"UNSUPPORTED_MR8_TERMS"};
        if (dates.empty()) out.warnings.emplace_back("prepayment_dates","ASSUMED_MR8_FIRST_YEAR_GRID");
        if (SET("current_period_interest_rate") || SET("current_period_base_indicator_rate"))
            out.warnings.emplace_back("interest_rate","MR8_CONTRACT_RATE_USED");
    }
    if (model!="MONTHLY_PERCENT") {
        OUT("prepayment_rate") = prepayment(params);
        OUT("prepayment_dates") = dates;
    } else if (!dates.empty()) throw Invalid{"CONFLICTING_PREPAYMENT_INPUT"};
    else if (params.size()>=8 && params[4]=='-' && params[7]=='=' &&
             params.substr(0,4).find_first_not_of("0123456789")==View::npos &&
             params.substr(5,2).find_first_not_of("0123456789")==View::npos)
        OUT("prepayment_rates") = schedule(params,Series::monthly);
    else OUT("prepayment_rate") = prepayment(params);
}

void subsidy(const Input& in, Output& out) {
    auto kind = upper(IN("sub_rate_type_cd"));
    if (kind!="FIXED" && kind!="FLOAT") throw Invalid{"INVALID_ENUM"};
    OUT("sub_rate_type_cd") = kind;
    if (kind=="FLOAT") {
        auto a = upper(IN("sub_float_indicator")), b = upper(IN("sub_base_indicator"));
        if ((a.empty() && b.empty()) || (!a.empty() && a!="CBKEY1M") || (!b.empty() && b!="CBKEY1M"))
            throw Invalid{"UNSUPPORTED_BASE_INDICATOR"};
        OUT("sub_float_indicator") = "CBKEY1M";
    }
    OUT("sub_accrued_interest") = accrued(IN("sub_accrued_interest"),"sub_accrued_interest",out);
    OUT("sub_day_convention_cd") = basis(IN("sub_day_convention_cd"));
    for (auto k : {col("sub_current_period_interest_rate"),col("sub_current_period_base_indicator_rate"),
                   col("sub_base_indicator_rate"),col("sub_interest_rate"),col("sub_coeff_index"),
                   col("sub_cap_limit_interest_rate"),col("sub_floor_limit_interest_rate")}) {
        if (k==col("sub_interest_rate") && in.cells[k].empty()) throw Invalid{"INVALID_NUMBER"};
        out.cells[k] = optional_rate(in.cells[k]);
    }
    if (SET("sub_cap_limit_interest_rate") && SET("sub_floor_limit_interest_rate") &&
        Decimal(OUT("sub_floor_limit_interest_rate")) > Decimal(OUT("sub_cap_limit_interest_rate"))) {
        OUT("sub_cap_limit_interest_rate").clear();
        OUT("sub_floor_limit_interest_rate").clear();
        out.warnings.emplace_back("sub_floor_limit_interest_rate","CONFLICTING_SUB_LIMITS_CLEARED");
    }
    if (kind=="FLOAT" && SET("sub_current_period_interest_rate") && !SET("sub_current_period_base_indicator_rate"))
        out.warnings.emplace_back("sub_current_period_base_indicator_rate","INDEX_FROM_CONTRACT_OR_HISTORY");
    for (size_t j=0; j<6; ++j) {
        auto k = col("sub_payment_rule_start_dttm")+j;
        auto raw = in.cells[k];
        auto alias = j<3 ? in.cells[col("sub_interest_payment_rule_start_dttm")+j] : View{};
        out.cells[k] = rule(raw.empty()?alias:raw, j%3);
        if (!raw.empty() && !alias.empty() && out.cells[k]!=rule(alias,j))
            throw Invalid{"CONFLICTING_SUB_RULE"};
    }
    if (!SET("sub_payment_rule_period_cd")) throw Invalid{"INVALID_RULE"};
    lag(IN("sub_indicator_lag_cd"),OUT("sub_lag_months"),OUT("sub_lag_days"));
}
} // namespace

void normalize(const Input& in, Output& out, const std::unordered_set<int64_t>& duplicates, bool profile) {
    if (HAS("currency_id") && upper(IN("currency_id"))!="RUB") throw Invalid{"UNSUPPORTED_CURRENCY"};
    for (auto i : {col("deal_id"),col("report_dttm"),col("discriminator"),col("currency_id"),
                   col("current_principal_amt"),col("deal_dttm"),col("maturity_dttm"),
                   col("rate_type_cd"),col("interest_rate"),col("day_convention_cd")})
        if (in.cells[i].empty()) throw Invalid{"MISSING_REQUIRED"};
    auto id = integer(IN("deal_id"),"INVALID_ID");
    if (duplicates.contains(id)) throw Invalid{"INVALID_ID"};
    OUT("deal_id") = to_string(id);
    OUT("currency_id") = "RUB";
    auto& kind = OUT("discriminator");
    kind = upper(IN("discriminator"));
    auto& rate = OUT("rate_type_cd");
    rate = upper(IN("rate_type_cd"));
    if (profile && rate=="FLOAT" && independent(in)) {
        rate = "FIXED";
        out.warnings.emplace_back("rate_type_cd","INDEPENDENT_SUBSIDY_PROFILE");
        out.warnings.emplace_back("rate_type_cd","PRODUCT_RATE_TYPE_OVERRIDE");
    }
    if ((kind!="ANN" && kind!="RGM" && kind!="SIMPLE") || (rate!="FIXED" && rate!="FLOAT"))
        throw Invalid{"INVALID_ENUM"};
    auto day = basis(IN("day_convention_cd"));
    OUT("plain_act_act") = day=="ACT_ACT" ? "1" : "0";
    OUT("day_convention_cd") = day=="ACT_ACT" ? "ACT_ACT_ISDA" : day;
    OUT("report_dttm") = date(IN("report_dttm"));
    OUT("deal_dttm") = date(IN("deal_dttm"));
    OUT("maturity_dttm") = date(IN("maturity_dttm"));
    if (OUT("maturity_dttm")<=OUT("report_dttm") || OUT("deal_dttm")>OUT("maturity_dttm"))
        throw Invalid{"INVALID_DATE"};
    if (OUT("deal_dttm")>OUT("report_dttm")) throw Invalid{"NOT_YET_OPEN"};
    constexpr size_t starts[] = {col("interest_payment_rule_start_dttm"),col("regular_payment_rule_start_dttm"),
                                 col("repricing_rule_start_dttm")};
    for (auto k : starts) out.cells[k] = date(in.cells[k]);
    auto principal = number(IN("current_principal_amt"),false);
    if (principal.iszero()) throw Invalid{"INVALID_NUMBER"};
    auto side = upper(IN("side"));
    if ((!side.empty() && side!="ASSET" && side!="LIABILITY") || (side=="ASSET" && principal.issigned()))
        throw Invalid{"INVALID_SIDE"};
    OUT("side") = side.empty() ? (principal.issigned()?"LIABILITY":"ASSET") : side;
    OUT("current_principal_amt") = principal.copy_abs().format("f");
    auto interest = number(IN("interest_rate"));
    OUT("interest_rate") = interest.format("f");
    OUT("base_indicator_rate") = optional_rate(IN("base_indicator_rate"));
    OUT("cap_limit_interest_rate") = optional_rate(IN("cap_limit_interest_rate"));
    OUT("floor_limit_interest_rate") = optional_rate(IN("floor_limit_interest_rate"));
    OUT("accrued_interest") = accrued(IN("accrued_interest"),"accrued_interest",out);
    if (interest.copy_abs()>1) out.warnings.emplace_back("interest_rate","RATE_ABOVE_100_PERCENT");
    if (rate=="FIXED" && interest<0) throw Invalid{"INVALID_NUMBER"};
    if (SET("cap_limit_interest_rate") && SET("floor_limit_interest_rate") &&
        Decimal(OUT("floor_limit_interest_rate"))>Decimal(OUT("cap_limit_interest_rate")))
        throw Invalid{"INVALID_NUMBER"};
    auto index = upper(IN("base_indicator"));
    if (rate=="FLOAT" && !HAS("base_indicator_rate") && !HAS("current_period_base_indicator_rate")) {
        if (index.empty()) throw Invalid{"MISSING_BASE_INDICATOR"};
        if (index!="CBKEY1M") throw Invalid{"UNSUPPORTED_BASE_INDICATOR"};
    }
    for (auto k : starts)
        for (size_t j=1; j<=2; ++j) out.cells[k+j] = rule(in.cells[k+j],j);
    auto& payments = OUT("interest_payment");
    payments = schedule(IN("interest_payment"));
    if (!payments.empty() && View(payments).substr(payments.size()-10)>OUT("maturity_dttm"))
        throw Invalid{"INVALID_SCHEDULE"};
    OUT("principal_payment") = schedule(IN("principal_payment"), Series::amounts);
    OUT("repricing_dttm_schedule") = schedule(IN("repricing_dttm_schedule"));
    OUT("repricing_dttm_rate_schedule_fixed") = schedule(IN("repricing_dttm_rate_schedule_fixed"),Series::rates);
    if (HAS("repricing_dttm_rate_schedule") ||
        (rate=="FLOAT" && SET("repricing_dttm_rate_schedule_fixed") && HAS("repricing_final_rate_schedule")))
        throw Invalid{"AMBIGUOUS_RATE_SCHEDULE"};
    OUT("repricing_final_rate_schedule") = schedule(IN("repricing_final_rate_schedule"),Series::rates);
    if (HAS("indicator_lag_days"))
        OUT("indicator_lag_days") = to_string(integer(IN("indicator_lag_days"),"INVALID_INDICATOR_LAG",0,INT32_MAX));
    OUT("v3_terms") = "1";
    if (rate=="FLOAT") {
        if (!index.empty() && index!="CBKEY1M") {
            if (!HAS("base_indicator_rate") || HAS("indicator_lag_cd") || SET("indicator_lag_days"))
                throw Invalid{"UNSUPPORTED_BASE_INDICATOR"};
            out.warnings.emplace_back("base_indicator","CONTRACT_INDEX_ONLY");
            index.clear();
        }
        OUT("base_indicator") = index;
    }
    for (auto k : {col("current_period_interest_rate"),col("current_period_base_indicator_rate"),col("coeff_index")})
        out.cells[k] = optional_rate(in.cells[k]);
    OUT("capitalization_flg") = HAS("capitalization_flg") ?
        to_string(integer(IN("capitalization_flg"),"INVALID_ENUM",0,1)) : "0";
    prepayments(in,out);
    if (rate=="FLOAT" && SET("current_period_interest_rate") && !SET("current_period_base_indicator_rate"))
        out.warnings.emplace_back("current_period_base_indicator_rate","INDEX_FROM_CONTRACT_OR_HISTORY");
    if (rate=="FLOAT" && !index.empty() && !SET("repricing_rule_period_cd") && !SET("repricing_dttm_schedule") &&
        !SET("repricing_final_rate_schedule") && !SET("repricing_dttm_rate_schedule_fixed")) {
        out.warnings.emplace_back("repricing_rule_period_cd","ASSUMED_MONTHLY_RESET");
        if (!SET("current_period_base_indicator_rate") && !HAS("base_indicator_rate") &&
            upper(IN("sub_rate_type_cd"))=="FLOAT" && HAS("sub_repricing_rule_period_cd"))
            out.warnings.emplace_back("rate_type_cd","AMBIGUOUS_RATE_TYPE");
    }
    if (HAS("indicator_lag_cd")) {
        if (SET("indicator_lag_days")) throw Invalid{"INVALID_INDICATOR_LAG"};
        lag(IN("indicator_lag_cd"),OUT("lag_months"),OUT("indicator_lag_days"));
    }
    if (in.subsidy) subsidy(in,out);
    if (HAS("portfolio_key"))
        OUT("portfolio_key") = to_string(integer(IN("portfolio_key"),"INVALID_PORTFOLIO_KEY",INT32_MIN,INT32_MAX));
}
} // namespace bank
