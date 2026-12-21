// staking.jsonnet's four validators, so one can restart with a new consensus
// key while the other three keep 3/4 of the power
local config = import 'staking.jsonnet';

config {
  'mantra-canary-net-1'+: {
    genesis+: {
      app_state+: {
        staking+: {
          // the window of one key rotation per validator
          params+: { unbonding_time: '600s' },
        },
      },
    },
  },
}
