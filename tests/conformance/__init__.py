"""Conformance suite for connector plugins.

Any connector wheel that wants to be published as *verified* must pass
every test in this directory. The suite is deliberately connector-agnostic:

- Each test parametrises over the ``conformance_targets`` fixture,
  which yields ``(plugin_cls, sample_config, sample_input, capability)``
  tuples supplied by ``conftest.py``.
- The default fixture ships a reference *echo* connector that passes
  every test \u2014 both a sanity check on the suite and a template
  connector authors can copy.
- Connectors outside this repo run the same suite via
  ``pytest --pyargs tests.conformance`` after installing their wheel;
  they override ``conformance_targets`` in their own ``conftest.py``.
"""
