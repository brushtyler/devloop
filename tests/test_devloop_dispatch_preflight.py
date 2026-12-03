"""devloop: readiness check moved to ``devloop/dispatch_preflight.py`` (#294, step S4 of #261).

The move changes no behaviour: the tests of the readiness check call the methods on
``Dispatcher``, which inherits them from the mixin. Since step S7 (#297) they import the
module-level names from ``devloop.dispatch_preflight``, and ``devloop.dispatcher`` no longer
re-exports them. Here only what the move adds is checked: where the names live, the composition
of ``Dispatcher`` and the documentation map of the new module.
"""

import unittest

from devloop import dispatch_preflight, dispatcher

from helpers import devloop_project

# Every module-level name the move took out of devloop/dispatcher.py.
MOVED = ('devloop_text', 'normalize_preflight')
# Every method of Dispatcher the move took into the mixin.
METHODS = ('_preflight_records', '_published', '_ledger_record', '_automatic',
           '_recheck_requested', '_owns_block', '_owned_block', '_preflight_view',
           '_publish_preflight', '_do_preflight', '_do_preflight_block')


class DispatchPreflightModuleTests(unittest.TestCase):
    def test_every_moved_name_lives_in_the_module(self):
        for name in MOVED:
            with self.subTest(name=name):
                self.assertTrue(hasattr(dispatch_preflight, name))
                self.assertEqual(getattr(dispatch_preflight, name).__module__,
                                 'devloop.dispatch_preflight')

    def test_the_dispatcher_inherits_the_methods_from_the_mixin(self):
        self.assertTrue(issubclass(dispatcher.Dispatcher, dispatch_preflight.PreflightMixin))
        for name in METHODS:
            with self.subTest(name=name):
                self.assertIn(name, vars(dispatch_preflight.PreflightMixin))
                self.assertNotIn(name, vars(dispatcher.Dispatcher))
                self.assertIs(getattr(dispatcher.Dispatcher, name),
                              getattr(dispatch_preflight.PreflightMixin, name))

    def test_the_documentation_map_covers_the_module(self):
        docs = devloop_project.load().docs
        self.assertEqual(dict(docs.entries)['devloop/dispatch_preflight.py'],
                         dict(docs.entries)['devloop/dispatcher.py'])
        self.assertEqual(sorted(docs.documents(['devloop/dispatch_preflight.py'])),
                         sorted(docs.documents(['devloop/dispatcher.py'])))


if __name__ == '__main__':
    unittest.main()
