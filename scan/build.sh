#!/usr/bin/env bash
# Build block_lin, or one of the reference BlockAssembler drivers used by harness/check.sh.
#
#   ./build.sh BITCOIN_SRC                  block_lin, then its self-test
#   ./build.sh --reference v31 V31_SRC      harness/v31_order (also v30, v32)
#
# BITCOIN_SRC is a configured and built Bitcoin Core tree that has node::GetChunks
# (github.com/ismaelsadeeq/bitcoin, branch 2026-12-miniminer-cluster). A reference tree is the
# release tag (v30.0, v31.0 or v32.1) with harness/patches/<tag>-miner.patch applied, configured
# with -DBUILD_TESTS=ON. Set CXX to choose the compiler and EXTRA_LIBS for extra link flags.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
CXX=${CXX:-clang++}
FLAGS=(-O2 -std=c++20 -w -DBOOST_MULTI_INDEX_DISABLE_SERIALIZATION -DBOOST_NO_CXX98_FUNCTION_BASE
       -DENABLE_EMBEDDED_ASMAP=1 -Ibuild/src -Isrc -Isrc/leveldb/include -Isrc/minisketch/include
       -Isrc/univalue/include)
LIBS=(build/lib/libbitcoin_node.a build/lib/libbitcoin_common.a build/lib/libbitcoin_consensus.a
      build/lib/libbitcoin_util.a build/lib/libbitcoin_clientversion.a build/lib/libbitcoin_crypto.a
      build/src/secp256k1/lib/libsecp256k1.a build/src/univalue/libunivalue.a build/src/libleveldb.a
      build/src/libcrc32c.a build/src/libminisketch.a -lpthread)
if [[ "${1:-}" == "--reference" ]]; then
    model=${2:?usage: build.sh --reference v30|v31|v32 SRC}
    cd "${3:?usage: build.sh --reference v30|v31|v32 SRC}"
    "$CXX" "${FLAGS[@]}" "$HERE/harness/${model}_order.cpp" -o "$HERE/harness/${model}_order" \
        build/lib/libtest_util.a "${LIBS[@]}" ${EXTRA_LIBS:-}
    exit
fi
cd "${1:?usage: build.sh BITCOIN_SRC}"
"$CXX" "${FLAGS[@]}" "$HERE/block_lin.cpp" -o "$HERE/block_lin" "${LIBS[@]}" ${EXTRA_LIBS:-}
"$HERE/block_lin" --self-test
