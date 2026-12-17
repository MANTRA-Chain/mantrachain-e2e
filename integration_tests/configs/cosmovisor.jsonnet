local config = import 'default.jsonnet';
local chain = (import 'chains.jsonnet')[std.extVar('CHAIN_CONFIG')];
local constant = import 'constant.jsonnet';
local coins = constant.coins;
local coin_type = config['mantra-canary-net-1'].validators[0]['coin-type'];

// Merged upgrade genesis: starts from the v8.7.0-pre.1 binary and upgrades
// through the rest of v8.x. Topology is 2 validators (node0, node1) + 1
// non-validating fullnode (node2). node2 is frozen at an early height and reused
// as a grpc-only archive node for the historical-query checks, so it must not
// count towards consensus (2 validators keep producing while it is offline).
config {
  'mantra-canary-net-1'+: {
    config+: {
      // the genesis binary predates 'app', see ensure_comet_mempool_app
      mempool+: { type: 'flood' },
      consensus+: {
        timeout_commit: '500ms',
      },
    },
    validators: super.validators[0:2] + [{
      name: 'fullnode',
      'coin-type': coin_type,
      coins: coins + chain.evm_denom,
      gas_prices: constant.gas_price + chain.evm_denom,
      'app-config'+: {
        'json-rpc': {
          enable: false,
        },
      },
    }],
    genesis+: {
      app_state+: {
        gov+: {
          params+: {
            // long enough for every validator's vote to land, short enough (in
            // blocks) to close before submit+WAIT_HEIGHT or the upgrade
            // schedules in the past; fast blocks here
            voting_period: '6s',
            max_deposit_period: '6s',
          },
        },
        // the genesis binary predates the field; the v8.11.0 migration adds it
        staking+: { params+: { key_rotation_fee:: super.key_rotation_fee } },
        // the v8.4.0 upgrade handler blacklisted it; starting past it, it has
        // to come from genesis, for the sanction v2 migration in v8.10.0-pre.1
        sanction+: {
          blacklist_accounts: ['mantra13n9sk3p8x7tpq9adgxvzv9q0qev953mld0hwva'],
        },
        // the v8.0.0 upgrade handler seeded these; starting past it they have to
        // come from genesis instead (see verify_provider)
        provider+: {
          params+: {
            blocks_per_epoch: 10,
            number_of_epochs_to_start_receiving_rewards: 2,
            consumer_reward_denom_registration_fee: {
              denom: chain.evm_denom,
              amount: '4000000000000000000',
            },
          },
        },
      },
    },
  },
}
