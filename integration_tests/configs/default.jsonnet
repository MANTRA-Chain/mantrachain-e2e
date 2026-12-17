local chain = (import 'chains.jsonnet')[std.extVar('CHAIN_CONFIG')];
local constant = import 'constant.jsonnet';
local gas_price = constant.gas_price;
local coins = constant.coins;
local staked = constant.staked;
local evm_mempool = import 'evm_mempool.jsonnet';
local coin_type = if std.objectHas(chain, 'coin-type') && chain['coin-type'] != null then chain['coin-type'] else 60;

{
  dotenv: '../../scripts/.env',
  'mantra-canary-net-1': evm_mempool(chain) {
    cmd: chain.cmd,
    'start-flags': '--trace',
    'app-config': {
      evm: {
        'evm-chain-id': chain.evm_chain_id,
      },
      grpc: {
        'skip-check-header': true,
      },
      'minimum-gas-prices': '0' + chain.evm_denom,
      'index-events': ['ethereum_tx.ethereumTxHash'],
      'iavl-lazy-loading': true,
      // a cache miss can refill it with state older than a concurrent commit
      // wrote, diverging the app hash (cosmos-sdk#23891)
      'inter-block-cache': false,
      'json-rpc': {
        enable: true,
        address: '127.0.0.1:{EVMRPC_PORT}',
        'ws-address': '127.0.0.1:{EVMRPC_PORT_WS}',
        api: 'eth,net,web3,debug,txpool',
        'feehistory-cap': 100,
        'block-range-cap': 10000,
        'logs-cap': 10000,
        'gas-cap': 30000000,
        'allow-unprotected-txs': true,
      },
      mempool: {
        'max-txs': 5000,
      },
    },
    validators: [{
      'coin-type': coin_type,
      coins: coins + chain.evm_denom,
      staked: staked + chain.evm_denom,
      gas_prices: gas_price + chain.evm_denom,
      mnemonic: '${VALIDATOR1_MNEMONIC}',
    }, {
      'coin-type': coin_type,
      coins: coins + chain.evm_denom,
      staked: staked + chain.evm_denom,
      gas_prices: gas_price + chain.evm_denom,
      mnemonic: '${VALIDATOR2_MNEMONIC}',
      config: {
        db_backend: 'pebbledb',
      },
      'app-config': {
        'app-db-backend': 'pebbledb',
      },
    }, {
      'coin-type': coin_type,
      coins: coins + chain.evm_denom,
      staked: staked + chain.evm_denom,
      gas_prices: gas_price + chain.evm_denom,
      mnemonic: '${VALIDATOR3_MNEMONIC}',
      config: {
        db_backend: 'goleveldb',
      },
      'app-config': {
        'app-db-backend': 'goleveldb',
      },
    }],
    accounts: [{
      'coin-type': coin_type,
      name: 'community',
      coins: coins + chain.evm_denom + ',1000000000000atoken',
      mnemonic: '${COMMUNITY_MNEMONIC}',
    }, {
      'coin-type': coin_type,
      name: 'signer1',
      coins: coins + chain.evm_denom,
      mnemonic: '${SIGNER1_MNEMONIC}',
    }, {
      'coin-type': coin_type,
      name: 'signer2',
      coins: coins + chain.evm_denom,
      mnemonic: '${SIGNER2_MNEMONIC}',
    }, {
      'coin-type': coin_type,
      name: 'reserve',
      coins: coins + chain.evm_denom,
      mnemonic: '${RESERVE_MNEMONIC}',
      vesting: '60s',
    }],
    genesis: {
      consensus: {
        params: {
          block: {
            max_bytes: '1048576',
            max_gas: '81500000',
          },
          abci: {
            vote_extensions_enable_height: '0',
          },
        },
      },
      app_state: {
        evm: chain.evm {
          params+: {
            evm_denom: chain.evm_denom,
            active_static_precompiles: [
              '0x0000000000000000000000000000000000000100',
              '0x0000000000000000000000000000000000000400',
              '0x0000000000000000000000000000000000000800',
              '0x0000000000000000000000000000000000000801',
              '0x0000000000000000000000000000000000000802',
              '0x0000000000000000000000000000000000000804',
              '0x0000000000000000000000000000000000000805',
              '0x0000000000000000000000000000000000000807',
            ] + (if std.objectHas(chain.evm, 'params') && std.objectHas(chain.evm.params, 'active_static_precompiles') then chain.evm.params.active_static_precompiles else []),
          },
        },
        erc20: {
          native_precompiles: [
            '0x4200000000000000000000000000000000000006',
          ],
          token_pairs: [{
            erc20_address: '0x4200000000000000000000000000000000000006',
            denom: chain.evm_denom,
            enabled: true,
            contract_owner: 1,
          }],
        },
        feemarket: chain.feemarket {
          params+: {
            min_gas_multiplier: '0',
          },
        },
        gov: {
          params: {
            expedited_voting_period: '1s',
            voting_period: '10s',
            max_deposit_period: '10s',
            min_deposit: [
              {
                denom: chain.evm_denom,
                amount: '1',
              },
            ],
            expedited_min_deposit: [
              {
                denom: chain.evm_denom,
                amount: '2',
              },
            ],
          },
        },
        circuit: {
          disabled_type_urls: [
            '/cosmos.distribution.v1beta1.MsgDepositValidatorRewardsPool',
          ],
        },
        crisis: {
          constant_fee: {
            denom: chain.evm_denom,
          },
        },
        mint: {
          params: {
            mint_denom: chain.evm_denom,
          },
        },
        staking: chain.staking {
          params+: {
            bond_denom: chain.evm_denom,
            unbonding_time: '10s',
          },
        },
        bank: chain.bank {
          denom_metadata+: [{
            denom_units+: [
              {
                denom: 'atoken',
                exponent: 0,
              },
              {
                denom: 'token',
                exponent: 18,
              },
            ],
            base: 'atoken',
            display: 'token',
            name: 'Test Coin',
            symbol: 'ATOKEN',
          }],
        },
      } + (
        if std.objectHas(chain, 'anchoring') then {
          anchoring: chain.anchoring,
        } else {}
      ),
    },
  },
}
