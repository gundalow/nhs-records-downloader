import unittest
from unittest.mock import patch, MagicMock
import os
import tempfile
import shutil

from nhs_records_downloader import NHSRecordsDownloader

class TestNHSRecordsDownloader(unittest.TestCase):
    def setUp(self):
        self.options = {
            "sections": [],
            "verbose": False,
            "skip_details": True,
            "test_login": True
        }

    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_driver')
    @patch('nhs_records_downloader.NHSRecordsDownloader.check_rate_limit_lock')
    @patch('nhs_records_downloader.NHSRecordsDownloader.load_download_history')
    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_download_directory')
    def test_parse_date_to_filename(self, mock_setup_dir, mock_load_hist, mock_lock, mock_setup_driver):
        downloader = NHSRecordsDownloader(self.options)

        # Correctly parses month names
        self.assertEqual(downloader.parse_date_to_filename("21 July 2025"), "2025-07-21")
        self.assertEqual(downloader.parse_date_to_filename("01 December 2024"), "2024-12-01")
        self.assertEqual(downloader.parse_date_to_filename("5 Jan 2023"), "2023-01-05")

        # Falls back to today's date for invalid formats
        invalid_parsed = downloader.parse_date_to_filename("not a date")
        self.assertRegex(invalid_parsed, r'^\d{4}-\d{2}-\d{2}$')

    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_driver')
    @patch('nhs_records_downloader.NHSRecordsDownloader.check_rate_limit_lock')
    @patch('nhs_records_downloader.NHSRecordsDownloader.load_download_history')
    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_download_directory')
    def test_generate_document_filename(self, mock_setup_dir, mock_load_hist, mock_lock, mock_setup_driver):
        downloader = NHSRecordsDownloader(self.options)
        filename = downloader.generate_document_filename("2025-07-21", "Letter", "pdf")

        # Format should be YYYY-MM-DD_doctype_uniqueid.ext
        self.assertTrue(filename.startswith("2025-07-21_letter_"))
        self.assertTrue(filename.endswith(".pdf"))
        # Check there is a hex unique id of 8 characters (4 bytes)
        parts = filename.split('_')
        self.assertEqual(len(parts), 3)
        self.assertEqual(len(parts[2].split('.')[0]), 8)

    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_driver')
    @patch('nhs_records_downloader.NHSRecordsDownloader.check_rate_limit_lock')
    @patch('nhs_records_downloader.NHSRecordsDownloader.load_download_history')
    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_download_directory')
    def test_generate_document_key(self, mock_setup_dir, mock_load_hist, mock_lock, mock_setup_driver):
        downloader = NHSRecordsDownloader(self.options)

        # Uses ID if present
        key_with_id = downloader.generate_document_key("12345", "Some Letter", "2025-07-21")
        self.assertEqual(key_with_id, "doc_12345")

        # Generates fallback MD5 hex key if ID is absent
        key_without_id = downloader.generate_document_key("", "Some Letter", "2025-07-21")
        self.assertTrue(key_without_id.startswith("doc_"))
        self.assertEqual(len(key_without_id), 17) # 'doc_' (4) + 13 hex characters

    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_driver')
    @patch('nhs_records_downloader.NHSRecordsDownloader.check_rate_limit_lock')
    @patch('nhs_records_downloader.NHSRecordsDownloader.load_download_history')
    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_download_directory')
    def test_document_already_downloaded(self, mock_setup_dir, mock_load_hist, mock_lock, mock_setup_driver):
        downloader = NHSRecordsDownloader(self.options)
        downloader.download_history = {
            "doc_12345": {
                "title": "Some Letter",
                "date": "2025-07-21",
                "filename": "2025-07-21_letter_abcdef.pdf"
            }
        }

        self.assertTrue(downloader.document_already_downloaded("12345", "Some Letter", "2025-07-21"))
        self.assertFalse(downloader.document_already_downloaded("99999", "Other Letter", "2025-07-21"))

    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_driver')
    @patch('nhs_records_downloader.NHSRecordsDownloader.check_rate_limit_lock')
    @patch('nhs_records_downloader.NHSRecordsDownloader.load_download_history')
    @patch('nhs_records_downloader.NHSRecordsDownloader.setup_download_directory')
    def test_init_with_no_options(self, mock_setup_dir, mock_load_hist, mock_lock, mock_setup_driver):
        downloader = NHSRecordsDownloader()
        self.assertEqual(downloader.options, {})

if __name__ == '__main__':
    unittest.main()
