local ibc = import 'ibc_evmd.jsonnet';

// Starts from the v8.7.0-pre.1 binary, paired with an evmd chain so the
// upgrades run while an IBC channel is live.
ibc {
  'mantra-canary-net-1'+: {
    config+: {
      // the genesis binary predates 'app', see ensure_comet_mempool_app
      mempool+: { type: 'flood' },
    },
    'app-config'+: {
      evm+: {
        'evm-chain-id': 5887,
      },
    },
    genesis+: {
      app_state+: {
        gov+: {
          params+: {
            // long enough for every validator's vote to land, short enough (in
            // blocks) to close before submit+WAIT_HEIGHT or the upgrade
            // schedules in the past; slower IBC blocks
            voting_period: '8s',
            max_deposit_period: '8s',
          },
        },
        // the genesis binary predates the field; the v8.11.0 migration adds it
        staking+: { params+: { key_rotation_fee:: super.key_rotation_fee } },
      },
    },
  },
}
