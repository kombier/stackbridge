cmake_minimum_required(VERSION 3.16)

project(stackchan_firmware_host_tests LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

include(FetchContent)

FetchContent_Declare(
    googletest
    GIT_REPOSITORY https://github.com/google/googletest.git
    GIT_TAG v1.17.0
)
FetchContent_MakeAvailable(googletest)

enable_testing()

add_executable(mdns_candidate_extract_test
    test_mdns_candidate_extract.cc
    ../main/protocols/mdns_candidate_extract.cc
)

target_compile_definitions(mdns_candidate_extract_test
    PRIVATE STACKCHAN_MDNS_HOST_TEST
)

target_include_directories(mdns_candidate_extract_test
    PRIVATE
        stubs
        ../main/protocols
)

target_link_libraries(mdns_candidate_extract_test
    PRIVATE GTest::gtest_main
)

add_executable(listening_profile_test
    test_listening_profile.cc
    ../main/listening_profile.cc
)

target_include_directories(listening_profile_test
    PRIVATE
        ../main
)

target_link_libraries(listening_profile_test
    PRIVATE GTest::gtest_main
)

add_executable(touch_gesture_test
    test_touch_gesture.cc
)

target_include_directories(touch_gesture_test
    PRIVATE
        ../main
)

target_link_libraries(touch_gesture_test
    PRIVATE GTest::gtest_main
)

add_executable(power_save_gate_test
    test_power_save_gate.cc
)

target_include_directories(power_save_gate_test
    PRIVATE
        ../main
)

target_link_libraries(power_save_gate_test
    PRIVATE GTest::gtest_main
)

include(GoogleTest)
add_executable(servo_calibration_test test_servo_calibration.cc)
target_include_directories(servo_calibration_test PRIVATE ../main)
target_link_libraries(servo_calibration_test PRIVATE GTest::gtest_main)
gtest_discover_tests(servo_calibration_test)
add_executable(delegated_motion_timing_test test_delegated_motion_timing.cc)
target_include_directories(delegated_motion_timing_test PRIVATE ../main)
target_link_libraries(delegated_motion_timing_test PRIVATE GTest::gtest_main)
gtest_discover_tests(delegated_motion_timing_test)
add_executable(status_packet_test test_status_packet.cc)
target_include_directories(status_packet_test PRIVATE ../components/feetech_scs)
target_link_libraries(status_packet_test PRIVATE GTest::gtest_main)
gtest_discover_tests(status_packet_test)
gtest_discover_tests(mdns_candidate_extract_test)
gtest_discover_tests(listening_profile_test)
gtest_discover_tests(touch_gesture_test)
gtest_discover_tests(power_save_gate_test)
