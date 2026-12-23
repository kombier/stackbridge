#include <gtest/gtest.h>
#include <vector>
#include "status_packet.h"

namespace {
std::vector<uint8_t> Reply(uint8_t id, std::vector<uint8_t> data, uint8_t error = 0) {
    std::vector<uint8_t> result = {0xff, 0xff, id, static_cast<uint8_t>(data.size() + 2), error};
    result.insert(result.end(), data.begin(), data.end());
    uint8_t sum = 0;
    for (size_t i = 2; i < result.size(); ++i) sum += result[i];
    result.push_back(static_cast<uint8_t>(~sum));
    return result;
}
bool Feed(feetech::StatusPacket& parser, const std::vector<uint8_t>& bytes) {
    bool found = false;
    for (auto byte : bytes) found |= parser.Feed(byte);
    return found;
}
}  // namespace

TEST(StatusPacket, CollectsFragmentedPositionReply) {
    feetech::StatusPacket parser(1, 2);
    auto reply = Reply(1, {0x01, 0xcc});
    for (size_t i = 0; i < reply.size() - 1; ++i) EXPECT_FALSE(parser.Feed(reply[i]));
    EXPECT_TRUE(parser.Feed(reply.back()));
    EXPECT_EQ(parser.Data()[0], 0x01);
    EXPECT_EQ(parser.Data()[1], 0xcc);
}

TEST(StatusPacket, SkipsNoiseAndLateOtherAxisReply) {
    feetech::StatusPacket parser(1, 2);
    EXPECT_FALSE(Feed(parser, {0x00, 0xff, 0xff, 0xff, 0x00}));
    EXPECT_FALSE(Feed(parser, Reply(2, {0x02, 0x58})));
    EXPECT_TRUE(Feed(parser, Reply(1, {0x01, 0xcc})));
    EXPECT_EQ(parser.Data()[1], 0xcc);
}

TEST(StatusPacket, RejectsBadChecksumAndWrongPayloadLength) {
    feetech::StatusPacket parser(1, 2);
    auto damaged = Reply(1, {0x01, 0xcc});
    damaged.back() ^= 1;
    EXPECT_FALSE(Feed(parser, damaged));
    EXPECT_FALSE(Feed(parser, Reply(1, {})));
    EXPECT_TRUE(Feed(parser, Reply(1, {0x01, 0xcc})));
}

TEST(StatusPacket, PreservesServoErrorForCallerToReject) {
    feetech::StatusPacket parser(2, 0);
    EXPECT_TRUE(Feed(parser, Reply(2, {}, 0x20)));
    EXPECT_EQ(parser.Error(), 0x20);
}

TEST(StatusPacket, RejectsOversizedHeadersAndRecovers) {
    feetech::StatusPacket parser(1, 0);
    EXPECT_FALSE(Feed(parser, {0xff, 0xff, 1, 0xff}));
    EXPECT_FALSE(Feed(parser, std::vector<uint8_t>(64, 0x10)));
    EXPECT_TRUE(Feed(parser, Reply(1, {})));
}

TEST(StatusReceive, DrainsBufferedReplyAfterTaskResumesPastDeadline) {
    feetech::StatusPacket packet(1, 2);
    feetech::ReceiveDiagnostics diagnostic;
    auto reply = Reply(1, {1, 204});
    uint32_t tick = 0;
    int clocks = 0;
    bool found = feetech::ReceiveStatusPacket(packet, 2, 5,
        [&](uint8_t* bytes, size_t, uint32_t wait) {
            EXPECT_EQ(wait, 0u);
            std::copy(reply.begin(), reply.end(), bytes);
            return static_cast<int>(reply.size());
        }, [&]() { return clocks++ ? 10u : tick; }, diagnostic);
    EXPECT_TRUE(found);
    EXPECT_EQ(packet.Data()[1], 204);
}

TEST(StatusReceive, RetainsFragmentWhenPreemptedBeforeRemainingBytes) {
    feetech::StatusPacket packet(2, 0);
    feetech::ReceiveDiagnostics diagnostic;
    auto reply = Reply(2, {});
    uint32_t tick = 0;
    size_t offset = 0;
    bool found = feetech::ReceiveStatusPacket(packet, 0, 5,
        [&](uint8_t* bytes, size_t, uint32_t wait) {
            const size_t count = offset ? reply.size() - offset : 1;
            EXPECT_EQ(wait, offset ? 0u : 5u);
            std::copy_n(reply.begin() + offset, count, bytes);
            offset += count;
            tick = 10;
            return static_cast<int>(count);
        }, [&]() { return tick; }, diagnostic);
    EXPECT_TRUE(found);
    EXPECT_EQ(diagnostic.received, reply.size());
}

TEST(StatusReceive, SilenceAndContinuousNoiseHaveFiniteBudgets) {
    for (bool noise : {false, true}) {
        feetech::StatusPacket packet(1, 0);
        feetech::ReceiveDiagnostics diagnostic;
        int calls = 0;
        EXPECT_FALSE(feetech::ReceiveStatusPacket(packet, 0, 5,
            [&](uint8_t* bytes, size_t count, uint32_t) {
                ++calls;
                std::fill_n(bytes, count, 0x10);
                return noise ? static_cast<int>(count) : 0;
            }, []() { return 0u; }, diagnostic));
        EXPECT_LE(calls, 43);
    }
}
