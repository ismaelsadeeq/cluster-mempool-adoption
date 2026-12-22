// Reference L_v31: real v31.0 BlockAssembler::CreateNewBlock on a v31.0 (cluster) CTxMemPool.
// Built against v31-src (patched only to skip IsFinalTx and block capacity, which decide
// inclusion, never order).
//
// Usage: v31_order <cases.json>
// cases.json: {"cases": [{"name": str, "transactions": [{"data": hex, "fee": int, "sigops": int}]}]}
// Transactions must be listed parents first. Prints one JSON line per case:
// {"name": str, "order": [txid hex, ...]}

#include <consensus/amount.h>
#include <consensus/consensus.h>
#include <core_io.h>
#include <node/miner.h>
#include <policy/feerate.h>
#include <test/util/setup_common.h>
#include <test/util/txmempool.h>
#include <txmempool.h>
#include <univalue.h>
#include <util/translation.h>
#include <validation.h>

#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <vector>

const std::function<void(const std::string&)> G_TEST_LOG_FUN{};
const std::function<std::vector<const char*>()> G_TEST_COMMAND_LINE_ARGUMENTS{[] { return std::vector<const char*>{}; }};
const std::function<std::string()> G_TEST_GET_FULL_NAME{[] { return std::string{"v31_order"}; }};

int main(int argc, char** argv)
{
    try {
        if (argc != 2) {
            std::cerr << "Usage: v31_order <cases.json>\n";
            return 2;
        }
        std::ifstream ifs(argv[1]);
        if (!ifs) throw std::runtime_error(std::string{"cannot open "} + argv[1]);
        UniValue root;
        if (!root.read(std::string(std::istreambuf_iterator<char>(ifs), std::istreambuf_iterator<char>()))) {
            throw std::runtime_error("bad JSON");
        }

        TestingSetup setup{ChainType::REGTEST, {.setup_net = false}};
        Chainstate& chainstate{WITH_LOCK(::cs_main, return setup.m_node.chainman->ActiveChainstate())};

        for (const UniValue& c : root["cases"].getValues()) {
            bilingual_str error;
            CTxMemPool mempool{MemPoolOptionsForTest(setup.m_node), error};
            if (!error.empty()) throw std::runtime_error(error.original);
            TestMemPoolEntryHelper entry;
            for (const UniValue& jt : c["transactions"].getValues()) {
                CMutableTransaction mtx;
                if (!DecodeHexTx(mtx, jt["data"].get_str())) throw std::runtime_error("bad tx hex");
                const CTransactionRef tx{MakeTransactionRef(std::move(mtx))};
                TryAddToMempool(mempool, entry.Fee(jt["fee"].getInt<int64_t>()).SigOpsCost(jt["sigops"].getInt<int64_t>()).FromTx(tx));
            }

            node::BlockAssembler::Options options;
            options.nBlockMaxWeight = MAX_BLOCK_WEIGHT;
            options.blockMinFeeRate = CFeeRate{0};
            options.test_block_validity = false;
            const auto tmpl{node::BlockAssembler{chainstate, &mempool, options}.CreateNewBlock()};

            UniValue order(UniValue::VARR);
            for (size_t i = 1; i < tmpl->block.vtx.size(); ++i) order.push_back(tmpl->block.vtx[i]->GetHash().GetHex());
            UniValue out(UniValue::VOBJ);
            out.pushKV("name", c["name"].get_str());
            out.pushKV("order", std::move(order));
            std::cout << out.write() << "\n";
        }
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "ERROR: " << e.what() << "\n";
        return 1;
    }
}
