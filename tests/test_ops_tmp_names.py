"""The filters of the lines of ops/host/check-host.sh in the tests do not depend on the random
name of the temporary directory (#1220).

``OpsTestCase`` (tests/helpers/ops.py) creates the directory of each test with
``tempfile.mkdtemp(prefix='ops-test-')``, whose random suffix may contain a short word a filter
looks for: with ``sudo`` in it, the filter of the errors of sudo of
``test_the_classic_sudo_passes_the_environment`` took the expected lines on the owner of the
files of the test, and the test failed on the CI of ``main``. Here the directory has the word in
its prefix (``tmp_prefix`` of ``OpsTestCase``), and the tests of
tests/test_ops_check_host_keys.py run on it unchanged.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new. It imports the module of the tests of the keys,
not its class, so that the tests of ``CheckHostKeysTests`` do not run twice.
"""
import unittest

import test_ops_check_host_keys as keys
from helpers.ops import CheckHostCase


class SudoInTheTemporaryDirectoryTests(CheckHostCase):
    """A temporary directory whose name contains ``sudo``: the lines of check-host.sh on the
    files of the test carry the word, and the filter of the errors of sudo must not take them."""

    tmp_prefix = 'ops-test-sudo-'
    real_sudo = keys.CheckHostKeysTests.real_sudo
    check_for_real = keys.CheckHostKeysTests.check_for_real

    def test_the_classic_sudo_passes_with_sudo_in_the_temporary_directory(self):
        self.assertIn('sudo', self.tmp.name)
        keys.CheckHostKeysTests.test_the_classic_sudo_passes_the_environment(self)


class SudoersInTheTemporaryDirectoryTests(CheckHostCase):
    """A temporary directory whose name contains ``sudoers``: ``check`` of ``CheckHostCase``
    leaves out the lines on the sudoers of the test, not every line on a file of the test."""

    tmp_prefix = 'ops-test-sudoers-'

    def test_a_key_error_stays_with_sudoers_in_the_temporary_directory(self):
        self.assertIn('sudoers', self.tmp.name)
        keys.CheckHostKeysTests.test_a_key_readable_by_others_is_an_error(self)


if __name__ == '__main__':
    unittest.main()
