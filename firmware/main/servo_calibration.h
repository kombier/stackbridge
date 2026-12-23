// SPDX-License-Identifier: MIT
#pragma once
#include <algorithm>

// The calibrated zero describes the actual horn mounting on this device.
// A different unit's factory zero is not an independently measured end stop.
constexpr int kSafePitchMinDeg = 5;
constexpr int kSafePitchMaxDeg = 85;

inline int CalibratedPitchToRaw(int zero, int degrees) {
    degrees = std::clamp(degrees, kSafePitchMinDeg, kSafePitchMaxDeg);
    return std::clamp(zero + degrees * 16 / 5, 0, 1000);
}
