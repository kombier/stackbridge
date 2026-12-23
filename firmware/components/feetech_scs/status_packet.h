// SPDX-License-Identifier: MIT
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace feetech {

// Status frames can be fragmented or preceded by a late reply from another
// axis. Only a complete, checksummed reply for this request is accepted.
class StatusPacket {
public:
    StatusPacket(uint8_t id, uint8_t payload_size) : id_(id), payload_size_(payload_size) {}

    bool Feed(uint8_t byte) {
        if (used_ == bytes_.size()) Drop(1);
        bytes_[used_++] = byte;
        while (used_ >= 4) {
            if (bytes_[0] != 0xff || bytes_[1] != 0xff || bytes_[3] < 2 || bytes_[3] > 12) {
                Drop(1);
                continue;
            }
            const size_t size = bytes_[3] + 4;
            if (used_ < size) return false;
            uint8_t sum = 0;
            for (size_t i = 2; i < size; ++i) sum += bytes_[i];
            if (sum != 0xff) {
                Drop(1);
                continue;
            }
            if (bytes_[2] == id_ && bytes_[3] == payload_size_ + 2) return true;
            Drop(size);
        }
        return false;
    }

    uint8_t Error() const { return bytes_[4]; }
    const uint8_t* Data() const { return bytes_.data() + 5; }

private:
    void Drop(size_t count) {
        used_ -= count;
        std::memmove(bytes_.data(), bytes_.data() + count, used_);
    }
    uint8_t id_;
    uint8_t payload_size_;
    std::array<uint8_t, 16> bytes_{};
    size_t used_ = 0;
};

struct ReceiveDiagnostics {
    size_t received = 0;
    std::array<uint8_t, 8> prefix{};
};

// The timeout bounds waiting for new bytes. Bytes already in the UART must
// still be drained if the task resumed late, including between fragments.
// Read and clock are injected so scheduler delays can be reproduced on host.
template<class Read, class Clock>
bool ReceiveStatusPacket(StatusPacket& packet, uint8_t payload_size,
                         uint32_t timeout, Read read, Clock clock,
                         ReceiveDiagnostics& diagnostic) {
    const uint32_t started = clock();
    uint8_t bytes[16];
    while (diagnostic.received < 256) {
        const uint32_t elapsed = clock() - started;
        const uint32_t wait = elapsed < timeout ? timeout - elapsed : 0;
        const int count = read(bytes, payload_size + 6, wait);
        if (count <= 0) return false;
        for (int i = 0; i < count; ++i) {
            if (diagnostic.received < diagnostic.prefix.size()) {
                diagnostic.prefix[diagnostic.received] = bytes[i];
            }
            ++diagnostic.received;
            if (packet.Feed(bytes[i])) return true;
        }
    }
    return false;
}

}  // namespace feetech
