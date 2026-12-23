#include <gtest/gtest.h>
#include <limits>
#include "servo_calibration.h"

TEST(ServoCalibration, UsesThisDevicesHorizontalReference) {
    EXPECT_EQ(CalibratedPitchToRaw(620, 15), 668);
    EXPECT_EQ(CalibratedPitchToRaw(549, 15), 597);
    EXPECT_EQ(CalibratedPitchToRaw(549, 5), 565);
    EXPECT_EQ(CalibratedPitchToRaw(549, 85), 821);
}

TEST(ServoCalibration, ExtremeRequestsCannotShiftPhysicalLimits) {
    for (int zero : {0, 500, 549, 620, 700, 1000}) {
        for (int request : {std::numeric_limits<int>::min(), -1, 0, 5, 15, 45, 85,
                            std::numeric_limits<int>::max()}) {
            int raw = CalibratedPitchToRaw(zero, request);
            EXPECT_GE(raw, 0);
            EXPECT_LE(raw, 1000);
        }
    }
}
