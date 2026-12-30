#include "bank.hpp"
#include "cfcore/task_pool.hpp"
#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>
#include <charconv>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <numeric>

namespace bank {
namespace {
using namespace std::chrono;
using std::string;
using Batch = std::shared_ptr<arrow::RecordBatch>;

void check(const arrow::Status& s) {
    if (!s.ok()) throw std::runtime_error(s.ToString());
}
template<class T> T get(arrow::Result<T> r) {
    check(r.status());
    return std::move(r).ValueUnsafe();
}

struct Column {
    const arrow::StringArray* regular = nullptr;
    const arrow::LargeStringArray* large = nullptr;

    explicit Column(const std::shared_ptr<arrow::Array>& data) {
        if (!data) return;
        if (data->type_id()==arrow::Type::STRING) regular = static_cast<const arrow::StringArray*>(data.get());
        else if (data->type_id()==arrow::Type::LARGE_STRING) large = static_cast<const arrow::LargeStringArray*>(data.get());
        else throw std::runtime_error("Expected string columns in source.parquet");
    }
    View operator[](int64_t i) const {
        if (regular && regular->IsValid(i)) return trim(regular->GetView(i));
        if (large && large->IsValid(i)) return trim(large->GetView(i));
        return {};
    }
};

// A projected first pass is necessary: all occurrences of an ID are rejected,
// and even a rejected deal can reserve an explicit portfolio key.
struct Groups {
    std::unordered_set<int64_t> duplicates, reserved;
    std::map<std::pair<string,string>,int64_t> assigned;
    int64_t next = 0;

    explicit Groups(parquet::arrow::FileReader& file) {
        std::shared_ptr<arrow::Schema> schema;
        check(file.GetSchema(&schema));
        std::vector<int> groups(file.num_row_groups());
        std::iota(groups.begin(),groups.end(),0);
        std::vector<int> columns{schema->GetFieldIndex("deal_id")};
        if (int k = schema->GetFieldIndex("portfolio_key"); k>=0) columns.push_back(k);
        auto reader = get(file.GetRecordBatchReader(groups,columns));
        std::unordered_set<int64_t> seen;
        for (Batch b; check(reader->ReadNext(&b)), b;) {
            Column ids(b->column(0)), keys(b->GetColumnByName("portfolio_key"));
            for (int64_t i=0; i<b->num_rows(); ++i) {
                try {
                    auto id = integer(ids[i],"INVALID_ID");
                    if (!seen.insert(id).second) duplicates.insert(id);
                } catch (Invalid&) {} // validated again in INP-14 priority order
                if (auto key=keys[i]; !key.empty()) {
                    try { reserved.insert(integer(key,"INVALID_PORTFOLIO_KEY",INT32_MIN,INT32_MAX)); }
                    catch (Invalid&) {}
                }
            }
        }
    }

    void assign(const Input& input, Output& row) {
        auto& key = row.cells[col("portfolio_key")];
        if (!key.empty()) return;
        View product = input.cells[col("product")];
        if (product=="product") product = {};
        auto pair = std::make_pair(string(product),string(input.cells[col("behavior_model_cd")]));
        while (reserved.contains(next)) ++next;
        auto [it, added] = assigned.try_emplace(std::move(pair), next);
        if (added) ++next;
        key = std::to_string(it->second);
    }
};

std::shared_ptr<arrow::DataType> type(size_t i) {
    if (i==col("deal_id")) return arrow::int64();
    if (i==col("portfolio_key") || i==col("indicator_lag_days") ||
        (i<col("interest_payment") && fields[i].ends_with("_day_num"))) return arrow::int32();
    if (i==col("current_principal_amt") || (i>=col("interest_rate") && i<=col("accrued_interest")))
        return arrow::float64();
    if (i<col("interest_payment") && fields[i].ends_with("_dttm")) return arrow::date32();
    return arrow::utf8();
}

template<class T> T parse(View s) {
    T value;
    auto [end,ec] = std::from_chars(s.data(),s.data()+s.size(),value);
    if (ec!=std::errc{} || end!=s.data()+s.size()) throw std::runtime_error("INP-14 conversion failed");
    return value;
}

void append(arrow::ArrayBuilder& builder, View s) {
    switch (builder.type()->id()) {
    case arrow::Type::INT64:
        return check(static_cast<arrow::Int64Builder&>(builder).Append(parse<int64_t>(s)));
    case arrow::Type::INT32:
        return check(static_cast<arrow::Int32Builder&>(builder).Append(parse<int32_t>(s)));
    case arrow::Type::DOUBLE:
        return check(static_cast<arrow::DoubleBuilder&>(builder).Append(parse<double>(s)));
    case arrow::Type::DATE32: {
        auto d = year(parse<int>(s.substr(0,4)))/parse<unsigned>(s.substr(5,2))/parse<unsigned>(s.substr(8,2));
        return check(static_cast<arrow::Date32Builder&>(builder).Append(sys_days(d).time_since_epoch().count()));
    }
    default:
        return check(static_cast<arrow::StringBuilder&>(builder).Append(s));
    }
}

struct Sink {
    std::shared_ptr<arrow::Schema> schema;
    std::shared_ptr<arrow::io::FileOutputStream> file;
    std::unique_ptr<parquet::arrow::FileWriter> writer;

    Sink(const string& path, std::shared_ptr<arrow::Schema> layout, int batch)
        : schema(std::move(layout)), file(get(arrow::io::FileOutputStream::Open(path))) {
        parquet::WriterProperties::Builder props;
        props.compression(parquet::Compression::ZSTD)->compression_level(1)->max_row_group_length(batch);
        parquet::ArrowWriterProperties::Builder arrow_props;
        arrow_props.set_use_threads(false);
        writer = get(parquet::arrow::FileWriter::Open(*schema,arrow::default_memory_pool(),
                                                       file,props.build(),arrow_props.build()));
    }
    void close() {
        check(writer->Close());
        check(file->Close());
    }
};

std::shared_ptr<arrow::Schema> contract() {
    arrow::FieldVector columns;
    for (size_t i=0; i<width; ++i)
        columns.push_back(arrow::field(string(fields[i]),type(i),i>col("interest_rate") && i!=col("day_convention_cd")));
    return arrow::schema(columns);
}

void write(Sink& sink, const std::vector<Output>& rows, cfcore::TaskPool& pool, int64_t count) {
    if (!count) return;
    arrow::ArrayVector arrays(width);
    pool.parallel_for(width,[&](size_t k) {
        auto builder = get(arrow::MakeBuilder(type(k)));
        check(builder->Reserve(count));
        for (auto& row : rows) {
            if (!row.error.empty()) continue;
            const auto& s = row.cells[k];
            // Empty index is distinct from null for contract-only floating rates.
            if (s.empty() && !(k==col("base_indicator") && row.cells[col("rate_type_cd")]=="FLOAT"))
                check(builder->AppendNull());
            else append(*builder,s);
        }
        check(builder->Finish(&arrays[k]));
    });
    check(sink.writer->WriteRecordBatch(*arrow::RecordBatch::Make(sink.schema,count,std::move(arrays))));
}

void csv(std::ostream& f, View id) {
    if (id.find_first_of(",\"\r\n")==View::npos) { f << id; return; }
    f.put('"');
    for (char c : id) {
        if (c=='"') f.put(c);
        f.put(c);
    }
    f.put('"');
}

struct Diagnostics {
    std::ofstream rejected, warnings;
    std::unique_ptr<Sink> positions;
    string folder;
    int batch;
    int64_t errors=0, notices=0;
    Diagnostics(const string& dir, int size) : folder(dir), batch(size) {
        for (auto* f : {&rejected,&warnings}) f->exceptions(std::ios::failbit|std::ios::badbit);
        rejected.open(dir+"/quarantine.csv",std::ios::binary);
        warnings.open(dir+"/warnings.csv",std::ios::binary);
        rejected << "deal_id,reason_code\n";
        warnings << "deal_id,field,warning_code\n";
    }
    void save(arrow::Int64Builder& indices) {
        if (!indices.length()) return;
        if (!positions)
            positions = std::make_unique<Sink>(folder+"/positions.parquet",
                arrow::schema({arrow::field("position",arrow::int64())}),batch);
        auto data = get(indices.Finish());
        check(positions->writer->WriteRecordBatch(*arrow::RecordBatch::Make(
            positions->schema,data->length(),arrow::ArrayVector{data})));
    }
    void close() {
        rejected.close();
        warnings.close();
        if (positions) positions->close();
    }
};

using Clock = steady_clock;
double elapsed(Clock::time_point start) { return duration<double>(Clock::now()-start).count(); }
} // namespace

int run(std::span<const string> args) try {
    if (args.size()!=4) throw std::runtime_error("--normalize-bank DIR THREADS BATCH PROFILE");
    const auto& dir = args[0];
    int threads = parse<int>(args[1]), size = parse<int>(args[2]);
    if (threads<1 || threads>64 || size<1 || size>65536 || (args[3]!="0" && args[3]!="1"))
        throw std::runtime_error("Invalid bank settings");
    auto started = Clock::now();
    auto source = get(arrow::io::ReadableFile::Open(dir+"/source.parquet"));
    auto file = get(parquet::arrow::OpenFile(source,arrow::default_memory_pool()));
    file->set_batch_size(size);
    file->set_use_threads(false);
    Groups groups(*file);
    double index = elapsed(started), reading=0, validation=0, encoding=0;
    auto reader = get(file->GetRecordBatchReader());
    cfcore::TaskPool pool(threads);
    Sink sink(dir+"/normalized_deals.parquet",contract(),size);
    Diagnostics log(dir,size);
    const char* progress = std::getenv("SPECTRUM_JOB_PROGRESS");
    const bool report = progress && View(progress) == "1";
    int64_t total = 0;
    while (true) {
        auto tick = Clock::now();
        Batch b;
        check(reader->ReadNext(&b));
        if (!b) break;
        std::vector<std::pair<size_t,Column>> columns;
        std::vector<std::pair<bool,Column>> subsidies;
        for (auto& f : b->schema()->fields()) {
            View name = f->name();
            auto it = std::find(std::begin(fields),std::end(fields),name);
            Column c(b->GetColumnByName(f->name()));
            if (it!=std::end(fields)) columns.emplace_back(it-fields,c);
            if (name.starts_with("sub_")) subsidies.emplace_back(name.ends_with("_flg"),c);
        }
        reading += elapsed(tick);
        tick = Clock::now();
        size_t count = b->num_rows();
        std::vector<Output> rows(count);
        Column ids(b->GetColumnByName("deal_id")), products(b->GetColumnByName("product"));
        Column models(b->GetColumnByName("behavior_model_cd"));
        constexpr size_t block = 256;
        pool.parallel_for((count+block-1)/block,[&](size_t k) {
            for (size_t i=k*block; i<std::min(count,(k+1)*block); ++i) {
                Input in;
                for (auto& [field,c] : columns) in.cells[field] = c[i];
                for (auto& [flag,c] : subsidies) {
                    auto s = c[i];
                    if (!s.empty() && !(flag && s=="0")) { in.subsidy=true; break; }
                }
                try { normalize(in,rows[i],groups.duplicates,args[3]=="1"); }
                catch (Invalid& e) { rows[i].error = e.code; }
            }
        });
        // Only the coordinator allocates group keys and commits diagnostic positions.
        arrow::Int64Builder positions;
        for (size_t i=0; i<count; ++i) {
            auto& row = rows[i];
            if (!row.error.empty()) {
                check(positions.Append(total+i));
                csv(log.rejected,ids[i]);
                log.rejected << ',' << row.error << '\n';
                ++log.errors;
                continue;
            }
            Input group;
            group.cells[col("product")] = products[i];
            group.cells[col("behavior_model_cd")] = models[i];
            groups.assign(group,row);
            for (auto [name,code] : row.warnings) {
                log.warnings << row.cells[col("deal_id")] << ',' << name << ',' << code << '\n';
                ++log.notices;
            }
        }
        total += count;
        if (report) std::cout << "SPECTRUM_VALIDATED " << total << std::endl;
        validation += elapsed(tick);
        tick = Clock::now();
        write(sink,rows,pool,count-positions.length());
        log.save(positions);
        encoding += elapsed(tick);
    }
    sink.close();
    log.close();
    std::cout << "{\"rows\":" << total << ",\"rejected\":" << log.errors << ",\"warnings\":" << log.notices
              << ",\"index\":" << index << ",\"read\":" << reading << ",\"validate\":" << validation
              << ",\"write\":" << encoding << ",\"native\":" << elapsed(started) << "}\n";
    return 0;
} catch (const std::exception& e) {
    std::cerr << "Bank normalization: " << e.what() << '\n';
    return 2;
}
} // namespace bank
