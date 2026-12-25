#pragma once
#include "cfcore/engine.hpp"
#include <filesystem>
#include <memory>

namespace cfcore {
// Each worker owns a chunk. Only the coordinator writes the ordered result.
struct PortfolioChunk {
    virtual ~PortfolioChunk() = default;
    virtual void add(const Deal&, const DealSummary&, std::span<const CashFlow>) = 0;
};
struct PortfolioSink {
    virtual ~PortfolioSink() = default;
    virtual std::unique_ptr<PortfolioChunk> chunk() const = 0;
    virtual void merge(PortfolioChunk&) = 0;
    virtual void finish() = 0;
};
std::unique_ptr<PortfolioSink> open_portfolio(const std::filesystem::path& grid,
                                              const std::filesystem::path& output);
} // namespace cfcore
