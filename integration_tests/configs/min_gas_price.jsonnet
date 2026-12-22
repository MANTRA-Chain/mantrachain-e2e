local config = import 'default.jsonnet';
local chain = (import 'chains.jsonnet')[std.extVar('CHAIN_CONFIG')];
local constant = import 'constant.jsonnet';
local gas_price = constant.gas_price;

config {
  'mantra-canary-net-1'+: {
    validators: [validator {
      gas_prices: gas_price + chain.evm_denom,
    } for validator in super.validators[0:1]],
    genesis+: {
      consensus+: {
        params+: {
          block+: {
            max_gas+: '81500000',
          },
        },
      },
      app_state+: {
        feemarket+: {
          params+: {
            base_fee_change_denominator: '3',
            elasticity_multiplier: '4',
            base_fee: gas_price + '',
            min_gas_price: gas_price + '',
          },
        },
      },
    },
  },
}
