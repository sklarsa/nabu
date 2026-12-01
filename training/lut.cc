// 256-entry lookup tables for int8 element-wise ops, computed by TFLite-Micro's own reference
// kernels (Apache-2.0), so the Rust interpreter only indexes a table. Prints 256 integers, the
// op's output for int8 inputs -128..127.
//   lut logistic IN_SCALE IN_ZP
//   lut requant  IN_SCALE IN_ZP OUT_SCALE OUT_ZP OUT_TYPE(int8|uint8)
// The float arguments are the tensors' float32 scales, printed with enough digits to round-trip.
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "tensorflow/lite/micro/kernels/internal/cppmath.h"
#include "tensorflow/lite/micro/kernels/internal/quantization_util.h"
#include "tensorflow/lite/micro/kernels/internal/reference/integer_ops/logistic.h"
#include "tensorflow/lite/micro/kernels/internal/reference/requantize.h"

using namespace tflite::micro;

int main(int argc, char** argv) {
  int8_t in[256];
  for (int i = 0; i < 256; ++i) in[i] = (int8_t)(i - 128);
  const float in_scale = strtof(argv[2], nullptr);
  const int32_t in_zp = atoi(argv[3]);

  if (!strcmp(argv[1], "logistic")) {
    // As CalculateArithmeticOpDataLogisticImpl's int8 branch (logistic_common.cc).
    static constexpr int kInputIntegerBits = 4;
    const double input_real_multiplier =
        static_cast<double>(in_scale) * static_cast<double>(1 << (31 - kInputIntegerBits));
    int left_shift;
    const double q = std::frexp(input_real_multiplier, &left_shift);
    const int32_t multiplier = static_cast<int32_t>(TfLiteRound(q * (1ll << 31)));
    const int32_t radius = CalculateInputRadius(kInputIntegerBits, left_shift, 31);
    int8_t out[256];
    reference_integer_ops::Logistic(in_zp, radius, multiplier, left_shift, 256, in, out);
    for (int i = 0; i < 256; ++i) printf("%d\n", out[i]);
  } else {
    // As quantize_common.cc's Prepare + Eval.
    const float out_scale = strtof(argv[4], nullptr);
    const int32_t out_zp = atoi(argv[5]);
    const double effective = static_cast<double>(in_scale) / static_cast<double>(out_scale);
    int32_t multiplier;
    int shift;
    QuantizeMultiplier(effective, &multiplier, &shift);
    if (!strcmp(argv[6], "uint8")) {
      uint8_t out[256];
      reference_ops::Requantize(in, 256, multiplier, shift, in_zp, out_zp, out);
      for (int i = 0; i < 256; ++i) printf("%d\n", out[i]);
    } else {
      int8_t out[256];
      reference_ops::Requantize(in, 256, multiplier, shift, in_zp, out_zp, out);
      for (int i = 0; i < 256; ++i) printf("%d\n", out[i]);
    }
  }
  return 0;
}
