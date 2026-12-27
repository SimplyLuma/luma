# SPDX-License-Identifier: Apache-2.0
"""The question about what an app's older version got after its data had moved."""
import unittest

from luma_depot.app_data_review import ADD_WORDS, left_behind


def item(words, count, entries=()):
    return {'left_behind': {'words': words, 'count': count}, 'native': {'entries': list(entries)}}


class Question(unittest.TestCase):
    def test_plain_words(self):
        title, body, words = left_behind('Leaf', {'items': [item('2 books', 2, ('Emma', 'Walden'))]})
        self.assertEqual(title, 'Leaf has 2 books from before. Add them?')
        self.assertTrue(body.startswith('Emma, Walden. What you have in Leaf now stays.'))
        self.assertEqual(words, ADD_WORDS)
        self.assertEqual(left_behind('Leaf', {'items': [item('1 book', 1)]})[0], 'Leaf has 1 book from before. Add it?')

    def test_a_first_import_keeps_its_own_question(self):
        self.assertIsNone(left_behind('Clock', {'items': [{'native': {}, 'sandbox': {}}]}))


if __name__ == '__main__':
    unittest.main()
