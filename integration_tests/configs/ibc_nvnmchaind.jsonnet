local config = import 'default.jsonnet';
local rly_chain = import 'rly_chain.jsonnet';
local rly_common = import 'rly_common.jsonnet';
local chain = (import 'chains.jsonnet')[std.extVar('CHAIN_CONFIG')];
local basic = config['mantra-canary-net-1'];
local ibc_common = import 'ibc_common.jsonnet';
local nvnmchaind_chain = (import 'chains.jsonnet').nvnmchaind;
local evm_mempool = import 'evm_mempool.jsonnet';

config {
  'mantra-canary-net-1'+: ibc_common {
    key_name: 'signer2',
    'account-prefix': chain['account-prefix'],
    genesis+: {
      app_state+: {
        erc20+: {
          params+: {
            enable_erc20: true,
            permissionless_registration: true,
          },
        },
        provider+: {
          params+: {
            blocks_per_epoch: 5,
            number_of_epochs_to_start_receiving_rewards: 2,
          },
        },
      },
    },
  },
  // replaces the mempool type basic took from CHAIN_CONFIG
  'nvnm-canary-net-1': basic + ibc_common + evm_mempool(nvnmchaind_chain) {
    key_name: 'signer1',
    'account-prefix': nvnmchaind_chain['account-prefix'],
    accounts: [account {
      coins: '100000000000000000000' + nvnmchaind_chain.evm_denom,
    } for account in super.accounts],
    'app-config'+: {
      evm+: {
        'evm-chain-id': nvnmchaind_chain.evm_chain_id,
      },
      'minimum-gas-prices': '0' + nvnmchaind_chain.evm_denom,
      // Off by default on a real node. Turned on here so registriesByName and
      // Query/SearchRegistriesByName have an index to read; without it both
      // report the index is disabled rather than answering.
      'anchoring-name-index': {
        enabled: true,
      },
    },
    cmd: nvnmchaind_chain.cmd,
    genesis+: {
      app_state+: {
        bank+: {
          denom_metadata: nvnmchaind_chain.bank.denom_metadata,
        },
        crisis+: {
          constant_fee: {
            denom: nvnmchaind_chain.evm_denom,
          },
        },
        evm+: {
          params+: {
            evm_denom: nvnmchaind_chain.evm_denom,
            extended_denom_options+: {
              extended_denom: nvnmchaind_chain.evm_denom,
            },
            active_static_precompiles: std.sort(
              [
                '0x0000000000000000000000000000000000000100',
                '0x0000000000000000000000000000000000000400',
                '0x0000000000000000000000000000000000000800',
                '0x0000000000000000000000000000000000000801',
                '0x0000000000000000000000000000000000000802',
                '0x0000000000000000000000000000000000000804',
                '0x0000000000000000000000000000000000000805',
                '0x0000000000000000000000000000000000000807',
              ] + nvnmchaind_chain.evm.params.active_static_precompiles,
              function(x) std.asciiLower(x)
            ),
          },
        },
        anchoring+: {
          params+: {
            admin: nvnmchaind_chain.anchoring.params.admin,
          },
        },
        // Native ERC20 precompile for the IBC evm-denom
        erc20: {
          params: {
            enable_erc20: true,
            permissionless_registration: true,
          },
          token_pairs: [{
            erc20_address: '0x35AB55d8a491d6926DFa91d1C8E226e1Cabd419E',
            denom: nvnmchaind_chain.evm_denom,
            enabled: true,
            contract_owner: 'OWNER_MODULE',
          }],
          native_precompiles: ['0x35AB55d8a491d6926DFa91d1C8E226e1Cabd419E'],
        },
        gov+: {
          params+: {
            expedited_min_deposit: [
              {
                amount: '2',
                denom: nvnmchaind_chain.evm_denom,
              },
            ],
            min_deposit: [{
              denom: nvnmchaind_chain.evm_denom,
              amount: '1',
            }],
          },
        },
        mint+: {
          params+: {
            mint_denom: nvnmchaind_chain.evm_denom,
          },
        },
        staking+: {
          params+: {
            bond_denom: nvnmchaind_chain.evm_denom,
          },
        },
      },
    },
    validators: std.mapWithIndex(function(i, validator) validator {
      base_port: 26800 + i * 10,
      coins: '100000000000000000000' + nvnmchaind_chain.evm_denom,
      gas_prices: '0.01' + nvnmchaind_chain.evm_denom,
      staked:: validator.staked,
      autostart: 'false',
    }, super.validators),
  },
  relayer: rly_common {
    chains: [
      rly_chain {
        id: 'mantra-canary-net-1',
        ccv_consumer_chain: false,
        gas_price+: {
          denom: chain.evm_denom,
        },
      },
      rly_chain {
        id: 'nvnm-canary-net-1',
        ccv_consumer_chain: true,
        gas_price+: {
          price: 87600000000,
          denom: nvnmchaind_chain.evm_denom,
        },
      },
    ],
  },
}
