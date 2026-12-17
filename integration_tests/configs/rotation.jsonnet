// pqc.jsonnet with a single validator
local config = import 'pqc.jsonnet';

config {
  'mantra-canary-net-1'+: {
    validators: [super.validators[0]],
  },
}
