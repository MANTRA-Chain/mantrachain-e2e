// indexer x mempool matrix for test_receipt_retry.py; mempool off is max-txs=-1,
// also as a start flag since cosmos/evm's forced --mempool.max-txs=0 shadows app.toml
local config = import 'default.jsonnet';

function(indexer, mempool)
  config {
    'mantra-canary-net-1'+: {
      validators: [config['mantra-canary-net-1'].validators[0]],
      'start-flags': config['mantra-canary-net-1']['start-flags']
                     + (if mempool then '' else ' --mempool.max-txs=-1'),
      config+: {
        tx_index+: {
          indexer: if indexer then 'null' else 'kv',
        },
        // off runs comet's own mempool
        mempool+: if mempool then {} else { type: 'flood' },
      },
      'app-config'+: {
        'json-rpc'+: {
          'enable-indexer': indexer,
        },
        mempool+: {
          'max-txs': if mempool then 5000 else -1,
        },
      },
    },
  }
