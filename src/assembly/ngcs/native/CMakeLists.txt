cmake_minimum_required(VERSION 3.16)
project(ngcs_unitig_engine LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(OpenMP REQUIRED)
find_package(ZLIB REQUIRED)

set(NGCS_CORE_SOURCES
    bidirected_graph_v2.cpp
    deadend_local_assembler.cpp
    haplotype_bubble_phaser.cpp
    exspander_resolver.cpp
    circularizer_scaffolder.cpp
)

set(NGCS_TEST_SOURCES
    test_unitig_engine.cpp
    tests/test_core_dbg.cpp
    tests/test_phasing_exspander.cpp
    tests/test_wave8_to_11.cpp
    tests/test_wave12.cpp
    tests/test_wave14.cpp
    tests/test_wave15.cpp
    tests/test_wave16.cpp
    tests/test_wave17.cpp
    tests/test_wave18.cpp
    tests/test_wave19.cpp
    tests/test_wave20.cpp
)

add_executable(ngcs_cxx_engine ngcs_unitig_engine.cpp ${NGCS_CORE_SOURCES})
target_include_directories(ngcs_cxx_engine PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
target_link_libraries(ngcs_cxx_engine PRIVATE OpenMP::OpenMP_CXX ZLIB::ZLIB)
target_compile_options(ngcs_cxx_engine PRIVATE -O3 -Wall -Wextra)

enable_testing()
add_executable(test_unitig_engine ${NGCS_TEST_SOURCES} ${NGCS_CORE_SOURCES})
target_include_directories(test_unitig_engine PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
target_link_libraries(test_unitig_engine PRIVATE OpenMP::OpenMP_CXX ZLIB::ZLIB)
target_compile_options(test_unitig_engine PRIVATE -O2 -Wall -Wextra)
add_test(NAME unitig_engine_tests COMMAND test_unitig_engine)
