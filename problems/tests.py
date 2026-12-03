from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from .polygon_api import PolygonAPI
from .S3Testcase import S3Storage
from .storage import BaseStorage, get_storage, get_storage_label


class FakeS3Client:
    """Minimal stand-in for a boto3 S3 client."""

    def __init__(self, existing_keys=(), fail_put=False):
        self.objects = {key: b'old' for key in existing_keys}
        self.fail_put = fail_put
        self.delete_calls = []

    def put_object(self, Bucket, Key, Body):
        if self.fail_put:
            raise RuntimeError('put failed')
        self.objects[Key] = Body

    def get_paginator(self, name):
        assert name == 'list_objects_v2'
        client = self

        class Paginator:
            def paginate(self, Bucket, Prefix):
                keys = sorted(k for k in client.objects if k.startswith(Prefix))
                # two pages to exercise pagination
                half = max(1, len(keys) // 2)
                for chunk in (keys[:half], keys[half:]):
                    yield {'Contents': [{'Key': k} for k in chunk]} if chunk else {}

        return Paginator()

    def delete_objects(self, Bucket, Delete):
        keys = [o['Key'] for o in Delete['Objects']]
        self.delete_calls.append(keys)
        for key in keys:
            self.objects.pop(key, None)


class RecordingStorage(BaseStorage):
    def __init__(self):
        self.events = []

    def upload_blob(self, name, data):
        self.events.append(('upload', name, data))

    def empty_blob(self, db_problem_id):
        self.events.append(('empty', db_problem_id))


class S3StorageTests(SimpleTestCase):
    def test_upload_test_case_uses_input_and_answer_keys(self):
        client = FakeS3Client()
        S3Storage('bucket', client=client).upload_test_case(7, 3, 'in', 'out')
        self.assertEqual(client.objects, {'test_cases/7/03': b'in', 'test_cases/7/03.a': b'out'})

    def test_empty_blob_only_removes_that_problem(self):
        client = FakeS3Client(existing_keys=[
            'test_cases/7/01', 'test_cases/7/01.a', 'test_cases/7/02', 'test_cases/70/01',
        ])
        S3Storage('bucket', client=client).empty_blob(7)
        self.assertEqual(list(client.objects), ['test_cases/70/01'])

    def test_empty_blob_with_nothing_stored_is_a_noop(self):
        client = FakeS3Client()
        S3Storage('bucket', client=client).empty_blob(7)
        self.assertEqual(client.delete_calls, [])

    def test_upload_errors_are_not_swallowed(self):
        storage = S3Storage('bucket', client=FakeS3Client(fail_put=True))
        with self.assertRaises(RuntimeError):
            storage.upload_test_case(1, 1, 'in', 'out')


class StorageFactoryTests(SimpleTestCase):
    @override_settings(STORAGE_PROVIDER='azure')
    def test_label_azure(self):
        self.assertEqual(get_storage_label(), 'Azure Blob Storage')

    @override_settings(STORAGE_PROVIDER='s3')
    def test_label_s3(self):
        self.assertEqual(get_storage_label(), 'Amazon S3')

    @override_settings(STORAGE_PROVIDER='dropbox')
    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            get_storage()

    @override_settings(STORAGE_PROVIDER='s3', AWS_ACCESS_KEY_ID=None, AWS_SECRET_ACCESS_KEY=None,
                       AWS_REGION=None, AWS_S3_BUCKET_NAME=None)
    def test_s3_requires_credentials(self):
        with self.assertRaises(ImproperlyConfigured) as ctx:
            get_storage()
        self.assertIn('AWS_S3_BUCKET_NAME', str(ctx.exception))

    @override_settings(STORAGE_PROVIDER='azure', AZURE_STORAGE_ACCOUNT_URL=None)
    def test_azure_requires_credentials(self):
        with self.assertRaises(ImproperlyConfigured):
            get_storage()

    @override_settings(STORAGE_PROVIDER='s3', AWS_ACCESS_KEY_ID='k', AWS_SECRET_ACCESS_KEY='s',
                       AWS_REGION='us-east-1', AWS_S3_BUCKET_NAME='b', AWS_S3_ENDPOINT_URL=None)
    def test_s3_provider_is_built_from_settings(self):
        with mock.patch('problems.S3Testcase.S3Storage.__init__', return_value=None) as init:
            storage = get_storage()
        self.assertIsInstance(storage, S3Storage)
        init.assert_called_once_with(
            bucket_name='b', region_name='us-east-1', access_key_id='k',
            secret_access_key='s', endpoint_url=None,
        )


class MigrateToStorageTests(SimpleTestCase):
    def setUp(self):
        with override_settings(POLYGON_API_KEY='k', POLYGON_API_SECRET='s'):
            self.api = PolygonAPI()

    def test_clears_old_objects_before_uploading_and_skips_incomplete_tests(self):
        tests = [
            {'input': 'a', 'output': 'b'},
            {'input': '', 'output': 'x'},      # skipped
            {'input': 'c', 'output': 'd'},
        ]
        storage = RecordingStorage()
        with mock.patch.object(self.api, 'get_test_cases_from_redis', return_value=tests), \
                mock.patch.object(self.api, 'upload_custom_checker') as checker:
            self.api.migrate_to_storage('123', db_problem_id=9, storage=storage)

        self.assertEqual(storage.events[0], ('empty', 9))
        uploaded = [e[1] for e in storage.events if e[0] == 'upload']
        self.assertEqual(uploaded, ['test_cases/9/01', 'test_cases/9/01.a',
                                    'test_cases/9/03', 'test_cases/9/03.a'])
        checker.assert_called_once_with('123', storage, 9)

    def test_falls_back_to_polygon_when_cache_is_empty(self):
        storage = RecordingStorage()
        with mock.patch.object(self.api, 'get_test_cases_from_redis', return_value=None), \
                mock.patch.object(self.api, 'get_all_test_cases',
                                  return_value=[{'input': 'a', 'output': 'b'}]) as fetch, \
                mock.patch.object(self.api, 'store_test_cases_in_redis') as store, \
                mock.patch.object(self.api, 'upload_custom_checker'):
            self.api.migrate_to_storage('123', db_problem_id=1, storage=storage)
        fetch.assert_called_once()
        store.assert_called_once()
