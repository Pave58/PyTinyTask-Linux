import unittest

from utils.key_names import format_key_display, vk_to_key_string


class KeyNamesTests(unittest.TestCase):
    def test_vk_to_key_string_covers_oem_numpad_and_extended_function_keys(self):
        self.assertEqual(vk_to_key_string(0xBA), ';')
        self.assertEqual(vk_to_key_string(0x60), 'np0')
        self.assertEqual(vk_to_key_string(0x7C), 'Key.f13')

    def test_format_key_display_prefers_vk_name_for_vk_placeholders(self):
        self.assertEqual(format_key_display({'key': '<vk:186>', 'vk': 0xBA}), ';')
        self.assertEqual(format_key_display({'key': '<vk:174>', 'vk': 0xAE}), 'VOL+')

    def test_format_key_display_compacts_large_key_names_for_timeline(self):
        self.assertEqual(format_key_display({'key': 'Key.backspace'}, max_chars=4), 'BKSP')
        self.assertEqual(format_key_display({'key': 'Key.enter'}, max_chars=4), 'ENT')


if __name__ == '__main__':
    unittest.main()
