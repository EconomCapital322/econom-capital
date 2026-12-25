#include "cfcore/portfolio.hpp"
#include <stdexcept>
#ifdef CFCORE_PORTFOLIO
#include "cfcore/date.hpp"
#include <arrow/api.h>
#include <arrow/io/file.h>
#include <parquet/arrow/writer.h>
#include <decimal.hh>
#include <algorithm>
#include <array>
#include <charconv>
#include <fstream>
#include <set>
#include <tuple>
#include <unordered_map>

namespace cfcore {
namespace {
using decimal::Decimal;
using decimal::Context;

constexpr int scenarios = 7;
constexpr int tenors = 23;
constexpr int gaps = 6;
const char* sides[] = {"ASSET", "LIABILITY"};

// Decimal() is NaN. Every sum must start with an explicit zero.
struct Sum {
    Decimal v{0};
    void add(const Decimal& x, Context& ctx) {
        uint32_t status = 0;
        mpd_qadd(v.get(), v.getconst(), x.getconst(), ctx.getconst(), &status);
        ctx.raise(status);
    }
};
Decimal decimal_value(double value, bool money) {
    char text[350];
    auto end = money ? std::to_chars(text, text+349, value, std::chars_format::fixed, 10)
                     : std::to_chars(text, text+349, value, std::chars_format::general);
    if (end.ec != std::errc{}) throw std::runtime_error("invalid portfolio amount");
    *end.ptr = 0;
    Decimal d(text);
    if (!d.isfinite()) throw std::runtime_error("non-finite portfolio amount");
    return d;
}
struct Point {
    Date end;
    Decimal shift;
    std::array<Decimal, scenarios> df;
};
struct Grid {
    Date report;
    int count, group;
    std::array<std::string, scenarios> names;
    std::array<Point, tenors> points;
    std::array<Date, gaps-1> ends;
    explicit Grid(const std::filesystem::path& path) {
        std::ifstream in(path);
        in.exceptions(std::ios::badbit | std::ios::failbit);
        in >> report >> count >> group;
        if (group < 1 || group > 65536) throw std::runtime_error("invalid price group");
        if (count != 0 && count != scenarios) throw std::runtime_error("invalid scenario count");
        for (int i=0; i<count; ++i) {
            in >> names[i];
            if (names[i].find_first_not_of("abcdefghijklmnopqrstuvwxyz_") != std::string::npos)
                throw std::runtime_error("invalid scenario");
        }
        Date last = report;
        for (auto& p : points) {
            std::string x;
            in >> p.end >> x;
            p.shift = Decimal(x);
            if (!p.shift.isfinite() || p.end <= last) throw std::runtime_error("invalid tenor");
            last = p.end;
            for (int i=0; i<count; ++i) {
                in >> x;
                p.df[i] = Decimal(x);
                if (!p.df[i].isfinite() || p.df[i] <= 0) throw std::runtime_error("invalid DF");
            }
        }
        int j = 0;
        for (int i : {1,2,3,5,8}) ends[j++] = points[i].end;
    }
};
using Leaders = std::multiset<std::tuple<Decimal,std::string,Decimal>>;
void rank(Leaders& leaders, const std::string& id, const Decimal& x) {
    auto a = x.copy_abs();
    if (leaders.size() == 10 && a < std::get<0>(*leaders.begin())) return;
    leaders.emplace(a,id,x);
    if (leaders.size() > 10) leaders.erase(leaders.begin());
}
struct Month {
    Sum cash;
    std::array<Sum,scenarios> pv;
    std::map<int,Sum> components;
};
struct Stats {
    std::map<int,Month> months;
    std::map<std::pair<int,int>,std::array<Sum,2>> gaps_by_month;
    std::array<Leaders,gaps> leaders;
    std::array<std::array<Leaders,2>,scenarios> top;
    std::array<std::array<Sum,2>,scenarios> exposure;
    std::array<Sum,scenarios> portfolio;
    std::array<Sum,2> weight, weighted;
    int missing = 0;
    Sum principal, days, delta;
};
struct Classification { int month, bucket, gap; };
struct Chunk final : PortfolioChunk {
    const Grid& g;
    Context pricing{34}, analytics{50}, wide{60};
    Stats stats;
    std::unordered_map<Date, Classification> cache;
    struct Price { int64_t id; int side; int scenario; std::string pv; };
    std::vector<Price> prices;
    explicit Chunk(const Grid& grid) : g(grid) {}
    Classification classify(Date day) {
        auto [it, fresh] = cache.try_emplace(day);
        if (fresh) {
            const auto dt = to_ymd(day);
            int i = std::lower_bound(g.points.begin(),g.points.end(),day,
                [](const Point& p, Date d){return p.end < d;}) - g.points.begin();
            if (g.count && (day <= g.report || i == tenors))
                throw std::runtime_error("Payment outside discount grid");
            int j = std::lower_bound(g.ends.begin(),g.ends.end(),day) - g.ends.begin();
            it->second = {dt.year*100 + dt.month,i,j};
        }
        return it->second;
    }
    void add(const Deal& deal, const DealSummary& summary, std::span<const CashFlow> flows) override {
        if (deal.report_date != g.report || (g.count && flows.empty()))
            throw std::runtime_error("Inconsistent report date or missing payments");
        int side = deal.side == Side::Liability;
        std::string id = std::to_string(deal.instrument_id);
        std::array<Sum,scenarios> totals;
        std::array<Sum,gaps> net;
        const CashFlow* first = nullptr;
        for (auto& f : flows) {
            if (f.instrument_id != deal.instrument_id) throw std::runtime_error("Invalid payment ID");
            const auto [month,bucket,gap] = classify(f.date);
            auto value = decimal_value(f.amount,true);
            if (g.count && value < 0 && f.type != FlowType::Capitalization && f.type != FlowType::Subsidy)
                throw std::runtime_error("Invalid signed payment");
            if (f.type == FlowType::Interest && (!first || f.date < first->date)) first = &f;
            if ((f.type == FlowType::Principal || f.type == FlowType::Prepayment || f.type == FlowType::Close) && value > 0) {
                stats.principal.add(value,analytics);
                stats.days.add(value.mul(Decimal(f.date-g.report),analytics),analytics);
            }
            if (side) value = value.copy_negate();
            auto& m = stats.months[month];
            m.cash.add(value,wide);
            m.components[static_cast<int>(f.type)].add(value,wide);
            stats.gaps_by_month[{gap,month}][value < 0].add(value,analytics);
            net[gap].add(value,analytics);
            if (!g.count) continue;
            const auto& pt = g.points[bucket];
            stats.delta.add(value.mul(pt.shift,analytics),analytics);
            for (int i=0; i<g.count; ++i) {
                const auto pv = value.mul(pt.df[i],pricing);
                totals[i].add(pv,pricing);
                m.pv[i].add(pv,wide);
            }
        }
        for (int i=0; i<gaps; ++i)
            if (!net[i].v.iszero()) rank(stats.leaders[i],id,net[i].v);
        auto balance = decimal_value(summary.opening_principal,true);
        if (balance > 0) {
            if (!first) ++stats.missing;
            else {
                stats.weight[side].add(balance,analytics);
                stats.weighted[side].add(balance.mul(decimal_value(first->rate_used,false),analytics),analytics);
            }
        }
        for (int i=0; i<g.count; ++i) {
            const auto& pv = totals[i].v;
            stats.portfolio[i].add(pv,wide);
            rank(stats.top[i][side],id,pv);
            stats.exposure[i][side].add(pv.copy_abs(),analytics);
            prices.push_back({deal.instrument_id,side,i,pv.to_sci()});
        }
    }
};
void check(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}
template<class T> T unwrap(arrow::Result<T> result) {
    check(result.status());
    return std::move(result).ValueOrDie();
}

// One group per GROUP successful deals, matching the web index and its
// deal_summary groups even when a chunk has rejected contracts.
class PriceWriter {
    std::shared_ptr<arrow::io::FileOutputStream> file;
    std::unique_ptr<parquet::arrow::FileWriter> writer;
    arrow::Int64Builder ids;
    arrow::StringBuilder side, code, pv;
    const Grid& g;
    void flush() {
        if (!ids.length()) return;
        const auto size = ids.length();
        auto batch = arrow::RecordBatch::Make(writer->schema(), size,
            {unwrap(ids.Finish()),unwrap(side.Finish()),unwrap(code.Finish()),unwrap(pv.Finish())});
        check(writer->WriteRecordBatch(*batch));
    }
public:
    PriceWriter(const Grid& grid,const std::filesystem::path& dir) : g(grid) {
        if (!g.count) return;
        auto path = (dir/"discounted_deal_summary.parquet").u8string();
        file = unwrap(arrow::io::FileOutputStream::Open(std::string(path.begin(),path.end())));
        auto schema = arrow::schema({arrow::field("instrument_id",arrow::int64()),
                                     arrow::field("side",arrow::utf8()),
                                     arrow::field("curveCode",arrow::utf8()),
                                     arrow::field("present_value",arrow::utf8())});
        parquet::WriterProperties::Builder props;
        props.max_row_group_length(g.group*g.count);
        props.compression(parquet::Compression::ZSTD);
        writer = unwrap(parquet::arrow::FileWriter::Open(*schema,arrow::default_memory_pool(),file,props.build()));
    }
    void append(const Chunk::Price& p) {
        check(ids.Append(p.id));
        check(side.Append(sides[p.side]));
        check(code.Append(g.names[p.scenario]));
        check(pv.Append(p.pv));
        if (ids.length() == g.group*g.count) flush();
    }
    void close() {
        if (!writer) return;
        flush();
        check(writer->Close());
        check(file->Close());
    }
};

// Merge in input order, independent of worker scheduling. No payment rows
// survive here except the normal Arrow writer's bounded output batch.
class Sink final : public PortfolioSink {
    Grid grid;
    Stats s;
    Context wide{60}, analytics{50};
    std::ofstream out;
    PriceWriter prices;
public:
    Sink(const std::filesystem::path& path, const std::filesystem::path& dir)
        : grid(path), out(dir/"analytics.tsv"), prices(grid,dir) {
        out.exceptions(std::ios::badbit | std::ios::failbit);
    }
    std::unique_ptr<PortfolioChunk> chunk() const override { return std::make_unique<Chunk>(grid); }
    void merge(PortfolioChunk& part) override {
        auto& chunk = static_cast<Chunk&>(part);
        auto& a = chunk.stats;
        for (auto& p : chunk.prices) prices.append(p);
        for (auto& [month,m] : a.months) {
            auto& b = s.months[month];
            b.cash.add(m.cash.v,wide);
            for (auto& [k,x] : m.components) b.components[k].add(x.v,wide);
            for (int i=0; i<grid.count; ++i) b.pv[i].add(m.pv[i].v,wide);
        }
        for (auto& [key,values] : a.gaps_by_month)
            for (int j=0; j<2; ++j) s.gaps_by_month[key][j].add(values[j].v,analytics);
        for (int i=0; i<gaps; ++i)
            for (auto& [_,key,v] : a.leaders[i]) rank(s.leaders[i],key,v);
        for (int i=0; i<grid.count; ++i) {
            s.portfolio[i].add(a.portfolio[i].v,wide);
            for (int j=0; j<2; ++j) {
                s.exposure[i][j].add(a.exposure[i][j].v,analytics);
                for (auto& [_,key,v] : a.top[i][j]) rank(s.top[i][j],key,v);
            }
        }
        for (int j=0; j<2; ++j) {
            s.weight[j].add(a.weight[j].v,analytics);
            s.weighted[j].add(a.weighted[j].v,analytics);
        }
        s.missing += a.missing;
        s.delta.add(a.delta.v,analytics);
        s.days.add(a.days.v,analytics);
        s.principal.add(a.principal.v,analytics);
    }
    void finish() override {
        prices.close();
        for (auto& [month,m] : s.months) {
            out << "M\t" << month << '\t' << m.cash.v;
            for (int i=0; i<grid.count; ++i) out << '\t' << m.pv[i].v;
            out << '\n';
            for (auto& [k,x] : m.components)
                out << "C\t" << month << '\t' << flow_names[k] << '\t' << x.v << '\n';
        }
        for (auto& [key,x] : s.gaps_by_month)
            out << "G\t" << key.first << '\t' << key.second << '\t' << x[0].v << '\t' << x[1].v << '\n';
        for (int i=0; i<gaps; ++i)
            for (auto& [_,key,v] : s.leaders[i]) out << "L\t" << i << '\t' << key << '\t' << v << '\n';
        for (int i=0; i<grid.count; ++i) {
            out << "P\t" << grid.names[i] << '\t' << s.portfolio[i].v << '\n';
            for (int j=0; j<2; ++j) {
                if (s.top[i][j].empty()) continue;
                out << "E\t" << grid.names[i] << '\t' << sides[j] << '\t' << s.exposure[i][j].v << '\n';
                for (auto& [_,key,v] : s.top[i][j])
                    out << "T\t" << grid.names[i] << '\t' << sides[j] << '\t' << key << '\t' << v << '\n';
            }
        }
        for (int j=0; j<2; ++j) if (!s.weight[j].v.iszero())
            out << "R\t" << sides[j] << '\t' << s.weight[j].v << '\t' << s.weighted[j].v << '\n';
        out << "A\t" << s.delta.v << '\t' << s.days.v << '\t' << s.principal.v << '\t' << s.missing << '\n';
        out.close();
    }
};
} // namespace
std::unique_ptr<PortfolioSink> open_portfolio(const std::filesystem::path& path,const std::filesystem::path& dir) {
    return std::make_unique<Sink>(path,dir);
}
} // namespace cfcore
#else
std::unique_ptr<cfcore::PortfolioSink> cfcore::open_portfolio(const std::filesystem::path&,const std::filesystem::path&) {
    throw std::runtime_error("Portfolio analytics require libmpdec++");
}
#endif
