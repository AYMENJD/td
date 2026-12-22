#include <cstdio>

#ifdef TEST_TDUTILS
#include "td/utils/logging.h"
#endif

extern "C" const char *c_source_path();

int main() {
#ifdef TEST_TDUTILS
  td::LogGuard guard;
#endif
  std::puts("C++ source: " __FILE__);
  std::puts(c_source_path());
}
