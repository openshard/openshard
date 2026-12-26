from __future__ import annotations

import unittest

from openshard.scoring.requirements import (
    requirements_from_category,
)


class TestRequirementsFromCategory(unittest.TestCase):

    def test_security(self):
        req = requirements_from_category("security")
        self.assertTrue(req.security_sensitive)
        self.assertEqual(req.complexity, "complex")
        self.assertEqual(req.min_context_window, 100_000)
        self.assertIsNone(req.preferred_max_cost_per_m)

    def test_complex(self):
        req = requirements_from_category("complex")
        self.assertEqual(req.complexity, "complex")
        self.assertEqual(req.min_context_window, 100_000)
        self.assertFalse(req.security_sensitive)
        self.assertIsNone(req.preferred_max_cost_per_m)

    def test_visual(self):
        req = requirements_from_category("visual")
        self.assertTrue(req.needs_vision)
        self.assertFalse(req.security_sensitive)
        self.assertIsNone(req.preferred_max_cost_per_m)

    def test_boilerplate(self):
        req = requirements_from_category("boilerplate")
        self.assertEqual(req.complexity, "simple")
        self.assertEqual(req.preferred_max_cost_per_m, 2.0)
        self.assertFalse(req.security_sensitive)

    def test_standard(self):
        req = requirements_from_category("standard")
        self.assertEqual(req.complexity, "standard")
        self.assertEqual(req.preferred_max_cost_per_m, 1.5)
        self.assertIsNone(req.min_context_window)
        self.assertFalse(req.security_sensitive)
