// comet's mempool.type for a chain: 'app' runs the EVM mempool, 'flood' is for
// binaries without one
local flood_cmds = [
  'simd',  // no EVM mempool
  'nvnmchaind',  // cosmos/evm too old for the app mempool
];

function(chain) {
  config+: {
    mempool+: {
      type: if std.member(flood_cmds, chain.cmd) then 'flood' else 'app',
    },
  },
}
