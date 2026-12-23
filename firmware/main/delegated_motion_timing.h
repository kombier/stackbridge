// SPDX-License-Identifier: MIT
#pragma once
#include <cstdint>
#include <algorithm>

inline bool DelegatedMotionAwaitingDeadline(uint32_t dispatch_ms, uint32_t duration_ms, uint32_t now_ms) {
    return dispatch_ms == 0 || static_cast<uint32_t>(now_ms - dispatch_ms) < duration_ms;
}

// Feetech's WritePos example calculates travel time from raw steps / speed.
// Use that bounded velocity field with GOAL_TIME=0, rather than speed=0
// (unbounded velocity) and relying on long GOAL_TIME execution.
inline uint16_t DelegatedServoSpeed(int start_raw, int target_raw, uint32_t duration_ms) {
    const uint32_t distance = static_cast<uint32_t>(start_raw > target_raw ?
        start_raw - target_raw : target_raw - start_raw);
    const uint32_t duration = std::max<uint32_t>(1, duration_ms);
    const uint32_t speed = static_cast<uint32_t>((static_cast<uint64_t>(distance) * 1000 + duration - 1) / duration);
    return static_cast<uint16_t>(std::clamp<uint32_t>(speed, 16, 1000));
}
