// No app-side mempool. The flag is set too, as cosmos/evm's start command can
// override a max-txs of -1 in app.toml.
local config = import 'long_timeout_commit.jsonnet';

config {
  'mantra-canary-net-1'+: {
    'start-flags'+: ' --mempool.max-txs=-1',
    config+: {
      // the start command refuses CometBFT's app mempool without the EVM one
      mempool+: { type: 'flood' },
    },
    'app-config'+: {
      mempool+: {
        'max-txs': -1,
      },
    },
  },
}
