import os

from app.testing import load_test_database_url


TEST_DATABASE_URL, TEST_DATABASE_NAME = load_test_database_url()
os.environ["CALMOPS_TEST_DATABASE_URL"] = TEST_DATABASE_URL
os.environ["CALMOPS_TEST_DATABASE_NAME"] = TEST_DATABASE_NAME
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
