local constant = import 'constant.jsonnet';
{
  max_gas: 2500000,
  gas_multiplier: 1.1,
  sequential_batch_tx: true,
  address_type: {
    derivation: 'ethermint',
    proto_type: {
      pk_type: '/cosmos.evm.crypto.v1.ethsecp256k1.PubKey',
    },
  },
  gas_price: {
    price: constant.gas_price,
  },
  event_source: {
    batch_delay: '50ms',
  },
  // hermes infers the RPC dialect only up to CometBFT v0.38
  compat_mode: '0.38',
  extension_options: [{
    type: 'cosmos_evm_dynamic_fee_v1',
    value: '10000000000000000',
  }],
}
