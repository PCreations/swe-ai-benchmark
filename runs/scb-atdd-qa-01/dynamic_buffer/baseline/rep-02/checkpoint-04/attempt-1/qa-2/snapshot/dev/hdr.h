#pragma once
#include <cstddef>
#include <map>
#include <memory>
#include <optional>
#include <string>

namespace @@NS@@ {

enum class ValueType {
    Null,
    Bool,
    Int,
    Double,
    String
};

struct Value {
    ValueType type = ValueType::Null;
    bool bool_value = false;
    long long int_value = 0;
    double double_value = 0.0;
    std::string string_value;
};

using Row = std::map<std::string, Value>;

class DynamicPreprocessor {
public:
    // No caching
    explicit DynamicPreprocessor(std::size_t buffer);

    // With caching
    DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir);

    ~DynamicPreprocessor();
    DynamicPreprocessor(DynamicPreprocessor&&) noexcept;
    DynamicPreprocessor& operator=(DynamicPreprocessor&&) noexcept;
    DynamicPreprocessor(const DynamicPreprocessor&) = delete;
    DynamicPreprocessor& operator=(const DynamicPreprocessor&) = delete;

    // Open a data file (same format/schema as the sample input).
    // Resets the stream/state to the start of this file, or -- when a cache
    // directory is configured -- to the checkpoint left by a previous run.
    void open(const std::string& path);

    // Get next transformed row. Returns true and writes into 'out' if a row
    // is available; returns false when the stream is exhausted.
    bool next(Row& out);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace @@NS@@
