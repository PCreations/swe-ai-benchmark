#include "dynamic_preprocessor.h"
#include <cstdio>
#include <cstdlib>
#include <string>
using namespace MODNAME;
static void esc(const std::string& s){ std::putchar('"'); for(unsigned char c: s){ if(c=='"'||c=='\\'){std::putchar('\\');std::putchar(c);} else if(c<0x20) std::printf("\\u%04x",c); else std::putchar(c);} std::putchar('"'); }
int main(int argc, char** argv){
  // argv: path buffer cache(or -) limit(-1 = all)
  std::size_t buf = std::atoi(argv[2]); std::string cache = argv[3]; long lim = std::atol(argv[4]);
  DynamicPreprocessor* p = cache=="-" ? new DynamicPreprocessor(buf) : new DynamicPreprocessor(buf, cache);
  p->open(argv[1]);
  Row row; long n=0;
  while((lim<0 || n<lim) && p->next(row)){
    n++; std::putchar('{'); bool first=true;
    for(auto& kv: row){ if(!first) std::putchar(','); first=false; esc(kv.first); std::putchar(':');
      const Value& v=kv.second;
      switch(v.type){ case ValueType::Null: std::printf("null"); break;
        case ValueType::Bool: std::printf(v.bool_value?"true":"false"); break;
        case ValueType::Int: std::printf("%lld", v.int_value); break;
        case ValueType::Double: std::printf("{\"f\":%.17g}", v.double_value); break;
        case ValueType::String: esc(v.string_value); break; } }
    std::printf("}\n"); }
  delete p; return 0; }
