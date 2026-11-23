// Harness for a generated C++ DynamicPreprocessor.
// Compiled with -DDYNA_NS=<module_name> and -I <out_dir>/<module_name>.
// Usage: runner <buffer> <cache_dir|-> <path>:<limit> [...]
// Each <path>:<limit> uses a NEW preprocessor and consumes at most <limit>
// rows (-1 = all). Prints a JSON list of row lists.
#include "dynamic_preprocessor.h"

#include <cstdio>
#include <cstdlib>
#include <map>
#include <string>
#include <type_traits>
#include <vector>

using namespace DYNA_NS;

static_assert(std::is_same<Row, std::map<std::string, Value>>::value, "Row must be std::map<std::string, Value>");
static_assert(std::is_same<decltype(Value::type), ValueType>::value, "Value::type");
static_assert(std::is_same<decltype(Value::bool_value), bool>::value, "Value::bool_value");
static_assert(std::is_same<decltype(Value::int_value), long long>::value, "Value::int_value");
static_assert(std::is_same<decltype(Value::double_value), double>::value, "Value::double_value");
static_assert(std::is_same<decltype(Value::string_value), std::string>::value, "Value::string_value");

static std::string esc(const std::string& s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"') o += "\\\"";
        else if (c == '\\') o += "\\\\";
        else if (c < 0x20) {
            char buf[8];
            std::snprintf(buf, sizeof buf, "\\u%04x", c);
            o += buf;
        } else o += (char)c;
    }
    return o + "\"";
}

static std::string val(const Value& v) {
    char buf[64];
    switch (v.type) {
        case ValueType::Null: return "null";
        case ValueType::Bool: return v.bool_value ? "true" : "false";
        case ValueType::Int: return std::to_string(v.int_value);
        case ValueType::Double:
            std::snprintf(buf, sizeof buf, "%.17g", v.double_value);
            return buf;
        case ValueType::String: return esc(v.string_value);
    }
    return "null";
}

int main(int argc, char** argv) {
    if (argc < 3) return 2;
    std::size_t buffer = (std::size_t)std::strtoull(argv[1], nullptr, 10);
    std::string cache = argv[2];
    // DYNA_REUSE=1: a single instance is reused, open() is called for every op.
    const char* reuse_env = std::getenv("DYNA_REUSE");
    bool reuse = reuse_env != nullptr && std::string(reuse_env) == "1";
    DynamicPreprocessor* shared = nullptr;
    std::string out = "[";
    for (int i = 3; i < argc; ++i) {
        std::string op = argv[i];
        std::size_t idx = op.rfind(':');
        std::string path = op.substr(0, idx);
        long limit = std::strtol(op.substr(idx + 1).c_str(), nullptr, 10);
        DynamicPreprocessor* pre = (reuse && shared) ? shared
                                   : cache == "-" ? new DynamicPreprocessor(buffer)
                                                  : new DynamicPreprocessor(buffer, cache);
        if (reuse) shared = pre;
        pre->open(path);
        if (i > 3) out += ",";
        out += "[";
        long n = 0;
        Row row;
        if (limit != 0) {
            while (pre->next(row)) {
                if (n > 0) out += ",";
                out += "{";
                bool first = true;
                for (const auto& kv : row) {
                    if (!first) out += ",";
                    first = false;
                    out += esc(kv.first) + ":" + val(kv.second);
                }
                out += "}";
                ++n;
                if (limit > 0 && n >= limit) break;
                row.clear();
            }
        }
        out += "]";
        if (!reuse) delete pre;
    }
    delete shared;
    out += "]";
    std::fwrite(out.data(), 1, out.size(), stdout);
    return 0;
}
