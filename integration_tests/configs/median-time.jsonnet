local config = import 'default.jsonnet';

config {
  'mantra-canary-net-1'+: {
    // two validators of equal power, so each precommit holds exactly half
    validators: super.validators[0:2],
  },
}
