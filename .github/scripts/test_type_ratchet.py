import unittest

from type_ratchet import compare


class CompareTest(unittest.TestCase):
    def test_more_errors_or_a_new_file_with_errors_is_worse(self):
        self.assertEqual(compare({"a.py": 3, "new.py": 1}, {"a.py": 2}), (["a.py", "new.py"], []))

    def test_fewer_errors_or_a_deleted_file_is_better(self):
        self.assertEqual(compare({"a.py": 1}, {"a.py": 2, "gone.py": 4}), ([], ["a.py", "gone.py"]))

    def test_the_same_counts_pass(self):
        self.assertEqual(compare({"a.py": 2}, {"a.py": 2}), ([], []))


if __name__ == "__main__":
    unittest.main()
