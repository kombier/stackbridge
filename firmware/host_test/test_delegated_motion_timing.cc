#include <gtest/gtest.h>
#include "delegated_motion_timing.h"

TEST(DelegatedMotionTiming, DoesNotPollBeforeAcceptedDuration) {
    EXPECT_TRUE(DelegatedMotionAwaitingDeadline(1000, 3000, 1250));
    EXPECT_TRUE(DelegatedMotionAwaitingDeadline(1000, 3000, 3999));
    EXPECT_FALSE(DelegatedMotionAwaitingDeadline(1000, 3000, 4000));
}

TEST(DelegatedMotionTiming, PendingDispatchIsNotPhysicalCompletion) {
    EXPECT_TRUE(DelegatedMotionAwaitingDeadline(0, 3000, 5000));
}

TEST(DelegatedMotionTiming, HandlesClockWrap) {
    EXPECT_TRUE(DelegatedMotionAwaitingDeadline(0xfffffff0, 50, 0x10));
    EXPECT_FALSE(DelegatedMotionAwaitingDeadline(0xfffffff0, 50, 0x30));
}

TEST(DelegatedServoSpeed, MapsFifteenDegreesPerSecondToRawVelocity) {
    EXPECT_EQ(DelegatedServoSpeed(549, 645, 2000), 48);
    EXPECT_EQ(DelegatedServoSpeed(645, 549, 2000), 48);
}

TEST(DelegatedServoSpeed, BoundsNoopsAndShortDurationRequests) {
    EXPECT_EQ(DelegatedServoSpeed(549, 549, 2000), 16);
    EXPECT_EQ(DelegatedServoSpeed(0, 1000, 0), 1000);
}
