cmake_minimum_required(VERSION 3.16)
project(ngcs_unitig_engine LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(OpenMP REQUIRED)
find_package(ZLIB REQUIRED)

add_executable(ngcs_cxx_engine ngcs_unitig_engine.cpp)
target_link_libraries(ngcs_cxx_engine PRIVATE OpenMP::OpenMP_CXX ZLIB::ZLIB)
target_compile_options(ngcs_cxx_engine PRIVATE -O3 -Wall -Wextra)

enable_testing()
add_executable(test_unitig_engine test_unitig_engine.cpp)
target_link_libraries(test_unitig_engine PRIVATE OpenMP::OpenMP_CXX ZLIB::ZLIB)
target_compile_options(test_unitig_engine PRIVATE -O2 -Wall -Wextra)
add_test(NAME unitig_engine_tests COMMAND test_unitig_engine)
